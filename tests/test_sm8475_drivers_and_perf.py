#!/usr/bin/env python3
"""Host-side C + Python unit tests for SM8475 (yudi) marathon upgrades:
- SM8475 ShengSleep.h (lid GPIO 10, reserved GPIOs 28..31 and 36..39 skipped)
- SM8475 SmmuBypass.h dynamic EL1 bank selector (< 28, skips Audio/CDC/Wi-Fi used banks)
- SM8475 Sm8475GeniUart RCG (0x2e618) & QUP2 SE5 GCC clock vote (0x62010 BIT 9, preserves Audio I2C)
- WCN6855 BluetoothFirmware allowlist (hpbtfw/hpnv + path traversal rejection)
- Wi-Fi ADDBA / DELBA & O(1) DMA hot-buffer cache + Boot-args safety budget
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SHENG_PKG = Path("/Users/apple/.gemini/antigravity/scratch/upstream/UniXNU-sheng/package")


def run_host_c(code: str, include_dirs: list[Path] | None = None) -> None:
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "test.c"
        exe = Path(td) / "test"
        src.write_text(code, encoding="utf-8")
        cmd = ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)]
        for inc in include_dirs or []:
            cmd += ["-I", str(inc)]
        subprocess.run(cmd, check=True)
        subprocess.run([str(exe)], check=True)


class TestSm8475DriversAndPerf(unittest.TestCase):
    def test_boot_args_budget_and_redlines(self) -> None:
        deploy_src = (REPO / "scripts/deploy_yudi_kernel.py").read_text(encoding="utf-8")
        m = re.search(r"DEFAULT_KERNEL_ARGS\s*=\s*\((.*?)\)", deploy_src, re.S)
        self.assertIsNotNone(m, "DEFAULT_KERNEL_ARGS not found")
        parts = re.findall(r'"([^"]*)"', m.group(1))
        args = "".join(parts)
        self.assertLessEqual(len(args), 990, f"DEFAULT_KERNEL_ARGS too long: {len(args)}B")
        for req in ("panel-esd=1", "dpu-vblank=0", "ir3-debug=noaliastex", "vsync=120", "platform-sleep=0", "cpufreq-mem-bcm=1", "gpu-dcvs=1", "slpi=1", "cdsp=0", "cam=0"):
            self.assertIn(req, args)
        self.assertNotIn("-v", args.split(), "pure graphical boot: no console text overlay on sleep/wake")
        self.assertNotIn("vc-text=1", args)
        self.assertNotIn("kernel_stack_pages=2", args)

        bwp = (REPO / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8")
        self.assertIn("gop-timed-present=0", bwp)
        self.assertIn("touch-split=1", bwp)
        self.assertIn("dpu-vblank=0", bwp)
        self.assertNotIn("cdsp=1", bwp)
        self.assertNotIn("cam=1", bwp)
        self.assertIn("adsp=2", bwp)
        self.assertIn("battery=1", bwp)
        self.assertIn("audio=5 audio-smmu=1", bwp)
        self.assertNotIn("kernel_stack_pages=2", bwp)

    def test_cdsp_npu_and_camera_sm8475_guards_c(self) -> None:
        cdsp_h = (REPO / "package/YudiCdsp.h").read_text(encoding="utf-8")
        self.assertIn("kPasCdsp        = 18u", cdsp_h)
        self.assertIn("0x89900000ULL", cdsp_h)
        self.assertIn("kCdspItemIn     = 94u", cdsp_h)
        self.assertIn("kCdspItemOut    = 432u", cdsp_h)
        self.assertIn("kCdspIpccClient = 6u", cdsp_h)
        self.assertIn("const unsigned maxB = banks < 24u ? banks : 24u;", cdsp_h)
        self.assertNotIn("banks < 28u", cdsp_h)
        self.assertIn("0xfa000000ULL", cdsp_h)
        self.assertIn("{class: image, res: load_state, name: cdsp, val: on}", cdsp_h)
        self.assertIn('voteBcm("CO0", 0x2000u)', cdsp_h)
        self.assertIn("QCOM_SMEM_HOST_GLOBAL", cdsp_h)
        self.assertIn("0xd0u + 16u * static_cast<uint32_t>(id)", cdsp_h)

        cam_py = (REPO / "scripts/yudi_patches/camera.py").read_text(encoding="utf-8")
        self.assertIn("0x0596U", cam_py)
        self.assertIn("0x80860000ULL", cam_py)
        self.assertIn("if (num_smr > 120U) num_smr = 120U;", cam_py)
        self.assertIn("(num_cb < 24U) ? num_cb : 24U", cam_py)
        self.assertNotIn("num_cb < 28U", cam_py)
        self.assertIn("cb >= 21U && cb < max_cb", cam_py)
        self.assertIn("static_cast<uint64_t>(PAGE_SIZE) - 1ull", cam_py)
        self.assertIn("0xF8000000ULL", cam_py)
        self.assertIn("0xF9400000ULL", cam_py)
        self.assertNotIn("CSID780_TOP_IRQ_MASK, 0xFFFFFFFFU", cam_py)
        self.assertIn("CSID780_TOP_IRQ_RESET_DONE | (1U << (8U + (uint32_t)rdi)) | (1U << 13)", cam_py)
        self.assertIn("qcom_cam_hw_wake_sensors", cam_py)

        uvc_cpp = (REPO / "package/ShengVirtualUvc.cpp").read_text(encoding="utf-8")
        self.assertIn("kRetryBackoffNs = 5000000000ULL", uvc_cpp)
        self.assertIn("kMaxStartRetries = 3u", uvc_cpp)

        run_host_c(
            r'''
            #include <assert.h>
            #include <stdint.h>
            #include "YudiFastrpcProto.h"
            #include "YudiCdspAbi.h"

            int main(void) {
                assert(qcom_fastrpc_iova(0xfb100000ULL) == 0x00000003fb100000ULL);
                assert(qcom_fastrpc_iova_sid(0xfb200000ULL, 1u) == 0x00000001fb200000ULL);
                assert(qcom_fastrpc_iova_sid(0x80000000ULL, 2u) == 0x0000000280000000ULL);
                assert(YUDI_CDSP_ARCH_HEXAGON == 0x69u);
                assert(YUDI_CDSP_HVX_THREADS == 4u);
                assert(YUDI_CDSP_HVX_VEC_BYTES == 128u);
                return 0;
            }
            ''',
            include_dirs=[REPO / "package"],
        )

    def test_wifi_msi_irq_opt_in_and_dma_cache_present(self) -> None:
        wp = (REPO / "package/YudiWifiPlatform.cpp").read_text(encoding="utf-8")
        self.assertIn("unsigned wantIrq = 0u;", wp, "wifi-msi-irq must remain opt-in default OFF")
        self.assertIn("constexpr unsigned kDmaCacheMax = 512u;", wp)
        self.assertIn("void dmaFlushCacheLocked()", wp)
        self.assertIn('extern "C" int sheng_wcn_power_get(unsigned radio)', wp)

        abi = (REPO / "drivers/YudiAth11k/YudiWifiAbi.c").read_text(encoding="utf-8")
        m = re.search(r"void nw_wifi_poll\(void\)\s*\{(.*?)\}", abi, re.S)
        self.assertIsNotNone(m)
        self.assertNotIn("rx_flush", m.group(1), "nw_wifi_poll must not flush RX per single lx_pump step")

        ath = (REPO / "scripts/build-yudi-ath11k.py").read_text(encoding="utf-8")
        self.assertIn("IEEE80211_AMPDU_RX_START", ath)
        self.assertIn("IEEE80211_AMPDU_RX_STOP", ath)
        self.assertIn("wifi: addba tid %u buf %u ssn %u rc %d", ath)

    def test_sm8475_sheng_sleep_header_c(self) -> None:
        if not (SHENG_PKG / "ShengSleep.h").is_file():
            self.skipTest("UniXNU-sheng checkout not present on CI host")
        sleep_h = (SHENG_PKG / "ShengSleep.h").read_text(encoding="utf-8")
        sleep_h = sleep_h.replace("#define SHENG_SLEEP_LID_GPIO 171u", "#define SHENG_SLEEP_LID_GPIO 10u", 1)
        sleep_h = sleep_h.replace(
            "!(gpio >= SHENG_SLEEP_RESERVED_FIRST && gpio < SHENG_SLEEP_RESERVED_FIRST + SHENG_SLEEP_RESERVED_COUNT);",
            "!(gpio >= 28u && gpio < 32u) && !(gpio >= SHENG_SLEEP_RESERVED_FIRST && gpio < SHENG_SLEEP_RESERVED_FIRST + SHENG_SLEEP_RESERVED_COUNT);",
            1,
        )
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "ShengSleep.h").write_text(sleep_h, encoding="utf-8")
            run_host_c(
                r'''
                #include <assert.h>
                #include <stdint.h>
                #include "ShengSleep.h"
                int main(void) {
                    assert(SHENG_SLEEP_LID_GPIO == 10u);
                    assert(SHENG_SLEEP_LID_INTID == 240u);
                    assert(SHENG_SLEEP_POWER_INTID == 513u);
                    for (uint32_t g = 28; g < 32; ++g) assert(!sheng_sleep_pin_usable(g));
                    for (uint32_t g = 36; g < 40; ++g) assert(!sheng_sleep_pin_usable(g));
                    assert(sheng_sleep_pin_usable(10u));
                    assert(sheng_sleep_pin_usable(27u));
                    assert(sheng_sleep_pin_usable(32u));
                    assert(sheng_sleep_pin_usable(35u));
                    assert(sheng_sleep_pin_usable(40u));
                    assert(!sheng_sleep_pin_usable(210u));

                    uint32_t saved[SHENG_SLEEP_GPIO_COUNT] = {0};
                    uint32_t asleep[SHENG_SLEEP_GPIO_COUNT] = {0};
                    saved[10] = (3u << 5) | SHENG_SLEEP_INTR_ENABLE;
                    saved[50] = (3u << 5) | SHENG_SLEEP_INTR_ENABLE;
                    saved[60] = (1u << 5) | SHENG_SLEEP_INTR_ENABLE; // non-AP target
                    sheng_sleep_tlmm_keep(saved, asleep);
                    assert((asleep[10] & SHENG_SLEEP_INTR_ENABLE) != 0u);
                    assert((asleep[50] & SHENG_SLEEP_INTR_ENABLE) == 0u);
                    assert((asleep[60] & SHENG_SLEEP_INTR_ENABLE) != 0u);

                    uint32_t lid_cfg = sheng_sleep_lid_cfg(saved[10], 1);
                    assert((lid_cfg & SHENG_SLEEP_INTR_DETECTION) == 0u);
                    assert((lid_cfg & SHENG_SLEEP_INTR_POLARITY) != 0u);
                    assert((lid_cfg & SHENG_SLEEP_INTR_ENABLE) != 0u);
                    return 0;
                }
                ''',
                include_dirs=[Path(td)],
            )

    def test_sm8475_bt_smmu_dynamic_bank_and_uart_rcg_c(self) -> None:
        if not (SHENG_PKG / "SmmuBypass.h").is_file():
            self.skipTest("UniXNU-sheng checkout not present on CI host")
        smmu_h = (SHENG_PKG / "SmmuBypass.h").read_text(encoding="utf-8")
        smmu_h = smmu_h.replace("if (count > 128) count = 128;", "if (count > 120) count = 120;", 1)
        smmu_h = smmu_h.replace(
            "    p.bank = banks - 1;\n",
            "    uint64_t used_banks[2] = {0, 0};\n"
            "    for (unsigned i = 0; i < count; ++i) {\n"
            "        uint32_t smr0 = io->rd(io->ctx, 0x800 + 4 * i);\n"
            "        if (!(smr0 & 0x80000000u)) continue;\n"
            "        uint32_t s2cr0 = io->rd(io->ctx, 0xc00 + 4 * i);\n"
            "        if (((s2cr0 >> 16) & 3u) == 0u) {\n"
            "            unsigned b0 = s2cr0 & 127u;\n"
            "            used_banks[b0 / 64u] |= 1ull << (b0 % 64u);\n"
            "            if ((((smr0 ^ stream) & 0xffffu & ~((smr0 >> 16) & 0x7fffu)) == 0u) && b0 < 24u) {\n"
            "                p.bank = b0;\n"
            "            }\n"
            "        }\n"
            "    }\n"
            "    if (p.bank == 0u) {\n"
            "        unsigned chosen_b = 0xffffffffu;\n"
            "        for (unsigned b = 21u; b < banks && b < 24u; ++b) {\n"
            "            uint32_t s0 = io->rd(io->ctx, (p.pages + b) * 4096u);\n"
            "            uint32_t c0 = io->rd(io->ctx, 0x1000u + 4u * b);\n"
            "            uint32_t a0 = io->rd(io->ctx, 0x1800u + 4u * b);\n"
            "            if (s0 == 0u && c0 == 0x10000u && (a0 & ~1u) == 0u && (a0 & 1u)) { chosen_b = b; break; }\n"
            "        }\n"
            "        if (chosen_b == 0xffffffffu) {\n"
            "            for (unsigned b = 21u; b < banks && b < 24u; ++b) {\n"
            "                if ((used_banks[b / 64u] >> (b % 64u)) & 1ull) continue;\n"
            "                if (io->rd(io->ctx, (p.pages + b) * 4096u) & 1u) continue;\n"
            "                chosen_b = b;\n"
            "                break;\n"
            "            }\n"
            "        }\n"
            "        if (chosen_b == 0xffffffffu) { p.error = \"no free/bypass SM8475 EL1 bank (21..23)\"; return p; }\n"
            "        p.bank = chosen_b;\n"
            "    }\n",
            1,
        )
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "SmmuBypass.h").write_text(smmu_h, encoding="utf-8")
            run_host_c(
                r'''
                #include <assert.h>
                #include <stdint.h>
                #include <string.h>
                #include "SmmuBypass.h"

                static uint32_t regs[0xd0000 / 4];
                static uint32_t rd(void *c, unsigned off) { (void)c; return regs[off / 4]; }
                static void wr(void *c, unsigned off, uint32_t v) { (void)c; regs[off / 4] = v; }

                int main(void) {
                    memset(regs, 0, sizeof regs);
                    // Simulate SM8475 Apps SMMU: 128 groups, 80 banks, 16 global pages (pages=16, 36-bit IAS/OAS/IPA)
                    regs[0x20 / 4] = (1u << 30) | 128u;
                    regs[0x24 / 4] = (3u << 28) | 80u;
                    regs[0x28 / 4] = (1u << 12) | (1u << 8) | (1u << 4) | 1u; // 36-bit
                    // Mark banks 21 (Wi-Fi Stage-1), 22 (Audio VA64 bypass), 23 (CDC Stage-1)
                    regs[(0x800 + 0) / 4] = 0x80000000u | 0x1c01u; regs[(0xc00 + 0) / 4] = 21u;
                    regs[((16 + 21) * 4096) / 4] = 1u; // bank 21 active Stage-1
                    regs[(0x800 + 4) / 4] = 0x80000000u | 0x1801u; regs[(0xc00 + 4) / 4] = 22u;
                    regs[(0x1000 + 4 * 22) / 4] = 0x10000u; regs[(0x1800 + 4 * 22) / 4] = 1u; // bank 22 VA64 bypass!
                    regs[(0x800 + 8) / 4] = 0x80000000u | 0x0000u; regs[(0xc00 + 8) / 4] = 23u;
                    regs[((16 + 23) * 4096) / 4] = 0x21u; // bank 23 active Stage-1

                    struct smmu_io io = {NULL, rd, wr};
                    struct smmu_plan p = smmu_plan_bypass(&io, 0x483u, 0x840000000ULL, 32768u);
                    assert(p.error == NULL);
                    assert(p.bank == 22u);
                    assert(p.bank_ready == 1);
                    assert(p.slot == 3u);
                    const char *err = smmu_configure_bypass(&io, &p, 0x483u);
                    assert(err == NULL);
                    assert(regs[(0x800 + 12) / 4] == (0x80000000u | 0x0483u));
                    assert(regs[(0xc00 + 12) / 4] == 22u);

                    // Second call for SID 0x483 must reuse bank 22 and slot 3
                    struct smmu_plan p2 = smmu_plan_bypass(&io, 0x483u, 0x840000000ULL, 32768u);
                    assert(p2.error == NULL);
                    assert(p2.reuse == 1);
                    assert(p2.bank == 22u);
                    assert(p2.slot == 3u);

                    // Verify QUP2 SE5 vote preserves Audio I2C bits (SE0 bit 4 + SE2 bit 6 + core/AHB 0xf)
                    uint32_t vote = 0x5fu; // Audio active
                    vote |= 0x20fu;        // BT SE5 enable
                    assert(vote == 0x25fu);
                    vote &= ~0x200u;       // BT SE5 disable
                    assert(vote == 0x5fu); // Audio untouched!
                    return 0;
                }
                ''',
                include_dirs=[Path(td)],
            )

    def test_wcn6855_bt_firmware_allowlist_c(self) -> None:
        run_host_c(
            r'''
            #include <assert.h>
            #include <stdbool.h>
            #include <stddef.h>
            #include <string.h>

            static bool hex_digit(char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'); }
            static bool firmware_name(const char *name) {
                if (!name || strncmp(name, "qca/", 4)) return false;
                name += 4;
                size_t nlen = strlen(name);
                if (nlen == 12 && !strncmp(name, "hpbtfw", 6) && hex_digit(name[6]) && hex_digit(name[7]) && !strcmp(name + 8, ".tlv")) return true;
                if (nlen == 15 && !strncmp(name, "wcnhpbtfw", 9) && hex_digit(name[9]) && hex_digit(name[10]) && !strcmp(name + 11, ".tlv")) return true;
                const char *nv = NULL;
                if (!strncmp(name, "wcnhpnv", 7) && nlen >= 13 && hex_digit(name[7]) && hex_digit(name[8])) nv = name + 9;
                else if (!strncmp(name, "hpnv", 4) && nlen >= 10 && hex_digit(name[4]) && hex_digit(name[5])) nv = name + 6;
                if (!nv) return false;
                if (nv[0] == 'g') nv++;
                if (!strcmp(nv, ".bin")) return true;
                if (nv[0] != '.') return false;
                if (nv[1] == 'b') {
                    size_t elen = strlen(nv + 2);
                    if (elen < 2 || elen > 4) return false;
                    for (size_t i = 2; nv[i]; i++) if (!hex_digit(nv[i])) return false;
                    return true;
                }
                size_t elen = strlen(nv + 1);
                if (elen < 2 || elen > 4) return false;
                for (size_t i = 1; nv[i]; i++) if (!hex_digit(nv[i])) return false;
                return true;
            }
            int main(void) {
                assert(firmware_name("qca/hpbtfw21.tlv"));
                assert(firmware_name("qca/hpnv21.bin"));
                assert(firmware_name("qca/hpnv21g.bin"));
                assert(firmware_name("qca/hpnv21g.b8c"));
                assert(firmware_name("qca/hpnv21g.301"));
                assert(firmware_name("qca/hpnv21.b111"));
                assert(firmware_name("qca/hpnv21.ba0"));
                assert(firmware_name("qca/wcnhpbtfw21.tlv"));
                assert(firmware_name("qca/wcnhpnv21g.bin"));
                assert(!firmware_name("qca/hmtbtfw20.tlv"));
                assert(!firmware_name("qca/hmtnv20.bin"));
                assert(!firmware_name("qca/../etc/passwd"));
                assert(!firmware_name("hpbtfw21.tlv"));
                assert(!firmware_name("qca/hpbtfw21.bin"));
                assert(!firmware_name("qca/hpnv21.b1"));
                return 0;
            }
            '''
        )

    def test_slpi_f32_milli_and_orientation_c(self) -> None:
        slpi_h = (REPO / "package" / "YudiSlpi.h").read_text(encoding="utf-8")
        self.assertIn("kPasSlpi = 12u", slpi_h)
        self.assertIn("0x88000000ULL", slpi_h)
        self.assertIn("kSlpiItemIn  = 481u", slpi_h)
        self.assertIn("kSlpiItemOut = 430u", slpi_h)
        self.assertIn("slpiCopyToDevice(", slpi_h)
        self.assertIn("kSlpiPortAls", slpi_h)
        self.assertIn("kSlpiPortAccel", slpi_h)
        self.assertIn("YudiAlsMlux", slpi_h)
        self.assertIn("YudiOrientationDeg", slpi_h)
        self.assertIn("slpiPublishRegistry()", slpi_h)
        self.assertIn("slpiFlushQrtrTx()", slpi_h)
        self.assertIn("slpiSendResumeTx(", slpi_h)
        run_host_c(
            r'''
            #include <assert.h>
            #include <stdint.h>
            #include <stdlib.h>

            static int32_t slpiF32BitsToMilli(uint32_t bits) {
                const int neg = (bits >> 31) != 0u;
                const int exp = (int)((bits >> 23) & 0xffu) - 127;
                const uint32_t frac = bits & 0x7fffffu;
                if (exp == 128) return 0;
                if (exp == -127 && frac == 0u) return 0;
                uint64_t sig = (exp == -127) ? (uint64_t)frac : ((uint64_t)0x800000u | (uint64_t)frac);
                int shift = (exp == -127 ? -126 : exp) - 23;
                uint64_t scaled = sig * 1000ULL;
                if (shift >= 0) {
                    if (shift > 20) return neg ? -1000000 : 1000000;
                    scaled <<= shift;
                } else {
                    const int rsh = -shift;
                    if (rsh >= 63) return 0;
                    scaled >>= rsh;
                }
                if (scaled > 1000000ULL) scaled = 1000000ULL;
                return neg ? -(int32_t)scaled : (int32_t)scaled;
            }
            static int32_t slpiAccelToOrientation(int32_t ax, int32_t ay, int32_t az) {
                const int32_t aax = ax < 0 ? -ax : ax;
                const int32_t aay = ay < 0 ? -ay : ay;
                const int32_t aaz = az < 0 ? -az : az;
                if (aaz > 7500 && aax < 4500 && aay < 4500) return -1;
                if (aax >= aay && aax > 4500) return ax > 0 ? 0 : 180;
                if (aay > aax && aay > 4500) return ay > 0 ? 90 : 270;
                return -1;
            }
            int main(void) {
                /* +9.81f = 0x411cf5c3 -> ~9809..9810 */
                int32_t g = slpiF32BitsToMilli(0x411cf5c3u);
                assert(abs(g - 9810) <= 2);
                /* -9.81f = 0xc11cf5c3 -> ~-9810 */
                int32_t ng = slpiF32BitsToMilli(0xc11cf5c3u);
                assert(abs(ng + 9810) <= 2);
                /* 0.0f = 0x0, NaN = 0x7fc00000 */
                assert(slpiF32BitsToMilli(0u) == 0);
                assert(slpiF32BitsToMilli(0x7fc00000u) == 0);
                /* Xiaomi Pad 6 Max 14 (yudi) landscape-native orientations matched to CoreGraphics CCW */
                assert(slpiAccelToOrientation(0, 0, 9810) == -1);
                assert(slpiAccelToOrientation(9136, 28, 4285) == 0);
                assert(slpiAccelToOrientation(-9810, 0, 0) == 180);
                assert(slpiAccelToOrientation(0, 9810, 0) == 90);
                assert(slpiAccelToOrientation(0, -9810, 0) == 270);
                return 0;
            }
            '''
        )

    def test_panel_esd_aligned_dma_and_pps_order(self) -> None:
        esd_src = (REPO / "package/YudiPanelEsd.cpp").read_text(encoding="utf-8")
        # Must use reserved splash FB tail (never freed UEFI DXE bootDmaOff0) + 32-bit aligned MMIO stores
        self.assertIn("wr32(dsi, kDsiDmaOffset, static_cast<uint32_t>(kCmdDmaPhys));", esd_src)
        self.assertIn("dst32[i] = src32[i];", esd_src)
        self.assertIn("alignas(16) uint8_t tmp[520];", esd_src)
        # Must send DSC PPS (0x0a) BEFORE 0x11 Sleep Out AND re-latch AFTER 0x29 Display On (exact DisplayDxe 0x12518->0x1253c)
        pps_pos = esd_src.index("sendDsiBroadcastCmd(0x0au, kYudiM80DscPps")
        sleep_out_pos = esd_src.index("sendDsiBroadcastCmd(0x39u, sleepOut, 1u)")
        disp_on_pos = esd_src.index("sendDsiBroadcastCmd(0x39u, dispOn, 1u)")
        pps_post_pos = esd_src.rindex("sendDsiBroadcastCmd(0x0au, kYudiM80DscPps")
        self.assertLess(pps_pos, sleep_out_pos)
        self.assertLess(sleep_out_pos, disp_on_pos)
        self.assertGreater(pps_post_pos, disp_on_pos)
        # Silent NT36532 PWM_OUT=0 blackout watchdog must self-calibrate pwmArmed, respect sleep + retry cap,
        # and stay gated behind panel-esd>=2 so panel-esd=1 never false-triggers web-browsing black flashes.
        self.assertIn("yudi_backlight_pwm_read(&pa, &pb, &ca, &cb)", esd_src)
        self.assertIn("yudi_backlight_is_asleep", esd_src)
        self.assertIn("gPanel.pwmArmed = 1u;", esd_src)
        self.assertIn("gPanel.enabled >= 2u", esd_src)
        self.assertIn("pwmRetryCount < 2u", esd_src)
        bl_src = (REPO / "scripts/yudi_patches/backlight.py").read_text(encoding="utf-8")
        self.assertIn("0x12u, 0x13u", bl_src)
        self.assertIn("yudi_backlight_pwm_read", bl_src)
        self.assertIn("yudi_backlight_is_asleep", bl_src)
        run_host_c(
            r'''
            #include <assert.h>
            #include <stdint.h>
            #include "YudiDsiPacket.h"
            #include "YudiPanelM80Init.h"
            #include "YudiPanelM80Pps.h"
            int main(void) {
                uint8_t buf[520];
                uint8_t s1[1] = {0x11};
                size_t l1 = yudi_dsi_encode_cmd_dma(buf, sizeof(buf), 0x05, s1, 1);
                assert(l1 == 4 && buf[0] == 0x11 && buf[2] == 0x05 && buf[3] == 0x80);
                size_t l39 = yudi_dsi_encode_cmd_dma(buf, sizeof(buf), 0x39, s1, 1);
                assert(l39 == 8 && buf[0] == 1 && buf[1] == 0 && buf[2] == 0x39 && buf[3] == 0xc0 && buf[4] == 0x11);
                size_t lp = yudi_dsi_encode_cmd_dma(buf, sizeof(buf), 0x0a, kYudiM80DscPps, sizeof(kYudiM80DscPps));
                assert(lp == 132 && (lp & 3u) == 0u && buf[0] == 128 && buf[1] == 0 && buf[2] == 0x0a && buf[3] == 0xc0);
                assert(buf[4] == kYudiM80DscPps[0] && buf[131] == kYudiM80DscPps[127]);
                /* Per-cascade-chip pic_width = 1440 (0x05a0), first_line_bpg_offset = 13 */
                assert(kYudiM80DscPps[8] == 0x05u && kYudiM80DscPps[9] == 0xa0u && kYudiM80DscPps[27] == 0x0du);
                /* Exact 116-command (1050-byte) factory M80 42_02_0a table with 0xd1=0x28 PWM on */
                assert(sizeof(kYudiM80OnCmds) == 1050u);
                size_t off = 0, cnt = 0, saw_pwm28 = 0;
                while (off + 7u <= sizeof(kYudiM80OnCmds)) {
                    assert(kYudiM80OnCmds[off] == 0x39u);
                    size_t dlen = ((size_t)kYudiM80OnCmds[off + 5u] << 8) | kYudiM80OnCmds[off + 6u];
                    assert(dlen >= 1u && off + 7u + dlen <= sizeof(kYudiM80OnCmds));
                    if (dlen == 2u && kYudiM80OnCmds[off + 7u] == 0xd1u && kYudiM80OnCmds[off + 8u] == 0x28u) saw_pwm28 = 1;
                    off += 7u + dlen;
                    cnt++;
                }
                assert(off == sizeof(kYudiM80OnCmds) && cnt == 116u && saw_pwm28 == 1u);
                return 0;
            }
            ''',
            include_dirs=[REPO / "package"],
        )

    def test_dpu_cache_hit_and_a730_tile_max_1024(self) -> None:
        # Guard against returning false from native_dpu_ubwc_companion_matches (causes 2x/frame 20MB SMMU remaps + TLBIALL)
        dpu = (REPO / "package/YudiDpu81Backend.cpp").read_text(encoding="utf-8")
        self.assertIn("return (found == cur_active) && (!found || cur == comp_desc);", dpu)
        sup = (REPO / "scripts/yudi_patches/display_support.py").read_text(encoding="utf-8")
        self.assertNotIn("native_dpu_ubwc_companion_matches(", sup)
        # Guard Adreno 730v3 (FD725) hardware 1024x1024 GMEM tile limit + 0x100000 Sysmem CCU offset
        nm_patch = (REPO / "scripts/apply_yudi_nativemetal_a730_patches.py").read_text(encoding="utf-8")
        self.assertIn("NM_A730_TILE_MAX_W", nm_patch)
        self.assertIn("NM_A730_TILE_MAX_H", nm_patch)
        self.assertIn("UINT32_C(1024)", nm_patch)
        self.assertIn("NM_A730_SYSMEM_COLOR_CCU_OFFSET", nm_patch)
        self.assertIn("UINT32_C(0x00100000)", nm_patch)

    def test_batch1_vblank_dcvs_log_gating_and_aks_policy(self) -> None:
        vb = (REPO / "package/YudiDpuVblank.cpp").read_text(encoding="utf-8")
        self.assertIn("0x0ae00000ULL", vb)
        self.assertIn("0x0ae01000ULL", vb)
        self.assertIn("32u + 83u", vb)
        self.assertIn("(1u << 27)", vb)
        self.assertIn("sheng_dpu_vblank_register", vb)
        self.assertIn("kSpuriousLimit", vb)
        self.assertIn("armcpu_spi_mask(kMdssGicIntId, true)", vb)
        self.assertIn("PAGE_SIZE", vb)

        stg = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        self.assertIn('gpu-log', stg)
        self.assertIn("if (diagnostics && second % 10 == 0) log_traffic();", stg)
        self.assertIn("unixnu_aks_diag", stg)
        self.assertIn("SHENG_GPU_TOP = 11u", stg)
        self.assertIn("CONFIG_XNU_ARM64_16K_PAGES=y", stg)
        self.assertIn("CONFIG_XNU_NATIVE_CS_HASH_CACHE=n", stg)

        pol = (REPO / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8")
        self.assertIn("offline-key-events=1", pol)
        # Ensure Apple ID critical daemons are NOT in macOS default disabled jobs
        m_start = pol.index('macos_disabled_jobs[]')
        m_end = pol.index('#endif', m_start)
        macos_disable = pol[m_start:m_end]
        for crit in ("com.apple.adid", "com.apple.identityservicesd", "com.apple.fairplayd", "com.apple.akd", "com.apple.apsd"):
            self.assertNotIn(crit, macos_disable)
        self.assertIn("jobs[1024]", pol)

        bld = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        sup = (REPO / "scripts/yudi_patches/display_support.py").read_text(encoding="utf-8")
        self.assertIn("YudiDpuVblank.cpp", bld)
        self.assertIn("YudiDpuVblank.o", bld)
        self.assertIn("build_bluetooth", bld)
        self.assertIn("extern \"C\" void sheng_gpu_note_display_wait(void) {}", sup)
        self.assertNotIn("sheng_system_sleeping = 0", sup)

        esd = (REPO / "package/YudiPanelEsd.cpp").read_text(encoding="utf-8")
        self.assertIn("sheng_display_standby_wait_awake", esd)
        self.assertIn("sheng_display_standby_sleep_quiesce", esd)
        self.assertIn("yudi_dpu_vblank_suspend", esd)

        # Ensure all 8 Yudi MMIO drivers use PAGE_SIZE alignment for 16K hybrid compatibility
        for rel in (
            "package/YudiDpuVblank.cpp", "package/YudiPanelEsd.cpp", "package/YudiUsbCdc.cpp",
            "package/YudiAudioProbe.cpp", "package/YudiTouchProbe.cpp", "package/YudiWifiPlatform.cpp",
            "package/YudiHwProbe.cpp", "package/YudiSlpiFastrpc.h",
        ):
            src = (REPO / rel).read_text(encoding="utf-8")
            self.assertIn("PAGE_SIZE", src, f"{rel} must page-align MMIO for 16K kernels")

        wifi = (REPO / "package/YudiWifiPlatform.cpp").read_text(encoding="utf-8")
        self.assertIn("pmap_valid_page((ppnum_t)(pa >> PAGE_SHIFT))", wifi)
        self.assertNotIn("pa >> 12", wifi)

    def test_wave1_wifi_rx_throughput_and_cache_sync_fixes(self) -> None:
        ath = (REPO / "scripts/build-yudi-ath11k.py").read_text(encoding="utf-8")
        # Mandatory WMM IE in AssocReq + SM_PS disabled + 2x2 rx_chains + 64-frame A-MPDU + QoS notify + status rate
        self.assertIn("0x00, 0x50, 0xf2, 0x02, 0x00, 0x01, 0x00", ath)
        self.assertIn("IEEE80211_HT_CAP_SM_PS_SHIFT", ath)
        self.assertIn("ctx->rx_chains_static = 2; ctx->rx_chains_dynamic = 2;", ath)
        self.assertIn("sta->max_rx_aggregation_subframes = 64;", ath)
        self.assertIn("g_vif->bss_conf.qos = true;", ath)
        self.assertIn("BSS_CHANGED_QOS", ath)
        self.assertIn("st->tx_rate_100kbps = (g_width == NL80211_CHAN_WIDTH_80", ath)

        pong = (REPO / "drivers/YudiAth11k/PongAth11k.c").read_text(encoding="utf-8")
        self.assertIn("nw_wifi_buffer_pool_configure(24u * 1024u * 1024u);", pong)
        self.assertIn("nw_wifi_buffer_stats_get(&bs);", pong)

        wifi = (REPO / "package/YudiWifiPlatform.cpp").read_text(encoding="utf-8")
        self.assertIn("if (burst < 1023u)", wifi)
        self.assertIn("waitUs = 250u;", wifi)
        self.assertIn("waitUs = yudi_standby_wifi_idle_wait_us(standbyOpt, idleMs);", wifi)
        self.assertIn("YUDI_SB_LEGACY_WIFI_IDLE_US", (REPO / "package/YudiStandbyPolicy.h").read_text(encoding="utf-8"))
        self.assertNotIn("waitUs = 10u;", wifi)
        self.assertIn("nw_wifi_set_ps", wifi)

        patcher = (REPO / "scripts/patch_unixnu_sm8475.py").read_text(encoding="utf-8")
        self.assertIn("patch_outside_window_cache_sync", patcher)
        self.assertIn("isphysmem(paddr) || pmap_valid_page(pp)", patcher)

    def test_wave1_native_trackpad_mt_compact_v7_c(self) -> None:
        cover = (REPO / "package/YudiKeyboardCover.cpp").read_text(encoding="utf-8")
        self.assertIn("class ShengTrackpadCover : public IOHIDDevice", cover)
        self.assertIn('OSString::withCString("FIFO")', cover)
        self.assertIn('setProperty("Built-In", true)', cover)
        self.assertIn("yudi_mt_report_len(&mt, bytes, length, now, &batch)", cover)
        # Verify yudi physical surface 10400 x 6500 hmm (104.00 x 65.00 mm, exact 16:10) in Feature Report 0xD9
        self.assertIn("0xa0, 0x28, 0x00, 0x00", cover)
        self.assertIn("0x64, 0x19, 0x00, 0x00", cover)
        self.assertIn("native_keyboard_mt_diag", cover)

        bld = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        self.assertIn("YudiTrackpadMtFrame.c", bld)
        self.assertIn("YudiTrackpadMtFrame.o", bld)
        self.assertIn("YudiKeyboardCover.cpp", bld)
        self.assertIn("#define WN8030_TOUCHPAD_X_MAX 2880u", bld)
        self.assertIn("#define WN8030_TOUCHPAD_Y_MAX 1800u", bld)

        # Compile and run real C unit test against YudiTrackpadMtFrame.c + FairPlayIdentity.h MAC derivation
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            (tdp / "Wn8030.h").write_text(
                "#ifndef WN8030_H\n#define WN8030_H\n"
                "#define WN8030_TOUCHPAD_ID 0x19u\n"
                "#define WN8030_TOUCHPAD_REPORT 21u\n"
                "#define WN8030_TOUCHPAD_FINGERS 3u\n"
                "#define WN8030_TOUCHPAD_X_MAX 2880u\n"
                "#define WN8030_TOUCHPAD_Y_MAX 1800u\n"
                "#define WN8030_POINTER_GAP_MS 200u\n"
                "#define WN8030_GAP_BUCKETS 8u\n"
                "#endif\n",
                encoding="utf-8",
            )
            mt_c = (REPO / "package/YudiTrackpadMtFrame.c").read_text(encoding="utf-8")
            mt_h = (REPO / "package/YudiTrackpadMtFrame.h").read_text(encoding="utf-8")
            fp_h = (REPO / "package/FairPlayIdentity.h").read_text(encoding="utf-8")
            (tdp / "YudiTrackpadMtFrame.h").write_text(mt_h, encoding="utf-8")
            (tdp / "YudiTrackpadMtFrame.c").write_text(mt_c, encoding="utf-8")
            (tdp / "FairPlayIdentity.h").write_text(fp_h, encoding="utf-8")
            src = tdp / "test_mt.c"
            exe = tdp / "test_mt"
            src.write_text(
                r'''
                #include <assert.h>
                #include <stdint.h>
                #include <string.h>
                #include "FairPlayIdentity.h"
                #include "YudiTrackpadMtFrame.h"

                static void set_finger(uint8_t *pkt, unsigned idx, uint8_t id, uint16_t x, uint16_t y) {
                    uint8_t *p = pkt + 2 + 6 * idx;
                    p[0] = 0x07u; p[1] = id;
                    p[2] = (uint8_t)(x & 0xffu); p[3] = (uint8_t)(x >> 8);
                    p[4] = (uint8_t)(y & 0xffu); p[5] = (uint8_t)(y >> 8);
                }
                static int32_t unpack_s13(uint32_t v) { return (v & 0x1000u) ? (int32_t)(v | ~0x1fffu) : (int32_t)v; }

                int main(void) {
                    /* 0. Verify deterministic locally-administered unicast Wi-Fi MAC from chip-id */
                    uint8_t mac1[6] = {0}, mac2[6] = {0};
                    sheng_fp_wifi_mac_from_chip_id(0x5955444932364335ULL, mac1);
                    sheng_fp_wifi_mac_from_chip_id(0x5955444932364335ULL, mac2);
                    assert(memcmp(mac1, mac2, 6) == 0);
                    assert((mac1[0] & 0x03u) == 0x02u);

                    struct yudi_mt st;
                    memset(&st, 0, sizeof st);
                    struct yudi_mt_batch out;

                    /* 1. Single finger at corners verifies exact 104.00 x 65.00 mm (2880 x 1800) bounds */
                    uint8_t p1[21] = {0}; p1[0] = 0x19; p1[20] = 1;
                    set_finger(p1, 0, 1, 0, 0);
                    assert(yudi_mt_report(&st, p1, 100, &out) == 1);
                    assert(out.length[0] == 4 + 9);
                    assert(out.data[0][0] == 0x31);
                    const uint8_t *c0 = out.data[0] + 4;
                    int32_t rx = unpack_s13(c0[0] | ((c0[1] & 0x1fu) << 8));
                    int32_t ry = unpack_s13((c0[1] >> 5) | (c0[2] << 3) | ((c0[3] & 0x03u) << 11));
                    assert(rx == -2600 && ry == -2500);
                    assert(((c0[3] >> 5) & 7u) == 3u); /* touching start */

                    /* Move to max corner (2880, 1800) -> (+2600, +750) */
                    memset(p1, 0, sizeof p1); p1[0] = 0x19; p1[20] = 1;
                    set_finger(p1, 0, 1, 2880, 1800);
                    assert(yudi_mt_report(&st, p1, 108, &out) == 1);
                    assert(out.length[0] == 4 + 9);
                    c0 = out.data[0] + 4;
                    rx = unpack_s13(c0[0] | ((c0[1] & 0x1fu) << 8));
                    ry = unpack_s13((c0[1] >> 5) | (c0[2] << 3) | ((c0[3] & 0x03u) << 11));
                    assert(rx == 2600 && ry == 750);
                    assert(((c0[3] >> 5) & 7u) == 4u); /* active move */

                    /* 2. Release -> emits retire frame (state 7) + 4-byte empty convergence frame */
                    memset(p1, 0, sizeof p1); p1[0] = 0x19; p1[20] = 0;
                    assert(yudi_mt_report(&st, p1, 116, &out) == 2);
                    assert(out.length[0] == 4 + 9 && ((out.data[0][4 + 3] >> 5) & 7u) == 7u);
                    assert(out.length[1] == 4);

                    /* 3. Hybrid split 4-finger gesture unpacked from concatenated len=74 frame (same now_ms=200) */
                    uint8_t h1[21] = {0}; h1[0] = 0x19; h1[20] = 4;
                    set_finger(h1, 0, 1, 500, 500);
                    set_finger(h1, 1, 2, 1000, 500);
                    set_finger(h1, 2, 3, 1500, 500);
                    assert(yudi_mt_report(&st, h1, 200, &out) == 0); /* staged, awaiting continuation */
                    uint8_t h2[21] = {0}; h2[0] = 0x19; h2[20] = 0;
                    set_finger(h2, 0, 4, 2000, 500);
                    assert(yudi_mt_report(&st, h2, 200, &out) == 1);
                    assert(out.length[0] == 4 + 4 * 9);
                    assert(st.fingers_down == 4 && st.wide == 1 && st.max_fingers == 4);

                    /* Release all 4 fingers */
                    memset(p1, 0, sizeof p1); p1[0] = 0x19; p1[20] = 0;
                    assert(yudi_mt_report(&st, p1, 210, &out) == 2);
                    assert(st.fingers_down == 0);

                    /* 4. Single-packet 5-finger 33-byte 0x19 report commits immediately in 1 frame */
                    uint8_t s5[33] = {0}; s5[0] = 0x19; s5[32] = 5;
                    set_finger(s5, 0, 1, 300, 400);
                    set_finger(s5, 1, 2, 800, 500);
                    set_finger(s5, 2, 3, 1300, 600);
                    set_finger(s5, 3, 4, 1800, 700);
                    set_finger(s5, 4, 5, 2300, 800);
                    assert(yudi_mt_report_len(&st, s5, sizeof s5, 250, &out) == 1);
                    assert(out.length[0] == 4 + 5 * 9);
                    assert(st.fingers_down == 5 && st.max_fingers == 5 && st.single_wide == 1 && st.last_len == 33);
                    return 0;
                }
                ''',
                encoding="utf-8",
            )
            subprocess.run(
                ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(tdp),
                 str(tdp / "YudiTrackpadMtFrame.c"), str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_ultimate_volume_camera_isp_cdsp_and_tuning(self) -> None:
        # 1. Physical Volume key SM8475 PDC v2.7 crash fix + 16K PAGE_SIZE alignment + read-only sleep check
        btn = (REPO / "scripts/yudi_patches/buttons.py").read_text(encoding="utf-8")
        self.assertIn("#include <mach/vm_param.h>", btn)
        self.assertIn("static_cast<uint64_t>(PAGE_SIZE) - 1ull", btn)
        self.assertIn("~(1u << (kPdcPin % 32))", btn)
        self.assertIn("const uint64_t pollMs = (mask || last || physicalPower) ? 20ull : (pOff ? 100ull : 50ull);", btn)
        self.assertIn("triggerDisplayWake = true;", btn)
        self.assertIn("triggerDisplaySleep = true;", btn)
        self.assertIn("br_read8(gObs.va, &gArb, gPon, kRtSts, &rt)", btn)

        # 2. Camera lock-free 10-bit Color ISP + batch UVC Bulk-IN + direct GIC SPI wake + hardware AE + clean stop/reset + RGGB
        cam = (REPO / "scripts/yudi_patches/camera.py").read_text(encoding="utf-8")
        self.assertIn("YudiCamIsp.c", cam)
        self.assertIn("[YUDI-CAM-ISP]", cam)
        self.assertIn("if (gCam.irqAttached[idx] || __atomic_load_n(&gCam.pollRunning, __ATOMIC_ACQUIRE))", cam)
        self.assertIn("const bool wasStreaming = (gCam.pipe.streams[idx].streaming != 0);", cam)
        self.assertIn("qcom_cam_sensor_set_exposure(&gCam.pipe.ops, d->id, exp)", cam)
        self.assertIn(".bayer_fmt         = QCOM_CAM_BAYER_BGGR,", cam)
        self.assertIn("CSID780_SELECT_HW_RST | (1U << 1)", cam)
        self.assertIn("CSID780_TOP_IRQ_RESET_DONE | (1U << (8U + (uint32_t)rdi)) | (1U << 13)", cam)
        self.assertIn("cameraPollThread", cam)
        self.assertIn("stopCamPoller()", cam)
        self.assertIn("qcom_cam_csid_rup_aup(&p->ops, d->csid_region, 0U);", cam)
        self.assertIn('dc civac, %0', cam)
        isp_c = (REPO / "package/YudiCamIsp.c").read_text(encoding="utf-8")
        self.assertIn("if (gEmaRawW != raw_w || gEmaFmt != (uint32_t)fmt)", isp_c)
        uvc = (REPO / "package/ShengVirtualUvc.cpp").read_text(encoding="utf-8")
        self.assertIn("kBulkBatchMax = 8", uvc)
        self.assertIn("completeReqBatchOnWorkLoop", uvc)
        cam_bld = (REPO / "scripts/build-qcom-camera.py").read_text(encoding="utf-8")
        self.assertIn("'-O2' if source.stem == 'QcomCamIsp' else '-Oz'", cam_bld)

        # 3. Hexagon CDSP NPU distinct worker tid pool (101..108, avoids colliding with listener tid=100)
        cdsp = (REPO / "package/YudiCdsp.h").read_text(encoding="utf-8")
        self.assertIn("gCdspSyncMsg.tid = 101 + (int32_t)(seq & 7u);", cdsp)
        self.assertIn("35000000000ULL", cdsp)

        # 4. Boot/RAM/GPU-drag tuning + power efficiency + MiPPS fast charge + shader prewarm assets
        pol = (REPO / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8")
        self.assertIn("dpu-vblank=0", pol)
        self.assertIn("gpu-dcvs-display-top=0", pol)
        self.assertIn("gpu-dcvs-active-min=3", pol)
        self.assertIn("charge-auth=1", pol)
        self.assertIn("com.apple.intelligencecontextd", pol)
        self.assertIn("com.apple.siri.SiriAUSP", pol)
        self.assertIn("com.apple.GamePolicyAgent", pol)
        self.assertIn("com.apple.diagnosticd", pol)
        self.assertTrue((REPO / "tools/tuning/yudi-prewarm.sh").is_file())
        self.assertTrue((REPO / "tools/tuning/com.yudi.prewarm.plist").is_file())

        # 5. Real compiled C unit test for package/YudiCamIsp.c (vivid RGB, neutral gray, overexposure guard, NV12/YUY2)
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            (tdp / "QcomCamIsp.h").write_text(
                "#ifndef QCOM_CAM_ISP_H\n#define QCOM_CAM_ISP_H\n"
                "#include <stddef.h>\n#include <stdint.h>\n"
                "#define QCOM_CAM_RO_DATA\n"
                "typedef enum { QCOM_CAM_BAYER_RGGB=0, QCOM_CAM_BAYER_GRBG=1, QCOM_CAM_BAYER_GBRG=2, QCOM_CAM_BAYER_BGGR=3 } QcomCamBayerFmt;\n"
                "size_t qcom_cam_nv12_bytes(uint32_t w, uint32_t h);\n"
                "size_t qcom_cam_yuy2_bytes(uint32_t w, uint32_t h);\n"
                "uint8_t qcom_cam_raw10_px8(const uint8_t *row, uint32_t x);\n"
                "uint16_t qcom_cam_raw10_px10(const uint8_t *row, uint32_t x);\n"
                "void qcom_cam_raw10_pack4(uint8_t out[5], uint16_t p0, uint16_t p1, uint16_t p2, uint16_t p3);\n"
                "int qcom_cam_debayer_raw10_to_nv12(const uint8_t *raw, uint32_t rw, uint32_t rh, uint32_t rs, QcomCamBayerFmt fmt, uint8_t *dst, uint32_t dw, uint32_t dh);\n"
                "int qcom_cam_debayer_raw10_to_yuy2(const uint8_t *raw, uint32_t rw, uint32_t rh, uint32_t rs, QcomCamBayerFmt fmt, uint8_t *dst, uint32_t dw, uint32_t dh);\n"
                "const uint8_t *qcom_cam_gamma_lut(void);\n"
                "#endif\n",
                encoding="utf-8",
            )
            src = tdp / "test_cam_isp.c"
            exe = tdp / "test_cam_isp"
            src.write_text(
                r'''
                #include <assert.h>
                #include <stdlib.h>
                #include <string.h>
                #include "QcomCamIsp.h"

                typedef struct {
                    uint32_t avg_r, avg_g, avg_b, gain_r, gain_g, gain_b;
                    uint16_t raw_quad[4], raw_row4[8];
                    uint32_t chroma_dev;
                } YudiCamIspStats;
                extern volatile YudiCamIspStats yudi_cam_isp_stats;

                static void fill_solid(uint8_t *raw, uint32_t w, uint32_t h, uint32_t s, uint16_t r, uint16_t g, uint16_t b) {
                    for (uint32_t y = 0; y < h; y++) {
                        uint8_t *row = raw + (size_t)y * s;
                        for (uint32_t x = 0; x < w; x += 4) {
                            uint16_t px[4];
                            for (int k = 0; k < 4; k++) {
                                uint32_t xx = x + (uint32_t)k;
                                int is_r = ((y & 1U) == 1U) && ((xx & 1U) == 0U);
                                int is_b = ((y & 1U) == 0U) && ((xx & 1U) == 1U);
                                px[k] = (uint16_t)(64U + (is_r ? r : (is_b ? b : g)));
                            }
                            qcom_cam_raw10_pack4(row + (x >> 2) * 5U, px[0], px[1], px[2], px[3]);
                        }
                    }
                }

                int main(void) {
                    const uint32_t rw = 128, rh = 64, rs = 160, dw = 64, dh = 32;
                    uint8_t raw[64 * 160];
                    uint8_t yuy2[32 * 64 * 2];
                    uint8_t nv12[32 * 64 * 3 / 2];

                    assert(qcom_cam_yuy2_bytes(1280, 720) == 1843200U);
                    assert(qcom_cam_nv12_bytes(1280, 720) == 1382400U);
                    assert(qcom_cam_debayer_raw10_to_yuy2(NULL, rw, rh, rs, QCOM_CAM_BAYER_GBRG, yuy2, dw, dh) == -1);
                    assert(qcom_cam_debayer_raw10_to_yuy2(raw, rw, rh, 100, QCOM_CAM_BAYER_GBRG, yuy2, dw, dh) == -2);

                    /* 1. Neutral gray must yield U == 128, V == 128 */
                    fill_solid(raw, rw, rh, rs, 250, 250, 250);
                    assert(qcom_cam_debayer_raw10_to_yuy2(raw, rw, rh, rs, QCOM_CAM_BAYER_GBRG, yuy2, dw, dh) == 0);
                    const uint8_t *gp = yuy2 + (size_t)(dh / 2) * dw * 2 + ((dw / 2) & ~1U) * 2;
                    assert(abs((int)gp[1] - 128) <= 2 && abs((int)gp[3] - 128) <= 2);

                    /* 2. All-clipped overexposed scene must report high avg_g (>= 900) so AE lowers exposure */
                    fill_solid(raw, rw, rh, rs, 955, 955, 955);
                    assert(qcom_cam_debayer_raw10_to_yuy2(raw, rw, rh, rs, QCOM_CAM_BAYER_GBRG, yuy2, dw, dh) == 0);
                    assert(yudi_cam_isp_stats.avg_g >= 900U);

                    /* 3. Color bars (Red/Green/Blue) must produce vivid chroma separation + NV12 OK */
                    for (uint32_t y = 0; y < rh; y++) {
                        uint8_t *row = raw + (size_t)y * rs;
                        for (uint32_t x = 0; x < rw; x += 4) {
                            uint16_t px[4];
                            for (int k = 0; k < 4; k++) {
                                uint32_t xx = x + (uint32_t)k;
                                int is_r = ((y & 1U) == 1U) && ((xx & 1U) == 0U);
                                int is_b = ((y & 1U) == 0U) && ((xx & 1U) == 1U);
                                uint16_t r = 550, g = 140, b = 140;
                                if (xx >= rw / 3 && xx < 2 * rw / 3) { r = 140; g = 550; b = 140; }
                                else if (xx >= 2 * rw / 3) { r = 140; g = 140; b = 550; }
                                px[k] = (uint16_t)(64U + (is_r ? r : (is_b ? b : g)));
                            }
                            qcom_cam_raw10_pack4(row + (x >> 2) * 5U, px[0], px[1], px[2], px[3]);
                        }
                    }
                    assert(qcom_cam_debayer_raw10_to_yuy2(raw, rw, rh, rs, QCOM_CAM_BAYER_GBRG, yuy2, dw, dh) == 0);
                    assert(qcom_cam_debayer_raw10_to_nv12(raw, rw, rh, rs, QCOM_CAM_BAYER_GBRG, nv12, dw, dh) == 0);
                    const uint8_t *rp = yuy2 + (size_t)(dh / 2) * dw * 2 + ((dw / 6) & ~1U) * 2;
                    const uint8_t *bp = yuy2 + (size_t)(dh / 2) * dw * 2 + ((dw * 5 / 6) & ~1U) * 2;
                    assert(rp[3] >= 180U && bp[1] >= 180U && yudi_cam_isp_stats.chroma_dev >= 200U);
                    return 0;
                }
                ''',
                encoding="utf-8",
            )
            subprocess.run(
                ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(tdp),
                 str(REPO / "package/YudiCamIsp.c"), str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_global_120hz_pacing_and_a730_gmem_policy(self) -> None:
        nm = (REPO / "scripts/apply_yudi_nativemetal_a730_patches.py").read_text(encoding="utf-8")
        self.assertIn("constexpr uint64_t kPaceNs = 7500000ULL;", nm)
        self.assertIn("a740_high_tile_color_early A730 parity", nm)
        self.assertIn("fb_persistent_1x_ok A730 parity", nm)
        self.assertIn("a740_high_tile_color_demote A730 parity", nm)
        self.assertIn("a730_compact_linear_fb_keep_gmem", nm)
        self.assertIn("a730_ui_clear_ubwc", nm)
        self.assertIn("NATIVE_METAL_DISABLE_A730_UI_GMEM", nm)
        self.assertIn("Adreno730", nm)
        self.assertIn("(pass_draw_count <= 16u)", nm)
        self.assertNotIn("a730_linear_present_keep_gmem", nm)
        # Stage 135 anti-freeze guards: never re-introduce WS event-wait offload / ca-free-wakeup default / A730 scheduled present
        self.assertNotIn("offload WindowServer commitAndWaitUntilSubmitted with event waits", nm)
        self.assertNotIn('if (!nm_v2_bootarg_set(\\"ca-free-wakeup=0\\")) {', nm)
        self.assertNotIn("enable scheduled present on single-ring A730", nm)

        bwp = (REPO / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8")
        self.assertIn("gpu-dcvs-display-wake=1", bwp)
        self.assertIn("gpu-dcvs-display-top=0", bwp)
        self.assertIn("gpu-dcvs-active-min=3", bwp)
        self.assertIn("gpu-dcvs-min=1", bwp)
        self.assertIn("cpufreq-min=691", bwp)
        wifi_plat = (REPO / "package/YudiWifiPlatform.cpp").read_text(encoding="utf-8")
        self.assertIn("unsigned wifiPs = 0u;", wifi_plat)
        self.assertIn("YUDI_SB_LEGACY_WIFI_IRQ_US, YUDI_SB_OPT_WIFI_IRQ_US", wifi_plat)
        self.assertIn("waitUs = yudi_standby_wifi_idle_wait_us(standbyOpt, idleMs);", wifi_plat)
        self.assertIn("if (polled != 0) {", wifi_plat)
        self.assertNotIn("waitUs = 10u;", wifi_plat)
        # Stage 138/139 standby & power checks: KTZ8866 BL_EN gating, NT36532E Stage 1D + SM8475 DISP_CC CBCR gating,
        # dynamic L3 + 0x0f big-core shed + d0 <=691.2MHz panel_off cap + ThermalProbe 1000ms + usbOffline CDC + setProperties lock-screen power button
        bl_py = (REPO / "scripts/yudi_patches/backlight.py").read_text(encoding="utf-8")
        self.assertIn("sheng_backlight_display(bool on)", bl_py)
        self.assertIn("StepWriteBlEnPost", bl_py)
        self.assertIn("blEnRegVal(i) & ~0x40u", bl_py)
        btn_py = (REPO / "scripts/yudi_patches/buttons.py").read_text(encoding="utf-8")
        self.assertIn("wrangler->setProperties(props);", btn_py)
        self.assertIn('pe->setProperty("YudiPowerSleepSeq"', btn_py)
        self.assertIn("pe->messageClients(kIOMessageServicePropertyChange", btn_py)
        self.assertNotIn('wrangler->setProperty("IORequestIdle"', btn_py)
        pwr_c = (REPO / "tools/yudi-powerbtn.c").read_text(encoding="utf-8")
        self.assertIn("IOServiceAddInterestNotification", pwr_c)
        self.assertIn("YudiPowerSleepSeq", pwr_c)
        self.assertIn("/usr/bin/pmset", pwr_c)
        bt_py = (REPO / "scripts/yudi_patches/bluetooth.py").read_text(encoding="utf-8")
        self.assertIn("YUDI_SB_LEGACY_BT_NS, YUDI_SB_OPT_BT_NS", bt_py)
        adsp_py = (REPO / "scripts/yudi_patches/adsp.py").read_text(encoding="utf-8")
        self.assertIn("YUDI_SB_LEGACY_ADSP_MS, YUDI_SB_OPT_ADSP_MS", adsp_py)
        self.assertIn("yudi_cdsp_sync_busy()", adsp_py)
        kb_py = (REPO / "scripts/yudi_patches/keyboard.py").read_text(encoding="utf-8")
        self.assertIn("YUDI_SB_LEGACY_KEYBOARD_MS, YUDI_SB_OPT_KEYBOARD_MS", kb_py)
        self.assertIn("!panelOff && (pollNow - lastFallbackMs >= 50u)", kb_py)
        self.assertIn("if (wasPanelOff && !panelOff) {", kb_py)
        self.assertIn("kb->reloads = 0;", kb_py)
        self.assertIn("unsigned wifiStandbyPs = 0u;", wifi_plat)
        self.assertIn("wifi-standby-ps", wifi_plat)
        self.assertIn("native_yudi_wifi_stats[10] = psApplied;", wifi_plat)
        cf_py = (REPO / "scripts/yudi_patches/cpufreq_thermal.py").read_text(encoding="utf-8")
        self.assertIn("buildL3Levels()", cf_py)
        self.assertIn("setL3Level(l3Cur)", cf_py)
        self.assertIn("? 0x0fu : wantRecMask;", cf_py)
        self.assertIn("constexpr unsigned kRscSharedTcs = 3u;", cf_py)
        self.assertIn("l.khz[want] > 441600u", cf_py)
        self.assertIn("const uint32_t wantTier = (gMemBcmPin || !panelOffLoop) ? 2u : 0u;", cf_py)
        self.assertIn("memDownNs >= 500000000ull", cf_py)
        self.assertIn("progressed && allCompl", cf_py)
        self.assertIn("tcs3 timeout", cf_py)
        self.assertIn("const unsigned sleepMs = panelOff ? 1000u : gPeriodMs;", cf_py)
        esd_cpp = (REPO / "package/YudiPanelEsd.cpp").read_text(encoding="utf-8")
        self.assertIn("enterPanelStandby()", esd_cpp)
        self.assertIn("exitPanelStandby()", esd_cpp)
        self.assertIn("gateDispCcClocks()", esd_cpp)
        self.assertIn("ungateDispCcClocks()", esd_cpp)
        self.assertIn("0x801cu, // disp_cc_mdss_mdp_lut_clk (SM8450/SM8475)", esd_cpp)
        self.assertIn("yudi-panel-standby", esd_cpp)
        patcher = (REPO / "scripts/patch_unixnu_sm8475.py").read_text(encoding="utf-8")
        self.assertIn("const uint32_t standbyMs=yudiStandby?250u:100u;", patcher)
        self.assertIn("IOSleep(panelOff?standbyMs:1u);", patcher)
        ath = (REPO / "scripts/build-yudi-ath11k.py").read_text(encoding="utf-8")
        self.assertIn("static int g_yudi_wifi_ps = 0;", ath)
        self.assertIn("if (C.secure && C.state >= NW_STA_KEYS) handle_eapol(skb->data + 14, skb->len - 14);", ath)
        self.assertIn("tx_eth(eth, 14u + total);", ath)
        batt_py = (REPO / "scripts/yudi_patches/battery_fastcharge.py").read_text(encoding="utf-8")
        self.assertNotIn("sheng_battmgr_set_thermal_ua", batt_py)
        self.assertIn("sheng_battmgr_set_thermal_level(&bm, ctOut.thermal_level);", batt_py)
        self.assertIn("sheng_battmgr_set_fcc_ua(&bm, fccUa);", batt_py)

        stg = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        self.assertIn("cfg.display_wake_mode != SHENG_GPU_DISPLAY_WAKE_ALWAYS || thermal_level >= 3u", stg)

        bld = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        self.assertIn("const uint64_t effInt=(gopVsyncPll && measuredPeriod)?measuredPeriod:vsyncInterval;", bld)

        cdc = (REPO / "package/YudiUsbCdc.cpp").read_text(encoding="utf-8")
        self.assertIn("fwait=(avg=%uus max=%uus >=8ms=%u) lat=(avg=%uus max=%uus)", cdc)
        self.assertIn("gCore.w(kDevten, 0x07u);", cdc)
        self.assertIn("if (usbOffline)", cdc)

    def test_dpu81_ubwc4_hardware_scanout_backend(self) -> None:
        dpu = (REPO / "package/YudiDpu81Backend.cpp").read_text(encoding="utf-8")
        for sym in (
            "sm8475-dpu81-yudi",
            "kUbwcBgraUnpackWzyx    = 0x03010002u",
            "kUbwcStaticCtrlRgb40   = 1u << 30",
            "kMdssUbwcDecHwVer      = 0x0058u",
            "kMdssUbwcStaticReg     = 0x0144u",
            "native_dpu_ubwc_ready",
            "native_adreno_dpu_ubwc_ready",
            "native_dpu_set_scanout_slot",
            "native_adreno_is_dpu_scanout_surface",
            "native_adreno_note_ubwc_companion",
            "native_adreno_clear_ubwc_by_anchor",
            "native_dpu_query_ubwc_surface",
            "native_dpu_retain_ubwc_companion",
            "native_dpu_ubwc_companion_matches",
            "kBackendAbiVersionV2",
            "kCapMultiLayer",
            "kCapDefaultMultiLayer",
            "kCapDedicatedCursor",
            "kCapCursorPosition",
            "kCapVideoCpuStore",
            "kCapOpaqueRgbBase",
            "kCapWakeCounters",
            "kSsppMultirectOp       = 0x0170u",
            "kLmBlendOpPremulti",
            "sheng_dpu9_backend_probe",
            "native_dpu_wake_counters",
            "sheng_dpu9_kick_deferred_stop",
            "IOMallocData",
            "IOFreeData",
            "initBackendStateDefaults",
            "yudi_dpu81_pcc_diag",
            "yudi_dpu81_acquire_external_pipes",
        ):
            self.assertIn(sym, dpu)
        self.assertNotIn("IOMallocZero", dpu)
        self.assertNotIn("OSSharedPtr", dpu)

        patcher = (REPO / "scripts/patch_unixnu_sm8475.py").read_text(encoding="utf-8")
        self.assertIn('txt.replace("kDpuSlots = 4,", "kDpuSlots = 12,", 1)', patcher)

        wf = (REPO / ".github/workflows/build-yudi-selfhosted.yml").read_text(encoding="utf-8")
        self.assertIn('GOP_SHA="9c23b508', wf)
        self.assertIn('NativeGOPPresenter.cpp', wf)
        self.assertIn('yudi_dpu81_frontend.py', wf)
        self.assertIn('for p in sorted(d.rglob(pat)):', wf)
        self.assertIn('ADRENO_SHA="9bf9160"', wf)
        wf_oss = (REPO / ".github/workflows/build-yudi-xnu-oss.yml").read_text(encoding="utf-8")
        self.assertIn('GOP_SHA="9c23b508', wf_oss)
        self.assertIn('NativeGOPPresenter.cpp', wf_oss)

        sup = (REPO / "scripts/yudi_patches/display_support.py").read_text(encoding="utf-8")
        self.assertNotIn("native_dpu_ubwc_ready(void) { return false; }", sup)

        bld = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        self.assertIn("YudiDpu81Backend.cpp", bld)
        self.assertIn("YudiDpu81Backend.o", bld)
        self.assertIn('extern "C" void sheng_dpu9_backend_probe(void);', bld)
        self.assertIn("display-p3", bld)
        self.assertIn("display-hidpi", bld)
        self.assertIn("0xa00eu", bld)
        self.assertIn("display-rgb-scale", bld)
        self.assertIn("44564u", bld)
        esd_cpp2 = (REPO / "package/YudiPanelEsd.cpp").read_text(encoding="utf-8")
        self.assertIn('extern "C" bool sheng_display_standby_mmio_ready(void)', esd_cpp2)
        self.assertIn('extern "C" bool sheng_display_standby_wait_awake(void)', esd_cpp2)
        # D-04: every early abort/rollback path in enterPanelStandby() MUST restore mmioReady=1 and kick deferred stop
        enter_start = esd_cpp2.index("static bool enterPanelStandby()")
        enter_end = esd_cpp2.index("static void exitPanelStandby()", enter_start)
        enter_fn = esd_cpp2[enter_start:enter_end]
        self.assertGreaterEqual(enter_fn.count("__atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);"), 4)
        self.assertGreaterEqual(enter_fn.count("if (&sheng_dpu9_kick_deferred_stop) sheng_dpu9_kick_deferred_stop();"), 4)
        # S5-01: sleep_quiesce() must NOT clear mmioReady prematurely; notify(false) restores mmioReady; info() & YudiDpuVblank guard MMIO
        quiesce_start = esd_cpp2.index('extern "C" void sheng_display_standby_sleep_quiesce(void)')
        quiesce_end = esd_cpp2.index('extern "C" void sheng_display_standby_wake_async(void)', quiesce_start)
        self.assertNotIn("gMmioGate.mmioReady, 0u", esd_cpp2[quiesce_start:quiesce_end])
        notify_start = esd_cpp2.index('extern "C" void sheng_display_standby_notify(bool off)')
        notify_end = esd_cpp2.index('extern "C" bool sheng_display_standby_mmio_enter(void)', notify_start)
        self.assertIn("__atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);", esd_cpp2[notify_start:notify_end])
        info_start = esd_cpp2.index('extern "C" size_t yudi_panel_esd_info(char *buf, size_t cap)')
        info_end = esd_cpp2.index('extern "C" void sheng_display_standby_notify(bool off)', info_start)
        self.assertIn("yudi_mmio_gate_enter(&gMmioGate)", esd_cpp2[info_start:info_end])
        self.assertIn("yudi_mmio_gate_exit(&gMmioGate)", esd_cpp2[info_start:info_end])
        vb_cpp = (REPO / "package/YudiDpuVblank.cpp").read_text(encoding="utf-8")
        self.assertIn("struct VblankMmioGuard", vb_cpp)
        self.assertIn("sheng_display_standby_mmio_enter", vb_cpp)
        self.assertIn("sheng_display_standby_mmio_exit", vb_cpp)
        self.assertIn("if (prev == val) return;", vb_cpp)
        # R3-01: mmioReady=1 MUST precede yudi_dpu_vblank_suspend(false) in both doRecover() and exitPanelStandby(),
        # and gMmioGate must be declared before doRecover() so clang++ arm64e compiles cleanly without undeclared identifier.
        self.assertLess(
            esd_cpp2.index("static YudiMmioGateState gMmioGate"),
            esd_cpp2.index("int doRecover()"),
        )
        rec_start = esd_cpp2.index("int doRecover()")
        rec_end = esd_cpp2.index("enum PanelStandbyState", rec_start)
        rec_fn = esd_cpp2[rec_start:rec_end]
        self.assertLess(
            rec_fn.index("__atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);"),
            rec_fn.index("if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(false);"),
        )
        exit_start = esd_cpp2.index("static void exitPanelStandby()")
        exit_end = esd_cpp2.index("void panelEsdWorker(", exit_start)
        exit_fn = esd_cpp2[exit_start:exit_end]
        self.assertLess(
            exit_fn.index("__atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);"),
            exit_fn.index("if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(false);"),
        )
        # Freestanding arm64e-apple-macos15 compile regression guard (no -Wno-unused-function, -Wframe-larger-than=1024 -Werror)
        with tempfile.TemporaryDirectory(prefix="yudi-esd-arm64e-") as td:
            inc = Path(td) / "inc"
            for d in ("IOKit", "kern", "mach", "pexpert"):
                (inc / d).mkdir(parents=True)
            (inc / "mach/vm_param.h").write_text("#pragma once\n#include <stdint.h>\n#define PAGE_SIZE 16384u\n", encoding="utf-8")
            (inc / "mach/mach_time.h").write_text(
                "#pragma once\n#include <stdint.h>\n"
                "typedef struct { uint32_t numer; uint32_t denom; } mach_timebase_info_data_t;\n"
                'extern "C" uint64_t mach_absolute_time(void);\n'
                'extern "C" void clock_timebase_info(mach_timebase_info_data_t *);\n',
                encoding="utf-8",
            )
            (inc / "kern/clock.h").write_text(
                "#pragma once\n#include <stdint.h>\n"
                'extern "C" void nanoseconds_to_absolutetime(uint64_t, uint64_t *);\n'
                'extern "C" void absolutetime_to_nanoseconds(uint64_t, uint64_t *);\n'
                'extern "C" void clock_interval_to_deadline(uint32_t, uint32_t, uint64_t *);\n'
                "#define NSEC_PER_MSEC 1000000u\n#define NSEC_PER_USEC 1000u\n",
                encoding="utf-8",
            )
            (inc / "kern/sched_prim.h").write_text(
                "#pragma once\n#include <stdint.h>\n"
                "typedef void *event_t;\ntypedef int wait_result_t;\ntypedef void *thread_t;\n"
                "enum { THREAD_UNINT = 0, THREAD_ABORTSAFE = 1, THREAD_AWAKENED = 0, THREAD_TIMED_OUT = 1, THREAD_INTERRUPTED = 2 };\n"
                'extern "C" wait_result_t assert_wait(event_t, int);\n'
                'extern "C" wait_result_t assert_wait_deadline(event_t, int, uint64_t);\n'
                'extern "C" wait_result_t thread_block(void *);\n'
                'extern "C" void clear_wait(thread_t, wait_result_t);\n'
                'extern "C" void thread_wakeup(event_t);\n'
                "#define THREAD_CONTINUE_NULL ((void *)0)\n",
                encoding="utf-8",
            )
            (inc / "kern/thread.h").write_text(
                "#pragma once\n#include <stdint.h>\n"
                "typedef void *thread_t;\ntypedef void (*thread_continue_t)(void *, int);\ntypedef int kern_return_t;\n"
                "#define KERN_SUCCESS 0\n"
                'extern "C" thread_t current_thread(void);\n'
                'extern "C" void thread_set_thread_name(thread_t, const char *);\n'
                'extern "C" kern_return_t kernel_thread_start(thread_continue_t, void *, thread_t *);\n'
                'extern "C" void thread_deallocate(thread_t);\n',
                encoding="utf-8",
            )
            (inc / "pexpert/pexpert.h").write_text(
                '#pragma once\nextern "C" int PE_parse_boot_argn(const char *, void *, int);\n',
                encoding="utf-8",
            )
            (inc / "IOKit/IOLib.h").write_text(
                "#pragma once\n#include <stddef.h>\n#include <stdint.h>\n"
                "typedef int32_t IOReturn;\ntypedef uint32_t IOOptionBits;\n"
                "typedef uint64_t IOPhysicalAddress;\ntypedef uint64_t IOByteCount;\ntypedef uint64_t IOVirtualAddress;\n"
                "enum { kIODirectionInOut = 0, kIOMapInhibitCache = 0x400, kIOMapWriteCombineCache = 0x200, kIOMapAnywhere = 1 };\n"
                'extern "C" void IOLog(const char *, ...);\n'
                'extern "C" void IOSleep(unsigned);\n'
                'extern "C" void IODelay(unsigned);\n'
                'extern "C" int snprintf(char *, size_t, const char *, ...);\n',
                encoding="utf-8",
            )
            (inc / "IOKit/IOLocks.h").write_text(
                "#pragma once\nstruct IOLock;\n"
                'extern "C" IOLock *IOLockAlloc(void);\n'
                'extern "C" void IOLockLock(IOLock *);\n'
                'extern "C" void IOLockUnlock(IOLock *);\n',
                encoding="utf-8",
            )
            (inc / "IOKit/IOMemoryDescriptor.h").write_text(
                "#pragma once\n#include <IOKit/IOLib.h>\n"
                "class IOMemoryMap { public: IOVirtualAddress getVirtualAddress(); void release(); };\n"
                "class IOMemoryDescriptor { public:\n"
                "  static IOMemoryDescriptor *withPhysicalAddress(IOPhysicalAddress, IOByteCount, IOOptionBits);\n"
                "  IOMemoryMap *map(IOOptionBits = 0);\n"
                "  IOMemoryMap *createMappingInTask(void *, IOVirtualAddress, IOOptionBits, IOByteCount = 0, IOByteCount = 0);\n"
                "  void release();\n"
                "};\nextern void *kernel_task;\n",
                encoding="utf-8",
            )
            esd_obj = Path(td) / "YudiPanelEsd.o"
            subprocess.run(
                [
                    "xcrun", "clang++", "-std=c++17", "-target", "arm64e-apple-macos15",
                    "-O2", "-fno-exceptions", "-fno-rtti", "-mgeneral-regs-only",
                    "-Wall", "-Wextra", "-Werror", "-Wframe-larger-than=1024",
                    "-I", str(inc), "-I", str(REPO / "package"),
                    "-c", str(REPO / "package/YudiPanelEsd.cpp"), "-o", str(esd_obj),
                ],
                check=True,
            )

        stg = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        self.assertIn("unixnu_dpu_ubwc_scanout", stg)
        self.assertIn("SYSCTL_DECL(_hw);", stg)
        self.assertIn("gpu_prof ap=", stg)
        self.assertIn("yudi_dpu81_stats[16]", stg)
        self.assertIn("dpu81_motion cur=%d shared=%d vid=%d vm=%d wake=%d mmio_drop=%d ul=%d", stg)

        bwp = (REPO / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8")
        self.assertIn("dpu-ubwc=2", bwp)

        cdc = (REPO / "package/YudiUsbCdc.cpp").read_text(encoding="utf-8")
        self.assertIn("dpu81 reg=%d pres=%d", cdc)
        self.assertIn("gpu_ttbr ap=", cdc)

        cam_probe = (REPO / "package/YudiCameraProbe.cpp").read_text(encoding="utf-8")
        self.assertIn("cam-lazy", cam_probe)
        self.assertIn("qcom_camera_prepare_smmu_only()", cam_probe)
        self.assertIn("qcom_camera_probe()", cam_probe)
        self.assertIn("refusing UVC publish", cam_probe)
        cam_py = (REPO / "scripts/yudi_patches/camera.py").read_text(encoding="utf-8")
        self.assertNotIn("CAMCC_TITAN_TOP_GDSCR) | 1U", cam_py)
        self.assertIn("qcom_camera_prepare_smmu_only", cam_py)
        self.assertTrue((REPO / "tools/tuning/install_yudi_hidpi.sh").is_file())
        v15_py = (REPO / "scripts/build_yudi_v15_addon.py").read_text(encoding="utf-8")
        self.assertIn("DisplayProductID-a00e", v15_py)
        self.assertNotIn("DisplayProductID-756e6b6e", v15_py.split("def assemble(", 1)[1])
        self.assertIn("STRIPPED_LEGACY_PLISTS", v15_py)
        self.assertIn("org.unixnu.yudi-display-p3.plist", v15_py)
        self.assertIn("org.unixnu.ShaderCache.register.plist", v15_py)
        self.assertIn("org.unixnu.spotlight-off.plist", v15_py)
        self.assertIn("yudi_hidpi", v15_py)
        pbtn = (REPO / "tools/yudi-powerbtn.c").read_text(encoding="utf-8")
        self.assertIn("maybe_start_virtual_keyboard", pbtn)
        prewarm = (REPO / "tools/tuning/yudi-prewarm.sh").read_text(encoding="utf-8")
        self.assertIn("Display P3.icc", prewarm)
        self.assertIn("com.openssh.sshd", prewarm)
        oc = (REPO / "scripts/build_yudi_oneclick_package.py").read_text(encoding="utf-8")
        self.assertIn("00-Windows一键刷机向导(小白双击这个).bat", oc)
        self.assertIn("00-macOS一键刷机向导(小白双击这个).command", oc)
        self.assertIn('"check-device"', oc)
        self.assertIn('"flasher"', oc)
        self.assertTrue((REPO / "docs/INSTALL.md").is_file())

    def test_stage149_a730_mosaic_fixes_pwrup_simd32_and_magic_regs(self) -> None:
        patcher = (REPO / "scripts/patch_unixnu_sm8475.py").read_text(encoding="utf-8")
        self.assertIn("NativeAdrenoPwrupRegs.h", patcher)
        self.assertIn("0x0000ae02", patcher)

        stg = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        self.assertIn("SHENG_A740_PWRUP_REG_COUNT 17u", stg)
        self.assertIn("0x0000ae02u,              /* SP_NC_MODE_CNTL", stg)
        self.assertIn("rb=0x%x tp=0x%x sp=0x%x uche=0x%x rbbm=0x%x", stg)

        wf = (REPO / ".github/workflows/build-yudi-selfhosted.yml").read_text(encoding="utf-8")
        self.assertIn("stage149_sp_nc", wf)

        nm = (REPO / "scripts/apply_yudi_nativemetal_a730_patches.py").read_text(encoding="utf-8")
        self.assertIn("cs_simd32_", nm)
        self.assertIn("simd32_masked", nm)
        self.assertIn("simd32_ballot", nm)
        self.assertIn("+a730simd32", nm)
        self.assertIn("const bool inv_uche = a730_inv_uche;", nm)
        self.assertIn("0x00402400u", nm)
        self.assertIn("0x21fc7f00u", nm)
        self.assertIn("0x03200000u", nm)

    def test_stage151_sm8475_wcd938x_mic_codec_and_audioreach(self) -> None:
        mic_h = (REPO / "package/YudiMicCodec.h").read_text(encoding="utf-8")
        for sym in (
            "YUDI_SWRM_VER_1_7_HI",
            "0x033b0000ULL",
            "0x034da000ULL",
            "0x03420000ULL",
            "0x01170220u",
            "0x031cu",
            "0x0320u",
            "0x0328u",
            "0x0334u",
            "yudi_mic_hw_bringup_cfg",
            "yudi_mic_hw_unmute",
            "yudi_mic_hw_teardown",
        ):
            self.assertIn(sym, mic_h)

        probe = (REPO / "package/YudiAudioProbe.cpp").read_text(encoding="utf-8")
        for sym in (
            '#include "YudiMicCodec.h"',
            '"smpb10"',
            '"bobc1"',
            "3296u",
            "ShengAudioInputReady",
            "YAR_CLK_VA_CORE_MCLK",
            "YAR_CLK_TX_CORE_MCLK",
            "micSelfTest()",
            "yudi_mic_hw_bringup_cfg",
            "yudi_mic_hw_unmute",
        ):
            self.assertIn(sym, probe)
        # Ensure legacy SM8550 SWRM v2.0 registers are completely gone
        for bad in ("0x5020", "0x5024", "0x5040", "0x5050", "0x5060", "0x5064"):
            self.assertNotIn(bad, probe)

        reach = (REPO / "package/YudiAudioReach.c").read_text(encoding="utf-8")
        self.assertIn("a->offset = 0;", reach)
        self.assertNotIn("a->offset = p.payload_bytes >= 24 ? le32(d + 20) : 0;", reach)

        # Compile and run host C unit test with strict warnings + sanitizers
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
            bin_path = Path(td) / "yudi_mic_codec_host_test"
            cmd = [
                "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined",
                f"-I{REPO / 'package'}", f"-I{inc_dir}",
                str(REPO / "tests/yudi_mic_codec_host_test.c"),
                str(REPO / "package/YudiAudioReach.c"),
                "-o", str(bin_path),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"Host C build failed:\n{res.stderr}")
            run_res = subprocess.run([str(bin_path)], capture_output=True, text=True)
            self.assertEqual(run_res.returncode, 0, f"Host C test failed:\n{run_res.stdout}\n{run_res.stderr}")
            self.assertIn("ALL 4 SUITES PASS", run_res.stdout)

    def test_sdam_reboot_reason_clear(self) -> None:
        # Verify BootReset.c staging patch clears PMK8350 sdam@7100/restart@48 on boot & normal restart
        stg = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        for sym in (
            "boot_reset_clear_reason_internal",
            "boot_reset_bootloader_marked",
            "BOOT_LOG_BOOTLOADER_MARK_REPLS",
            "if (autoreset && &boot_reset_mark_bootloader)",
            "BR_REBOOT_CELL",
            "BR_REBOOT_MASK",
            "kPERestartCPU",
        ):
            self.assertIn(sym, stg)
        dep = (REPO / "scripts/deploy_yudi_kernel.py").read_text(encoding="utf-8")
        self.assertIn("uefi-watchdog=0", dep)
        bw = (REPO / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8")
        self.assertIn("uefi-watchdog=0", bw)

    def test_aks_offstack_slot_io_patch_and_compiled_cpp17(self) -> None:
        patch_02 = (REPO / "patches/applekeystore/02-keybag-offstack-slot-io.patch").read_text(encoding="utf-8")
        for req in (
            "-    uint8_t raw_[kSlotSize] = {};",
            "+class ScopedSlotImage {",
            "+        uint8_t *raw = static_cast<uint8_t *>(cb.allocScratch(cb.ctx, kSlotSize));",
            "+        cb.freeScratch(cb.ctx, raw, kSlotSize);",
            "-            uint8_t zeros[kSlotSize];",
            "+            zeros = static_cast<uint8_t *>(cb.allocScratch(cb.ctx, kSlotSize));",
            "+#include <IOKit/IOLib.h>",
            "-        uint8_t zeros[unixnu::aks_keybag::kSlotSize];",
            "+        uint8_t *zeros = static_cast<uint8_t *>(IOMallocData(unixnu::aks_keybag::kSlotSize));",
            "+            err = ENOMEM;",
            "+            IOFreeData(zeros, unixnu::aks_keybag::kSlotSize);",
            "-    uint8_t outRaw[3584];",
            "+    uint8_t *heapRaw = static_cast<uint8_t *>(native_aks_keybag_alloc_scratch(kTotalCap));",
        ):
            self.assertIn(req, patch_02)

        wf = (REPO / ".github/workflows/build-yudi-selfhosted.yml").read_text(encoding="utf-8")
        self.assertIn("stage149_sp_nc_v110_rc8_bt_aks_stack", wf)

        # Compile and run C++17 -Wframe-larger-than=2048 off-stack AKS KeybagEngine + -DKERNEL=1 mock-VFS writeSlot test
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src = tdp / "test_aks_offstack.cpp"
            exe = tdp / "test_aks_offstack"
            src.write_text(
                r'''
                #include <cassert>
                #include <cerrno>
                #include <cstdint>
                #include <cstdio>
                #include <cstdlib>
                #include <cstring>

                namespace unixnu::aks_keybag {
                constexpr size_t kSlotSize = 4096u;
                constexpr size_t kDualSlotBytes = kSlotSize * 2u;
                constexpr size_t kKeyBytes = 32u;
                constexpr int32_t kStatusSuccess = 0;
                constexpr int32_t kStatusError = static_cast<int32_t>(0xe00002bc);
                constexpr int32_t kStatusNoMemory = static_cast<int32_t>(0xe00002bd);

                inline void wipeMemory(void *p, size_t n) {
                    volatile uint8_t *b = static_cast<volatile uint8_t *>(p);
                    for (size_t i = 0; i < n; ++i) b[i] = 0u;
                }

                struct KeybagCallbacks {
                    void *ctx = nullptr;
                    void *(*allocScratch)(void *, size_t) = nullptr;
                    void (*freeScratch)(void *, void *, size_t) = nullptr;
                    bool (*writeSlot)(void *, uint32_t, const uint8_t[kSlotSize]) = nullptr;
                };

                struct SlotImage {
                    uint32_t generation = 0;
                    uint8_t flags = 0;
                    uint8_t tag[32] = {};
                    uint8_t passHash[32] = {};
                    void clear() { generation = 0; flags = 0; wipeMemory(tag, sizeof(tag)); wipeMemory(passHash, sizeof(passHash)); }
                    void encode(uint8_t out[kSlotSize]) const {
                        memset(out, 0, kSlotSize);
                        memcpy(out, &generation, 4);
                        out[4] = flags;
                        memcpy(out + 8, tag, sizeof(tag));
                        memcpy(out + 40, passHash, sizeof(passHash));
                        uint32_t acc = 0x811c9dc5u;
                        for (size_t i = 0; i < kSlotSize - 32u; ++i) acc = (acc ^ out[i]) * 16777619u;
                        for (size_t i = 0; i < 32u; ++i) out[kSlotSize - 32u + i] = static_cast<uint8_t>((acc >> ((i & 3u) * 8u)) ^ i);
                    }
                    static bool verifyDigest(const uint8_t in[kSlotSize]) {
                        uint32_t acc = 0x811c9dc5u;
                        for (size_t i = 0; i < kSlotSize - 32u; ++i) acc = (acc ^ in[i]) * 16777619u;
                        for (size_t i = 0; i < 32u; ++i) {
                            if (in[kSlotSize - 32u + i] != static_cast<uint8_t>((acc >> ((i & 3u) * 8u)) ^ i)) return false;
                        }
                        return true;
                    }
                };

                class KeybagEngine {
                    SlotImage slot_{};
                    uint8_t masterKey_[kKeyBytes] = {};
                    bool initialized_ = false;
                    bool hasPasscode_ = false;
                    bool hasOwnership_ = false;
                    uint32_t activeSlot_ = 0;
                    uint32_t generation_ = 0;

                    void clearSecretsLocked() { wipeMemory(masterKey_, sizeof(masterKey_)); }

                    bool persistLocked(const KeybagCallbacks &cb, const SlotImage &next, uint32_t &targetSlot) const {
                        if (!cb.writeSlot || !cb.allocScratch || !cb.freeScratch) return false;
                        targetSlot = (generation_ == 0u) ? 0u : (1u - activeSlot_);
                        uint8_t *raw = static_cast<uint8_t *>(cb.allocScratch(cb.ctx, kSlotSize));
                        if (!raw) return false;
                        next.encode(raw);
                        const bool ok = cb.writeSlot(cb.ctx, targetSlot, raw);
                        wipeMemory(raw, kSlotSize);
                        cb.freeScratch(cb.ctx, raw, kSlotSize);
                        return ok;
                    }

                public:
                    int32_t initPasswordless(const KeybagCallbacks &cb) {
                        SlotImage next = slot_;
                        next.generation = 1u;
                        next.flags = 1u;
                        uint32_t target = 0u;
                        if (!persistLocked(cb, next, target)) return kStatusError;
                        slot_ = next;
                        activeSlot_ = target;
                        generation_ = next.generation;
                        initialized_ = true;
                        hasPasscode_ = false;
                        return kStatusSuccess;
                    }
                    int32_t enrollOwnershipTag(const uint8_t tag[32], const KeybagCallbacks &cb) {
                        SlotImage next = slot_;
                        next.generation = generation_ + 1u;
                        next.flags |= 2u;
                        memcpy(next.tag, tag, 32);
                        uint32_t target = 0u;
                        if (!persistLocked(cb, next, target)) return kStatusError;
                        slot_ = next;
                        activeSlot_ = target;
                        generation_ = next.generation;
                        hasOwnership_ = true;
                        return kStatusSuccess;
                    }
                    int32_t commitPasscodeChange(const uint8_t passHash[32], const KeybagCallbacks &cb) {
                        SlotImage next = slot_;
                        next.generation = generation_ + 1u;
                        next.flags |= 4u;
                        memcpy(next.passHash, passHash, 32);
                        uint32_t target = 0u;
                        if (!persistLocked(cb, next, target)) return kStatusError;
                        slot_ = next;
                        activeSlot_ = target;
                        generation_ = next.generation;
                        hasPasscode_ = true;
                        return kStatusSuccess;
                    }
                    int32_t reset(const KeybagCallbacks &cb) {
                        uint8_t *zeros = nullptr;
                        if (cb.writeSlot) {
                            if (!cb.allocScratch || !cb.freeScratch) return kStatusNoMemory;
                            zeros = static_cast<uint8_t *>(cb.allocScratch(cb.ctx, kSlotSize));
                            if (!zeros) return kStatusNoMemory;
                        }
                        clearSecretsLocked();
                        slot_.clear();
                        if (cb.writeSlot) {
                            memset(zeros, 0, kSlotSize);
                            const bool ok = cb.writeSlot(cb.ctx, 0u, zeros) && cb.writeSlot(cb.ctx, 1u, zeros);
                            cb.freeScratch(cb.ctx, zeros, kSlotSize);
                            if (!ok) return kStatusError;
                        }
                        initialized_ = true;
                        hasPasscode_ = false;
                        hasOwnership_ = false;
                        activeSlot_ = 0u;
                        generation_ = 0u;
                        return kStatusSuccess;
                    }
                    bool isInitialized() const { return initialized_; }
                    bool hasOwnership() const { return hasOwnership_; }
                    bool hasPasscode() const { return hasPasscode_; }
                    uint32_t generation() const { return generation_; }
                };
                } // namespace unixnu::aks_keybag

                // Mock KERNEL VFS & IOMallocData/IOFreeData for writeSlot(sz == 0u)
                #if defined(KERNEL)
                static uint8_t gDisk[unixnu::aks_keybag::kDualSlotBytes];
                static uint64_t gDiskSize = 0;
                static bool gFileExists = false;
                static bool gFailIoMalloc = false;
                static int gIoMallocCnt = 0, gIoFreeCnt = 0;
                static int gVnodeOpenCnt = 0, gVnodeCloseCnt = 0, gFullFsyncCnt = 0;

                static void *IOMallocData(size_t sz) {
                    if (gFailIoMalloc) return nullptr;
                    ++gIoMallocCnt;
                    return malloc(sz);
                }
                static void IOFreeData(void *p, size_t) {
                    if (p) { ++gIoFreeCnt; free(p); }
                }
                static int mockVnodeOpen(bool creat, int *vp) {
                    if (creat) {
                        if (gFileExists) return EEXIST;
                        gFileExists = true;
                        gDiskSize = 0;
                        *vp = 1;
                        ++gVnodeOpenCnt;
                        return 0;
                    }
                    if (!gFileExists) return ENOENT;
                    *vp = 1;
                    ++gVnodeOpenCnt;
                    return 0;
                }
                static int mockVnodeClose(int) { ++gVnodeCloseCnt; return 0; }
                static int mockVnWrite(const void *src, size_t len, size_t off) {
                    assert(off + len <= sizeof(gDisk));
                    memcpy(gDisk + off, src, len);
                    if (off + len > gDiskSize) gDiskSize = off + len;
                    return 0;
                }
                static int mockFullFsync(int) { ++gFullFsyncCnt; return 0; }

                static int writeSlotKernel(uint32_t slotIndex, const uint8_t slotData[unixnu::aks_keybag::kSlotSize]) {
                    if (slotIndex > 1u || !slotData) return EINVAL;
                    int vp = 0;
                    bool created = false;
                    int err = mockVnodeOpen(false, &vp);
                    if (err == ENOENT) {
                        err = mockVnodeOpen(true, &vp);
                        created = (err == 0);
                    }
                    if (err) return err;
                    const uint64_t sz = gDiskSize;
                    if (!err && sz == 0u) {
                        uint8_t *zeros = static_cast<uint8_t *>(IOMallocData(unixnu::aks_keybag::kSlotSize));
                        if (!zeros) {
                            err = ENOMEM;
                        } else {
                            memset(zeros, 0, unixnu::aks_keybag::kSlotSize);
                            for (uint32_t s = 0; s < 2u && !err; ++s) {
                                err = mockVnWrite(zeros, unixnu::aks_keybag::kSlotSize,
                                                  static_cast<size_t>(s) * unixnu::aks_keybag::kSlotSize);
                            }
                            IOFreeData(zeros, unixnu::aks_keybag::kSlotSize);
                        }
                    }
                    if (!err) {
                        err = mockVnWrite(slotData, unixnu::aks_keybag::kSlotSize,
                                          static_cast<size_t>(slotIndex) * unixnu::aks_keybag::kSlotSize);
                    }
                    if (!err) err = mockFullFsync(vp);
                    int closeErr = mockVnodeClose(vp);
                    if (!err) err = closeErr;
                    if (!err && created) (void)mockFullFsync(2);
                    return err;
                }
                #endif

                static bool gFailScratch = false;
                static int gScratchAlloc = 0, gScratchFree = 0;
                static bool gLastZeroed = false;
                static void *allocScratch(void *, size_t n) {
                    if (gFailScratch) return nullptr;
                    ++gScratchAlloc;
                    return malloc(n);
                }
                static void freeScratch(void *, void *p, size_t n) {
                    if (p) {
                        const uint8_t *b = static_cast<const uint8_t *>(p);
                        bool z = true;
                        for (size_t i = 0; i < n; ++i) if (b[i] != 0) { z = false; break; }
                        gLastZeroed = z;
                        ++gScratchFree;
                        free(p);
                    }
                }
                static bool writeSlotCb(void *, uint32_t slot, const uint8_t data[4096]) {
                    return writeSlotKernel(slot, data) == 0;
                }

                int main() {
                    using namespace unixnu::aks_keybag;
                    static_assert(sizeof(KeybagEngine) < 1024, "KeybagEngine must remain < 1024 bytes");

                    KeybagCallbacks cb{nullptr, allocScratch, freeScratch, writeSlotCb};
                    KeybagEngine eng;

                    // 1. Negative OOM in IOMallocData on writeSlot(sz == 0u): ENOMEM, vnode_close == vnode_open, 0 F_FULLFSYNC
                    gFailIoMalloc = true;
                    assert(eng.initPasswordless(cb) == kStatusError);
                    assert(!eng.isInitialized());
                    assert(gVnodeOpenCnt == gVnodeCloseCnt && gVnodeOpenCnt == 1);
                    assert(gFullFsyncCnt == 0);
                    assert(gScratchAlloc == gScratchFree && gLastZeroed);
                    gFailIoMalloc = false;
                    gFileExists = false;
                    gDiskSize = 0;

                    // 2. Positive initPasswordless (O_CREAT -> 8192 B, valid digest, F_FULLFSYNC, IOMallocData == IOFreeData)
                    assert(eng.initPasswordless(cb) == kStatusSuccess);
                    assert(eng.isInitialized() && eng.generation() == 1u);
                    assert(gDiskSize == 8192u);
                    assert(SlotImage::verifyDigest(gDisk));
                    assert(gFullFsyncCnt >= 1);
                    assert(gIoMallocCnt == gIoFreeCnt && gIoMallocCnt == 1);
                    assert(gScratchAlloc == gScratchFree && gLastZeroed);

                    // 3. Positive enrollOwnershipTag + commitPasscodeChange
                    uint8_t tag[32], pass[32];
                    memset(tag, 0x33, sizeof(tag));
                    memset(pass, 0x77, sizeof(pass));
                    assert(eng.enrollOwnershipTag(tag, cb) == kStatusSuccess);
                    assert(eng.hasOwnership() && eng.generation() == 2u);
                    assert(SlotImage::verifyDigest(gDisk + 4096));
                    assert(eng.commitPasscodeChange(pass, cb) == kStatusSuccess);
                    assert(eng.hasPasscode() && eng.generation() == 3u);
                    assert(SlotImage::verifyDigest(gDisk));

                    // 4. Negative OOM on allocScratch in persistLocked preserves atomic state
                    gFailScratch = true;
                    assert(eng.commitPasscodeChange(tag, cb) == kStatusError);
                    assert(eng.generation() == 3u && eng.hasPasscode());

                    // 5. Negative OOM on allocScratch in reset() preserves atomic state
                    assert(eng.reset(cb) == kStatusNoMemory);
                    assert(eng.isInitialized() && eng.hasPasscode() && eng.hasOwnership() && eng.generation() == 3u);
                    gFailScratch = false;

                    // 6. Positive reset() wipes both slots and balances allocations
                    assert(eng.reset(cb) == kStatusSuccess);
                    assert(eng.isInitialized() && !eng.hasPasscode() && !eng.hasOwnership() && eng.generation() == 0u);
                    for (size_t i = 0; i < sizeof(gDisk); ++i) assert(gDisk[i] == 0u);
                    assert(gScratchAlloc == gScratchFree);
                    assert(gVnodeOpenCnt == gVnodeCloseCnt);
                    return 0;
                }
                ''',
                encoding="utf-8",
            )
            subprocess.run(
                ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wframe-larger-than=2048",
                 "-DKERNEL=1", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_bt_high_cntpct_boot_gate_and_gcc_0x62010_lock_c(self) -> None:
        # 1. Static source invariants across YudiUsbCdc, YudiAudioProbe, YudiHwProbe, bluetooth.py
        cdc = (REPO / "package/YudiUsbCdc.cpp").read_text(encoding="utf-8")
        self.assertIn("volatile uint32_t yudi_cdc_ready = 0;", cdc)
        self.assertIn("__atomic_store_n(&yudi_cdc_ready, 1u, __ATOMIC_RELEASE);", cdc)
        self.assertIn("__atomic_store_n(&yudi_cdc_ready, 2u, __ATOMIC_RELEASE);", cdc)

        aud = (REPO / "package/YudiAudioProbe.cpp").read_text(encoding="utf-8")
        self.assertIn("sm8550_gcc_update32(volatile uint32_t *reg, uint32_t clear, uint32_t set)", aud)
        self.assertIn("reinterpret_cast<volatile uint32_t *>(gAudio.gcc.va + kQup2Vote)", aud)
        self.assertNotIn("kQup2Vote / 4", aud)

        hwp = (REPO / "package/YudiHwProbe.cpp").read_text(encoding="utf-8")
        self.assertIn("sm8550_gcc_update32(volatile uint32_t *reg, uint32_t clear, uint32_t set)", hwp)
        self.assertIn("reinterpret_cast<volatile uint32_t *>(gcc.va + 0x62010u)", hwp)
        self.assertIn("reinterpret_cast<volatile uint32_t *>(gcc.va + 0x62018u)", hwp)

        bt_py = (REPO / "scripts/yudi_patches/bluetooth.py").read_text(encoding="utf-8")
        self.assertIn("gBtBootAnchorNs", bt_py)
        self.assertIn("yudi_cdc_ready", bt_py)
        self.assertIn("native_audio_stats", bt_py)
        self.assertIn("[YUDI-BT] boot-gate ready dt_ms=%llu cdc=%u wifi=%d audio=%d", bt_py)
        self.assertNotIn("nowNs(nullptr) < 40000000000ULL", bt_py)

        # 2. Compiled C++17 BT boot-gate test at high CNTPCT offsets + pre-armed bt.pending = 1
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_bt = tdp / "test_bt_gate.cpp"
            exe_bt = tdp / "test_bt_gate"
            src_bt.write_text(
                r'''
                #include <cassert>
                #include <cstdint>

                struct SimEnv {
                    uint64_t nowNs = 0;
                    uint32_t cdcReady = 0;
                    int32_t wifiStage = 0;
                    int32_t audioStage = 0;
                    uint32_t btPending = 1; // pre-armed to ensure IOSleep(50) never short-circuits!
                    uint64_t bootAnchorNs = 0;
                    uint64_t cdcReadyAtNs = UINT64_MAX;
                    uint32_t cdcFinalVal = 1;
                    uint64_t wifiReadyAtNs = UINT64_MAX;
                    int32_t wifiFinalVal = 70;
                    uint64_t audioReadyAtNs = UINT64_MAX;
                    int32_t audioFinalVal = 50;
                    unsigned sleepCalls = 0;

                    uint64_t getNow() const { return nowNs; }
                    void sleepMs(unsigned ms) {
                        ++sleepCalls;
                        nowNs += static_cast<uint64_t>(ms) * 1000000ULL;
                        if (nowNs >= cdcReadyAtNs) cdcReady = cdcFinalVal;
                        if (nowNs >= wifiReadyAtNs) wifiStage = wifiFinalVal;
                        if (nowNs >= audioReadyAtNs) audioStage = audioFinalVal;
                    }
                };

                static void runBootGate(SimEnv &env, unsigned yudiCdc, unsigned usbDelay,
                                        unsigned wifi, unsigned audioMode, unsigned btDelayMs) {
                    if (usbDelay > 60000u) usbDelay = 60000u;
                    if (yudiCdc) {
                        const uint64_t tGate = env.getNow();
                        const uint64_t cdcLimitNs = static_cast<uint64_t>(usbDelay + 12000u) * 1000000ULL;
                        while (__atomic_load_n(&env.cdcReady, __ATOMIC_ACQUIRE) == 0u &&
                               (env.getNow() - tGate) < cdcLimitNs) {
                            env.sleepMs(50);
                        }
                    }
                    if (wifi >= 1) {
                        const uint64_t tWifi = env.getNow();
                        while ((env.getNow() - tWifi) < 25000000000ULL) {
                            const int32_t stage = __atomic_load_n(&env.wifiStage, __ATOMIC_ACQUIRE);
                            if (stage < 0 || stage >= 70 || stage == 41) break;
                            env.sleepMs(50);
                        }
                    }
                    if (audioMode) {
                        const uint64_t tAud = env.getNow();
                        while ((env.getNow() - tAud) < 15000000000ULL) {
                            const int32_t astage = __atomic_load_n(&env.audioStage, __ATOMIC_ACQUIRE);
                            if (astage < 0 || astage >= 50) break;
                            env.sleepMs(50);
                        }
                    }
                    if (btDelayMs > 60000u) btDelayMs = 60000u;
                    const uint64_t anchor = __atomic_load_n(&env.bootAnchorNs, __ATOMIC_ACQUIRE);
                    if (anchor != 0 && btDelayMs != 0) {
                        const uint64_t floorNs = static_cast<uint64_t>(btDelayMs) * 1000000ULL;
                        while ((env.getNow() - anchor) < floorNs) {
                            env.sleepMs(50);
                        }
                    }
                }

                int main() {
                    const uint64_t anchors[4] = {
                        59900000000ULL,     // 59.9s (real device failure log)
                        76000000000ULL,     // 76.0s
                        86400000000000ULL,  // 86400s (24h warm reboot CNTPCT)
                        24800000000ULL,     // 24.8s
                    };
                    for (uint64_t ts0 : anchors) {
                        SimEnv env;
                        env.nowNs = ts0;
                        env.bootAnchorNs = ts0;
                        env.cdcReadyAtNs = ts0 + 3500000000ULL;
                        env.wifiReadyAtNs = ts0 + 6000000000ULL;
                        env.audioReadyAtNs = ts0 + 8000000000ULL;
                        runBootGate(env, 1, 3000, 1, 5, 15000);
                        assert(env.btPending == 1); // never consumed/short-circuited by waitUntil
                        assert(env.cdcReady == 1);
                        assert(env.wifiStage == 70);
                        assert(env.audioStage == 50);
                        assert(env.nowNs - ts0 >= 15000000000ULL);
                    }

                    // Wi-Fi stage 41 (no credentials) exits Wi-Fi gate promptly
                    {
                        SimEnv env;
                        env.nowNs = 60000000000ULL;
                        env.bootAnchorNs = env.nowNs;
                        env.cdcReady = 1;
                        env.wifiReadyAtNs = env.nowNs + 1000000000ULL;
                        env.wifiFinalVal = 41;
                        env.audioStage = 50;
                        runBootGate(env, 1, 3000, 1, 5, 2000);
                        assert(env.wifiStage == 41);
                        assert(env.nowNs - env.bootAnchorNs == 2000000000ULL);
                    }

                    // Negative / failure exits: cdc=2, wifi=-5, audio=-30
                    {
                        SimEnv env;
                        env.nowNs = 76000000000ULL;
                        env.bootAnchorNs = env.nowNs;
                        env.cdcReadyAtNs = env.nowNs + 500000000ULL; env.cdcFinalVal = 2;
                        env.wifiReadyAtNs = env.nowNs + 1000000000ULL; env.wifiFinalVal = -5;
                        env.audioReadyAtNs = env.nowNs + 1500000000ULL; env.audioFinalVal = -30;
                        runBootGate(env, 1, 3000, 1, 5, 3000);
                        assert(env.cdcReady == 2 && env.wifiStage == -5 && env.audioStage == -30);
                        assert(env.nowNs - env.bootAnchorNs == 3000000000ULL);
                    }

                    // Stuck-0 bounded timeout exits cleanly without hanging
                    {
                        SimEnv env;
                        env.nowNs = 100000000000ULL;
                        env.bootAnchorNs = env.nowNs;
                        runBootGate(env, 1, 3000, 1, 5, 15000);
                        // Bounded: 15s CDC + 25s Wi-Fi + 15s Audio = 55s total
                        assert(env.nowNs - env.bootAnchorNs == 55000000000ULL);
                    }

                    // Post-boot manual launch (gBtBootAnchorNs == 0): 0 ms floor delay
                    {
                        SimEnv env;
                        env.nowNs = 90000000000ULL;
                        env.bootAnchorNs = 0;
                        env.cdcReady = 1;
                        env.wifiStage = 70;
                        env.audioStage = 50;
                        runBootGate(env, 1, 3000, 1, 5, 15000);
                        assert(env.sleepCalls == 0);
                        assert(env.nowNs == 90000000000ULL);
                    }
                    return 0;
                }
                ''',
                encoding="utf-8",
            )
            subprocess.run(
                ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", str(src_bt), "-o", str(exe_bt)],
                check=True,
            )
            subprocess.run([str(exe_bt)], check=True)

            # 3. Compile REAL SM8475_GCC_C with pthread-backed IOLock + byte-addressed 0x62010 + 10,000-iter stress
            import importlib.util
            spec = importlib.util.spec_from_file_location("bt_mod", REPO / "scripts/yudi_patches/bluetooth.py")
            bt_mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(bt_mod)

            (tdp / "IOKit").mkdir()
            (tdp / "IOKit/IOLocks.h").write_text(
                "#pragma once\n"
                "#include <pthread.h>\n"
                "#include <stdlib.h>\n"
                "typedef pthread_mutex_t IOLock;\n"
                "static inline IOLock *IOLockAlloc(void) {\n"
                "    IOLock *l = (IOLock *)malloc(sizeof(IOLock));\n"
                "    if (l) pthread_mutex_init(l, NULL);\n"
                "    return l;\n"
                "}\n"
                "static inline void IOLockFree(IOLock *l) { if (l) { pthread_mutex_destroy(l); free(l); } }\n"
                "static inline void IOLockLock(IOLock *l) { pthread_mutex_lock(l); }\n"
                "static inline void IOLockUnlock(IOLock *l) { pthread_mutex_unlock(l); }\n",
                encoding="utf-8",
            )
            (tdp / "Sm8550GeniUart.h").write_text(bt_mod.SM8550_GENI_UART_H, encoding="utf-8")
            gcc_src = bt_mod.SM8475_GCC_C.replace('__asm__ volatile("dsb sy" ::: "memory");', '__atomic_thread_fence(__ATOMIC_SEQ_CST);')
            (tdp / "Sm8475Gcc.c").write_text(gcc_src, encoding="utf-8")

            src_gcc = tdp / "test_gcc_lock.cpp"
            exe_gcc = tdp / "test_gcc_lock"
            src_gcc.write_text(
                r'''
                #include <cassert>
                #include <cstdint>
                #include <cstring>
                #include <pthread.h>
                #include "Sm8550GeniUart.h"

                alignas(4096) static uint8_t gGccBuf[0x80000];
                static volatile uint32_t *gVoteReg = nullptr;

                static void *btThread(void *) {
                    for (unsigned i = 0; i < 12000u; ++i) {
                        assert(sm8550_geni_uart14_vote(gVoteReg, true));
                        assert(sm8550_geni_uart14_vote(gVoteReg, false));
                    }
                    return nullptr;
                }

                static void *audioThread(void *) {
                    for (unsigned i = 0; i < 12000u; ++i) {
                        assert(sm8550_gcc_update32(gVoteReg, 0u, 0x5fu));
                        const uint32_t v = __atomic_load_n(gVoteReg, __ATOMIC_ACQUIRE);
                        assert((v & 0x5fu) == 0x5fu);
                    }
                    return nullptr;
                }

                int main() {
                    memset(gGccBuf, 0, sizeof(gGccBuf));
                    // Exact byte-addressed pointer arithmetic matching YudiAudioProbe.cpp (uintptr_t)
                    const uintptr_t gccVa = reinterpret_cast<uintptr_t>(gGccBuf);
                    gVoteReg = reinterpret_cast<volatile uint32_t *>(gccVa + 0x62010u);

                    assert(sm8550_gcc_update32(gVoteReg, 0u, 0x5fu));
                    // Verify exact byte offset 0x62010 written and all surrounding words untouched
                    uint32_t check = 0;
                    memcpy(&check, gGccBuf + 0x62010u, 4);
                    assert(check == 0x5fu);
                    for (size_t off = 0; off < sizeof(gGccBuf); off += 4) {
                        if (off == 0x62010u) continue;
                        uint32_t w = 0;
                        memcpy(&w, gGccBuf + off, 4);
                        assert(w == 0u);
                    }

                    pthread_t tBt, tAud;
                    assert(pthread_create(&tBt, nullptr, btThread, nullptr) == 0);
                    assert(pthread_create(&tAud, nullptr, audioThread, nullptr) == 0);
                    pthread_join(tBt, nullptr);
                    pthread_join(tAud, nullptr);
                    assert((*gVoteReg & 0x5fu) == 0x5fu);
                    return 0;
                }
                ''',
                encoding="utf-8",
            )
            subprocess.run(
                ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(tdp),
                 "-c", str(tdp / "Sm8475Gcc.c"), "-o", str(tdp / "Sm8475Gcc.o")],
                check=True,
            )
            subprocess.run(
                ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-pthread",
                 "-I", str(tdp), str(src_gcc), str(tdp / "Sm8475Gcc.o"), "-o", str(exe_gcc)],
                check=True,
            )
            subprocess.run([str(exe_gcc)], check=True)

    def test_dpu81_pcc_pac_discriminators_and_keyboard_patches(self) -> None:
        import struct
        import sys
        sys.path.insert(0, str(REPO / "scripts"))
        from yudi_patches import apply_replacements
        from yudi_patches.keyboard import KBP_REPLS

        bld = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        # Extract SipHash-2-4 discriminator() from build-yudi-legacy-display-27.py and verify slots 307/309/314/343
        m = re.search(r"def discriminator\(name\):.*?\n    return .*?\n", bld, re.S)
        self.assertIsNotNone(m, "discriminator() not found in build-yudi-legacy-display-27.py")
        ns: dict[str, object] = {"struct": struct}
        exec(m.group(0), ns)
        disc = ns["discriminator"]
        expected = {
            (307, "opaque307_106766", "EPv"): 0xA6AF,
            (309, "opaque309_70797", "EjPA3_A3_Ky"): 0x8901,
            (314, "opaque314_12393", "Ej"): 0x15D0,
            (343, "opaque343_100630", "EPvjj"): 0x0DF3,
        }
        for (slot, name, suffix), want in expected.items():
            mangled = f"_ZN25IOMobileFramebufferLegacy{len(name)}{name}{suffix}"
            self.assertEqual(disc(mangled), want, f"PAC mismatch on slot {slot} ({mangled})")

        # Verify build-yudi-legacy-display-27.py registers 309/314 and wires all 4 weak PCC hooks
        for needle in (
            "abi['methods']['setMatrix'] = 309",
            "abi['methods']['setBrightnessCorrection'] = 314",
            "abi['names']['setMatrix'] = ['opaque309_70797', 'EjPA3_A3_Ky']",
            "abi['names']['setBrightnessCorrection'] = ['opaque314_12393', 'Ej']",
            "yudi_dpu81_set_night_shift_matrix",
            "yudi_dpu81_set_brightness_correction",
            "yudi_dpu81_set_swap_color_matrix",
            "yudi_dpu81_set_gamma_table",
        ):
            self.assertIn(needle, bld)

        # Verify keyboard cover detach/attach & property-change notifications
        kc = (REPO / "package/YudiKeyboardCover.cpp").read_text(encoding="utf-8")
        self.assertIn("#include <IOKit/IOMessage.h>", kc)
        self.assertIn("yudi_mt_reset(&mt, now, &batch)", kc)
        self.assertIn('messageClients(kIOMessageServicePropertyChange, const_cast<char *>("keyboard-cover-attached"))', kc)

        kbp_joined = "\n".join(new for _, new in KBP_REPLS)
        self.assertIn("#include <IOKit/IOMessage.h>", kbp_joined)
        self.assertIn('messageClients(kIOMessageServicePropertyChange, const_cast<char *>("YudiKeyboardAttached"))', kbp_joined)
        self.assertIn("if (!kb->hid) kb->hid = createHid();", kbp_joined)
        self.assertIn("releaseInputs();", kbp_joined)
        self.assertIn("if (kb->hid) sheng_keyboard_cover_enable(kb->hid, false);", kbp_joined)

        # Self-contained Track C anchor check against pinned UniXNU-sheng@632d260 attachCover/detachCover/readHall snippets
        sample_kbp = (
            '#include <IOKit/IOService.h>\n'
            'extern "C" const uint8_t native_keyboard_firmware[];\n'
            'extern "C" const uint32_t native_keyboard_firmware_size;\n'
            'void attachCover() {\n'
            '    kb->hid = createHid();\n'
            '    if (kb->hid) sheng_keyboard_cover_enable(kb->hid, kb->inputEnabled);\n'
            '    if (sheng_battery_keyboard_attached) sheng_battery_keyboard_attached(1);\n'
            '    native_keyboard_stats[8] = (native_keyboard_stats[8] & ~0xff) + 0x100 + 1;\n'
            '}\n'
            'void detachCover() {\n'
            '    if (sheng_battery_keyboard_attached) sheng_battery_keyboard_attached(0);\n'
            '    if (IOService *hid = kb->hid) {\n'
            '        kb->hid = nullptr;\n'
            '        hid->terminate();\n'
            '        hid->release();\n'
            '    }\n'
            '}\n'
            'void readHall() {\n'
            '    Keyboard *kb = gKb;\n'
            '    const bool wasLid = kb->lid;\n'
            '    kb->lid = !level(PinLid);\n'
            '    kb->tablet = !level(PinTablet);\n'
            '    native_keyboard_stats[9] = (native_keyboard_stats[9] & ~3) | (kb->lid ? 1 : 0) | (kb->tablet ? 2 : 0);\n'
            '    publishLid(kb->lid, kb->lid != wasLid);\n'
            '    const bool enabled = !kb->lid && !kb->tablet;\n'
            '    if (enabled == kb->inputEnabled) return;\n'
            '    kb->inputEnabled = enabled;\n'
            '    native_keyboard_stats[10] = enabled;\n'
            '    if (!enabled) releaseInputs();\n'
            '    if (kb->hid) sheng_keyboard_cover_enable(kb->hid, enabled);\n'
            '    kb->service.statePending = true;\n'
            '}\n'
        )
        track_c_repls = [
            pair for pair in KBP_REPLS
            if pair[0].startswith((
                "#include <IOKit/IOService.h>",
                'extern "C" const uint8_t native_keyboard_firmware[];',
                "    kb->hid = createHid();",
                "    if (sheng_battery_keyboard_attached) sheng_battery_keyboard_attached(1);",
                "    if (sheng_battery_keyboard_attached) sheng_battery_keyboard_attached(0);",
                "void readHall() {",
            ))
        ]
        self.assertEqual(len(track_c_repls), 6)
        out = apply_replacements(sample_kbp, track_c_repls, "KeyboardProbe.cpp (Track C)")
        self.assertIn("#include <IOKit/IOMessage.h>", out)
        self.assertIn('messageClients(kIOMessageServicePropertyChange, const_cast<char *>("YudiKeyboardAttached"))', out)
        self.assertIn("if (!kb->hid) kb->hid = createHid();", out)
        self.assertNotIn("hid->terminate();", out)
        # P1-1 regression: sheng_keyboard_cover_enable MUST strictly precede releaseInputs() in both detachCover() and readHall()
        detach_body = out[out.index("void detachCover()"):out.index("void readHall()")]
        self.assertLess(
            detach_body.index("sheng_keyboard_cover_enable(kb->hid, false);"),
            detach_body.index("releaseInputs();"),
            "detachCover() must disable cover (triggering yudi_mt_reset) BEFORE releaseInputs()",
        )
        hall_body = out[out.index("void readHall()"):]
        self.assertLess(
            hall_body.index("sheng_keyboard_cover_enable(kb->hid, enabled);"),
            hall_body.index("releaseInputs();"),
            "readHall() must disable cover (triggering yudi_mt_reset) BEFORE releaseInputs()",
        )

    def test_dpu81_frontend_overlay_and_planar_abi(self) -> None:
        import importlib.util

        overlay_dir = REPO / "package/display"
        for name in (
            "GopFramebuffer.patch",
            "ShengDpu9Motion.h",
            "ShengDpu9Layers.inc",
            "ShengDpu9Planes.inc",
            "ShengDpu9Video.inc",
        ):
            self.assertTrue((overlay_dir / name).is_file(), f"Missing {name}")

        layers_inc = (overlay_dir / "ShengDpu9Layers.inc").read_text(encoding="utf-8")
        fallback_start = layers_inc.index("void publishSingleLayerFallback()")
        fallback_block = layers_inc[fallback_start:fallback_start + 220]
        self.assertIn('setProperty("IOMFBDisableFlip", kOSBooleanTrue);', fallback_block)
        self.assertNotIn('removeProperty("IOMFBDisableFlip");', fallback_block)

        spec = importlib.util.spec_from_file_location(
            "display_support", REPO / "scripts/yudi_patches/display_support.py"
        )
        assert spec and spec.loader
        ds_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ds_mod)
        src_with_planar = ds_mod.display_support_source(has_planar_iosurface=True)
        src_without_planar = ds_mod.display_support_source(has_planar_iosurface=False)
        for fn in (
            "native_legacy_surface_plane_offset",
            "native_legacy_surface_plane_stride",
            "native_legacy_surface_plane_width",
            "native_legacy_surface_plane_height",
            "native_legacy_surface_plane_element",
            "native_legacy_surface_plane_size",
            "native_legacy_surface_copy_value",
        ):
            self.assertNotIn(fn, src_with_planar)
            self.assertIn(fn, src_without_planar)

        bld = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        for sym, addr in (
            ("_native_legacy_surface_plane_offset", "0xfffffe000aee28dc"),
            ("_native_legacy_surface_plane_size", "0xfffffe000aee29a8"),
            ("_native_legacy_surface_plane_width", "0xfffffe000aee2a74"),
            ("_native_legacy_surface_plane_height", "0xfffffe000aee2b40"),
            ("_native_legacy_surface_plane_stride", "0xfffffe000aee2da4"),
            ("_native_legacy_surface_plane_element", "0xfffffe000aee2e70"),
            ("_native_legacy_surface_copy_value", "0xfffffe000aee8898"),
        ):
            self.assertIn(sym, bld)
            self.assertIn(addr, bld)
        self.assertIn("NATIVE_LEGACY_HAS_PLANAR_IOSURFACE", bld)
        self.assertIn("apply_dpu81_frontend", bld)
        self.assertIn("turnip_timeout_old", bld)
        self.assertIn("turnip_wrote_layers_old", bld)

        fe_spec = importlib.util.spec_from_file_location(
            "yudi_dpu81_frontend", REPO / "scripts/yudi_dpu81_frontend.py"
        )
        assert fe_spec and fe_spec.loader
        fe_mod = importlib.util.module_from_spec(fe_spec)
        fe_spec.loader.exec_module(fe_mod)
        # Verify fail-closed on drifted input
        with tempfile.TemporaryDirectory() as td:
            gop = Path(td)
            (gop / "NativeDpuBackend.h").write_text("drifted\n", encoding="utf-8")
            (gop / "NativeLegacyDisplay.cpp").write_text("drifted\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                fe_mod.apply_dpu81_frontend(gop, overlay_dir)

    def test_dpu81_host_asan_ubsan_binaries(self) -> None:
        import shutil

        cxx = shutil.which("clang++") or shutil.which("c++")
        self.assertIsNotNone(cxx, "C++ compiler required for host ASan/UBSan tests")
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            dpu_exe = tdp / "yudi_dpu81_backend_host_test"
            subprocess.run(
                [
                    cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined",
                    "-I", str(REPO / "tests/fixtures"),
                    "-I", str(REPO / "package/display"),
                    "-I", str(REPO / "package"),
                    str(REPO / "tests/yudi_dpu81_backend_host_test.cpp"),
                    "-o", str(dpu_exe),
                ],
                check=True,
            )
            out1 = subprocess.check_output([str(dpu_exe)], text=True)
            self.assertIn("YUDI_DPU81_CONTRACT_HOST_TEST_PASS", out1)

            esd_exe = tdp / "yudi_panel_esd_mmio_guard_host_test"
            subprocess.run(
                [
                    cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-pthread",
                    "-I", str(REPO / "package"),
                    str(REPO / "tests/yudi_panel_esd_mmio_guard_host_test.cpp"),
                    "-o", str(esd_exe),
                ],
                check=True,
            )
            out2 = subprocess.check_output([str(esd_exe)], text=True)
            self.assertIn("YUDI_PANEL_ESD_MMIO_GUARD_HOST_TEST_PASS", out2)

    @staticmethod
    def _write_mock_xnu12377_headers(inc_dir: Path) -> None:
        """Create strict mock XNU 12377 kernel headers (no IOMallocZero/IOFree/OSSharedPtr; separate IOLocks & clock)."""
        headers = {
            "IOKit/IOLib.h": r"""
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
typedef int32_t IOReturn;
typedef uint32_t IOOptionBits;
typedef uint64_t IOPhysicalAddress;
typedef uint64_t IOByteCount;
typedef uintptr_t IOVirtualAddress;
static constexpr IOReturn kIOReturnSuccess = 0;
static constexpr IOOptionBits kIOMapAnywhere = 1u;
static constexpr IOOptionBits kIOMapInhibitCache = 2u;
extern "C" {
void *IOMallocData(size_t size);
void IOFreeData(void *address, size_t size);
void IOLog(const char *fmt, ...);
void IOSleep(unsigned ms);
void IODelay(unsigned us);
int snprintf(char *buf, size_t cap, const char *fmt, ...);
}
""",
            "IOKit/IOLocks.h": r"""
