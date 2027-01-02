#!/usr/bin/env python3
"""Run the staged Yudi decoder against QcomIris's fake firmware and VT guest."""
import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from yudi_patches import apply_replacements
from yudi_patches.video_venus import (
    VIDEO_CC_REPLS,
    QCOM_IRIS_VPU_H_VPU2_REPLS,
    IRIS_VPU_VPU2_REPLS,
    IRIS_CORE_VPU2_REPLS,
    QCOM_IRIS_SESSION_H_VPU2_REPLS,
    IRIS_SESSION_VPU2_REPLS,
    IRIS_MEDIA_VPU2_REPLS,
    IRIS_BUFFERS_VPU2_REPLS,
    VTHOST_VPU2_REPLS,
    VTHOST_DELIVERY_REPLS,
    VTHOST_YUDI_REPLS,
)

SHADOW_IOSERVICE_H = """/* Shadow IOKit/IOService.h extending upstream vt-stub with isInactive() + copyProperty(). */
#ifndef VT_STUB_IOSERVICE_H
#define VT_STUB_IOSERVICE_H
#include <IOKit/IOLib.h>

struct OSMetaClass {
    const char *name;
    const char *getClassName() const { return name; }
};

class OSObject {
public:
    uint32_t refs = 1;
    virtual ~OSObject() = default;
    virtual const OSMetaClass *getMetaClass() const { static const OSMetaClass m{"OSObject"}; return &m; }
    void retain() { ++refs; }
    void release() { if (--refs == 0) delete this; }
};

class OSDictionary : public OSObject {};

class OSIterator : public OSObject {
public:
    virtual OSObject *getNextObject() { return nullptr; }
};

class IOUserClient;
class IOService : public OSObject {
public:
    bool inactive = false;
    bool isInactive() const { return inactive; }
    static OSDictionary *serviceMatching(const char *);
    static IOService *waitForMatchingService(OSDictionary *, uint64_t);
    virtual IOReturn newUserClient(task_t, task_t, uint32_t, OSDictionary *, IOUserClient **) { return kIOReturnBadArgument; }
    virtual OSIterator *getClientIterator() { return nullptr; }
    virtual OSObject *getProperty(const char *) const { return nullptr; }
    virtual OSObject *copyProperty(const char *key) const {
        OSObject *p = getProperty(key);
        if (p) p->retain();
        return p;
    }
};

#define OSDynamicCast(Type, obj) dynamic_cast<Type *>(obj)
#endif
"""

SHADOW_IOMEMORYDESCRIPTOR_H = """/* Shadow IOKit/IOMemoryDescriptor.h extending upstream vt-stub with prepare() failure & complete() balance check. */
#ifndef VT_STUB_IOMEMORYDESCRIPTOR_H
#define VT_STUB_IOMEMORYDESCRIPTOR_H
#include <IOKit/IOLib.h>
#include <assert.h>
#include <stdint.h>

inline bool gFailNextPrepare = false;

class IOMemoryMap {
public:
    void *addr = nullptr;
    uint32_t refs = 1;
    uintptr_t getVirtualAddress() const { return reinterpret_cast<uintptr_t>(addr); }
    void release() { if (--refs == 0) delete this; }
};

class IOMemoryDescriptor {
public:
    uint8_t *backing = nullptr;
    uint64_t length = 0;
    bool ownsBacking = false;
    uint32_t refs = 1;
    uint32_t prepareCount = 0;
    unsigned flushes = 0;
    uint64_t flushed = 0;
    virtual ~IOMemoryDescriptor() { if (ownsBacking && backing) free(backing); }
    uint64_t getLength() const { return length; }
    IOReturn prepare() {
        if (gFailNextPrepare) { gFailNextPrepare = false; return kIOReturnBadArgument; }
        ++prepareCount;
        return kIOReturnSuccess;
    }
    IOReturn complete() {
        assert(prepareCount > 0);
        --prepareCount;
        return kIOReturnSuccess;
    }
    void retain() { ++refs; }
    void release() { if (--refs == 0) delete this; }
    int performOperation(int, uint64_t, uint64_t bytes) { ++flushes; flushed += bytes; return 0; }
    IOMemoryMap *createMappingInTask(task_t, uint64_t, IOOptionBits) {
        IOMemoryMap *m = new IOMemoryMap();
        m->addr = backing;
        return m;
    }
    static IOMemoryDescriptor *withAddressRange(uint64_t address, uint64_t len, IOOptionBits, task_t) {
        IOMemoryDescriptor *d = new IOMemoryDescriptor();
        d->backing = reinterpret_cast<uint8_t *>(uintptr_t(address));
        d->length = len;
        d->ownsBacking = false;
        return d;
    }
};
#endif
"""

