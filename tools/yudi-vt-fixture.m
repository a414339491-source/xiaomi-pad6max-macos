// SPDX-License-Identifier: MIT
// Make a local, silent H.264 1080p30 fixture, independent of the Iris encoder.
// Build with the same frameworks as yudi-vt-decode.m. Argument: new MP4 path.
#import <AVFoundation/AVFoundation.h>
#import <VideoToolbox/VideoToolbox.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

enum { W = 1920, H = 1080, FPS = 30, Frames = 60 * FPS };

static bool paint(CVPixelBufferRef b, unsigned i) {
    if (CVPixelBufferGetPixelFormatType(b) != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange ||
        CVPixelBufferGetPlaneCount(b) != 2 || CVPixelBufferGetWidth(b) != W ||
        CVPixelBufferGetHeight(b) != H || CVPixelBufferLockBaseAddress(b, 0) != kCVReturnSuccess)
        return false;
    // Moving bar and stepped background. Distinct Cb and Cr expose swapped lanes.
    const size_t left = i * 8 % (W - 64);
    bool valid = true;
    for (size_t p = 0; p < 2; ++p) {
        uint8_t *row = CVPixelBufferGetBaseAddressOfPlane(b, p);
        size_t stride = CVPixelBufferGetBytesPerRowOfPlane(b, p);
        size_t lines = H >> p;
        if (!row || stride < W || CVPixelBufferGetHeightOfPlane(b, p) < lines) {
            valid = false;
            break;
        }
        for (size_t y = 0; y < lines; ++y, row += stride) {
            if (!p) {
                memset(row, 48 + (y / 64) * 7, W);
                memset(row + left, 175, 64);
            } else {
                for (size_t x = 0; x < W; x += 2) {
                    bool bar = x >= left && x < left + 64;
                    row[x] = bar ? 82 : 144;
                    row[x + 1] = bar ? 158 : 115;
                }
            }
        }
    }
    return CVPixelBufferUnlockBaseAddress(b, 0) == kCVReturnSuccess && valid;
}

static bool generate(NSURL *tmp) {
    NSError *error = nil;
    AVAssetWriter *writer = [[AVAssetWriter alloc] initWithURL:tmp fileType:AVFileTypeMPEG4 error:&error];
    if (!writer) {
        fprintf(stderr, "Cannot create MP4 (error=%ld)\n", (long)error.code);
        return false;
    }
    NSDictionary *settings = @{
        AVVideoCodecKey: AVVideoCodecTypeH264, AVVideoWidthKey: @(W), AVVideoHeightKey: @(H),
        AVVideoEncoderSpecificationKey: @{
            (__bridge NSString *)kVTVideoEncoderSpecification_EnableHardwareAcceleratedVideoEncoder: @NO
        },
        AVVideoCompressionPropertiesKey: @{
            AVVideoExpectedSourceFrameRateKey: @(FPS), AVVideoAverageBitRateKey: @2000000,
            AVVideoAllowFrameReorderingKey: @NO
        }
    };
    AVAssetWriterInput *input = [AVAssetWriterInput assetWriterInputWithMediaType:AVMediaTypeVideo
                                                                 outputSettings:settings];
    if (![writer canAddInput:input]) {
        fprintf(stderr, "Cannot add AVC track\n");
        return false;
    }
    NSDictionary *attrs = @{
        (__bridge NSString *)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange),
        (__bridge NSString *)kCVPixelBufferWidthKey: @(W), (__bridge NSString *)kCVPixelBufferHeightKey: @(H)
    };
    AVAssetWriterInputPixelBufferAdaptor *out =
        [AVAssetWriterInputPixelBufferAdaptor assetWriterInputPixelBufferAdaptorWithAssetWriterInput:input
                                                                         sourcePixelBufferAttributes:attrs];
    [writer addInput:input];
    if (![writer startWriting]) {
        fprintf(stderr, "Software AVC encoder unavailable (error=%ld)\n", (long)writer.error.code);
        return false;
    }
    [writer startSessionAtSourceTime:kCMTimeZero];
    for (unsigned i = 0; i < Frames; ++i) @autoreleasepool {
        while (!input.readyForMoreMediaData && writer.status == AVAssetWriterStatusWriting)
            usleep(2000);
        CVPixelBufferRef b = NULL;
        bool ok = writer.status == AVAssetWriterStatusWriting && out.pixelBufferPool &&
            CVPixelBufferPoolCreatePixelBuffer(NULL, out.pixelBufferPool, &b) == kCVReturnSuccess &&
            paint(b, i) && [out appendPixelBuffer:b withPresentationTime:CMTimeMake(i, FPS)];
        if (b) CFRelease(b);
        if (!ok) {
            fprintf(stderr, "Encoding failed at frame %u (error=%ld)\n", i, (long)writer.error.code);
            if (writer.status == AVAssetWriterStatusWriting) [writer cancelWriting];
            return false;
        }
    }
    [input markAsFinished];
    [writer endSessionAtSourceTime:CMTimeMake(Frames, FPS)];
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    [writer finishWritingWithCompletionHandler:^{ dispatch_semaphore_signal(done); }];
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER); // bounded by process alarm
    if (writer.status != AVAssetWriterStatusCompleted) {
        fprintf(stderr, "MP4 finalization failed (error=%ld)\n", (long)writer.error.code);
        return false;
    }
    return true;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc != 2 || !argv[1][0] || argv[1][0] == '-') {
            fprintf(stderr, "usage: %s new-file.mp4\n", argv[0]);
            return 2;
        }
        struct stat st;
        if (lstat(argv[1], &st) == 0 || errno != ENOENT) {
            fprintf(stderr, "Expected a new output path; refusing to overwrite\n");
            return 2;
        }
        alarm(300);
        NSURL *dest = [NSURL fileURLWithFileSystemRepresentation:argv[1] isDirectory:NO relativeToURL:nil];
        NSString *name = [NSString stringWithFormat:@".yudi-%@.mp4", [NSUUID UUID].UUIDString];
        NSURL *tmp = [dest.URLByDeletingLastPathComponent URLByAppendingPathComponent:name];
        if (!generate(tmp)) {
            unlink(tmp.fileSystemRepresentation);
            return 1;
        }
        // Exclusive rename also protects a destination created during the encode.
        if (renamex_np(tmp.fileSystemRepresentation, dest.fileSystemRepresentation, RENAME_EXCL)) {
            perror("publish fixture");
            unlink(tmp.fileSystemRepresentation);
            return 1;
        }
        printf("H.264 NV12 1920x1080 fps=%d frames=%d software-encoded\n", FPS, Frames);
        return 0;
    }
}