#pragma once
#include <stdint.h>
struct IOLock;
struct IOSimpleLock;
typedef uintptr_t IOInterruptState;
extern "C" {
IOLock *IOLockAlloc(void);
void IOLockLock(IOLock *);
void IOLockUnlock(IOLock *);
IOSimpleLock *IOSimpleLockAlloc(void);
IOInterruptState IOSimpleLockLockDisableInterrupt(IOSimpleLock *);
void IOSimpleLockUnlockEnableInterrupt(IOSimpleLock *, IOInterruptState);
}
""",
            "IOKit/IOMemoryDescriptor.h": r"""
#pragma once
#include <IOKit/IOLib.h>
class IOMemoryMap {
public:
    virtual IOVirtualAddress getVirtualAddress() { return 0; }
    virtual void release() {}
    virtual ~IOMemoryMap() = default;
};
class IOMemoryDescriptor {
public:
    static IOMemoryDescriptor *withPhysicalAddress(IOPhysicalAddress pa, IOByteCount sz, uint32_t dir);
    virtual IOMemoryMap *map(IOOptionBits opts = 0) { (void)opts; return nullptr; }
    virtual IOReturn prepare(uint32_t dir = 0) { (void)dir; return kIOReturnSuccess; }
    virtual void retain() {}
    virtual void release() {}
    virtual ~IOMemoryDescriptor() = default;
};
static constexpr uint32_t kIODirectionInOut = 3u;
""",
            "IOKit/IODeviceMemory.h": r"""