# Observe actual packets at the firmware boundary, including the second word
# of the U64. Accept no VPU3 OPB or COMV count on ANY session, and verify
# encoder HFI_PROP_QUALITY_MODE arrives strictly after internal output buffers.
CHECK_PACKETS = """
        CHECK(p->type != HFI_PROP_COMV_BUFFER_COUNT);
        if (fw.codec && !fw.encoder) {
            CHECK(p->type != HFI_PROP_OPB_ENABLE);
            if (p->type == HFI_PROP_LUMA_CHROMA_BIT_DEPTH)
                CHECK(fw.codec != HFI_CODEC_DECODE_AVC);
            if (p->type == HFI_CMD_SUBSCRIBE_MODE && p->payload[0] == HFI_MODE_PORT_SETTINGS_CHANGE) {
                bool depth = false;
                for (unsigned i = 1; i < (p->size - sizeof(*p)) / 4; ++i)
                    depth |= p->payload[i] == HFI_PROP_LUMA_CHROMA_BIT_DEPTH;
                CHECK(depth == (fw.codec != HFI_CODEC_DECODE_AVC));
            }
            if (p->type == HFI_PROP_COLOR_FORMAT) {
                CHECK(p->port == HFI_PORT_RAW && p->payload_info == HFI_PAYLOAD_U32);
                CHECK(p->payload[0] == ((fw.bitDepth & 0xffff) == 10 ? HFI_COLOR_FMT_P010 : HFI_COLOR_FMT_NV12));
                fw.outputStep = 1;
            }
            if (p->type == HFI_PROP_LINEAR_STRIDE_SCANLINE) {
                CHECK(fw.outputStep == 1 && p->port == HFI_PORT_RAW);
                CHECK(p->payload_info == HFI_PAYLOAD_U64 && p->size == sizeof(*p) + 8);
                CHECK(p->payload[0] == ((s->dst_width << 16) | s->dst_height));
                CHECK(p->payload[1] == ((s->dst_width << 16) | (s->dst_height / 2)));
                fw.outputStep = 2;
            }
            if (p->type == HFI_PROP_BUFFER_HOST_MAX_COUNT && p->port == HFI_PORT_RAW) {
                CHECK(fw.outputStep == 2 && p->payload_info == HFI_PAYLOAD_U32 && p->payload[0] == 64);
                fw.outputStep = 3;
            }
            if (p->type == HFI_CMD_START && p->port == HFI_PORT_RAW) CHECK(fw.outputStep == 3);
            if (p->type == HFI_CMD_RESUME) CHECK(p->payload_info == HFI_PAYLOAD_NONE);
        } else if (fw.encoder) {
            if (p->type == HFI_PROP_COLOR_FORMAT) CHECK(p->payload_info == HFI_PAYLOAD_U32_ENUM);
            if (p->type == HFI_PROP_LINEAR_STRIDE_SCANLINE) CHECK(p->payload_info == HFI_PAYLOAD_64_PACKED);
            if (p->type == HFI_CMD_BUFFER && p->port == HFI_PORT_BITSTREAM) fw.sawEncOutBuf = true;
            if (p->type == 0x03000148u /* HFI_PROP_QUALITY_MODE */) {
                CHECK(fw.sawEncOutBuf);
                fw.sawQualityMode = p->payload[0];
            }
        }
"""

COUNTERS = (
    'extern "C" { extern uint32_t yudi_h264_ok, yudi_h264_err, yudi_h264_active, yudi_h264_sessions;'
    ' extern uint32_t yudi_hevc_ok, yudi_hevc_err, yudi_hevc_active, yudi_hevc_sessions;'
    ' extern uint32_t yudi_vp9_ok, yudi_vp9_err, yudi_vp9_active, yudi_vp9_sessions;'
    ' extern uint32_t yudi_h264_enc_ok, yudi_h264_enc_err, yudi_h264_enc_active, yudi_h264_enc_sessions;'
    ' extern uint32_t yudi_hevc_enc_ok, yudi_hevc_enc_err, yudi_hevc_enc_active, yudi_hevc_enc_sessions; }\n'
)


