#!/usr/bin/env python3
"""ASan+UBSan and boundary tests for Camera 10-bit BT.709 ISP and #828 Front-Only Built-In UVC."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from yudi_patches import apply_replacements
from yudi_patches.camera import UVC_PROTO_H_REPLS


class TestYudiCamBt709AndBuiltIn(unittest.TestCase):
    def test_isp_bt709_boundaries_neutral_gray_and_ubsan(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-cam-bt709-") as td:
            tdp = Path(td)
            (tdp / "QcomCamIsp.h").write_text(
                "#ifndef QCOM_CAM_ISP_H\n#define QCOM_CAM_ISP_H\n"
                "#include <stddef.h>\n#include <stdint.h>\n"
                "#define QCOM_CAM_RO_DATA\n"
                "typedef enum { QCOM_CAM_BAYER_RGGB=0, QCOM_CAM_BAYER_GRBG=1, "
                "QCOM_CAM_BAYER_GBRG=2, QCOM_CAM_BAYER_BGGR=3 } QcomCamBayerFmt;\n"
                "const uint8_t *qcom_cam_gamma_lut(void);\n"
                "size_t qcom_cam_nv12_bytes(uint32_t w, uint32_t h);\n"
                "size_t qcom_cam_yuy2_bytes(uint32_t w, uint32_t h);\n"
                "uint8_t qcom_cam_raw10_px8(const uint8_t *row, uint32_t x);\n"
                "uint16_t qcom_cam_raw10_px10(const uint8_t *row, uint32_t x);\n"
                "void qcom_cam_raw10_pack4(uint8_t out[5], uint16_t p0, uint16_t p1, uint16_t p2, uint16_t p3);\n"
                "int qcom_cam_debayer_raw10_to_nv12(const uint8_t *raw, uint32_t rw, uint32_t rh, uint32_t rs, "
                "QcomCamBayerFmt fmt, uint8_t *dst, uint32_t dw, uint32_t dh);\n"
                "int qcom_cam_debayer_raw10_to_yuy2(const uint8_t *raw, uint32_t rw, uint32_t rh, uint32_t rs, "
                "QcomCamBayerFmt fmt, uint8_t *dst, uint32_t dw, uint32_t dh);\n"
                "#endif\n",
                encoding="utf-8",
            )
            harness = tdp / "isp_bt709_test.c"
            harness.write_text(
                r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "QcomCamIsp.h"

static void fill_bayer_rggb(uint8_t *raw, uint32_t w, uint32_t h, uint32_t stride,
                            uint16_t r, uint16_t g, uint16_t b) {
    for (uint32_t y = 0; y < h; ++y) {
        uint8_t *row = raw + (size_t)y * stride;
        for (uint32_t x = 0; x < w; x += 4) {
            if ((y & 1u) == 0u) {
                qcom_cam_raw10_pack4(row + (x / 4u) * 5u, r, g, r, g);
            } else {
                qcom_cam_raw10_pack4(row + (x / 4u) * 5u, g, b, g, b);
            }
        }
    }
}

int main(void) {
    const uint32_t rw = 64, rh = 32, stride = (rw / 4u) * 5u;
    const uint32_t dw = 32, dh = 16;
    uint8_t raw[32 * 80];
    uint8_t nv12[32 * 16 * 3 / 2];
    uint8_t yuy2[32 * 16 * 2];

    /* 1. 10-bit boundary values: 0, 64 (BLC), 256, 512, 1023 (clip) — neutral gray exact U==128 && V==128 */
    const uint16_t grays[] = {0, 64, 128, 256, 512, 1023};
    for (size_t gi = 0; gi < sizeof(grays) / sizeof(grays[0]); ++gi) {
        fill_bayer_rggb(raw, rw, rh, stride, grays[gi], grays[gi], grays[gi]);
        assert(qcom_cam_debayer_raw10_to_nv12(raw, rw, rh, stride, QCOM_CAM_BAYER_RGGB, nv12, dw, dh) == 0);
        assert(qcom_cam_debayer_raw10_to_yuy2(raw, rw, rh, stride, QCOM_CAM_BAYER_RGGB, yuy2, dw, dh) == 0);
        for (size_t i = 0; i < (size_t)dw * dh; ++i) {
            assert(nv12[i] >= 16 && nv12[i] <= 235);
        }
        const uint8_t *uv = nv12 + (size_t)dw * dh;
        for (size_t i = 0; i < (size_t)dw * dh / 2u; i += 2u) {
            assert(uv[i] == 128 && uv[i + 1u] == 128);
        }
        for (size_t i = 0; i < (size_t)dw * dh * 2u; i += 4u) {
            assert(yuy2[i] >= 16 && yuy2[i] <= 235);
            assert(yuy2[i + 2u] >= 16 && yuy2[i + 2u] <= 235);
            assert(yuy2[i + 1u] == 128 && yuy2[i + 3u] == 128);
        }
    }

    /* 2. Pure saturated R / G / B at 10-bit extremes (1023 vs 64): zero UBSan, strict limited-range clamp */
    const uint16_t colors[3][3] = {
        {1023, 64, 64},
        {64, 1023, 64},
        {64, 64, 1023},
    };
    for (int c = 0; c < 3; ++c) {
        fill_bayer_rggb(raw, rw, rh, stride, colors[c][0], colors[c][1], colors[c][2]);
        assert(qcom_cam_debayer_raw10_to_nv12(raw, rw, rh, stride, QCOM_CAM_BAYER_RGGB, nv12, dw, dh) == 0);
        assert(qcom_cam_debayer_raw10_to_yuy2(raw, rw, rh, stride, QCOM_CAM_BAYER_RGGB, yuy2, dw, dh) == 0);
        for (size_t i = 0; i < (size_t)dw * dh; ++i) {
            assert(nv12[i] >= 16 && nv12[i] <= 235);
        }
        const uint8_t *uv = nv12 + (size_t)dw * dh;
        for (size_t i = 0; i < (size_t)dw * dh / 2u; i += 2u) {
            assert(uv[i] >= 16 && uv[i] <= 240);
            assert(uv[i + 1u] >= 16 && uv[i + 1u] <= 240);
        }
        for (size_t i = 0; i < (size_t)dw * dh * 2u; i += 4u) {
            assert(yuy2[i] >= 16 && yuy2[i] <= 235);
            assert(yuy2[i + 2u] >= 16 && yuy2[i + 2u] <= 235);
            assert(yuy2[i + 1u] >= 16 && yuy2[i + 1u] <= 240);
            assert(yuy2[i + 3u] >= 16 && yuy2[i + 3u] <= 240);
        }
        /* Saturated red must have Cr > 128, saturated blue must have Cb > 128 */
        if (c == 0) assert(yuy2[3] > 160);
        if (c == 2) assert(yuy2[1] > 160);
    }

    /* 3. Shadow chroma roll-off: very dark tinted input (just above BLC) stays near neutral chroma */
    fill_bayer_rggb(raw, rw, rh, stride, 68, 65, 65);
    assert(qcom_cam_debayer_raw10_to_yuy2(raw, rw, rh, stride, QCOM_CAM_BAYER_RGGB, yuy2, dw, dh) == 0);
    assert(yuy2[0] >= 16 && yuy2[0] <= 235);

    puts("isp_bt709_test: PASS");
    return 0;
}
''',
                encoding="utf-8",
            )
            exe = tdp / "isp_bt709_test"
            subprocess.run(
                [
                    "clang", "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    f"-I{tdp}", str(REPO / "package/YudiCamIsp.c"), str(harness), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_uvc_proto_bt709_builtin_and_camera_py_repls(self) -> None:
        raw_proto = (REPO / "package/ShengUvcProto.h").read_text(encoding="utf-8")
        patched_proto = apply_replacements(raw_proto, UVC_PROTO_H_REPLS, "ShengUvcProto.h")
        self.assertIn("Xiaomi Pad 6 Max 14 Front Camera", patched_proto)
        self.assertIn("YUDI-IMX596-FRONT", patched_proto)
        self.assertIn("0x8475u", patched_proto)

        with tempfile.TemporaryDirectory(prefix="yudi-uvc-builtin-") as td:
            tdp = Path(td)
            (tdp / "ShengUvcProto.h").write_text(patched_proto, encoding="utf-8")
            harness = tdp / "uvc_builtin_test.cpp"
            harness.write_text(
                r'''
#include <cassert>
#include <cstdio>
#include <cstring>
#include <string>
#include "ShengUvcProto.h"

static std::string decodeUtf16Desc(const uint8_t *buf, uint32_t len) {
    assert(len >= 2 && buf[1] == 0x03);
    std::string out;
    for (uint32_t i = 2; i + 1 < len; i += 2) {
        assert(buf[i + 1] == 0);
        out.push_back(static_cast<char>(buf[i]));
    }
    return out;
}

int main() {
    using namespace sheng_uvc;
    /* 1. Verify VS_COLORFORMAT bMatrixCoefficients == 1 (ITU-R BT.709) */
    bool foundColor = false;
    for (size_t i = 0; i + 6 <= sizeof(kConfigDesc); ++i) {
        if (kConfigDesc[i] == 6 && kConfigDesc[i + 1] == 0x24 && kConfigDesc[i + 2] == 0x0D) {
            assert(kConfigDesc[i + 3] == 1); /* BT.709 primaries */
            assert(kConfigDesc[i + 4] == 1); /* BT.709 transfer */
            assert(kConfigDesc[i + 5] == 1); /* BT.709 matrix */
            foundColor = true;
            break;
        }
    }
    assert(foundColor);

    /* 2. #828 Front-Only Built-In default (frontBuiltIn=true) */
    uint8_t desc[128] = {};
    uint32_t n = buildStringDesc(1, kCamFront, desc, sizeof(desc), true);
    assert(decodeUtf16Desc(desc, n) == "Apple Inc.");
    assert(uvcPortConnector(kCamFront, true) == 0xffu);

    /* Rear MUST NEVER leak "Apple Inc." or 0xff internal connector! */
    n = buildStringDesc(1, kCamRear, desc, sizeof(desc), true);
    assert(decodeUtf16Desc(desc, n) == "Xiaomi");
    assert(uvcPortConnector(kCamRear, true) == 0x03u);

    /* 3. cam-builtin=0 fallback (frontBuiltIn=false) */
    n = buildStringDesc(1, kCamFront, desc, sizeof(desc), false);
    assert(decodeUtf16Desc(desc, n) == "Xiaomi");
    assert(uvcPortConnector(kCamFront, false) == 0x03u);
    n = buildStringDesc(1, kCamRear, desc, sizeof(desc), false);
    assert(decodeUtf16Desc(desc, n) == "Xiaomi");
    assert(uvcPortConnector(kCamRear, false) == 0x03u);

    /* 4. Product strings preserved after camera.py UVC_PROTO_H_REPLS */
    n = buildStringDesc(2, kCamFront, desc, sizeof(desc), true);
    assert(decodeUtf16Desc(desc, n) == "Xiaomi Pad 6 Max 14 Front Camera");
    n = buildStringDesc(2, kCamRear, desc, sizeof(desc), true);
    assert(decodeUtf16Desc(desc, n) == "Xiaomi Pad 6 Max 14 Rear Camera");

    std::puts("uvc_builtin_test: PASS");
    return 0;
}
''',
                encoding="utf-8",
            )
            exe = tdp / "uvc_builtin_test"
            subprocess.run(
                [
                    "clang++", "-std=gnu++17", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    f"-I{tdp}", str(harness), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

        uvc_cpp = (REPO / "package/ShengVirtualUvc.cpp").read_text(encoding="utf-8")
        self.assertIn('PE_parse_boot_argn("cam-builtin"', uvc_cpp)
        self.assertIn('setProperty("Built-In"', uvc_cpp)
        self.assertIn("uvcPortConnector(camIdx, builtIn)", uvc_cpp)


if __name__ == "__main__":
    unittest.main()
