// SPDX-License-Identifier: MIT
// macOS 12+: local low-latency H.264 / HEVC hardware encode check (1280x720@60).
// Verifies UsingHardwareAcceleratedVideoEncoder, NV12 IOSurface frames, p50/p95 latency,
// VTCompressionSessionInvalidate completion, and kern.yudi_video h264_enc/hevc_enc deltas.
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <Foundation/Foundation.h>
#import <VideoToolbox/VideoToolbox.h>
#include <inttypes.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>
#include <unistd.h>

enum { MaxFrames = 600 };

typedef struct {
    uint32_t ok, err, sessions, active, recoveries;
    const char *key;
} EncCounters;

static uint64_t nowNs(void) {
    static mach_timebase_info_data_t tb = {0, 0};
    if (tb.denom == 0) mach_timebase_info(&tb);
    return (mach_absolute_time() * tb.numer) / tb.denom;
}

static bool parseU32(const char *text, const char *key, uint32_t *out) {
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

static bool parseEncQuad(const char *text, const char *key, uint32_t out[4]) {
    const size_t n = strlen(key);
    for (const char *p = text; (p = strstr(p, key)); p += n) {
        if (p != text && p[-1] != ' ' && p[-1] != '\t') continue;
        if (p[n] != '=') continue;
        unsigned a = 0, b = 0, c = 0, d = 0;
        if (sscanf(p + n + 1, "%u/%u/%u/%u", &a, &b, &c, &d) == 4) {
            out[0] = a; out[1] = b; out[2] = c; out[3] = d;
            return true;
        }
    }
    return false;
}

static bool readEncCounters(EncCounters *c, CMVideoCodecType codec) {
    char text[1024] = {0};
    size_t len = sizeof(text) - 1;
    if (sysctlbyname("kern.yudi_video", text, &len, NULL, 0) != 0) {
        perror("kern.yudi_video");
        return false;
    }
    uint32_t vpu = 0, rc = 1, vt = 0;
    if (!parseU32(text, "vpu", &vpu) || !parseU32(text, "rc", &rc) ||
        !parseU32(text, "vt", &vt) || !parseU32(text, "recoveries", &c->recoveries))
        return false;
    c->key = (codec == kCMVideoCodecType_HEVC) ? "hevc_enc" : "h264_enc";
    uint32_t quad[4] = {0};
    if (!parseEncQuad(text, c->key, quad)) return false;
    c->ok = quad[0];
    c->err = quad[1];
    c->sessions = quad[2];
    c->active = quad[3];
    return vpu == 6 && rc == 0 && vt == 2;
}

typedef struct {
    pthread_mutex_t lock;
    unsigned submitted, encoded, keyframes, dropped, errors;
    size_t totalBytes;
    OSStatus firstError;
    uint64_t submitNs[MaxFrames];
    double latencyMs[MaxFrames];
    unsigned latencyCount;
} EncStats;

static int cmpDouble(const void *a, const void *b) {
    const double da = *(const double *)a, db = *(const double *)b;
    return (da > db) - (da < db);
}

static void encodeOutput(void *outputCallbackRefCon, void *sourceFrameRefCon, OSStatus status,
                         VTEncodeInfoFlags infoFlags, CMSampleBufferRef sampleBuffer) {
    EncStats *st = (EncStats *)outputCallbackRefCon;
    const uintptr_t idx = (uintptr_t)sourceFrameRefCon;
    const uint64_t doneNs = nowNs();

    pthread_mutex_lock(&st->lock);
    if (status != noErr) {
        ++st->errors;
        if (st->firstError == noErr) st->firstError = status;
    } else if ((infoFlags & kVTEncodeInfo_FrameDropped) != 0 || !sampleBuffer) {
        ++st->dropped;
    } else {
        ++st->encoded;
        CMBlockBufferRef bb = CMSampleBufferGetDataBuffer(sampleBuffer);
        if (bb) st->totalBytes += CMBlockBufferGetDataLength(bb);
        CFArrayRef attachments = CMSampleBufferGetSampleAttachmentsArray(sampleBuffer, false);
        bool notSync = false;
        if (attachments && CFArrayGetCount(attachments) > 0) {
            CFDictionaryRef dict = (CFDictionaryRef)CFArrayGetValueAtIndex(attachments, 0);
            if (dict && CFDictionaryContainsKey(dict, kCMSampleAttachmentKey_NotSync)) {
                CFBooleanRef b = (CFBooleanRef)CFDictionaryGetValue(dict, kCMSampleAttachmentKey_NotSync);
                notSync = (b == kCFBooleanTrue);
            }
        }
        if (!notSync) ++st->keyframes;
        if (idx < MaxFrames && st->submitNs[idx] != 0 && st->latencyCount < MaxFrames) {
            st->latencyMs[st->latencyCount++] = (double)(doneNs - st->submitNs[idx]) / 1e6;
        }
    }
    pthread_mutex_unlock(&st->lock);
}

static CVPixelBufferRef makeNv12Surface(int32_t width, int32_t height, unsigned frameIdx, bool globalSurface) {
    NSDictionary *surfProps = globalSurface ? @{ @"IOSurfaceIsGlobal" : @YES } : @{};
    NSDictionary *attrs = @{
        (id)kCVPixelBufferIOSurfacePropertiesKey : surfProps,
        (id)kCVPixelBufferPixelFormatTypeKey : @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange),
        (id)kCVPixelBufferWidthKey : @(width),
        (id)kCVPixelBufferHeightKey : @(height),
    };
    CVPixelBufferRef pb = NULL;
    if (CVPixelBufferCreate(kCFAllocatorDefault, (size_t)width, (size_t)height,
                            kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                            (__bridge CFDictionaryRef)attrs, &pb) != kCVReturnSuccess) {
        return NULL;
    }
    if (CVPixelBufferLockBaseAddress(pb, 0) != kCVReturnSuccess) {
        CVPixelBufferRelease(pb);
        return NULL;
    }
    uint8_t *yPlane = (uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 0);
    size_t yStride = CVPixelBufferGetBytesPerRowOfPlane(pb, 0);
    for (int32_t y = 0; y < height; ++y) {
        uint8_t v = (uint8_t)(16u + ((uint32_t)(y + (int32_t)frameIdx * 3) % 220u));
        memset(yPlane + (size_t)y * yStride, v, (size_t)width);
    }
    uint8_t *uvPlane = (uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 1);
    size_t uvStride = CVPixelBufferGetBytesPerRowOfPlane(pb, 1);
    for (int32_t y = 0; y < height / 2; ++y) {
        for (int32_t x = 0; x < width; x += 2) {
            uvPlane[(size_t)y * uvStride + (size_t)x] = (uint8_t)(64u + ((frameIdx * 2u) & 0x7fu));
            uvPlane[(size_t)y * uvStride + (size_t)x + 1] = (uint8_t)(192u - ((frameIdx * 2u) & 0x7fu));
        }
    }
    CVPixelBufferUnlockBaseAddress(pb, 0);
    return pb;
}