def guest_test(iris):
    text = (iris / "tests/vthost_host.cpp").read_text()
    # AV1 is off on SM8475. Test its absence from the registry instead of
    # opening a VPU3-only session. Do not change the source checkout.
    start = text.index("    /* 2a. AV1 Decode")
    end = text.index("    /* 2b. VP9 Decode", start)
    av1 = 'containsBytes(raw, reinterpret_cast<const uint8_t *>("com.unixnu.videodecoder.iris.av1"), 32)'
    switch = "        switch (p->type) {\n        case HFI_PROP_CODEC:"
    depth = "            qcom_iris_hfi_add(&w, HFI_PROP_LUMA_CHROMA_BIT_DEPTH,"
    return apply_replacements(text[:start] + text[end:], [
        (av1, "!" + av1),
        ("ALL 4 DECODE", "YUDI 3 DECODE"),
        ("struct FwSession {", COUNTERS + "struct FwSession {\n    unsigned outputStep = 0;\n    bool sawEncOutBuf = false;\n    uint32_t sawQualityMode = 0;"),
        (switch, CHECK_PACKETS + switch),
        (depth, "            if (fw.codec != HFI_CODEC_DECODE_AVC)\n    " + depth),
        # Encoder HFI_CMD_DRAIN ends with flags=0 on real phone/tablet firmware
        (
            "qcom_iris_hfi_add(&w, HFI_CMD_DRAIN, HFI_FW_FLAGS_SUCCESS, HFI_PAYLOAD_NONE, p->port, 0, NULL, 0);",
            "qcom_iris_hfi_add(&w, HFI_CMD_DRAIN, fw.encoder ? 0 : HFI_FW_FLAGS_SUCCESS, HFI_PAYLOAD_NONE, p->port, 0, NULL, 0);",
        ),
        # Delayed startEncoderQueues: queues start on Frame 1 efrm (GOP = period - 1 = 59)
        (
            "    /* Check firmware got aligned stride/scanline + bitrate/GOP/fps/clamped-profile/B-frames=0/default limited color range */\n"
            "    const uint32_t expectStride = (w + 127u) & ~127u;\n"
            "    const uint32_t expectScanline = (h + 31u) & ~31u;\n"
            "    {\n"
            "        for (int tries = 0; tries < 200; ++tries) {\n"
            "            bool ready = false;\n"
            "            IOLockLock(&gDeviceLock);\n"
            "            if (gFwSessions.size() == 1 && gFwSessions.begin()->second.outputStarted) ready = true;\n"
            "            IOLockUnlock(&gDeviceLock);\n"
            "            if (ready) break;\n"
            "            IOSleep(5);\n"
            "        }\n"
            "        IOLockLock(&gDeviceLock);\n"
            "        CHECK(gFwSessions.size() == 1);\n"
            "        const FwSession &fw = gFwSessions.begin()->second;\n"
            "        CHECK(fw.encoder);\n"
            "        CHECK(fw.sawStrideScanline == ((expectStride << 16) | expectScanline));\n"
            "        CHECK(fw.sawBitrate == (isHevc ? 12000000u : 8000000u));\n"
            "        CHECK(fw.sawGop == 60u);\n"
            "        CHECK(fw.sawFrameRate == (60u << 16));\n"
            "        CHECK(fw.sawProfile == (isHevc ? 0u : 4u));\n"
            "        CHECK(fw.sawMaxBFrames == 0u);\n"
            "        CHECK(fw.sawSignalColorInfo == 0x34000003u);   /* limited range ('420v') default */\n"
            "        IOLockUnlock(&gDeviceLock);\n"
            "    }",
            "    const uint32_t expectStride = (w + 127u) & ~127u;\n"
            "    const uint32_t expectScanline = (h + 31u) & ~31u;",
        ),
        (
            "    /* Frame 1: IDR */\n"
            "    uint32_t colorCountBeforeF1 = 0;\n"
            "    {\n"
            "        IOLockLock(&gDeviceLock);\n"
            "        colorCountBeforeF1 = gFwSessions.begin()->second.signalColorInfoCount;\n"
            "        IOLockUnlock(&gDeviceLock);\n"
            "    }\n"
            "    sendEfrm(1, 500, false);\n"
            "    g.waitCondition([&] { return g.eemtCount >= 1; });\n"
            "    CHECK(g.lastEemtErr == 0 && g.efdsCount == 1);\n"
            "\n"
            "    /* Verify firmware received NV12 with exact aligned stride/scanline chroma offset, matching color range, + CAPTURE DMA cache invalidation! */\n"
            "    uint32_t colorCountAfterF1 = 0;\n"
            "    {\n"
            "        IOLockLock(&gDeviceLock);\n"
            "        const FwSession &fw = gFwSessions.begin()->second;\n"
            "        const uint32_t yBytes = expectStride * expectScanline;\n"
            "        CHECK(fw.sawSignalColorInfo == (isHevc ? 0x36000003u : 0x34000003u));\n"
            "        colorCountAfterF1 = fw.signalColorInfoCount;\n"
            "        if (isHevc) CHECK(colorCountAfterF1 == colorCountBeforeF1 + 1);\n"
            "        else CHECK(colorCountAfterF1 == colorCountBeforeF1);",
            "    /* Frame 1: IDR (delayed startEncoderQueues starts on Frame 1) */\n"
            "    sendEfrm(1, 500, false);\n"
            "    g.waitCondition([&] { return g.eemtCount >= 1; });\n"
            "    CHECK(g.lastEemtErr == 0 && g.efdsCount == 1);\n"
            "\n"
            "    /* Verify firmware received aligned stride/scanline, bitrate, GOP=59, fps=60, profile, B=0, quality mode after internal bufs */\n"
            "    uint32_t colorCountAfterF1 = 0;\n"
            "    {\n"
            "        IOLockLock(&gDeviceLock);\n"
            "        const FwSession &fw = gFwSessions.begin()->second;\n"
            "        const uint32_t yBytes = expectStride * expectScanline;\n"
            "        CHECK(fw.encoder && fw.outputStarted);\n"
            "        CHECK(fw.sawStrideScanline == ((expectStride << 16) | expectScanline));\n"
            "        CHECK(fw.sawBitrate == (isHevc ? 12000000u : 8000000u));\n"
            "        CHECK(fw.sawGop == 59u);\n"
            "        CHECK(fw.sawFrameRate == (60u << 16));\n"
            "        CHECK(fw.sawProfile == (isHevc ? 0u : 4u));\n"
            "        CHECK(fw.sawMaxBFrames == 0u);\n"
            "        CHECK(fw.sawQualityMode == 1u);\n"
            "        CHECK(fw.sawSignalColorInfo == (isHevc ? 0x36000003u : 0x34000003u));\n"
            "        colorCountAfterF1 = fw.signalColorInfoCount;",
        ),
        ("    /* 2b. VP9 Decode",
         "    CHECK(!yudi_h264_ok && !yudi_hevc_ok && !yudi_vp9_ok);\n    /* 2b. VP9 Decode"),
        ("    /* 2c. H.264 Decode",
         "    CHECK(yudi_vp9_ok == 4 && !yudi_vp9_err && yudi_vp9_sessions == 2 && !yudi_vp9_active);\n"
         "    /* 2c. H.264 Decode"),
        ("    /* 2d. HEVC Decode",
         "    CHECK(yudi_h264_ok == 2 && !yudi_h264_err && yudi_h264_sessions == 1 && !yudi_h264_active);\n"
         "    /* 2d. HEVC Decode"),
        ("    /* 3c.",
         "    CHECK(yudi_hevc_ok == 4 && !yudi_hevc_err && yudi_hevc_sessions == 2 && !yudi_hevc_active);\n"
         "    CHECK(yudi_h264_ok == 2 && yudi_vp9_ok == 4);\n    /* 3c."),
        ("    CHECK(vt_host_errors == 0);",
         "    CHECK(vt_host_errors == 0);\n"
         "    CHECK(yudi_h264_ok == 3 && !yudi_h264_err && yudi_h264_sessions == 2 && !yudi_h264_active);\n"
         "    CHECK(!yudi_hevc_active && !yudi_vp9_active && yudi_hevc_sessions == 2 && yudi_vp9_sessions == 2);\n"
         "    CHECK(yudi_h264_enc_ok > 0 && !yudi_h264_enc_err && yudi_h264_enc_sessions >= 2 && !yudi_h264_enc_active);\n"
         "    CHECK(yudi_hevc_enc_ok > 0 && !yudi_hevc_enc_err && yudi_hevc_enc_sessions >= 1 && !yudi_hevc_enc_active);"),
        ("sz[3] == 96 && sz[4] == 8192", "sz[3] == 96 && sz[4] == 4096"),
    ], "vthost_host.cpp")