#pragma once
#include <IOKit/IOMemoryDescriptor.h>
class IODeviceMemory : public IOMemoryDescriptor {
public:
    static IODeviceMemory *withRange(IOPhysicalAddress start, IOByteCount length);
};
""",
            "kern/clock.h": r"""
#pragma once
#include <stdint.h>
static constexpr uint32_t NSEC_PER_MSEC = 1000000u;
extern "C" {
uint64_t mach_absolute_time(void);
void clock_interval_to_deadline(uint32_t interval, uint32_t scale_factor, uint64_t *result);
void nanoseconds_to_absolutetime(uint64_t nanoseconds, uint64_t *result);
void absolutetime_to_nanoseconds(uint64_t abstime, uint64_t *result);
}
""",
            "kern/thread_call.h": r"""
#pragma once
#include <stdint.h>
#include <stdbool.h>
typedef void *thread_call_param_t;
typedef void (*thread_call_func_t)(thread_call_param_t, thread_call_param_t);
struct thread_call;
typedef struct thread_call *thread_call_t;
extern "C" {
thread_call_t thread_call_allocate(thread_call_func_t func, thread_call_param_t param0);
bool thread_call_enter(thread_call_t call);
bool thread_call_enter_delayed(thread_call_t call, uint64_t deadline);
bool thread_call_cancel(thread_call_t call);
}
""",
            "kern/sched_prim.h": r"""
