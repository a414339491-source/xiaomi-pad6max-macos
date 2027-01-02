#!/usr/bin/env python3
"""Run the staged Yudi decoder against QcomIris's fake firmware and VT guest."""
import argparse
import hashlib
import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from yudi_patches import apply_replacements
from yudi_patches.video_venus import (
    IRIS_SESSION_VPU2_REPLS, IRIS_MEDIA_VPU2_REPLS, IRIS_BUFFERS_VPU2_REPLS,
    VTHOST_VPU2_REPLS, VTHOST_DELIVERY_REPLS, VTHOST_YUDI_REPLS,
)

# Observe actual packets at the firmware boundary, including the second word
# of the U64. Accept no VPU3 OPB or COMV count even on reconfiguration.
CHECK_PACKETS = """
        if (fw.codec && !fw.encoder) {
            CHECK(p->type != HFI_PROP_OPB_ENABLE && p->type != HFI_PROP_COMV_BUFFER_COUNT);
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
        ("struct FwSession {", COUNTERS + "struct FwSession {\n    unsigned outputStep = 0;"),
        (switch, CHECK_PACKETS + switch),
        (depth, "            if (fw.codec != HFI_CODEC_DECODE_AVC)\n    " + depth),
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


def run(iris, out):
    linux = iris / "deps/linux"
    deps = linux / "drivers/media/platform/qcom/iris"
    for path, digest in json.loads((iris / "tools/source-lock.json").read_text())["linux"]["files"].items():
        if hashlib.sha256((linux / path).read_bytes()).hexdigest() != digest:
            raise ValueError(f"untrusted or stale Linux source: {path}")
    for path, patches in (("src/IrisSession.c", IRIS_SESSION_VPU2_REPLS),
                          ("src/IrisBuffers.c", IRIS_BUFFERS_VPU2_REPLS),
                          ("kernel/IrisMedia.cpp", IRIS_MEDIA_VPU2_REPLS),
                          ("kernel/VtHost.cpp", VTHOST_VPU2_REPLS + VTHOST_DELIVERY_REPLS + VTHOST_YUDI_REPLS)):
        src = iris / path
        (out / src.name).write_text(apply_replacements(src.read_text(), patches, path))
    guest = out / "guest.cpp"
    guest.write_text(guest_test(iris))
    sanitize = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    includes = [out, iris / "tests/vt-stub", iris / "include", iris / "kernel",
                iris / "src", iris / "shim", deps]
    flags = ["-O1", "-g", "-Wall", "-Werror", "-Wno-unused-parameter", "-Wno-unused-function",
             "-DQCOM_IRIS_ENABLE_ENCODER=1", "-DQCOM_IRIS_HEAP_TABLES=1",
             *sanitize, *(f"-I{d}" for d in includes)]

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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iris", type=Path, help="QcomIris @ 3944d59 with pinned deps/linux")
    with tempfile.TemporaryDirectory(prefix="yudi-video-") as stage:
        run(parser.parse_args().iris.resolve(), Path(stage))