def run(iris, out, video_cc_dir=None):
    linux = iris / "deps/linux"
    deps = linux / "drivers/media/platform/qcom/iris"
    for path, digest in json.loads((iris / "tools/source-lock.json").read_text())["linux"]["files"].items():
        if hashlib.sha256((linux / path).read_bytes()).hexdigest() != digest:
            raise ValueError(f"untrusted or stale Linux source: {path}")

    # Copy all include/*.h into out so relative #include "..." in QcomIrisCore.h / QcomIrisDevice.h sees patched headers
    for hdr in (iris / "include").glob("*.h"):
        (out / hdr.name).write_text(hdr.read_text())
    for path, patches in (("include/QcomIrisVpu.h", QCOM_IRIS_VPU_H_VPU2_REPLS),
                          ("include/QcomIrisSession.h", QCOM_IRIS_SESSION_H_VPU2_REPLS),
                          ("src/IrisVpu.c", IRIS_VPU_VPU2_REPLS),
                          ("src/IrisCore.c", IRIS_CORE_VPU2_REPLS),
                          ("src/IrisSession.c", IRIS_SESSION_VPU2_REPLS),
                          ("src/IrisBuffers.c", IRIS_BUFFERS_VPU2_REPLS),
                          ("kernel/IrisMedia.cpp", IRIS_MEDIA_VPU2_REPLS),
                          ("kernel/VtHost.cpp", VTHOST_VPU2_REPLS + VTHOST_DELIVERY_REPLS + VTHOST_YUDI_REPLS)):
        src = iris / path
        (out / src.name).write_text(apply_replacements(src.read_text(), patches, path))

    # Shadow IOKit stub headers in out/IOKit so VtHost.cpp tests isInactive(), copyProperty(), and prepare()/complete() balance
    (out / "IOKit").mkdir(exist_ok=True)
    (out / "IOKit/IOService.h").write_text(SHADOW_IOSERVICE_H)
    (out / "IOKit/IOMemoryDescriptor.h").write_text(SHADOW_IOMEMORYDESCRIPTOR_H)

    guest = out / "guest.cpp"
    guest.write_text(guest_test(iris))
    sanitize = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    includes = [out, iris / "tests/vt-stub", iris / "include", iris / "kernel",
                iris / "src", iris / "shim", deps]
    flags = ["-O1", "-g", "-Wall", "-Werror", "-Wno-unused-parameter", "-Wno-unused-function",
             "-DQCOM_IRIS_ENABLE_ENCODER=1", "-DQCOM_IRIS_HEAP_TABLES=1",
             *sanitize, *(f"-I{d}" for d in includes)]

    # Strict C11 prototype & zero-unused-function compile check (matching XNU kernel C build)
    strict_c_flags = ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                      "-Wmissing-prototypes", "-Wstrict-prototypes",
                      "-DQCOM_IRIS_ENABLE_ENCODER=1", "-DQCOM_IRIS_HEAP_TABLES=1",
                      *(f"-I{d}" for d in includes)]
    for cname in ("IrisVpu.c", "IrisCore.c", "IrisSession.c", "IrisBuffers.c"):
        subprocess.run(["clang", *strict_c_flags, "-Wno-unused-parameter",
                        "-c", out / cname, "-o", out / f"strict_{cname}.o"], check=True)
    print("strict_c: PASS", flush=True)

    def compile_obj(src, *extra):
        dest = out / (src.stem + ("_stub" if extra else "") + ".o")
        cc = ["clang", "-std=gnu11"] if src.suffix == ".c" else ["clang++", "-std=gnu++20"]
        subprocess.run([*cc, *flags, *extra, "-c", src, "-o", dest], check=True)
        return dest

    hfi_src = iris / "src/IrisHfi.c"
    if platform.machine() not in ("arm64", "aarch64"):
        hfi_staged = out / "IrisHfi.c"
        hfi_staged.write_text(
            hfi_src.read_text().replace('__asm__ volatile("dsb sy" ::: "memory");', "/* host fence */")
        )
        hfi_src = hfi_staged
    common = [compile_obj(src) for src in (deps / "iris_vpu_buffer.c", out / "IrisBuffers.c",
              hfi_src, out / "IrisSession.c", out / "IrisMedia.cpp")]
    for name, objs in [
        ("roundtrip", [compile_obj(out / "VtHost.cpp"), compile_obj(guest)]),
        ("delivery", [compile_obj(guest, "-Dmain=upstream_host_main"),
                      compile_obj(ROOT / "tests/yudi_video_delivery_host_test.cpp")]),
        ("encode_dinv", [compile_obj(guest, "-Dmain=upstream_host_main"),
                         compile_obj(ROOT / "tests/yudi_video_encode_dinv_host_test.cpp")]),
    ]:
        subprocess.run(["clang++", *sanitize, "-pthread", *common, *objs, "-o", out / name], check=True)
        subprocess.run([out / name], check=True, timeout=90)
        print(f"{name}: PASS", flush=True)

    buffers = out / "buffers"
    subprocess.run(["clang", "-O1", "-g", "-Wall", "-Werror", "-Wno-unused-parameter",
                    *sanitize, *(f"-I{d}" for d in includes),
                    out / "IrisBuffers.c", deps / "iris_vpu_buffer.c",
                    ROOT / "tests/yudi_video_buffer_host_test.c", "-o", buffers], check=True)
    subprocess.run([buffers], check=True, timeout=30)
    print("buffers: PASS", flush=True)

    # VPU 2.0 suspend/resume PM host test (AT-3) + optional Sm8550VideoCc dual-reset check
    vpu2_pm = out / "vpu2_pm"
    pm_srcs = [out / "IrisVpu.c", out / "IrisCore.c", hfi_src, iris / "src/IrisSystem.c",
               out / "IrisSession.c", out / "IrisBuffers.c", deps / "iris_vpu_buffer.c",
               ROOT / "tests/yudi_video_vpu2_pm_host_test.c"]
    pm_extra = []
    vcc_dir = video_cc_dir or (Path(os.environ["SM8550_VIDEO_CC_DIR"]) if os.environ.get("SM8550_VIDEO_CC_DIR") else None)
    if vcc_dir is None and Path("/tmp/Sm8550VideoCc.c").is_file() and Path("/tmp/Sm8550VideoCc.h").is_file():
        vcc_dir = Path("/tmp")
    if vcc_dir and (vcc_dir / "Sm8550VideoCc.c").is_file() and (vcc_dir / "Sm8550VideoCc.h").is_file():
        (out / "Sm8550VideoCc.h").write_text((vcc_dir / "Sm8550VideoCc.h").read_text())
        (out / "Sm8550VideoCc.c").write_text(
            apply_replacements((vcc_dir / "Sm8550VideoCc.c").read_text(), VIDEO_CC_REPLS, "Sm8550VideoCc.c"))
        subprocess.run(["clang", *strict_c_flags, "-c", out / "Sm8550VideoCc.c", "-o", out / "strict_vcc.o"], check=True)
        pm_srcs.append(out / "Sm8550VideoCc.c")
        pm_extra.append("-DWITH_SM8550_VIDEO_CC=1")
    subprocess.run(["clang", "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                    "-DQCOM_IRIS_ENABLE_ENCODER=1", "-DQCOM_IRIS_HEAP_TABLES=1",
                    *pm_extra, *sanitize, *(f"-I{d}" for d in includes),
                    *pm_srcs, "-o", vpu2_pm], check=True)
    subprocess.run([vpu2_pm], check=True, timeout=30)
    print("vpu2_pm: PASS", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iris", type=Path, help="QcomIris @ 3944d59 with pinned deps/linux")
    parser.add_argument("--video-cc-dir", type=Path, default=None, help="Optional dir containing Sm8550VideoCc.{c,h}")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="yudi-video-") as stage:
        run(args.iris.resolve(), Path(stage), video_cc_dir=args.video_cc_dir.resolve() if args.video_cc_dir else None)
