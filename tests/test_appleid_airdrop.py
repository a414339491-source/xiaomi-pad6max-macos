#!/usr/bin/env python3
"""Host checks for yudi Apple ID identity and AirDrop/AWDL plumbing."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import patch_yudi_adt  # noqa: E402
import yudi_identity  # noqa: E402


class TestAppleIdAirdrop(unittest.TestCase):
    def test_identity_formats_and_nvram(self) -> None:
        chip = bytes.fromhex("0102030405060708")
        mac = yudi_identity.wifi_mac_from_chip_id(chip)
        self.assertEqual(len(mac), 6)
        self.assertEqual(mac[0] & 0x03, 0x02)
        serial = yudi_identity.serial_from_entropy(bytes(range(10)))
        mlb = yudi_identity.mlb_from_entropy(bytes(range(17)))
        self.assertEqual(len(serial), 10)
        self.assertEqual(len(mlb), 17)
        self.assertEqual(len(yudi_identity.pad_serial(serial)), 32)
        bank = yudi_identity.nvv3_build(mlb, mac)
        self.assertEqual(yudi_identity.nvv3_names(bank), ["MLB", "ROM"])

    def test_adt_identity_nvram_roundtrip(self) -> None:
        chip = bytes.fromhex("1122334455667788")
        mac = yudi_identity.wifi_mac_from_chip_id(chip)
        mlb = "C024ABCDEFGHJKLMN"
        root = patch_yudi_adt.AdtNode(
            properties=[
                ("name", 0, b"device-tree\x00"),
                ("serial-number", 0, yudi_identity.pad_serial("YUDI6MAX14")),
                ("mlb-serial-number", 0, yudi_identity.pad_mlb(mlb)),
            ],
            children=[
                patch_yudi_adt.AdtNode(
                    properties=[
                        ("name", 0, b"chosen\x00"),
                        ("unique-chip-id", 0, chip),
                        ("mac-address-wifi0", 0, mac),
                    ]
                )
            ],
        )
        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / "in.adt"
            out = Path(td) / "out.adt"
            inp.write_bytes(patch_yudi_adt.serialize_adt(root))
            subprocess.run(
                [sys.executable, str(ROOT / "scripts/patch_yudi_adt.py"), str(inp), "-o", str(out), "--identity-nvram"],
                check=True,
                capture_output=True,
            )
            parsed = patch_yudi_adt.parse_adt(out.read_bytes())
            chosen = parsed.find("/chosen")
            self.assertIsNotNone(chosen)
            props = {name: val for name, _flags, val in chosen.properties}
            self.assertEqual(props["mac-address-wifi0"][:6], mac)
            self.assertEqual(yudi_identity.nvv3_names(props["nvram-proxy-data"]), ["MLB", "ROM"])
            self.assertEqual(props["nvram-raw"], b"\x00\x00\x00\x00")

    def test_awdl_sources_and_boot_args(self) -> None:
        self.assertTrue((ROOT / "package/WifiAwdl.cpp").is_file())
        self.assertTrue((ROOT / "package/ShengEthernet.cpp").is_file())
        eth = (ROOT / "package/ShengEthernet.cpp").read_text(encoding="utf-8")
        self.assertIn("sheng_ethernet_awdl_attach", eth)
        self.assertIn('PE_parse_boot_argn("awdl"', eth)
        core = (ROOT / "package/WifiAwdlCore.h").read_text(encoding="utf-8")
        self.assertIn('static const char kHwVer[] SHENG_AWDL_DC = "WCN6855";', core)
        assemble = (ROOT / "installer/backend/yudi_assemble.py").read_text(encoding="utf-8")
        self.assertIn("awdl=1", assemble)
        self.assertIn("--identity-nvram", assemble)
        self.assertIn("pad_serial", assemble)
        deploy = (ROOT / "scripts/deploy_yudi_kernel.py").read_text(encoding="utf-8")
        self.assertIn("awdl=1", deploy)
        seed = (ROOT / "installer/backend/yudi_data_seed.py").read_text(encoding="utf-8")
        self.assertIn("PINPairingAirDrop", seed)
        stage = (ROOT / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        self.assertIn("WifiAwdl.cpp", stage)
        self.assertIn("ShengEthernet.cpp", stage)
        radio = (ROOT / "drivers/YudiAth11k/YudiAwdlRadio.c").read_text(encoding="utf-8")
        self.assertIn("remain_on_channel", radio)
        self.assertIn("remain_on_channel", radio)
        self.assertNotIn("0x44050001", radio)
        self.assertNotIn("WCN7860 firmware", radio)

    def test_awdl_frame_host(self) -> None:
        src = r"""
#include "YudiAwdlFrame.h"
#include <stdio.h>
int main(void) {
    uint8_t primary[6] = {0x02, 0x11, 0x22, 0x33, 0x44, 0x55};
    uint8_t awdl[6];
    yudi_awdl_derive_mac(primary, awdl);
    if ((awdl[0] & 0x03) != 0x02) return 1;
    if (!yudi_awdl_is_social_freq(5745)) return 2;
    uint8_t frame[32] = {0};
    frame[0] = 0xd0;
    frame[24] = 127;
    frame[25] = 0x00; frame[26] = 0x17; frame[27] = 0xf2;
    if (!yudi_awdl_is_action(frame, sizeof frame)) return 3;
    frame[25] = 0x00;
    frame[26] = 0x00;
    if (yudi_awdl_is_action(frame, sizeof frame)) return 4;
    if (YUDI_AWDL_TX_INFLIGHT < 32) return 5;
    puts("yudi_awdl_frame_host: PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            c = Path(td) / "awdl.c"
            exe = Path(td) / "awdl"
            c.write_text(src, encoding="utf-8")
            subprocess.run(
                ["clang", "-I", str(ROOT / "drivers/YudiAth11k"), str(c), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_kernel_arg_budget_with_awdl(self) -> None:
        sys.path.insert(0, str(ROOT / "installer/backend"))
        import yudi_assemble  # noqa: E402
        full = f"{yudi_assemble.V110_KERNEL_ARGS} aks-data-identity=2"
        self.assertIn("awdl=1", full)
        self.assertLess(len(full.encode("utf-8")), 900)


if __name__ == "__main__":
    unittest.main()
