// SPDX-License-Identifier: MIT
// macOS 12+: local H.264, HEVC 8/10-bit, VP9 8/10-bit. No display or network.
// VT flags alone are NOT proof of Iris execution. Default mode also checks Yudi counters.
#import <AVFoundation/AVFoundation.h>
#import <VideoToolbox/VideoToolbox.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

enum { MaxFixtureFrames = 1800 };
typedef struct {
    uint32_t ok, err, sessions, active, recoveries;
    const char *prefix;
} Counters;

static bool parseField(const char *text, const char *key, uint32_t *out) {
    const size_t n = strlen(key);
    for (const char *p = text; (p = strstr(p, key)); p += n) {
        if (p != text && p[-1] != ' ' && p[-1] != '\t') continue;
        if (p[n] != '=') continue;
        char *end = NULL;
        unsigned long long v = strtoull(p + n + 1, &end, 10);
        if (!end || (*end && *end != ' ' && *end != '\t' && *end != '\n') || v > UINT32_MAX) return false;
        *out = (uint32_t)v;
        return true;
    }
    return false;
}

static bool readCounters(Counters *counters, FourCharCode codec) {
    char text[1024] = {0};
    size_t len = sizeof(text) - 1;
    if (sysctlbyname("kern.yudi_video", text, &len, NULL, 0) != 0) {
        perror("kern.yudi_video");
        return false;
    }
    uint32_t vpu = 0, rc = 1, vt = 0;
    if (!parseField(text, "vpu", &vpu) || !parseField(text, "rc", &rc) || !parseField(text, "vt", &vt) ||
        !parseField(text, "recoveries", &counters->recoveries))
        return false;
    counters->prefix = codec == kCMVideoCodecType_HEVC ? "hevc" :
                       codec == kCMVideoCodecType_VP9 ? "vp9" : "h264";
    char key[32];
    snprintf(key, sizeof key, "%s_ok", counters->prefix);
    if (!parseField(text, key, &counters->ok)) return false;
    snprintf(key, sizeof key, "%s_err", counters->prefix);
    if (!parseField(text, key, &counters->err)) return false;
    snprintf(key, sizeof key, "%s_sessions", counters->prefix);
    if (!parseField(text, key, &counters->sessions)) return false;
    snprintf(key, sizeof key, "%s_active", counters->prefix);
    if (!parseField(text, key, &counters->active)) return false;
    return vpu == 6 && rc == 0 && vt == 2;
}

typedef struct {
    pthread_mutex_t lock;
    size_t width, height;
    int32_t fps;
    unsigned expectFrames;
    bool smoke, tenBit, seen[MaxFixtureFrames];
    unsigned callbacks, decoded, dropped, errors;
    OSStatus firstError;
    uint64_t signature;
} Stats;

