#!/usr/bin/env python3
"""Static guards for SM8475 Iris2 H.264 / HEVC / VP9 hardware decode."""
from __future__ import annotations

import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class TestYudiIris2Video(unittest.TestCase):
    def test_vpu2_packets_and_unpublished_av1(self) -> None:
        venus = (REPO / "scripts/yudi_patches/video_venus.py").read_text(encoding="utf-8")
        self.assertIn("HFI_PROP_OPB_ENABLE", venus)
        self.assertIn("false && type == QcomIrisBufComv && !release", venus)
        self.assertIn("VPU3 count property", venus)
        self.assertIn("HFI_PROP_BUFFER_HOST_MAX_COUNT", venus)
        self.assertIn("reset_ahb2axi_bridge", venus)
        self.assertIn("qcom_iris_vpu2_unhalt", venus)
        self.assertIn("HFI_LEVEL_NONE", venus)
        self.assertIn("set_quality_mode", venus)
        self.assertIn("IrisCidSpeedOverQuality", venus)
        self.assertIn("inst->codec == V4L2_PIX_FMT_HEVC", venus)
        self.assertIn("q.max_mbpf = (4096 * 4096) / 256;", venus)
        self.assertIn("s->operating_rate = encoder ? 30 : 60;", venus)
        self.assertIn("MaxWidth = 4096, MaxHeight = 4096", venus)
        self.assertIn("FourccAv1) return Einval", venus)
        self.assertIn("vt-av1", venus)
        self.assertIn("int value = 0;", venus)
        self.assertIn("CaptureInFlight = 12", venus)
        self.assertIn("yudi_hevc_ok", venus)
        self.assertIn("yudi_vp9_ok", venus)
        self.assertIn(
            "static const uint32_t dec_out[] = {HFI_PROP_COLOR_FORMAT, HFI_PROP_LINEAR_STRIDE_SCANLINE, HFI_PROP_BUFFER_HOST_MAX_COUNT};",
            venus,
        )

    def test_sysctl_exposes_three_codecs(self) -> None:
        stage = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        for key in (
            "h264_ok", "hevc_ok", "vp9_ok",
            "h264_sessions", "hevc_sessions", "vp9_sessions",
            "recoveries",
        ):
            self.assertIn(key, stage)
        self.assertIn("CTLFLAG_RD", stage)

    def test_delivery_fails_closed(self) -> None:
        delivery = (REPO / "scripts/yudi_patches/video_delivery.py").read_text(encoding="utf-8")
        self.assertIn("kVTVideoDecoderMalfunctionErr", delivery)
        self.assertIn("return false;", delivery)

    def test_verification_covers_4k60_codecs(self) -> None:
        check = (REPO / "tools/yudi-video-check.sh").read_text(encoding="utf-8")
        decode = (REPO / "tools/yudi-vt-decode.m").read_text(encoding="utf-8")
        for name in ("avc-4k60.mp4", "hevc10-4k60.mp4", "vp9-4k60.mp4", "vp9-10-4k60.mp4"):
            self.assertIn(name, check)
        self.assertIn("kCMVideoCodecType_VP9", decode)
        self.assertIn("kCMVideoCodecType_HEVC", decode)
        self.assertNotIn("kCMVideoCodecType_AV1", decode)

    def test_low_latency_encode_dinv_and_telemetry(self) -> None:
        venus = (REPO / "scripts/yudi_patches/video_venus.py").read_text(encoding="utf-8")
        stage = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        enc_tool = (REPO / "tools/yudi-vt-encode.m").read_text(encoding="utf-8")
        for sym in (
            "VTHOST_YUDI_REPLS",
            "RealTime",
            "ConstantBitRate",
            "MaxKeyFrameIntervalDuration",
            "PrioritizeEncodingSpeedOverQuality",
            "retireHeldForInvalidate",
            "claimInvalidateReply",
            "yudi_h264_enc_ok",
            "yudi_hevc_enc_ok",
            "lookupRefused",
            "processSurfaceClient(int pid, const IOUserClient *exclude = nullptr)",
            "view.base != ~0ULL",
            "const bool prepared = memory && memory->prepare() == kIOReturnSuccess;",
            "startEncoderQueues",
            "failEncoder",
            "EncoderForceKeyframe",
            "EncoderProperties",
        ):
            self.assertIn(sym, venus)
        self.assertIn("h264_enc=%u/%u/%u/%u hevc_enc=%u/%u/%u/%u", stage)
        self.assertIn("kVTCompressionPropertyKey_RealTime", enc_tool)
        self.assertIn("kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder", enc_tool)
        self.assertIn("VTCompressionSessionInvalidate", enc_tool)
        self.assertIn("errors=%u first_err=%d", enc_tool)
        self.assertIn("--global-surface", enc_tool)
        self.assertIn("--repeat-after-ms", enc_tool)


if __name__ == "__main__":
    unittest.main()
