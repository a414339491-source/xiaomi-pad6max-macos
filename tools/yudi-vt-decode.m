// SPDX-License-Identifier: MIT
// macOS 12+, local progressive H.264, 8-bit 4:2:0. No display or network needed.
// xcrun clang -fobjc-arc -O2 tools/yudi-vt-decode.m -framework Foundation -framework AVFoundation -framework CoreMedia -framework CoreVideo -framework VideoToolbox -o /tmp/yudi-vt-decode
// Default fixture: 1920x1080, 1800 frames, PTS 0..1799/30. --smoke relaxes fixture checks.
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

enum { FixtureFrames = 1800 };
typedef struct {
    uint32_t ok, err, sessions, active, recoveries;
} Counters;

static bool readCounters(Counters *counters) {
    char text[1024] = {0};
    size_t len = sizeof(text) - 1;
    if (sysctlbyname("kern.yudi_video", text, &len, NULL, 0) != 0) {
        perror("kern.yudi_video");
        return false;
    }
    static const char *const keys[] = {"vpu", "rc", "vt", "h264_ok", "h264_err",
                                       "h264_sessions", "h264_active", "recoveries"};
    enum { FieldCount = sizeof(keys) / sizeof(keys[0]) };
    uint32_t fields[FieldCount] = {0};
    bool seen[FieldCount] = {false};
    char *next = NULL;
    for (char *token = strtok_r(text, " \t\n", &next); token; token = strtok_r(NULL, " \t\n", &next)) {
        char *value = strchr(token, '=');
        if (!value) continue;
        *value++ = 0;
        for (size_t i = 0; i < FieldCount; i++) {
            if (strcmp(token, keys[i])) continue;
            if (seen[i] || *value < '0' || *value > '9') return false;
            char *end;
            unsigned long long n = strtoull(value, &end, 10);
            if (*end || n > UINT32_MAX) return false;
            fields[i] = (uint32_t)n;
            seen[i] = true;
            break;
        }
    }
    for (size_t i = 0; i < FieldCount; i++) if (!seen[i]) return false;
    counters->ok = fields[3];
    counters->err = fields[4];
    counters->sessions = fields[5];
    counters->active = fields[6];
    counters->recoveries = fields[7];
    return fields[0] == 6 && fields[1] == 0 && fields[2] == 2;
}

typedef struct {
    pthread_mutex_t lock;
    size_t width, height;
    bool smoke, seen[FixtureFrames];
    unsigned callbacks, decoded, dropped, errors;
    OSStatus firstError;
    uint64_t signature;
} Stats;

