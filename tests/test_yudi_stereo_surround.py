#!/usr/bin/env python3
"""Host tests for yudi stereo / 8-speaker surround routing."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

from yudi_patches.audio_service import patch_sheng_audio_service_source  # noqa: E402

_FIXTURE_SHENG_AUDIO_SERVICE_632D260 = (
    "#include <IOKit/IOService.h>\r\n"
    "#include <IOKit/IOPlatformExpert.h>\r\n"
    '#include "ShengAudioAbi.h"\r\n'
    "class ShengAudio : public IOService {\r\n"
    "public:\r\n"
    "    bool startAudio() {\r\n"
    '        setProperty("IOUserClientClass", "ShengAudioUserClient");\r\n'
    "        registerService();\r\n"
    "        return true;\r\n"
    "    }\r\n"
    "};\r\n"
)


class TestYudiStereoSurround(unittest.TestCase):
    def test_source_invariants(self) -> None:
        route = (REPO / "package/YudiSpeakerRoute.c").read_text(encoding="utf-8")
        probe = (REPO / "package/YudiAudioProbe.cpp").read_text(encoding="utf-8")
        cs35 = (REPO / "package/YudiCs35l43.c").read_text(encoding="utf-8")
        reach = (REPO / "package/YudiAudioReach.c").read_text(encoding="utf-8")
        build = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")

        for name in ("TLH", "TLL", "TRL", "TRH", "BLH", "BLL", "BRL", "BRH"):
            self.assertIn(f'"{name}"', route)
        self.assertIn("YUDI_SPK_LEFT_MASK", route)
        self.assertIn("vpbr_thld", route)
        self.assertIn("yudi_spk_stereo_ready", probe)
        self.assertIn("yudi_spk_id_ok", probe)
        self.assertIn("yudi_spk_fill_tone", probe)
        self.assertIn("audio-tone-lr", probe)
        self.assertIn("stereo fail-closed", probe)
        self.assertNotIn("gAudio.out[2 * i] = gAudio.out[2 * i + 1]", probe)
        self.assertIn("yudi_spk_vpbr_config(amp)", cs35)
        self.assertNotIn("(5u << 12) | (3u << 8) | 8u", cs35)
        self.assertIn("YAR_PCM_CHANNEL_L", reach)
        self.assertIn("YAR_PCM_CHANNEL_R", reach)
        self.assertIn("yar_playback_format_ok", reach)
        self.assertIn("YudiSpeakerRoute.c", build)
        self.assertIn("YudiSpeakerRoute.o", build)
        self.assertNotIn("0x00158000", probe)  # do not copy SM8550/SM8750 amp windows
        self.assertIn("0x00880000ULL", probe)
        self.assertIn("0x00888000ULL", probe)
        # 4-angle dynamic speaker rotation anchors across AudioProbe, ShengAudioService, and sysctl
        stage = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        for needle in (
            "YudiOutputVolume.h",
            "yudi_audio_set_rotation",
            "yudi_audio_get_rotation",
            "ycs35_init_program_rot",
            "ycs35_slot_program",
            "yudi_spk_stereo_ready_for",
            "syncAmpRotation",
            "hasPendingControl",
            "yudi_spk_control_wake_pending",
            "seenControlSeq",
            "controlSeq",
            "audio-rot",
            "rot=%u/%u",
        ):
            self.assertIn(needle, probe, f"YudiAudioProbe.cpp missing rotation anchor: {needle}")
        self.assertIn("patch_sheng_audio_service_source", build)
        for needle in (
            "yudi_speaker_rotation_sysctl",
            "speaker_rotation",
            "yudi_audio_set_rotation",
            "yudi_audio_get_rotation",
        ):
            self.assertIn(needle, stage, f"stage_yudi_device.py missing speaker_rotation sysctl anchor: {needle}")

    def test_sheng_audio_service_patch_632d260_and_head(self) -> None:
        required_symbols = (
            "#include <libkern/c++/OSDictionary.h>",
            "#include <libkern/c++/OSNumber.h>",
            "#include <sys/kauth.h>",
            'extern "C" int yudi_audio_set_rotation(uint32_t degrees);',
            'extern "C" uint32_t yudi_audio_get_rotation(void);',
            "IOReturn setProperties(OSObject *properties) override",
            "YudiSpeakerRotation",
            "const kauth_cred_t cred = kauth_cred_get();",
            "kIOReturnNotPrivileged",
            "lockForArbitration()",
            "unlockForArbitration()",
        )

        # (a) Unconditional embedded 632d260-shape fixture (CRLF, no ShengAudioClient.h)
        patched_fix = patch_sheng_audio_service_source(_FIXTURE_SHENG_AUDIO_SERVICE_632D260)
        for sym in required_symbols:
            self.assertIn(sym, patched_fix)
        # Idempotence
        self.assertEqual(patch_sheng_audio_service_source(patched_fix), patched_fix)
        # Fail-fast on missing anchors
        with self.assertRaises(RuntimeError):
            patch_sheng_audio_service_source("int unrelated = 1;\n")
        with self.assertRaises(RuntimeError):
            patch_sheng_audio_service_source('#include "ShengAudioAbi.h"\nint no_start_audio = 1;\n')

        # (b) Real upstream UniXNU-sheng@632d260 and HEAD when sibling repo is present locally
        upstream = REPO.parent / "upstream" / "UniXNU-sheng"
        head_file = upstream / "package" / "ShengAudioService.cpp"
        if head_file.is_file():
            patched_head = patch_sheng_audio_service_source(head_file.read_text(encoding="utf-8"))
            for sym in required_symbols:
                self.assertIn(sym, patched_head)
            self.assertEqual(patch_sheng_audio_service_source(patched_head), patched_head)

            chk = subprocess.run(
                ["git", "-C", str(upstream), "cat-file", "-e", "632d260:package/ShengAudioService.cpp"],
                capture_output=True,
            )
            if chk.returncode == 0:
                src_632 = subprocess.check_output(
                    ["git", "-C", str(upstream), "show", "632d260:package/ShengAudioService.cpp"],
                    text=True,
                )
                self.assertNotIn("ShengAudioClient.h", src_632)
                patched_632 = patch_sheng_audio_service_source(src_632)
                for sym in required_symbols:
                    self.assertIn(sym, patched_632)
                self.assertEqual(patch_sheng_audio_service_source(patched_632), patched_632)

    def test_host_c_route_program_and_audioreach(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            inc_dir = Path(td) / "inc"
            inc_dir.mkdir()
            (inc_dir / "ShengGpr.h").write_text(
                "#ifndef SHENG_GPR_H\n#define SHENG_GPR_H\n#include <stdint.h>\n"
                "#define GPR_VERSION 0u\n#define GPR_HEADER_BYTES 24u\n#define GPR_MAX_PACKET 512u\n"
                "#define GPR_DOMAIN_ADSP 2u\n#define GPR_DOMAIN_APPS 4u\n"
                "#define GPR_OP_BASIC_RESULT 0x02001005u\n#define GPR_OP_APM_SPF_STATE 0x02001006u\n"
                "enum { GprOk = 0 };\n"
                "typedef struct { uint8_t dst_domain, src_domain; uint32_t src_port, dst_port, token, opcode; "
                "const uint8_t *payload; uint32_t payload_bytes; } GprPacket;\n"
                "int gpr_decode(const uint8_t *in, uint32_t length, GprPacket *p);\n#endif\n",
                encoding="utf-8",
            )
            bin_path = Path(td) / "yudi_speaker_route_host_test"
            cmd = [
                "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined",
                f"-I{REPO / 'package'}", f"-I{inc_dir}",
                str(REPO / "tests/yudi_speaker_route_host_test.c"),
                str(REPO / "package/YudiSpeakerRoute.c"),
                str(REPO / "package/YudiCs35l43.c"),
                str(REPO / "package/YudiAudioReach.c"),
                "-o", str(bin_path),
            ]
            built = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, f"Host C build failed:\n{built.stderr}")
            ran = subprocess.run([str(bin_path)], capture_output=True, text=True)
            self.assertEqual(ran.returncode, 0, f"Host C test failed:\n{ran.stdout}\n{ran.stderr}")
            self.assertIn("ALL 5 SUITES PASS", ran.stdout)
            self.assertIn("+4 rotation/wake suites", ran.stdout)


if __name__ == "__main__":
    unittest.main()