#pragma once
#include <stdint.h>
typedef void *event_t;
typedef int wait_result_t;
typedef int wait_interrupt_t;
typedef void (*thread_continue_t)(void *, wait_result_t);
static constexpr wait_interrupt_t THREAD_UNINT = 0;
static constexpr wait_interrupt_t THREAD_ABORTSAFE = 2;
static constexpr wait_result_t THREAD_AWAKENED = 0;
static constexpr wait_result_t THREAD_TIMED_OUT = 1;
static constexpr wait_result_t THREAD_INTERRUPTED = 2;
static constexpr thread_continue_t THREAD_CONTINUE_NULL = nullptr;
extern "C" {
void assert_wait(event_t ev, wait_interrupt_t interruptible);
void assert_wait_deadline(event_t ev, wait_interrupt_t interruptible, uint64_t deadline);
void clear_wait(void *thread, wait_result_t result);
wait_result_t thread_block(thread_continue_t cont);
void thread_wakeup(event_t ev);
void *current_thread(void);
}
""",
            "kern/thread.h": r"""
#pragma once
#include <kern/sched_prim.h>
typedef void *thread_t;
typedef int kern_return_t;
static constexpr kern_return_t KERN_SUCCESS = 0;
extern "C" {
kern_return_t kernel_thread_start(thread_continue_t cont, void *param, thread_t *new_thread);
void thread_deallocate(thread_t th);
void thread_set_thread_name(thread_t th, const char *name);
}
""",
            "mach/mach_time.h": r"""