static void setIntProp(VTCompressionSessionRef s, CFStringRef key, int32_t val) {
    CFNumberRef num = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &val);
    if (num) {
        (void)VTSessionSetProperty(s, key, num);
        CFRelease(num);
    }
}

int main(int argc, char **argv) {
    @autoreleasepool {
        CMVideoCodecType codec = kCMVideoCodecType_H264;
        const char *codecName = "h264";
        int32_t width = 1280, height = 720, fps = 60, bitrate = 4000000;
        unsigned frames = 60;
        bool checkCounters = true;
        bool requireHw = true;
        bool globalSurface = false;
        unsigned repeatAfterMs = 0;

        for (int i = 1; i < argc; ++i) {
            if (!strcmp(argv[i], "--codec") && i + 1 < argc) {
                codecName = argv[++i];
                if (!strcmp(codecName, "hevc") || !strcmp(codecName, "h265")) {
                    codec = kCMVideoCodecType_HEVC;
                    codecName = "hevc";
                } else if (!strcmp(codecName, "h264") || !strcmp(codecName, "avc")) {
                    codec = kCMVideoCodecType_H264;
                    codecName = "h264";
                } else {
                    fprintf(stderr, "Unsupported codec: %s\n", codecName);
                    return 2;
                }
            } else if (!strcmp(argv[i], "--width") && i + 1 < argc) {
                width = atoi(argv[++i]);
            } else if (!strcmp(argv[i], "--height") && i + 1 < argc) {
                height = atoi(argv[++i]);
            } else if (!strcmp(argv[i], "--fps") && i + 1 < argc) {
                fps = atoi(argv[++i]);
            } else if (!strcmp(argv[i], "--frames") && i + 1 < argc) {
                frames = (unsigned)atoi(argv[++i]);
            } else if (!strcmp(argv[i], "--bitrate") && i + 1 < argc) {
                bitrate = atoi(argv[++i]);
            } else if (!strcmp(argv[i], "--no-counters")) {
                checkCounters = false;
            } else if (!strcmp(argv[i], "--allow-software")) {
                requireHw = false;
            } else if (!strcmp(argv[i], "--global-surface")) {
                globalSurface = true;
            } else if (!strcmp(argv[i], "--repeat-after-ms") && i + 1 < argc) {
                repeatAfterMs = (unsigned)atoi(argv[++i]);
            } else {
                fprintf(stderr, "Usage: %s [--codec h264|hevc] [--width W] [--height H] [--fps FPS] [--frames N] [--bitrate BPS] [--no-counters] [--allow-software] [--global-surface] [--repeat-after-ms MS]\n", argv[0]);
                return 2;
            }
        }
        if (frames == 0 || frames > MaxFrames || width <= 0 || height <= 0 || fps <= 0) {
            fprintf(stderr, "Invalid geometry or frame count.\n");
            return 2;
        }

        const unsigned passes = repeatAfterMs > 0 ? 2u : 1u;
        bool allOk = true;
        for (unsigned pass = 0; pass < passes; ++pass) {
            if (pass > 0) usleep((useconds_t)repeatAfterMs * 1000u);

            EncCounters before = {0}, after = {0};
            if (checkCounters && !readEncCounters(&before, codec)) {
                fprintf(stderr, "FAIL: kern.yudi_video unavailable or Venus VPU not ready\n");
                return 1;
            }

            EncStats stats;
            memset(&stats, 0, sizeof(stats));
            pthread_mutex_init(&stats.lock, NULL);

            NSDictionary *encoderSpec = @{
                (id)kVTVideoEncoderSpecification_EnableHardwareAcceleratedVideoEncoder : @YES,
            };
            NSDictionary *srcAttrs = @{
                (id)kCVPixelBufferPixelFormatTypeKey : @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange),
                (id)kCVPixelBufferWidthKey : @(width),
                (id)kCVPixelBufferHeightKey : @(height),
                (id)kCVPixelBufferIOSurfacePropertiesKey : globalSurface ? @{ @"IOSurfaceIsGlobal" : @YES } : @{},
            };

            VTCompressionSessionRef session = NULL;
            OSStatus st = VTCompressionSessionCreate(
                kCFAllocatorDefault, width, height, codec,
                (__bridge CFDictionaryRef)encoderSpec,
                (__bridge CFDictionaryRef)srcAttrs,
                NULL, encodeOutput, &stats, &session);
            if (st != noErr || !session) {
                fprintf(stderr, "FAIL: VTCompressionSessionCreate(%s) status=%d\n", codecName, (int)st);
                pthread_mutex_destroy(&stats.lock);
                return 1;
            }

            (void)VTSessionSetProperty(session, kVTCompressionPropertyKey_RealTime, kCFBooleanTrue);
            (void)VTSessionSetProperty(session, kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse);
            setIntProp(session, kVTCompressionPropertyKey_ExpectedFrameRate, fps);
            setIntProp(session, kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration, 2);
            setIntProp(session, kVTCompressionPropertyKey_AverageBitRate, bitrate);

            CFBooleanRef usingHw = NULL;
            bool isHw = false;
            if (VTSessionCopyProperty(session, kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder,
                                      kCFAllocatorDefault, &usingHw) == noErr && usingHw) {
                isHw = (usingHw == kCFBooleanTrue);
                CFRelease(usingHw);
            }
            if (requireHw && !isHw) {
                fprintf(stderr, "FAIL: %s encoder is NOT hardware accelerated\n", codecName);
                VTCompressionSessionInvalidate(session);
                CFRelease(session);
                pthread_mutex_destroy(&stats.lock);
                return 1;
            }

            st = VTCompressionSessionPrepareToEncodeFrames(session);
            if (st != noErr) {
                fprintf(stderr, "FAIL: PrepareToEncodeFrames status=%d\n", (int)st);
                VTCompressionSessionInvalidate(session);
                CFRelease(session);
                pthread_mutex_destroy(&stats.lock);
                return 1;
            }

            for (unsigned i = 0; i < frames; ++i) {
                CVPixelBufferRef pb = makeNv12Surface(width, height, i, globalSurface);
                if (!pb) {
                    fprintf(stderr, "FAIL: makeNv12Surface(%u)\n", i);
                    VTCompressionSessionInvalidate(session);
                    CFRelease(session);
                    pthread_mutex_destroy(&stats.lock);
                    return 1;
                }
                CMTime pts = CMTimeMake((int64_t)i, fps);
                CMTime dur = CMTimeMake(1, fps);
                stats.submitNs[i] = nowNs();
                ++stats.submitted;
                st = VTCompressionSessionEncodeFrame(session, pb, pts, dur, NULL, (void *)(uintptr_t)i, NULL);
                CVPixelBufferRelease(pb);
                if (st != noErr) {
                    fprintf(stderr, "FAIL: EncodeFrame(%u) status=%d\n", i, (int)st);
                    break;
                }
            }

            OSStatus finSt = VTCompressionSessionCompleteFrames(session, kCMTimeInvalid);
            const uint64_t invStartNs = nowNs();
            VTCompressionSessionInvalidate(session);
            const double invMs = (double)(nowNs() - invStartNs) / 1e6;
            CFRelease(session);

            double p50 = 0.0, p95 = 0.0;
            if (stats.latencyCount > 0) {
                qsort(stats.latencyMs, stats.latencyCount, sizeof(double), cmpDouble);
                p50 = stats.latencyMs[stats.latencyCount / 2];
                size_t i95 = (size_t)((stats.latencyCount - 1) * 95 / 100);
                p95 = stats.latencyMs[i95];
            }

            bool ok = (st == noErr && finSt == noErr && stats.errors == 0 && stats.encoded == frames && invMs < 2000.0);
            const char *irisResult = "SKIP";
            if (checkCounters) {
                if (!readEncCounters(&after, codec)) {
                    irisResult = "READ_ERR";
                    ok = false;
                } else {
                    const uint32_t dOk = after.ok - before.ok;
                    const uint32_t dErr = after.err - before.err;
                    const uint32_t dSess = after.sessions - before.sessions;
                    const uint32_t dRec = after.recoveries - before.recoveries;
                    if (dOk >= frames && dErr == 0 && dSess >= 1 && after.active == 0 && dRec == 0) {
                        irisResult = "OK";
                    } else {
                        irisResult = "MISMATCH";
                        ok = false;
                    }
                }
            }

            printf("codec=%s size=%dx%d@%d hw=%d frames=%u/%u keyframes=%u dropped=%u errors=%u first_err=%d bytes=%zu "
                   "p50_ms=%.2f p95_ms=%.2f inv_ms=%.2f iris_result=%s\n",
                   codecName, width, height, fps, isHw ? 1 : 0, stats.encoded, frames,
                   stats.keyframes, stats.dropped, stats.errors, (int)stats.firstError, stats.totalBytes,
                   p50, p95, invMs, irisResult);

            pthread_mutex_destroy(&stats.lock);
            if (!ok) allOk = false;
        }
        return allOk ? 0 : 1;
    }
}