static bool samplePlanes(CVPixelBufferRef image, Stats *s, int64_t time, uint64_t *digest) {
    const OSType fmt = CVPixelBufferGetPixelFormatType(image);
    const bool wide = fmt == kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange ||
                      fmt == kCVPixelFormatType_420YpCbCr10BiPlanarFullRange;
    const bool nv12 = fmt == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange ||
                      fmt == kCVPixelFormatType_420YpCbCr8BiPlanarFullRange;
    if ((s->tenBit ? !wide : !nv12) ||
        CVPixelBufferGetWidth(image) != s->width || CVPixelBufferGetHeight(image) != s->height ||
        CVPixelBufferGetPlaneCount(image) != 2 ||
        CVPixelBufferLockBaseAddress(image, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess)
        return false;
    bool valid = true;
    uint64_t hash = UINT64_C(14695981039346656037) ^ (uint64_t)time;
    for (size_t p = 0; p < 2; ++p) {
        const uint8_t *base = CVPixelBufferGetBaseAddressOfPlane(image, p);
        size_t stride = CVPixelBufferGetBytesPerRowOfPlane(image, p), lines = s->height >> p;
        const size_t minStride = s->tenBit ? s->width * 2 : s->width;
        if (!base || stride < minStride || CVPixelBufferGetHeightOfPlane(image, p) < lines) {
            valid = false;
            break;
        }
        for (size_t y = 0; y < lines; y += 23) {
            for (size_t x = 0; x < s->width; x += 29) {
                if (s->tenBit) {
                    uint16_t sample = 0;
                    memcpy(&sample, base + y * stride + x * 2, 2);
                    hash = (hash ^ sample) * UINT64_C(1099511628211);
                } else {
                    hash = (hash ^ base[y * stride + x]) * UINT64_C(1099511628211);
                }
            }
        }
    }
    *digest = hash;
    return CVPixelBufferUnlockBaseAddress(image, kCVPixelBufferLock_ReadOnly) == kCVReturnSuccess && valid;
}

static void output(void *ctx, void *source, OSStatus status, VTDecodeInfoFlags flags,
                   CVImageBufferRef image, CMTime pts, CMTime duration) {
    (void)source;
    (void)duration;
    Stats *s = ctx;
    uint64_t hash = 0;
    bool dropped = (flags & kVTDecodeInfo_FrameDropped) != 0;
    bool valid = !status && !dropped && image && CMTIME_IS_NUMERIC(pts);
    int64_t frame = 0;
    if (valid) {
        CMTime tick = CMTimeConvertScale(pts, s->smoke ? 1000000 : s->fps, kCMTimeRoundingMethod_Default);
        frame = tick.value;
        valid = CMTIME_IS_NUMERIC(tick) && (s->smoke ||
            (frame >= 0 && (unsigned)frame < s->expectFrames && CMTimeCompare(tick, pts) == 0));
        if (valid) valid = samplePlanes(image, s, frame, &hash);
    }
    pthread_mutex_lock(&s->lock);
    s->callbacks++;
    if (status && !s->firstError) s->firstError = status;
    if (dropped) {
        s->dropped++;
    } else if (!valid || (!s->smoke && s->seen[frame])) {
        s->errors++;
    } else {
        if (!s->smoke) s->seen[frame] = true;
        s->decoded++;
        s->signature ^= hash;
    }
    pthread_mutex_unlock(&s->lock);
}

static bool supportedCodec(FourCharCode codec) {
    return codec == kCMVideoCodecType_H264 || codec == kCMVideoCodecType_HEVC ||
           codec == kCMVideoCodecType_VP9;
}

static int decode(AVAsset *asset, AVAssetTrack *track, bool smoke, bool software, bool vtOnly,
                  unsigned expectFrames, int32_t expectFps, int expectW, int expectH, int forceTenBit) {
    NSError *error = nil;
    AVAssetReader *reader = [[AVAssetReader alloc] initWithAsset:asset error:&error];
    AVAssetReaderTrackOutput *src = [[AVAssetReaderTrackOutput alloc] initWithTrack:track outputSettings:nil];
    src.alwaysCopiesSampleData = NO;
    if (![reader canAddOutput:src] || ![reader startReading]) {
        fprintf(stderr, "reader unavailable (error=%ld)\n", (long)(error ? error.code : reader.error.code));
        return 2;
    }
    CMFormatDescriptionRef firstFormat = NULL;
    FourCharCode codec = 0;
    bool tenBit = forceTenBit > 0;
    {
        CMSampleBufferRef sample = [src copyNextSampleBuffer];
        if (!sample) {
            fprintf(stderr, "empty video track\n");
            return 2;
        }
        firstFormat = CMSampleBufferGetFormatDescription(sample);
        codec = firstFormat ? CMFormatDescriptionGetMediaSubType(firstFormat) : 0;
        CFRelease(sample);
        [reader cancelReading];
        reader = [[AVAssetReader alloc] initWithAsset:asset error:&error];
        src = [[AVAssetReaderTrackOutput alloc] initWithTrack:track outputSettings:nil];
        src.alwaysCopiesSampleData = NO;
        if (![reader canAddOutput:src] || ![reader startReading]) return 2;
    }
    if (!supportedCodec(codec)) {
        fprintf(stderr, "Unsupported codec. AV1 stays unpublished on SM8475.\n");
        return 2;
    }
    if (codec == kCMVideoCodecType_HEVC || codec == kCMVideoCodecType_VP9) {
        CMFormatDescriptionRef fmt = (__bridge CMFormatDescriptionRef)track.formatDescriptions.firstObject;
        CFDictionaryRef ext = fmt ? CMFormatDescriptionGetExtensions(fmt) : NULL;
        CFDictionaryRef atoms = ext ? CFDictionaryGetValue(ext, kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms) : NULL;
        if (atoms && codec == kCMVideoCodecType_HEVC) {
            CFDataRef hvcC = CFDictionaryGetValue(atoms, CFSTR("hvcC"));
            if (hvcC && CFDataGetLength(hvcC) >= 19) tenBit = (CFDataGetBytePtr(hvcC)[17] & 7) != 0;
        } else if (atoms && codec == kCMVideoCodecType_VP9) {
            CFDataRef vpcC = CFDictionaryGetValue(atoms, CFSTR("vpcC"));
            if (vpcC && CFDataGetLength(vpcC) >= 7) tenBit = ((CFDataGetBytePtr(vpcC)[6] >> 4) & 0x0f) == 10;
        }
    }

    const bool requireIris = !software && !vtOnly;
    Counters before = {0}, after = {0};
    if (requireIris && !readCounters(&before, codec)) {
        fprintf(stderr, "Iris not ready: need kern.yudi_video vpu=6 rc=0 vt=2 and per-codec counters.\n");
        return 1;
    }
    if (requireIris && before.active) {
        fprintf(stderr, "Another %s session is active. Close players and retry.\n", before.prefix);
        return 1;
    }

    NSDictionary *spec = software
        ? @{(__bridge NSString *)kVTVideoDecoderSpecification_EnableHardwareAcceleratedVideoDecoder: @NO}
        : @{(__bridge NSString *)kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder: @YES};
    OSType pix = tenBit ? kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange
                        : kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
    NSDictionary *attrs = @{(__bridge NSString *)kCVPixelBufferPixelFormatTypeKey: @(pix)};
    Stats stats = {.lock = PTHREAD_MUTEX_INITIALIZER, .fps = expectFps, .expectFrames = expectFrames,
                   .smoke = smoke, .tenBit = tenBit};
    VTDecompressionOutputCallbackRecord cb = {output, &stats};
    VTDecompressionSessionRef session = NULL;
    OSStatus status = 0, finish = 0, wait = 0, property = 0;
    unsigned submitted = 0;
    bool invalid = false, hardware = false, known = false;
    uint64_t start = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    while (!invalid && !status) {
        @autoreleasepool {
            CMSampleBufferRef sample = [src copyNextSampleBuffer];
            if (!sample) break;
            CMItemCount n = CMSampleBufferGetNumSamples(sample);
            if (n == 0) {
                CFRelease(sample);
                continue;
            }
            CMFormatDescriptionRef format = CMSampleBufferGetFormatDescription(sample);
            if (!format || CMFormatDescriptionGetMediaSubType(format) != codec ||
                n != 1 || (!smoke && submitted >= expectFrames)) {
                invalid = true;
            } else if (!session) {
                CMVideoDimensions d = CMVideoFormatDescriptionGetDimensions(format);
                if (d.width <= 0 || d.height <= 0 ||
                    (!smoke && expectW && (d.width != expectW || d.height != expectH))) {
                    invalid = true;
                } else {
                    stats.width = d.width;
                    stats.height = d.height;
                    status = VTDecompressionSessionCreate(NULL, format, (__bridge CFDictionaryRef)spec,
                        (__bridge CFDictionaryRef)attrs, &cb, &session);
                    if (status) fprintf(stderr, "VTDecompressionSessionCreate failed: %d\n", (int)status);
                }
            }
            if (!invalid && !status && session) {
                status = VTDecompressionSessionDecodeFrame(session, sample,
                    kVTDecodeFrame_EnableAsynchronousDecompression, NULL, NULL);
                if (!status) submitted++;
            }
            CFRelease(sample);
        }
    }
    if (!invalid && !status && reader.status != AVAssetReaderStatusCompleted) {
        fprintf(stderr, "asset read incomplete (error=%ld)\n", (long)reader.error.code);
        invalid = true;
    }
    if (session) {
        finish = VTDecompressionSessionFinishDelayedFrames(session);
        wait = VTDecompressionSessionWaitForAsynchronousFrames(session);
        CFTypeRef value = NULL;
        property = VTSessionCopyProperty(session, kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder,
                                         NULL, &value);
        known = !property && value && CFGetTypeID(value) == CFBooleanGetTypeID();
        hardware = known && CFBooleanGetValue((CFBooleanRef)value);
        if (value) CFRelease(value);
        VTDecompressionSessionInvalidate(session);
        CFRelease(session);
    }
    double elapsed = (clock_gettime_nsec_np(CLOCK_MONOTONIC) - start) / 1e9;
    pthread_mutex_destroy(&stats.lock);
    bool selected = software ? ((known && !hardware) || property == kVTPropertyNotSupportedErr)
                             : (known && hardware);
    bool ok = !invalid && !status && !finish && !wait && selected &&
        submitted && submitted == stats.callbacks && submitted == stats.decoded &&
        !stats.errors && !stats.dropped && (smoke || submitted == expectFrames);
    const char *codecName = codec == kCMVideoCodecType_HEVC ? "hevc" :
                            codec == kCMVideoCodecType_VP9 ? "vp9" : "h264";
    printf("vt_result=%s mode=%s codec=%s tenbit=%s width=%zu height=%zu vt_hw=%s "
           "submitted=%u callbacks=%u decoded=%u drops=%u errors=%u sample=%016" PRIx64 " "
           "status=%d callback_status=%d finish=%d wait=%d property=%d wall_s=%.3f fps=%.2f\n",
           ok ? "OK" : "FAIL", software ? "software" : "require-hardware", codecName, tenBit ? "yes" : "no",
           stats.width, stats.height, known ? (hardware ? "yes" : "no") : "unknown",
           submitted, stats.callbacks, stats.decoded, stats.dropped, stats.errors, stats.signature,
           (int)status, (int)stats.firstError, (int)finish, (int)wait, (int)property,
           elapsed, elapsed > 0 ? stats.decoded / elapsed : 0.0);
    if (invalid) fprintf(stderr, "Invalid input. Use a local single-track H.264, HEVC or VP9 fixture.\n");
    if (requireIris) {
        if (!readCounters(&after, codec)) {
            fprintf(stderr, "Iris counters unavailable after decode.\n");
            return 1;
        }
        uint32_t frames = after.ok - before.ok, errors = after.err - before.err;
        uint32_t sessions = after.sessions - before.sessions;
        uint32_t recoveries = after.recoveries - before.recoveries;
        ok = ok && frames == stats.decoded && !errors && sessions == 1 && !recoveries;
        printf("iris_result=%s %s_ok_delta=%" PRIu32 " %s_err_delta=%" PRIu32
               " sessions_delta=%" PRIu32 " recoveries_delta=%" PRIu32 "\n",
               ok ? "OK" : "FAIL", after.prefix, frames, after.prefix, errors, sessions, recoveries);
        if (!ok) fprintf(stderr, "Close all other players before retesting: counters are system-wide.\n");
    } else {
        puts("iris_result=NOT_CHECKED");
    }
    return ok ? 0 : 1;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        bool software = false, smoke = false, vtOnly = false;
        unsigned frames = 0;
        int32_t fps = 30;
        int width = 0, height = 0, tenBit = -1;
        int i = 1;
        for (; i < argc; ++i) {
            if (!strcmp(argv[i], "--smoke")) smoke = true;
            else if (!strcmp(argv[i], "--software")) software = true;
            else if (!strcmp(argv[i], "--vt-only")) vtOnly = true;
            else if (!strcmp(argv[i], "--frames") && i + 1 < argc) frames = (unsigned)atoi(argv[++i]);
            else if (!strcmp(argv[i], "--fps") && i + 1 < argc) fps = atoi(argv[++i]);
            else if (!strcmp(argv[i], "--width") && i + 1 < argc) width = atoi(argv[++i]);
            else if (!strcmp(argv[i], "--height") && i + 1 < argc) height = atoi(argv[++i]);
            else if (!strcmp(argv[i], "--tenbit")) tenBit = 1;
            else break;
        }
        if (i + 1 != argc || argv[i][0] == '-' || (software && vtOnly) || fps <= 0 ||
            frames > MaxFixtureFrames) {
            fprintf(stderr, "usage: %s [--smoke] [--software | --vt-only] [--frames N] [--fps N] "
                            "[--width W] [--height H] [--tenbit] local-video.mp4\n", argv[0]);
            return 2;
        }
        if (!frames) frames = smoke ? MaxFixtureFrames : 1800;
        alarm(300);
        NSURL *url = [NSURL fileURLWithFileSystemRepresentation:argv[i] isDirectory:NO relativeToURL:nil];
        AVURLAsset *asset = [AVURLAsset URLAssetWithURL:url options:nil];
        [asset loadTracksWithMediaType:AVMediaTypeVideo completionHandler:^(NSArray<AVAssetTrack *> *tracks, NSError *error) {
            @autoreleasepool {
                if (error || tracks.count != 1) {
                    fprintf(stderr, "Expected one video track (error=%ld)\n", (long)error.code);
                    exit(2);
                }
                exit(decode(asset, tracks.firstObject, smoke, software, vtOnly, frames, fps, width, height, tenBit));
            }
        }];
        dispatch_main();
    }
}