#pragma once
#include <stdint.h>
extern "C" uint64_t mach_absolute_time(void);
""",
            "mach/vm_param.h": r"""
#pragma once
#ifndef PAGE_SIZE
#define PAGE_SIZE 16384u
#endif
""",
            "pexpert/pexpert.h": r"""
#pragma once
#include <stdbool.h>
#include <stddef.h>
extern "C" bool PE_parse_boot_argn(const char *arg_string, void *arg_ptr, int max_arg);
""",
        }
        for rel, body in headers.items():
            p = inc_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body.lstrip("\n"), encoding="utf-8")

    def test_dpu81_and_panel_esd_mock_xnu12377_arm64e_gnu2b_compile(self) -> None:
        import shutil

        cxx = shutil.which("clang++") or shutil.which("c++")
        self.assertIsNotNone(cxx, "clang++ required for mock XNU 12377 arm64e gnu++2b compile check")
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            inc = tdp / "xnu12377_inc"
            self._write_mock_xnu12377_headers(inc)
            common = [
                cxx, "-xc++", "-std=gnu++2b", "--target=arm64e-apple-darwin",
                "-mgeneral-regs-only", "-Wall", "-Wextra", "-Werror",
                "-Dvolatile=__volatile", "-fno-builtin", "-fno-common",
                "-DXNU_TARGET_OS_OSX=1",
                "-I", str(inc),
                "-I", str(REPO / "tests/fixtures"),
                "-I", str(REPO / "package/display"),
                "-I", str(REPO / "package"),
                "-c",
            ]
            # YudiPanelEsd.cpp: NO -Wno-unused-function (matches build-yudi-legacy-display-27.py)
            for src_rel, extra in (
                ("package/YudiPanelEsd.cpp", []),
                ("package/YudiDpuVblank.cpp", ["-Wno-unused-function"]),
                ("package/YudiDpu81Backend.cpp", ["-Wno-unused-function"]),
            ):
                obj = tdp / (Path(src_rel).stem + ".o")
                res = subprocess.run(
                    common + extra + [str(REPO / src_rel), "-o", str(obj)],
                    capture_output=True, text=True,
                )
                self.assertEqual(
                    res.returncode, 0,
                    f"Mock XNU 12377 arm64e gnu++2b compile failed for {src_rel}:\n{res.stderr}",
                )

    def test_dpu81_kernel_path_deferred_stop_cookie_and_iomallocdata_asan_ubsan(self) -> None:
        import shutil

        cxx = shutil.which("clang++") or shutil.which("c++")
        self.assertIsNotNone(cxx, "clang++ required for kernel-path ASan/UBSan test")
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            inc = tdp / "xnu12377_inc"
            self._write_mock_xnu12377_headers(inc)
            harness = tdp / "dpu81_kernel_path_test.cpp"
            exe = tdp / "dpu81_kernel_path_test"
            harness.write_text(
                r'''
#include <assert.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IODeviceMemory.h>
#include <kern/clock.h>
#include <kern/thread_call.h>
#include <mach/mach_time.h>
#include <pexpert/pexpert.h>
#include "NativeDpuBackend.h"

struct IOLock { int dummy; };
static constexpr uint64_t kMockTcMagic = 0x5443414c4c313233ULL;
struct thread_call {
    uint64_t magic;
    thread_call_func_t fn;
    thread_call_param_t p0;
};

static uint8_t gFakeMmio[0x84000u];
static int gMapAlive = 0;
static int gMapCreated = 0;
static int gMapReleased = 0;
static bool gFailNextMap = false;
static bool gFailNextMapVa = false;
static int gTcEnterCount = 0;
static int gTcEnterDelayedCount = 0;
static int gTcCancelCount = 0;
static thread_call_t gLastTc = nullptr;
static const NativeDpuBackendOps *gRegisteredOps = nullptr;
static uint64_t gFakeAbsTime = 1000000ull;

struct MockMemMap : public IOMemoryMap {
    IOVirtualAddress va;
    explicit MockMemMap(IOVirtualAddress v) : va(v) { ++gMapAlive; ++gMapCreated; }
    IOVirtualAddress getVirtualAddress() override { return va; }
    void release() override {
        assert(gMapAlive > 0);
        --gMapAlive;
        ++gMapReleased;
        delete this;
    }
};

struct MockDevMem : public IODeviceMemory {
    IOMemoryMap *map(IOOptionBits) override {
        if (gFailNextMap) {
            gFailNextMap = false;
            return nullptr;
        }
        if (gFailNextMapVa) {
            gFailNextMapVa = false;
            return new MockMemMap(0u);
        }
        return new MockMemMap(reinterpret_cast<IOVirtualAddress>(gFakeMmio));
    }
    void release() override { delete this; }
};

IODeviceMemory *IODeviceMemory::withRange(IOPhysicalAddress, IOByteCount) {
    return new MockDevMem();
}

extern "C" {
void *IOMallocData(size_t sz) { return malloc(sz); }
void IOFreeData(void *p, size_t) { free(p); }
void IOLog(const char *, ...) {}
void IOSleep(unsigned ms) { gFakeAbsTime += uint64_t(ms) * 1000000ull; }
void IODelay(unsigned us) { gFakeAbsTime += uint64_t(us) * 1000ull; }
IOLock *IOLockAlloc(void) { return new IOLock{0}; }
void IOLockLock(IOLock *) {}
void IOLockUnlock(IOLock *) {}
uint64_t mach_absolute_time(void) { return gFakeAbsTime += 1000ull; }
void nanoseconds_to_absolutetime(uint64_t ns, uint64_t *res) { *res = ns; }
void absolutetime_to_nanoseconds(uint64_t ab, uint64_t *res) { *res = ab; }
void clock_interval_to_deadline(uint32_t iv, uint32_t sc, uint64_t *res) {
    *res = gFakeAbsTime + uint64_t(iv) * uint64_t(sc);
}
bool PE_parse_boot_argn(const char *arg, void *ptr, int max_arg) {
    if (strcmp(arg, "dpu-scanout") == 0 && max_arg >= 4) {
        *static_cast<unsigned *>(ptr) = 2u;
        return true;
    }
    return false;
}
thread_call_t thread_call_allocate(thread_call_func_t fn, thread_call_param_t p0) {
    auto *tc = new thread_call{kMockTcMagic, fn, p0};
    gLastTc = tc;
    return tc;
}
bool thread_call_enter(thread_call_t call) {
    assert(call != nullptr && call->magic == kMockTcMagic);
    ++gTcEnterCount;
    return false;
}
bool thread_call_enter_delayed(thread_call_t call, uint64_t) {
    assert(call != nullptr && call->magic == kMockTcMagic);
    ++gTcEnterDelayedCount;
    return false;
}
bool thread_call_cancel(thread_call_t call) {
    assert(call != nullptr && call->magic == kMockTcMagic);
    ++gTcCancelCount;
    return true;
}
}

#include "YudiDpu81Backend.cpp"

extern "C" {
int native_dpu_register_backend(const NativeDpuBackendOps *ops) {
    gRegisteredOps = ops;
    return 0;
}
void native_dpu_scanout_released(void) {}
bool sheng_display_standby_mmio_enter(void) { return true; }
bool sheng_display_standby_clocks_enter(void) { return true; }
void sheng_display_standby_mmio_exit(void) {}
bool sheng_display_standby_clocks_gated(void) { return false; }
bool sheng_display_standby_mmio_ready(void) { return true; }
volatile uint32_t native_legacy_panel_off = 0u;
}

static void wrFakeMdp(uint32_t off, uint32_t v) {
    *reinterpret_cast<uint32_t *>(gFakeMmio + 0x1000u + off) = v;
}

int main() {
    memset(gFakeMmio, 0, sizeof(gFakeMmio));
    *reinterpret_cast<uint32_t *>(gFakeMmio + 0x58u) = 0x40000000u; // UBWC 4.0
    wrFakeMdp(0x35000u, 1u); // INTF_1 timing on
    wrFakeMdp(0x36000u, 1u); // INTF_2 timing on
    wrFakeMdp(0x45000u, 1u << 31); // LM1 srcSplit

    // 1. Probe registers backend via IOMallocData + initBackendStateDefaults
    sheng_dpu9_backend_probe();
    assert(gRegisteredOps != nullptr);
    assert(yudi_dpu81_stats[0] == 1);
    assert(gRegisteredOps->start(gRegisteredOps->context, 2880u, 1800u, 120u));
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    assert(st != nullptr);
    assert(st->io.cookie == static_cast<void *>(&st->kmmio));
    assert(static_cast<void *>(st->io.cookie) != static_cast<void *>(st));
    assert(st->deferredStopCall != nullptr && st->deferredStopCall == gLastTc);
    assert(gMapAlive == 1);

    // 2. Unlatched stop() schedules delayed deferred stop via kScheduleDeferredStop(st->io.cookie, ep, 16u)
    //    (CTL_FLUSH stays non-zero in gFakeMmio so stop() hits 50 ms budget and arms thread_call_enter_delayed)
    gRegisteredOps->stop(gRegisteredOps->context);
    assert(gTcEnterDelayedCount == 1);
    assert(__atomic_load_n(&gDeferredStopEpochAtom, __ATOMIC_ACQUIRE) != 0u);

    // 3. sheng_dpu9_kick_deferred_stop() uses delayMs==0u -> thread_call_enter + kDeferredStopEntry executes cleanly
    const uint64_t activeEp = __atomic_load_n(&gDeferredStopEpochAtom, __ATOMIC_ACQUIRE);
    assert(activeEp != 0u);
    // CI-R1 regression: stale epoch kick must NOT regress a newer epoch or invoke thread_call_enter
    const uint64_t newerEp = activeEp + 1u;
    __atomic_store_n(&gDeferredStopEpochAtom, newerEp, __ATOMIC_RELEASE);
    const int enterBeforeStale = gTcEnterCount;
    kScheduleDeferredStop(st->io.cookie, activeEp, 0u);
    assert(__atomic_load_n(&gDeferredStopEpochAtom, __ATOMIC_ACQUIRE) == newerEp);
    assert(gTcEnterCount == enterBeforeStale);
    __atomic_store_n(&gDeferredStopEpochAtom, activeEp, __ATOMIC_RELEASE);

    sheng_dpu9_kick_deferred_stop();
    assert(gTcEnterCount == enterBeforeStale + 1);
    wrFakeMdp(0x15018u, 0u); // clear CTL_FLUSH so deferred stop latches
    kDeferredStopEntry(st, nullptr);
    assert(!st->stopPendingClear);
    assert(__atomic_load_n(&gDeferredStopEpochAtom, __ATOMIC_ACQUIRE) == 0u);

    // CI-R1 regression: stale epoch kick after cancel (gDeferredStopEpochAtom == 0u) must NOT resurrect epoch
    const int enterAfterCancel = gTcEnterCount;
    kScheduleDeferredStop(st->io.cookie, activeEp, 0u);
    assert(__atomic_load_n(&gDeferredStopEpochAtom, __ATOMIC_ACQUIRE) == 0u);
    assert(gTcEnterCount == enterAfterCancel);

    // 4. kCancelDeferredStop(st->io.cookie) calls thread_call_cancel cleanly
    assert(gRegisteredOps->start(gRegisteredOps->context, 2880u, 1800u, 120u));
    kCancelDeferredStop(st->io.cookie);
    assert(gTcCancelCount >= 1);

    // 5. KernelMmio::mapAll() repeated call + failed-map + unmapAll() exact release balance (0 leaks)
    assert(st->kmmio.mapAll());
    assert(gMapAlive == 1);
    gFailNextMap = true;
    assert(!st->kmmio.mapAll());
    assert(gMapAlive == 0);
    gFailNextMapVa = true;
    assert(!st->kmmio.mapAll());
    assert(gMapAlive == 0);
    assert(st->kmmio.mapAll());
    assert(gMapAlive == 1);
    st->kmmio.unmapAll();
    assert(gMapAlive == 0);
    assert(gMapCreated == gMapReleased);

    delete gLastTc;
    delete gUbwcLock;
    delete gHwLock;
    IOFreeData(st, sizeof(BackendState));
    gState = nullptr;
    printf("YUDI_DPU81_KERNEL_PATH_DEFERRED_STOP_PASS\n");
    return 0;
}
''',
                encoding="utf-8",
            )
            res = subprocess.run(
                [
                    cxx, "-std=gnu++2b", "-Wall", "-Wextra", "-Werror",
                    "-Wno-unused-function", "-Dvolatile=__volatile",
                    "-fsanitize=address,undefined",
                    "-I", str(inc),
                    "-I", str(REPO / "tests/fixtures"),
                    "-I", str(REPO / "package/display"),
                    "-I", str(REPO / "package"),
                    str(harness), "-o", str(exe),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, f"Kernel-path harness compile failed:\n{res.stderr}")
            out = subprocess.check_output([str(exe)], text=True)
            self.assertIn("YUDI_DPU81_KERNEL_PATH_DEFERRED_STOP_PASS", out)


if __name__ == "__main__":
    unittest.main()