// Sample Y and interleaved UV on a sparse grid. Ignore stride padding. Combine
// timestamps with pixels before XOR so reordered asynchronous delivery is OK.
static bool sampleNV12(CVPixelBufferRef image, size_t w, size_t h, int64_t time, uint64_t *digest) {
    if (CVPixelBufferGetPixelFormatType(image) != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange ||
        CVPixelBufferGetWidth(image) != w || CVPixelBufferGetHeight(image) != h ||
        CVPixelBufferGetPlaneCount(image) != 2 ||
        CVPixelBufferLockBaseAddress(image, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess)
        return false;
    bool valid = true;
    uint64_t hash = UINT64_C(14695981039346656037) ^ (uint64_t)time;
    for (size_t p = 0; p < 2; ++p) {
        const uint8_t *base = CVPixelBufferGetBaseAddressOfPlane(image, p);
        size_t stride = CVPixelBufferGetBytesPerRowOfPlane(image, p), lines = h >> p;
        if (!base || stride < w || CVPixelBufferGetHeightOfPlane(image, p) < lines) {
            valid = false;
            break;
        }
        for (size_t y = 0; y < lines; y += 23)
            for (size_t x = 0; x < w; x += 29)
                hash = (hash ^ base[y * stride + x]) * UINT64_C(1099511628211);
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
        CMTime tick = CMTimeConvertScale(pts, s->smoke ? 1000000 : 30, kCMTimeRoundingMethod_Default);
        frame = tick.value;
        valid = CMTIME_IS_NUMERIC(tick) && (s->smoke ||
            (frame >= 0 && frame < FixtureFrames && CMTimeCompare(tick, pts) == 0));
        if (valid) valid = sampleNV12(image, s->width, s->height, frame, &hash);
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

static int decode(AVAsset *asset, AVAssetTrack *track, bool smoke, bool software, bool vtOnly) {
    const bool requireIris = !software && !vtOnly;
    Counters before = {0}, after = {0};
    if (requireIris && !readCounters(&before)) {
        fprintf(stderr, "Iris not ready: need kern.yudi_video vpu=6 rc=0 vt=2 and H.264 counters. "
                        "--vt-only checks only the VT API.\n");
        return 1;
    }
    if (requireIris && before.active) {
        fprintf(stderr, "Another H.264 session is active. Close players and retry.\n");
        return 1;
    }
    NSError *error = nil;
    AVAssetReader *reader = [[AVAssetReader alloc] initWithAsset:asset error:&error];
    // nil preserves compressed AVC samples. Never let AVAssetReader decode first.
    AVAssetReaderTrackOutput *src = [[AVAssetReaderTrackOutput alloc] initWithTrack:track outputSettings:nil];
    src.alwaysCopiesSampleData = NO;
    if (![reader canAddOutput:src]) {
        fprintf(stderr, "reader unavailable (error=%ld)\n", (long)error.code);
        return 2;
    }
    [reader addOutput:src];
    if (![reader startReading]) {
        fprintf(stderr, "reader failed to start (error=%ld)\n", (long)reader.error.code);
        return 2;
    }
    NSDictionary *spec = software
        ? @{(__bridge NSString *)kVTVideoDecoderSpecification_EnableHardwareAcceleratedVideoDecoder: @NO}
        : @{(__bridge NSString *)kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder: @YES};
    NSDictionary *attrs = @{(__bridge NSString *)kCVPixelBufferPixelFormatTypeKey:
                                @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange)};
    Stats stats = {.lock = PTHREAD_MUTEX_INITIALIZER, .smoke = smoke};
    VTDecompressionOutputCallbackRecord cb = {output, &stats};
    VTDecompressionSessionRef session = NULL;
    OSStatus status = 0, finish = 0, wait = 0, property = 0;
    unsigned submitted = 0;
    bool invalid = false, hardware = false, known = false;
    uint64_t start = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    while (!invalid && !status) @autoreleasepool {
        CMSampleBufferRef sample = [src copyNextSampleBuffer];
        if (!sample) break;
        CMItemCount n = CMSampleBufferGetNumSamples(sample);
        if (n == 0) {
            CFRelease(sample);
            continue;
        }
        CMFormatDescriptionRef format = CMSampleBufferGetFormatDescription(sample);
        if (!format || CMFormatDescriptionGetMediaSubType(format) != kCMVideoCodecType_H264 ||
            n != 1 || (!smoke && submitted >= FixtureFrames)) {
            invalid = true;
        } else if (!session) {
            CMVideoDimensions d = CMVideoFormatDescriptionGetDimensions(format);
            if (d.width <= 0 || d.height <= 0 || (!smoke && (d.width != 1920 || d.height != 1080))) {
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
    // Some software decoders do not implement the VT hardware property (-12900).
    // Only the explicit software control may accept that response.
    bool selected = software ? ((known && !hardware) || property == kVTPropertyNotSupportedErr)
                             : (known && hardware);
    bool ok = !invalid && !status && !finish && !wait && selected &&
        submitted && submitted == stats.callbacks && submitted == stats.decoded &&
        !stats.errors && !stats.dropped && (smoke || submitted == FixtureFrames);
    printf("vt_result=%s mode=%s fixture=%s width=%zu height=%zu vt_hw=%s "
           "submitted=%u callbacks=%u decoded=%u drops=%u errors=%u sample=%016" PRIx64 " "
           "status=%d callback_status=%d finish=%d wait=%d property=%d wall_s=%.3f fps=%.2f\n",
           ok ? "OK" : "FAIL", software ? "software" : "require-hardware", smoke ? "smoke" : "1080p30-60s",
           stats.width, stats.height, known ? (hardware ? "yes" : "no") : "unknown",
           submitted, stats.callbacks, stats.decoded, stats.dropped, stats.errors, stats.signature,
           (int)status, (int)stats.firstError, (int)finish, (int)wait, (int)property,
           elapsed, elapsed > 0 ? stats.decoded / elapsed : 0.0);
    if (invalid) fprintf(stderr, "Invalid input. Use local single-track 8-bit AVC with the requested fixture.\n");
    if (requireIris) {
        if (!readCounters(&after)) {
            fprintf(stderr, "Iris counters unavailable after decode.\n");
            return 1;
        }
        // Unsigned subtraction also handles a single counter wrap.
        uint32_t frames = after.ok - before.ok, errors = after.err - before.err;
        uint32_t sessions = after.sessions - before.sessions;
        uint32_t recoveries = after.recoveries - before.recoveries;
        ok = ok && frames == stats.decoded && !errors && sessions == 1 && !recoveries;
        printf("iris_result=%s h264_ok_delta=%" PRIu32 " h264_err_delta=%" PRIu32
               " sessions_delta=%" PRIu32 " recoveries_delta=%" PRIu32 "\n",
               ok ? "OK" : "FAIL", frames, errors, sessions, recoveries);
        if (!ok) fprintf(stderr, "Close all other players before retesting: counters are system-wide.\n");
    } else {
        puts("iris_result=NOT_CHECKED");
    }
    return ok ? 0 : 1;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        bool software = false, smoke = false, vtOnly = false;
        int i = 1;
        for (; i < argc; ++i) {
            if (!strcmp(argv[i], "--smoke")) smoke = true;
            else if (!strcmp(argv[i], "--software")) software = true;
            else if (!strcmp(argv[i], "--vt-only")) vtOnly = true;
            else break;
        }
        if (i + 1 != argc || argv[i][0] == '-' || (software && vtOnly)) {
            fprintf(stderr, "usage: %s [--smoke] [--software | --vt-only] local-h264.mp4\n", argv[0]);
            return 2;
        }
        alarm(180);  // A stuck driver must not hang the acceptance run indefinitely.
        NSURL *url = [NSURL fileURLWithFileSystemRepresentation:argv[i] isDirectory:NO relativeToURL:nil];
        AVURLAsset *asset = [AVURLAsset URLAssetWithURL:url options:nil];
        [asset loadTracksWithMediaType:AVMediaTypeVideo completionHandler:^(NSArray<AVAssetTrack *> *tracks, NSError *error) {
            @autoreleasepool {
                if (error || tracks.count != 1) {
                    fprintf(stderr, "Expected one AVC track (error=%ld)\n", (long)error.code);
                    exit(2);
                }
                exit(decode(asset, tracks.firstObject, smoke, software, vtOnly));
            }
        }];
        dispatch_main();
    }
}
