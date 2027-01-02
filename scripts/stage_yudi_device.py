#!/usr/bin/env python3
"""Stage the Xiaomi Pad 6 Max 14 (yudi, SM8475) device tree for UniXNU builds.

Single source of truth shared by both GitHub-hosted (`build-yudi-xnu-oss.yml`)
and self-hosted M1 Pro (`build-yudi-selfhosted.yml`) workflows.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path


GPU_POWER_BOARD_REPLS: list[tuple[str, str]] = [
    ("#define GPB_GCC_GPU_PAGE 0x00171000ULL", "#define GPB_GCC_GPU_PAGE 0x00181000ULL"),
    ("#define GPB_GCC_VOTE_PAGE 0x00152000ULL", "#define GPB_GCC_VOTE_PAGE 0x00162000ULL"),
    (
        "#define GPB_CC_CXO_AON_CLK 0x9004",
        "#define GPB_CC_CXO_AON_CLK 0x9004\n"
        "#define GPB_CC_XO_RCGR 0x9010\n"
        "#define GPB_CC_HUB_AON_CLK 0x93e8\n"
        "#define GPB_CC_CAPE_PROBE_REG 0x9534",
    ),
    (
        "io->write32(io->cookie, GPB_WIN_GPUCC, rcgr + 4, (cfg & ~GPB_RCG_CFG_CLEAR) | sel << 8 | div)",
        "io->write32(io->cookie, GPB_WIN_GPUCC, rcgr + 4, (cfg & ~GPB_RCG_CFG_CLEAR) | (1u << 20) | sel << 8 | div)",
    ),
    (
        "\n".join([
            "    if (!gpb_pll_running(k->pll1_mode, k->pll1_opmode)) {",
            "        uint32_t m0 = 0, op0 = 0;",
            "        if (gpb_rd(io, r, GPB_WIN_GPUCC, GPB_CC_PLL0 + GPB_PLL_MODE, &m0) || gpb_rd(io, r, GPB_WIN_GPUCC, GPB_CC_PLL0 + GPB_PLL_OPMODE, &op0)) goto io;",
            "        if (!gpb_pll_running(m0, op0) && gpb_pll_configure(io, r, GPB_CC_PLL0, 0x1e, 0xbaaa)) goto io;",
            "        if (gpb_pll_configure(io, r, GPB_CC_PLL1, 0x16, 0xeaaa)) goto io;",
            "        o->step = 3;",
            "        if (gpb_rd(io, r, GPB_WIN_GPUCC, GPB_CC_PLL1 + GPB_PLL_MODE, &v) ||",
            "            io->write32(io->cookie, GPB_WIN_GPUCC, GPB_CC_PLL1 + GPB_PLL_MODE, v | GPB_PLL_RESET_N) ||",
            "            io->write32(io->cookie, GPB_WIN_GPUCC, GPB_CC_PLL1 + GPB_PLL_OPMODE, GPB_PLL_RUN)) goto io;",
            "        e = 1;",
            "        for (unsigned i = 0; i < 1500; ++i) {",
            "            ++o->lock_polls;",
            "            if (gpb_rd(io, r, GPB_WIN_GPUCC, GPB_CC_PLL1 + GPB_PLL_MODE, &v)) goto io;",
            "            if (v & GPB_PLL_LOCK_DET) {e = 0; break;}",
            "            if (io->delay_us) io->delay_us(io->cookie, 1);",
            "        }",
            "        if (e) {o->failed = 1; goto out;}",
            "        if (gpb_rd(io, r, GPB_WIN_GPUCC, GPB_CC_PLL1 + GPB_PLL_USER_CTL, &v) ||",
            "            io->write32(io->cookie, GPB_WIN_GPUCC, GPB_CC_PLL1 + GPB_PLL_USER_CTL, v | GPB_PLL_OUT_MASK) ||",
            "            gpb_rd(io, r, GPB_WIN_GPUCC, GPB_CC_PLL1 + GPB_PLL_MODE, &v) ||",
            "            io->write32(io->cookie, GPB_WIN_GPUCC, GPB_CC_PLL1 + GPB_PLL_MODE, v | GPB_PLL_OUTCTRL)) goto io;",
            "    }",
            "    o->step = 4;",
            "    e = gpb_rcg_set(io, r, GPB_CC_HUB_RCGR, 5, 5, &o->hub_cfg, &o->hub_polls);",
            "    if (e) {o->failed = e < 0 ? 2 : 1; goto out;}",
            "    o->step = 5;",
            "    e = gpb_rcg_set(io, r, GPB_CC_GMU_RCGR, 3, 3, &o->gmu_cfg, &o->gmu_polls);",
            "    if (e) {o->failed = e < 0 ? 2 : 1; goto out;}",
            "    o->step = 6;",
            "    if (gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_CXO_AON_CLK) || gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_DEMET_CLK) ||",
            "        gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_AHB_CLK) || gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_CX_GMU_CLK) ||",
            "        gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_CXO_CLK) || gpb_set_bit0(io, r, GPB_WIN_GCC_GPU, GPB_GCC_DDRSS_GPU_AXI) ||",
            "        gpb_set_bit0(io, r, GPB_WIN_GCC_GPU, GPB_GCC_GPU_MEMNOC_GFX) || gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_HUB_CX_INT_CLK)) goto io;",
        ]),
        "\n".join([
            "    /* SM8475 (Cape): enable GCC SNOC DVM GFX clock, configure PLL0/PLL1 in STANDBY with RESET_N asserted,",
            "     * write Cape probe 0x9534=0, set HW_CLK_CTRL RCGs (GMU/HUB/XO), and enable hub_aon_clk (0x93e8). */",
            "    if (gpb_set_bit0(io, r, GPB_WIN_GCC_GPU, GPB_GCC_GPU_SNOC_DVM_GFX)) goto io;",
            "    if (io->delay_us) io->delay_us(io->cookie, 10);",
            "    if (!gpb_pll_running(k->pll1_mode, k->pll1_opmode)) {",
            "        uint32_t m0 = 0, op0 = 0;",
            "        if (gpb_rd(io, r, GPB_WIN_GPUCC, GPB_CC_PLL0 + GPB_PLL_MODE, &m0) || gpb_rd(io, r, GPB_WIN_GPUCC, GPB_CC_PLL0 + GPB_PLL_OPMODE, &op0)) goto io;",
            "        if (!gpb_pll_running(m0, op0) && gpb_pll_configure(io, r, GPB_CC_PLL0, 0x1d, 0xb000)) goto io;",
            "        if (gpb_pll_configure(io, r, GPB_CC_PLL1, 0x34, 0x1555)) goto io;",
            "    }",
            "    o->step = 3;",
            "    if (io->write32(io->cookie, GPB_WIN_GPUCC, GPB_CC_CAPE_PROBE_REG, 0)) goto io;",
            "    o->step = 4;",
            "    e = gpb_rcg_set(io, r, GPB_CC_HUB_RCGR, 6, 3, &o->hub_cfg, &o->hub_polls);",
            "    if (e) {o->failed = e < 0 ? 2 : 1; goto out;}",
            "    o->step = 5;",
            "    e = gpb_rcg_set(io, r, GPB_CC_GMU_RCGR, 6, 2, &o->gmu_cfg, &o->gmu_polls);",
            "    if (e) {o->failed = e < 0 ? 2 : 1; goto out;}",
            "    { uint32_t xo_cfg = 0; unsigned xo_polls = 0; e = gpb_rcg_set(io, r, GPB_CC_XO_RCGR, 0, 1, &xo_cfg, &xo_polls); if (e) {o->failed = e < 0 ? 2 : 1; goto out;} }",
            "    o->step = 6;",
            "    if (gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_CXO_AON_CLK) || gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_DEMET_CLK) ||",
            "        gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_HUB_AON_CLK) ||",
            "        gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_AHB_CLK) || gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_CX_GMU_CLK) ||",
            "        gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_CXO_CLK) || gpb_set_bit0(io, r, GPB_WIN_GCC_GPU, GPB_GCC_DDRSS_GPU_AXI) ||",
            "        gpb_set_bit0(io, r, GPB_WIN_GCC_GPU, GPB_GCC_GPU_MEMNOC_GFX) || gpb_set_bit0(io, r, GPB_WIN_GPUCC, GPB_CC_HUB_CX_INT_CLK)) goto io;",
        ]),
    ),
]

GPU_POWER_PROBE_REPLS: list[tuple[str, str]] = [
    (
        "#include <IOKit/IOService.h>",
        '#include <IOKit/IOService.h>\n#include "YudiTurnipA730.h"',
    ),
    (
        "    if (w == GPB_WIN_GCC_GPU) return off == GPB_GCC_DDRSS_GPU_AXI || off == GPB_GCC_GPU_MEMNOC_GFX;",
        "    if (w == GPB_WIN_GCC_GPU) return off == GPB_GCC_DDRSS_GPU_AXI || off == GPB_GCC_GPU_MEMNOC_GFX || off == GPB_GCC_GPU_SNOC_DVM_GFX;",
    ),
    (
        "           off == GPB_CC_CXO_CLK || off == GPB_CC_HUB_CX_INT_CLK;",
        "           off == GPB_CC_CXO_CLK || off == GPB_CC_HUB_CX_INT_CLK || off == GPB_CC_XO_RCGR || off == GPB_CC_XO_RCGR + 4 || off == GPB_CC_HUB_AON_CLK || off == GPB_CC_CAPE_PROBE_REG;",
    ),
    (
        "    base[(bank0 + 0x4) / 4] = 0x301;",
        "    { uint32_t yActlr = 0x301u; PE_parse_boot_argn(\"gpu-actlr\", &yActlr, sizeof yActlr); base[(bank0 + 0x4) / 4] = yActlr; }",
    ),
    (
        "    gActlrSet = base[(bank0 + 0x4) / 4];",
        "    gActlrSet = base[(bank0 + 0x4) / 4];\n    IOLog(\"[YUDI-GPU-ACTLR] pre=0x%x set=0x%x sacr=0x%x\\n\", gActlr, gActlrSet, gSacr);",
    ),
    (
        "    coherenceProbe(vm);",
        "    coherenceProbe(vm);\n    IOLog(\"[YUDI-GPU-COH] %s | %s\\n\", native_gpu_coherence_row, native_gpu_walk_row);",
    ),
    (
        "    gpuWr(A740_RBBM_GBIF_HALT, 0); (void)gpuRd(A740_RBBM_GBIF_HALT);",
        "    gpuWr(A740_RBBM_GBIF_HALT, 0); (void)gpuRd(A740_RBBM_GBIF_HALT);\n    for (uint32_t qi = 0; qi < 4; ++qi) gpuWr(0x3c03u + qi, 0x00071620u);",
    ),
    (
        "    gpuWr(A740_CP_LPAC_APRIV_CNTL, 0x0f);",
        "    gpuWr(A740_CP_LPAC_APRIV_CNTL, 0x0f);\n    gpuWr(0x00841u, 1u); gpuWr(0x00adau, 1u); gpuWr(0x00b30u, 1u);",
    ),
    (
        "constexpr uint64_t kCmdDbBase = 0x81c60000, kCmdDbBytes = 0x20000;",
        "constexpr uint64_t kCmdDbBase = 0x80860000, kCmdDbBytes = 0x20000;",
    ),
    (
        "constexpr uint64_t kColdPhys[5] = {0x03d6a000, 0x03d50000, 0x0b280000, 0x03d00000, 0x03d9e000};",
        "constexpr uint64_t kColdPhys[5] = {0x03d6a000, 0x03d50000, 0x0b290000, 0x03d00000, 0x03d9e000};",
    ),
    (
        "constexpr uint64_t kZapPhys = 0x9b09a000, kZapBytes = 0x2000;",
        "constexpr uint64_t kZapPhys = 0x8b91a000, kZapBytes = 0x2000;",
    ),
    (
        "r = scmCall(kScmPil(0x02), 3, kGpuPasId, kZapPhys, hi - lo);",
        "r = scmCall(kScmPil(0x02), 3, kGpuPasId, kZapPhys, (hi - lo + 0xfff) & ~0xfffull);",
    ),
    (
        "gmuWr(A740_GPU_GMU_AO_GMU_CGC_MODE_CNTL, 0x00020202);",
        "gmuWr(A740_GPU_GMU_AO_GMU_CGC_MODE_CNTL, 0x00020000);",
    ),
    (
        "\n".join([
            "    if (gpuRd(A740_RBBM_CLOCK_CNTL) != 0x8aa8aa82) {",
            "        for (unsigned i = 0; i < NATIVE_ADRENO_A740_HWCG_COUNT; ++i) gpuWr(NativeAdrenoA740Hwcg[i][0], NativeAdrenoA740Hwcg[i][1]);",
            "        gpuWr(A740_RBBM_CLOCK_CNTL, 0x8aa8aa82);",
            "    }",
        ]),
        "\n".join([
            "    /* SM8475 Adreno 730v3 exact Linux mainline a730_hwcg (fixes RBBM_CLOCK_CNTL3_TP0=0x22220222 & SP0/UCHE/HLSQ_2). */",
            "    (void)NativeAdrenoA740Hwcg;",
            "    static const uint32_t kYudiA730Hwcg[][2] = {",
            "        {0x000b0, 0x02222222}, {0x000b4, 0x02022222}, {0x000bc, 0x0000f3cf}, {0x000b8, 0x00000080},",
            "        {0x000c0, 0x22222220}, {0x000c4, 0x22222222}, {0x000c8, 0x22220222}, {0x000cc, 0x00222222},",
            "        {0x000e0, 0x77777777}, {0x000e4, 0x77777777}, {0x000e8, 0x77777777}, {0x000ec, 0x00077777},",
            "        {0x000d0, 0x11111111}, {0x000d4, 0x11111111}, {0x000d8, 0x11111111}, {0x000dc, 0x00011111},",
            "        {0x0010b, 0x22222222}, {0x00110, 0x00000004}, {0x0010f, 0x00000002},",
            "        {0x000f0, 0x22222222}, {0x000f4, 0x01002222}, {0x000f8, 0x00002220}, {0x00100, 0x44000f00},",
            "        {0x00104, 0x25222022}, {0x00105, 0x00555555}, {0x00106, 0x00000011}, {0x00107, 0x00440044},",
            "        {0x00108, 0x04222222}, {0x00286, 0x00000222}, {0x00285, 0x00222222}, {0x00114, 0x02222223},",
            "        {0x00111, 0x00002222}, {0x00288, 0x00222222}, {0x00287, 0x00002222}, {0x0010a, 0x00000000},",
            "        {0x00116, 0x04104004}, {0x00113, 0x00000000}, {0x00109, 0x00004000}, {0x00115, 0x00000200},",
            "        {0x00112, 0x00002222}, {0x0011b, 0x00002222}, {0x0011c, 0x00000000}, {0x0011d, 0x00000000},",
            "        {0x00117, 0x00000002}, {0x00284, 0x55555552}, {0x00260, 0x00000223}, {0x000ae, 0x8aa8aa82},",
            "        {0x00533, 0x00000182}, {0x00044, 0x00000000}, {0x00042, 0x00000000},",
            "        {0x00118, 0x00000222}, {0x00119, 0x00000111}, {0x0011a, 0x00000555},",
            "    };",
            "    if (bootArg(\"gpu-hwcg\", 1) == 0) {",
            "        gpuWr(A740_RBBM_CLOCK_CNTL, 0);",
            "    } else if (gpuRd(A740_RBBM_CLOCK_CNTL) != 0x8aa8aa82) {",
            "        for (unsigned i = 0; i < sizeof(kYudiA730Hwcg) / sizeof(kYudiA730Hwcg[0]); ++i) gpuWr(kYudiA730Hwcg[i][0], kYudiA730Hwcg[i][1]);",
            "        gpuWr(A740_RBBM_CLOCK_CNTL, 0x8aa8aa82);",
            "    }",
        ]),
    ),
    (
        "    gpuWr64(A740_UCHE_GMEM_RANGE_MIN, 0x1000000);                    // a740 family: SZ_16M\n"
        "    gpuWr64(A740_UCHE_GMEM_RANGE_MAX, 0x1000000 + 3 * 0x100000 - 1);  // gmem 3 MiB",
        "    /* SM8475 Adreno 730: mainline a6xx_gpu.c skips UCHE_GMEM_RANGE_MIN/MAX on adreno_is_a730(). */",
    ),
    (
        "NativeAdrenoAbiDeviceInfo gDeviceInfo = {0x43050a01u, 3u << 20,",
        "NativeAdrenoAbiDeviceInfo gDeviceInfo = {0x07030002u, 2u << 20,",
    ),
    (
        "step(info.chip_id == 0x43050a01u && info.gmem_bytes == (3u << 20) ? 0 : kIOReturnError);",
        "step(info.chip_id == gDeviceInfo.chip_id && info.gmem_bytes == (2u << 20) ? 0 : kIOReturnError);",
    ),
    ("gColdConfig.chip_id = 0x43050a01;", "gColdConfig.chip_id = 0x07030002;"),
    ("gVoteInputs.chip_id = 0x43050a01;", "gVoteInputs.chip_id = 0x07030002;"),
    (
        "constexpr uint32_t kGpuMHz[9] = {0, 220, 295, 348, 401, 475, 550, 615, 680};\nconstexpr unsigned kGpuTop = 8;",
        "constexpr uint32_t kGpuMHz[12] = {0, 220, 317, 439, 515, 580, 645, 710, 765, 815, 862, 900};\nconstexpr unsigned kGpuTop = 11;",
    ),
    (
        "for (unsigned l = 1; l <= kGpuTop; ++l) {native_gpu_dcvs[4 + l] = (uint32_t)(atLevel[l] * 100 / winNs); atLevel[l] = 0;}",
        "for (unsigned l = 1; l <= kGpuTop; ++l) {if (l <= 8) native_gpu_dcvs[4 + l] = (uint32_t)(atLevel[l] * 100 / winNs); atLevel[l] = 0;}",
    ),
    (
        "extern volatile uint32_t native_hid_input_events[8] __attribute__((weak_import));",
        "extern volatile uint32_t native_hid_input_events[8] __attribute__((weak_import));\n"
        "extern volatile uint32_t native_legacy_panel_off __attribute__((weak_import));\n"
        "extern volatile uint32_t native_heat_limit_pm[4] __attribute__((weak_import));\n"
        "#define YUDI_STANDBY_WITH_BOOTARG 1\n"
        "#include \"YudiStandbyPolicy.h\"",
    ),
    (
        "        const unsigned thermalCap = lastThermalCap;",
        "        unsigned effectiveThermalCap = lastThermalCap;\n"
        "        if (&native_heat_limit_pm) {\n"
        "            const uint32_t gpm = __atomic_load_n(&native_heat_limit_pm[3], __ATOMIC_ACQUIRE);\n"
        "            if (gpm < 1000u) {\n"
        "                const uint64_t gMost = (uint64_t)kGpuMHz[kGpuTop] * gpm;\n"
        "                unsigned gTop = kGpuTop;\n"
        "                while (gTop > 1u && (uint64_t)kGpuMHz[gTop] * 1000ull > gMost) --gTop;\n"
        "                if (gTop < effectiveThermalCap) effectiveThermalCap = gTop;\n"
        "            }\n"
        "        }\n"
        "        const unsigned thermalCap = effectiveThermalCap;",
    ),
    (
        "bool gpuVote(unsigned level) {\n"
        "    unsigned bw = 1;\n"
        "    level = ShengGmuPerfVote ? ShengGmuPerfVote(level, &bw) : level;\n"
        "    const uint32_t vote[3] = {1, level, bw};",
        "bool gpuVote(unsigned level, bool zeroBw = false) {\n"
        "    unsigned bw = 1;\n"
        "    level = ShengGmuPerfVote ? ShengGmuPerfVote(level, &bw) : level;\n"
        "    if (zeroBw) bw = 0;\n"
        "    const uint32_t vote[3] = {1, level, bw};",
    ),
    (
        "    bool idle = false;\n"
        "    const bool tracePerf=bootArg(\"gpu-perf\",0)==1;unsigned perfTick=0;\n"
        "    for (;;) {\n"
        "        IOSleep(16);",
        "    bool idle = false;\n"
        "    bool zeroBwActive = false;\n"
        "    const bool tracePerf=bootArg(\"gpu-perf\",0)==1;unsigned perfTick=0;\n"
        "    for (;;) {\n"
        "        const bool panelOff = (&native_legacy_panel_off &&\n"
        "            __atomic_load_n(&native_legacy_panel_off, __ATOMIC_ACQUIRE) != 0);\n"
        "        IOSleep(panelOff ? yudi_standby_pick_u32(yudi_standby_optimized(), YUDI_SB_LEGACY_GPU_DCVS_MS, YUDI_SB_OPT_GPU_DCVS_MS) : 16u);",
    ),
    (
        "        if (want != cur) {\n"
        "            const bool voted = gpuVote(want);\n"
        "            const uint32_t slot = native_gpu_dcvs_log_count & 255;\n"
        "            uint64_t tns = 0;\n"
        "            absolutetime_to_nanoseconds(t, &tns);\n"
        "            native_gpu_dcvs_log[slot][0] = tns / 1000;\n"
        "            native_gpu_dcvs_log[slot][1] = (uint64_t)cur << 56 | (uint64_t)want << 48 | (uint64_t)(voted ? reason : 8) << 40 |\n"
        "                                           (uint64_t)(sumBusy * 100 / sumNs) << 32 | (uint32_t)need;\n"
        "            boot_latency_record(4,cur,want,voted?reason:8,sumBusy*100/sumNs,need,voted?want:cur);\n"
        "            native_gpu_dcvs_log_count = native_gpu_dcvs_log_count + 1;\n"
        "            native_gpu_dcvs_reasons[voted ? reason : 8] = native_gpu_dcvs_reasons[voted ? reason : 8] + 1;\n"
        "            if (voted) {hold = want > cur; cur = want; native_gpu_dcvs[1] = cur; native_gpu_dcvs[2] = native_gpu_dcvs[2] + 1;}\n"
        "            else native_gpu_dcvs[3] = native_gpu_dcvs[3] + 1;\n"
        "            down = 0;\n"
        "        }",
        "        const bool wantZeroBw = panelOff && !active && !lightActive && (want <= 1u);\n"
        "        if (want != cur || wantZeroBw != zeroBwActive) {\n"
        "            const bool voted = gpuVote(want, wantZeroBw);\n"
        "            const uint32_t slot = native_gpu_dcvs_log_count & 255;\n"
        "            uint64_t tns = 0;\n"
        "            absolutetime_to_nanoseconds(t, &tns);\n"
        "            native_gpu_dcvs_log[slot][0] = tns / 1000;\n"
        "            native_gpu_dcvs_log[slot][1] = (uint64_t)cur << 56 | (uint64_t)want << 48 | (uint64_t)(voted ? reason : 8) << 40 |\n"
        "                                           (uint64_t)(sumBusy * 100 / sumNs) << 32 | (uint32_t)need;\n"
        "            boot_latency_record(4,cur,want,voted?reason:8,sumBusy*100/sumNs,need,voted?want:cur);\n"
        "            native_gpu_dcvs_log_count = native_gpu_dcvs_log_count + 1;\n"
        "            native_gpu_dcvs_reasons[voted ? reason : 8] = native_gpu_dcvs_reasons[voted ? reason : 8] + 1;\n"
        "            if (voted) {hold = want > cur; cur = want; zeroBwActive = wantZeroBw; native_gpu_dcvs[1] = cur; native_gpu_dcvs[2] = native_gpu_dcvs[2] + 1;}\n"
        "            else native_gpu_dcvs[3] = native_gpu_dcvs[3] + 1;\n"
        "            down = 0;\n"
        "        }",
    ),
    (
        "void setRow(unsigned slot, const char *text) {\n",
        "void setRow(unsigned slot, const char *text) {\n"
        "    static int yGpuLog = -1;\n"
        "    if (yGpuLog < 0) { uint32_t v = 0; yGpuLog = (PE_parse_boot_argn(\"gpu-log\", &v, sizeof(v)) && v != 0) ? 1 : 0; }\n"
        "    if (yGpuLog) IOLog(\"[YUDI-GPU r%u] %s\\n\", slot, text);\n",
    ),
    (
        "    IOSleep(10000);\n    native_gpu_power_stage = 1;",
        "    IOSleep(500);\n    native_gpu_power_stage = 1;",
    ),
    (
        "    if (native_adreno_gpu_interrupt) native_adreno_gpu_interrupt(status);",
        "    if (yudi_turnip_active()) yudi_turnip_irq(status);\n"
        "    else if (native_adreno_gpu_interrupt) native_adreno_gpu_interrupt(status);",
    ),
    (
        "    {unsigned preempt = 2; PE_parse_boot_argn(\"gpu-preempt\", &preempt, sizeof preempt); gPreemptWanted = preempt == 1 || preempt == 2; gPreemptMode = preempt == 2 ? 2 : 1;}",
        "    {unsigned preempt = 2; PE_parse_boot_argn(\"gpu-preempt\", &preempt, sizeof preempt); gPreemptWanted = !yudi_turnip_wanted() && (preempt == 1 || preempt == 2); gPreemptMode = preempt == 2 ? 2 : 1;}",
    ),
    (
        "        setRow(5, \"P start\");\n"
        "        if (native_adreno_set_restart) native_adreno_set_restart(gpuRestart, nullptr);\n"
        "        publishAndWrapperTest(selftest);",
        "        setRow(5, \"P start\");\n"
        "        if (yudi_turnip_wanted()) {\n"
        "            coherenceProbe(NativeAdrenoGpuContextVm ? NativeAdrenoGpuContextVm() : nullptr);\n"
        "            IOLog(\"[YUDI-GPU-COH] %s | %s\\n\", native_gpu_coherence_row, native_gpu_walk_row);\n"
        "            setRow(5, \"P turnip-pre\");\n"
        "        } else {\n"
        "            if (native_adreno_set_restart) native_adreno_set_restart(gpuRestart, nullptr);\n"
        "            publishAndWrapperTest(selftest);\n"
        "        }",
    ),
    (
        "void publishMetal() {",
        "IOReturn gpuRestart(void *, NativeAdrenoRing *, uint32_t);\nvoid publishMetal() {",
    ),
    (
        "    accelerator->setProperty(\"MetalPluginName\", \"NativeAdrenoMetal\");\n"
        "    // Every process that opens this accelerator gets it in place of the sandbox verdict (\"*\", patches/xnu/zzw-native-adreno-sandbox-grant.patch):\n"
        "    // the original profiles name no class of this driver, and any Metal client (the wallpaper's poster extensions, widgets, icons) runs the plugin.\n"
        "    accelerator->setProperty(\"NativeSandboxGrantProcess\", \"*\");\n"
        "    accelerator->setProperty(\"MetalPluginClassName\", \"NativeAdrenoMetalDevice\");",
        "    const bool useTurnip = yudi_turnip_wanted();\n"
        "    accelerator->setProperty(\"MetalPluginName\", useTurnip ? \"TurnipMetal\" : \"NativeAdrenoMetal\");\n"
        "    // Every process that opens this accelerator gets it in place of the sandbox verdict (\"*\", patches/xnu/zzw-native-adreno-sandbox-grant.patch):\n"
        "    // the original profiles name no class of this driver, and any Metal client (the wallpaper's poster extensions, widgets, icons) runs the plugin.\n"
        "    accelerator->setProperty(\"NativeSandboxGrantProcess\", \"*\");\n"
        "    accelerator->setProperty(\"MetalPluginClassName\", useTurnip ? \"TurnipMetalDevice\" : \"NativeAdrenoMetalDevice\");",
    ),
    (
        "    if (!accelerator->attach(attachParent)) {accelerator->release(); gMetalStatus = kIOReturnNotAttached; return;}\n"
        "    accelerator->registerService();",
        "#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n"
        "    accelerator->setProperty(\"model\", \"Adreno 730\");\n"
        "    accelerator->setProperty(\"gpu-core-count\", 4, 32);\n"
        "    if (useTurnip) {\n"
        "        const uint32_t qcomVid = 0x17cbu, chipDid = gDeviceInfo.chip_id;\n"
        "        if (OSData *vd = OSData::withBytes(&qcomVid, sizeof(qcomVid))) { accelerator->setProperty(\"vendor-id\", vd); vd->release(); }\n"
        "        if (OSData *dd = OSData::withBytes(&chipDid, sizeof(chipDid))) { accelerator->setProperty(\"device-id\", dd); dd->release(); }\n"
        "        if (OSData *dt = OSData::withBytes(\"sgx\", 4)) { accelerator->setProperty(\"device_type\", dt); dt->release(); }\n"
        "    }\n"
        "    IOService *origAttachParent = attachParent;\n"
        "    IOService *gpuNode = new IOService;\n"
        "    if (gpuNode && gpuNode->init()) {\n"
        "        gpuNode->setName(\"sgx\");\n"
        "        if (gpuNode->attach(attachParent)) attachParent = gpuNode;\n"
        "    }\n"
        "    const bool gpuNodeUp = (attachParent == gpuNode);\n"
        "    OSSafeReleaseNULL(gpuNode);\n"
        "#endif\n"
        "    if (!accelerator->attach(attachParent)) {\n"
        "#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n"
        "        if (gpuNodeUp) attachParent->detach(origAttachParent);\n"
        "#endif\n"
        "        accelerator->release(); gMetalStatus = kIOReturnNotAttached; return;\n"
        "    }\n"
        "    if (useTurnip) {\n"
        "        const uint32_t id1 = native_gpu_context.id1;\n"
        "        const size_t smmuPage = (id1 >> 31) ? 0x10000u : 0x1000u;\n"
        "        const uint64_t cb0Off = uint64_t(smmuPage) << (((id1 >> 28) & 7u) + 1u);\n"
        "        auto installTtbr0 = [](uint64_t ttbr0) -> IOReturn {\n"
        "            NativeAdrenoGpuContext *ctx = NativeAdrenoGpuContextObject();\n"
        "            if (!ctx) return kIOReturnNotReady;\n"
        "            IOReturn st = ctx->enableSwitching();\n"
        "            if (!st) st = ctx->writeTtbr0(ttbr0);\n"
        "            if (!st) gRing.tableInstalled(ttbr0);\n"
        "            return st;\n"
        "        };\n"
        "        auto submitRaw = [](const uint32_t *words, size_t count, uint32_t *fence) -> IOReturn {\n"
        "            return gRing.submit(words, count, fence);\n"
        "        };\n"
        "        auto submitFramed = [](uint32_t context, bool hasIbs, const uint32_t *words, size_t count, uint32_t *fence) -> IOReturn {\n"
        "            if (hasIbs && context != 0u) gRing.useContext(context);\n"
        "            return gRing.submitFramed(words, count, fence);\n"
        "        };\n"
        "        auto restartGpu = [](uint32_t completed) -> IOReturn {\n"
        "            return gpuRestart(nullptr, &gRing, completed);\n"
        "        };\n"
        "        YudiTurnipHw thw{};\n"
        "        thw.smmuBase = gSmmuMap ? reinterpret_cast<volatile uint8_t *>(gSmmuMap->getVirtualAddress()) : nullptr;\n"
        "        thw.smmuBytes = kSmmuWindow;\n"
        "        thw.cb0Offset = cb0Off;\n"
        "        thw.ias = NativeAdrenoGpuContextInputBits();\n"
        "        thw.asid = 2u;\n"
        "        for (unsigned i = 0; i < 5u; ++i) {\n"
        "            thw.buffers[i] = {gGpuBuffers[i].physical, gGpuBuffers[i].bytes, gGpuBuffers[i].iova};\n"
        "        }\n"
        "        thw.memptrsCpu = reinterpret_cast<volatile uint32_t *>(gGpuCpu[2]);\n"
        "        thw.scratchCpu = reinterpret_cast<volatile uint32_t *>(gGpuCpu[4]);\n"
        "        thw.gpuRd = gpuRd;\n"
        "        thw.gpuWr = gpuWr;\n"
        "        thw.installTtbr0 = installTtbr0;\n"
        "        thw.ringSubmitRaw = submitRaw;\n"
        "        thw.ringSubmitFramed = submitFramed;\n"
        "        thw.restartGpu = restartGpu;\n"
        "        thw.chipId = gDeviceInfo.chip_id;\n"
        "        thw.hbb = gDeviceInfo.highest_bank_bit;\n"
        "        thw.ioCoherent = (&native_adreno_io_coherent && native_adreno_io_coherent != 0u);\n"
        "        thw.irqAttached = gIrqAttached;\n"
        "        thw.onPlaced = nullptr;\n"
        "        const IOReturn tst = yudi_turnip_start(&thw, accelerator);\n"
        "        if (tst != kIOReturnSuccess) {\n"
        "            IOLog(\"[YUDI-GPU-METAL] TurnipMetal start failed: 0x%x\\n\", unsigned(tst));\n"
        "            accelerator->detach(attachParent);\n"
        "#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n"
        "            if (gpuNodeUp) attachParent->detach(origAttachParent);\n"
        "#endif\n"
        "            accelerator->release();\n"
        "            gMetalStatus = tst;\n"
        "            return;\n"
        "        }\n"
        "        setRow(5, \"P turnip-on\");\n"
        "    }\n"
        "    accelerator->registerService();\n"
        "#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n"
        "    if (gpuNodeUp) attachParent->registerService();\n"
        "#endif",
    ),
    (
        "    if (bootArg(\"gpu-metal\", 0) == 1) publishMetal();",
        "    if (bootArg(\"gpu-metal\", 0) == 1) { publishMetal(); IOLog(\"[YUDI-GPU-METAL] st=%u kx=%x err=%x reg=%u\\n\", (unsigned)gMetalStage, (unsigned)gMetalKext, (unsigned)gMetalStatus, (unsigned)gMetalRegistered); }",
    ),
    (
        "uint32_t gpuFsr() {",
        "void gpuFaultLog() {\n"
        "    static uint32_t lastFsr = 0xdeadbeefu;\n"
        "    static uint64_t lastFar = 0;\n"
        "    const uint32_t id1 = native_gpu_context.id1;\n"
        "    if (!gSmmuMap || !id1) return;\n"
        "    const size_t page = (id1 >> 31) ? 0x10000 : 0x1000, bank0 = page << (((id1 >> 28) & 7) + 1);\n"
        "    if (bank0 + 0x70 > kSmmuWindow) return;\n"
        "    const volatile uint32_t *b = reinterpret_cast<const volatile uint32_t *>(gSmmuMap->getVirtualAddress() + bank0);\n"
        "    const uint32_t fsr = b[0x58 / 4];\n"
        "    const uint64_t far = (uint64_t(b[0x64 / 4]) << 32) | b[0x60 / 4];\n"
        "    const uint32_t syn0 = b[0x68 / 4], syn1 = b[0x6c / 4];\n"
        "    if ((fsr & 0x800001feu) && (fsr != lastFsr || far != lastFar)) {\n"
        "        lastFsr = fsr; lastFar = far;\n"
        "        IOLog(\"[YUDI-GPU-FAULT] fsr=0x%x far=0x%llx syn0=0x%x syn1=0x%x\\n\", fsr, (unsigned long long)far, syn0, syn1);\n"
        "    }\n"
        "}\n"
        "uint32_t gpuFsr() {",
    ),
    (
        "        setRow(4, row);\n        metalRows();",
        "        gpuFaultLog();\n        setRow(4, row);\n        metalRows();",
    ),
    (
        "    gpuWr(A740_RB_NC_MODE_CNTL, (1u << 11) | (1u << 4) | (3u << 1));\n"
        "    gpuWr(A740_TPL1_NC_MODE_CNTL, 3u << 1);\n"
        "    gpuWr(A740_SP_NC_MODE_CNTL, (2u << 4) | (3u << 1));\n"
        "    for (uint32_t pipe = 1; pipe <= 2; ++pipe) {   // PIPE_BR, PIPE_BV\n"
        "        gpuWr(A740_CP_APERTURE_CNTL_HOST, pipe << 12);\n"
        "        gpuWr(A740_GRAS_NC_MODE_CNTL, 3u << 5);\n"
        "    }\n"
        "    gpuWr(A740_CP_APERTURE_CNTL_HOST, 0);           // PIPE_NONE\n"
        "    gpuWr(A740_UCHE_MODE_CNTL, 3u << 21);\n"
        "    gpuWr(A740_RBBM_NC_MODE_CNTL, 1);",
        "    { uint32_t yHbb = uint32_t(bootArg(\"gpu-hbb\", 16));\n"
        "      if (yHbb < 13 || yHbb > 17) yHbb = 16;\n"
        "      uint32_t yChip = uint32_t(bootArg(\"gpu-chip-id\", 0x07030002));\n"
        "      gDeviceInfo.highest_bank_bit = yHbb;\n"
        "      gDeviceInfo.chip_id = yChip;\n"
        "      const uint32_t hbbLo = (yHbb - 13u) & 3u, hbbHi = ((yHbb - 13u) >> 2) & 1u;\n"
        "      gpuWr(A740_RB_NC_MODE_CNTL, (1u << 11) | (hbbHi << 10) | (1u << 4) | (hbbLo << 1));\n"
        "      gpuWr(A740_TPL1_NC_MODE_CNTL, (hbbHi << 4) | (hbbLo << 1));\n"
        "      gpuWr(A740_SP_NC_MODE_CNTL, (hbbHi << 10) | (2u << 4) | (hbbLo << 1));\n"
        "      for (uint32_t pipe = 1; pipe <= 2; ++pipe) {\n"
        "          gpuWr(A740_CP_APERTURE_CNTL_HOST, pipe << 12);\n"
        "          gpuWr(A740_GRAS_NC_MODE_CNTL, hbbLo << 5);\n"
        "      }\n"
        "      gpuWr(A740_CP_APERTURE_CNTL_HOST, 0);\n"
        "      gpuWr(A740_UCHE_MODE_CNTL, hbbLo << 21);\n"
        "      gpuWr(A740_RBBM_NC_MODE_CNTL, 1);\n"
        "      IOLog(\"[YUDI-GPU-CFG] chip=0x%x hbb=%u rb=0x%x tp=0x%x sp=0x%x uche=0x%x rbbm=0x%x\\n\",\n"
        "            yChip, yHbb, gpuRd(A740_RB_NC_MODE_CNTL), gpuRd(A740_TPL1_NC_MODE_CNTL),\n"
        "            gpuRd(A740_SP_NC_MODE_CNTL), gpuRd(A740_UCHE_MODE_CNTL), gpuRd(A740_RBBM_NC_MODE_CNTL)); }",
    ),
    (
        "bool physRead64(uint64_t pa, uint64_t *out) {\n"
        "    const vm_offset_t va = ml_io_map_unmappable(vm_offset_t(pa & ~uint64_t(0xfff)), 0x1000, 0x7 /* VM_WIMG_IO */);\n"
        "    if (!va) return false;\n"
        "    *out = *reinterpret_cast<volatile uint64_t *>(va + (pa & 0xff8));\n"
        "    ml_io_unmap(va, 0x1000);\n"
        "    return true;\n"
        "}",
        "bool physRead64(uint64_t pa, uint64_t *out) {\n"
        "    const uint64_t pageMask = uint64_t(PAGE_SIZE) - 1u;\n"
        "    const vm_offset_t va = ml_io_map_unmappable(vm_offset_t(pa & ~pageMask), PAGE_SIZE, 0x7 /* VM_WIMG_IO */);\n"
        "    if (!va) return false;\n"
        "    *out = *reinterpret_cast<volatile uint64_t *>(va + ((pa & pageMask) & ~uint64_t(7)));\n"
        "    ml_io_unmap(va, PAGE_SIZE);\n"
        "    return true;\n"
        "}",
    ),
    (
        "int lineAudit(uint64_t pa, size_t bytes, uint32_t *dirty, uint32_t *stale) {\n"
        "    if (!bytes || ((pa | bytes) & 63) || (pa & 0xfff) + bytes > 0x1000 || !pmap_valid_address(pa)) return 1;\n"
        "    const uint64_t began = mach_absolute_time();\n"
        "    const vm_offset_t page = ml_io_map_unmappable(vm_offset_t(pa & ~uint64_t(0xfff)), 0x1000, 0x7 /* VM_WIMG_IO */);\n"
        "    const vm_offset_t cached = phystokv(pa);\n"
        "    if (!page || !cached) {if (page) ml_io_unmap(page, 0x1000); return 1;}\n"
        "    const vm_offset_t dram = page + vm_offset_t(pa & 0xfff);",
        "int lineAudit(uint64_t pa, size_t bytes, uint32_t *dirty, uint32_t *stale) {\n"
        "    const uint64_t pageMask = uint64_t(PAGE_SIZE) - 1u;\n"
        "    if (!bytes || ((pa | bytes) & 63) || (pa & pageMask) + bytes > PAGE_SIZE || !pmap_valid_address(pa)) return 1;\n"
        "    const uint64_t began = mach_absolute_time();\n"
        "    const vm_offset_t page = ml_io_map_unmappable(vm_offset_t(pa & ~pageMask), PAGE_SIZE, 0x7 /* VM_WIMG_IO */);\n"
        "    const vm_offset_t cached = phystokv(pa);\n"
        "    if (!page || !cached) {if (page) ml_io_unmap(page, PAGE_SIZE); return 1;}\n"
        "    const vm_offset_t dram = page + vm_offset_t(pa & pageMask);",
    ),
    (
        "            if (!*dirty && !native_adreno_audit_attr) native_adreno_audit_attr = 0x100 | (pmap_cache_attributes(unsigned(pa >> 12)) & 0xff);\n"
        "            ++*dirty;\n"
        "        } else {\n"
        "            ++*stale;\n"
        "        }\n"
        "    }\n"
        "    ml_io_unmap(page, 0x1000);",
        "            if (!*dirty && !native_adreno_audit_attr) native_adreno_audit_attr = 0x100 | (pmap_cache_attributes(unsigned(pa >> PAGE_SHIFT)) & 0xff);\n"
        "            ++*dirty;\n"
        "        } else {\n"
        "            ++*stale;\n"
        "        }\n"
        "    }\n"
        "    ml_io_unmap(page, PAGE_SIZE);",
    ),
    (
        "bool dramPage(uint64_t pa, uint32_t *out) {\n"
        "    const vm_offset_t page = ml_io_map_unmappable(vm_offset_t(pa), 0x1000, 0x7 /* VM_WIMG_IO */);\n"
        "    if (!page) return false;\n"
        "    for (unsigned i = 0; i < 1024; ++i) out[i] = reinterpret_cast<const volatile uint32_t *>(page)[i];\n"
        "    ml_io_unmap(page, 0x1000);\n"
        "    return true;\n"
        "}",
        "bool dramPage(uint64_t pa, uint32_t *out) {\n"
        "    const uint64_t pageMask = uint64_t(PAGE_SIZE) - 1u;\n"
        "    const vm_offset_t page = ml_io_map_unmappable(vm_offset_t(pa & ~pageMask), PAGE_SIZE, 0x7 /* VM_WIMG_IO */);\n"
        "    if (!page) return false;\n"
        "    const volatile uint32_t *src = reinterpret_cast<const volatile uint32_t *>(page + vm_offset_t(pa & pageMask));\n"
        "    for (unsigned i = 0; i < 1024; ++i) out[i] = src[i];\n"
        "    ml_io_unmap(page, PAGE_SIZE);\n"
        "    return true;\n"
        "}",
    ),
]

BOOT_RESET_16K_REPLS: list[tuple[str, str]] = [
    (
        "enum {SpmiCore = 0xc400000, SpmiCoreSize = 0x3000, SpmiObsrvr = 0xc440000, SpmiChnls = 0xc500000, SpmiCnfg = 0xc42d000, SpmiCnfgSize = 0x4000};",
        "enum {SpmiCore = 0xc400000, SpmiCoreSize = 0x3000, SpmiObsrvr = 0xc440000, SpmiChnls = 0xc500000, SpmiCnfg = 0xc42d000, SpmiCnfgSize = 0x4000};\n"
        "static uint64_t boot_reset_page_size(void) {return (uint64_t)PAGE_SIZE;}\n"
        "static uint64_t boot_reset_page_round(uint64_t size) {\n"
        "  const uint64_t mask = boot_reset_page_size() - 1u;\n"
        "  return (size + mask) & ~mask;\n"
        "}\n"
        "static volatile int boot_reset_bootloader_marked;\n"
        "static void boot_reset_clear_reason_internal(void);",
    ),
    (
        "static int platform_halt_restart(unsigned type) {\n"
        "  IOLog(\"[power] platform request %u off=%d reset=%d\\n\", type,\n"
        "        platform_off_available, platform_reset_available);\n"
        "  return boot_power_dispatch(type, platform_off_available, platform_reset_available,\n"
        "                             platform_power_invoke);\n"
        "}\n"
        "void boot_reset_install_platform(void) {\n"
        "  platform_off_available = (int32_t)psci(PsciFeatures, BootPowerOff) >= 0;\n"
        "  platform_reset_available = (int32_t)psci(PsciFeatures, BootPowerReset) >= 0;\n"
        "  int (*expected)(unsigned) = NULL;\n"
        "  const int installed = __atomic_compare_exchange_n(&PE_halt_restart, &expected,\n"
        "      platform_halt_restart, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);\n"
        "  IOLog(\"[power] platform handler %s off=%d reset=%d\\n\",\n"
        "        installed ? \"installed\" : \"retained\", platform_off_available, platform_reset_available);\n"
        "}",
        "static int platform_halt_restart(unsigned type) {\n"
        "  if (type == kPERestartCPU && !__atomic_load_n(&boot_reset_bootloader_marked, __ATOMIC_ACQUIRE)) {\n"
        "    boot_reset_clear_reason_internal();\n"
        "  }\n"
        "  IOLog(\"[power] platform request %u off=%d reset=%d fb=%d\\n\", type,\n"
        "        platform_off_available, platform_reset_available, boot_reset_bootloader_marked);\n"
        "  return boot_power_dispatch(type, platform_off_available, platform_reset_available,\n"
        "                             platform_power_invoke);\n"
        "}\n"
        "void boot_reset_install_platform(void) {\n"
        "  boot_reset_clear_reason_internal();\n"
        "  platform_off_available = (int32_t)psci(PsciFeatures, BootPowerOff) >= 0;\n"
        "  platform_reset_available = (int32_t)psci(PsciFeatures, BootPowerReset) >= 0;\n"
        "  int (*expected)(unsigned) = NULL;\n"
        "  const int installed = __atomic_compare_exchange_n(&PE_halt_restart, &expected,\n"
        "      platform_halt_restart, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);\n"
        "  IOLog(\"[power] platform handler %s off=%d reset=%d\\n\",\n"
        "        installed ? \"installed\" : \"retained\", platform_off_available, platform_reset_available);\n"
        "}",
    ),
    (
        "  rc = br_set_bootloader(m.obs, m.chn, &m.a, m.f.apid, &before, &after);\n"
        "  snprintf(text, cap, \"mark: cell %02x -> %02x rc=%d\", before, after, rc);\n"
        "  unmap_all(&m);\n"
        "  return rc ? 10 + rc : 0;",
        "  rc = br_set_bootloader(m.obs, m.chn, &m.a, m.f.apid, &before, &after);\n"
        "  if (!rc) __atomic_store_n(&boot_reset_bootloader_marked, 1, __ATOMIC_RELEASE);\n"
        "  snprintf(text, cap, \"mark: cell %02x -> %02x rc=%d\", before, after, rc);\n"
        "  unmap_all(&m);\n"
        "  return rc ? 10 + rc : 0;",
    ),
    (
        "  return 0;\n"
        "}\n\n"
        "// The arbiter and the SDAM cell, read only.",
        "  return 0;\n"
        "}\n\n"
        "static void boot_reset_clear_reason_internal(void) {\n"
        "  struct reset_maps m;\n"
        "  uint8_t before = 0xff;\n"
        "  if (open_maps(&m, 1) == 0 && m.f.owner == m.a.ee) {\n"
        "    if (br_read8(m.obs, &m.a, m.f.apid, BR_REBOOT_CELL, &before) == 0 && (before & BR_REBOOT_MASK) != 0) {\n"
        "      uint8_t next = (uint8_t)(before & ~BR_REBOOT_MASK);\n"
        "      (void)br_write8(m.chn, m.f.apid, BR_REBOOT_CELL, next);\n"
        "      IOLog(\"[power] cleared PMK8350 sdam48 %02x -> %02x\\n\", before, next);\n"
        "    }\n"
        "  }\n"
        "  unmap_all(&m);\n"
        "}\n\n"
        "int boot_reset_next(int target, char *text, size_t cap) {\n"
        "  struct reset_maps m;\n"
        "  uint8_t before = 0, after = 0;\n"
        "  if (!ns_known_target((unsigned)target)) {\n"
        "    if (text && cap) snprintf(text, cap, \"next: invalid target %d\", target);\n"
        "    return -1;\n"
        "  }\n"
        "  int rc = open_maps(&m, 1);\n"
        "  if (rc || m.f.owner != m.a.ee) {\n"
        "    if (text && cap) snprintf(text, cap, \"next: open rc=%d owner=%d\", rc, m.f.owner);\n"
        "    unmap_all(&m);\n"
        "    return rc ? rc : 5;\n"
        "  }\n"
        "  rc = br_set_next_target(m.obs, m.chn, &m.a, m.f.apid, target, &before, &after);\n"
        "  if (!rc) {\n"
        "    __atomic_store_n(&boot_reset_bootloader_marked, target == NS_FASTBOOT ? 1 : 0, __ATOMIC_RELEASE);\n"
        "  }\n"
        "  if (text && cap) snprintf(text, cap, \"next: target=%d sdam48 %02x->%02x rc=%d\", target, before, after, rc);\n"
        "  unmap_all(&m);\n"
        "  return rc;\n"
        "}\n\n"
        "int boot_reset_next_read(void) {\n"
        "  struct reset_maps m;\n"
        "  int val = -2;\n"
        "  if (open_maps(&m, 0) == 0) {\n"
        "    struct br_ns_ctx ctx = {m.obs, NULL, &m.a, m.f.apid};\n"
        "    const struct ns_cells cells = {br_ns_read_cb, NULL, &ctx};\n"
        "    val = ns_get(&cells);\n"
        "    if (val == NS_NONE && __atomic_load_n(&boot_reset_bootloader_marked, __ATOMIC_ACQUIRE)) val = NS_FASTBOOT;\n"
        "  }\n"
        "  unmap_all(&m);\n"
        "  return val;\n"
        "}\n\n"
        "// The arbiter and the SDAM cell, read only.",
    ),
    (
        "struct reset_maps {\n"
        "  struct br_arbiter a;\n"
        "  struct br_found f;\n"
        "  volatile uint32_t *obs, *chn;\n"
        "  uint64_t obs_size, chn_size;\n"
        "  int find;   // br_find's result, -1 before it ran\n"
        "};\n"
        "static void unmap_all(struct reset_maps *m) {\n"
        "  if (m->a.core) ml_io_unmap((vm_offset_t)m->a.core, SpmiCoreSize);\n"
        "  if (m->a.cnfg) ml_io_unmap((vm_offset_t)m->a.cnfg, SpmiCnfgSize);\n"
        "  if (m->obs) ml_io_unmap((vm_offset_t)m->obs, (vm_size_t)m->obs_size);\n"
        "  if (m->chn) ml_io_unmap((vm_offset_t)m->chn, (vm_size_t)m->chn_size);\n"
        "  memset(m, 0, sizeof *m);\n"
        "}\n"
        "// Maps the arbiter, finds the SDAM's APID and maps its observer (and, when asked, read/write) channels. 0 = ready.\n"
        "static int open_maps(struct reset_maps *m, int want_write) {\n"
        "  memset(m, 0, sizeof *m);\n"
        "  m->find = -1;\n"
        "  m->a.ee = 0;   // qcom,ee = <0>\n"
        "  m->a.core = map(SpmiCore, SpmiCoreSize);\n"
        "  m->a.cnfg = map(SpmiCnfg, SpmiCnfgSize);\n"
        "  if (!m->a.core || !m->a.cnfg) return 1;\n"
        "  m->find = br_find(&m->a, &m->f);\n"
        "  if (m->find) return 2;\n"
        "  m->obs_size = ((uint64_t)BR_OBS_APID_STRIDE * ((uint64_t)m->f.apid + 1) + 0xfff) & ~0xfffull;\n"
        "  m->obs = map(SpmiObsrvr, m->obs_size);\n"
        "  if (!m->obs) return 3;\n"
        "  if (want_write) {\n"
        "    m->chn_size = (uint64_t)BR_CHNL_APID_STRIDE * ((uint64_t)m->f.apid + 1);\n"
        "    m->chn = map(SpmiChnls, m->chn_size);\n"
        "    if (!m->chn) return 4;\n"
        "  }\n"
        "  return 0;\n"
        "}",
        "struct reset_maps {\n"
        "  struct br_arbiter a;\n"
        "  struct br_found f;\n"
        "  volatile uint32_t *core_map, *cnfg_map, *obs, *chn;\n"
        "  uint64_t core_size, cnfg_size, obs_size, chn_size;\n"
        "  int find;   // br_find's result, -1 before it ran\n"
        "};\n"
        "static void unmap_all(struct reset_maps *m) {\n"
        "  if (m->core_map) ml_io_unmap((vm_offset_t)m->core_map, (vm_size_t)m->core_size);\n"
        "  if (m->cnfg_map) ml_io_unmap((vm_offset_t)m->cnfg_map, (vm_size_t)m->cnfg_size);\n"
        "  if (m->obs) ml_io_unmap((vm_offset_t)m->obs, (vm_size_t)m->obs_size);\n"
        "  if (m->chn) ml_io_unmap((vm_offset_t)m->chn, (vm_size_t)m->chn_size);\n"
        "  memset(m, 0, sizeof *m);\n"
        "}\n"
        "// Maps the arbiter, finds the SDAM's APID and maps its observer (and, when asked, read/write) channels. 0 = ready.\n"
        "static int open_maps(struct reset_maps *m, int want_write) {\n"
        "  const uint64_t mask = boot_reset_page_size() - 1u;\n"
        "  const uint64_t cnfg_off = (uint64_t)SpmiCnfg & mask;\n"
        "  const uint64_t cnfg_base = (uint64_t)SpmiCnfg & ~mask;\n"
        "  memset(m, 0, sizeof *m);\n"
        "  m->find = -1;\n"
        "  m->a.ee = 0;   // qcom,ee = <0>\n"
        "  m->core_size = boot_reset_page_round(SpmiCoreSize);\n"
        "  m->cnfg_size = boot_reset_page_round(cnfg_off + SpmiCnfgSize);\n"
        "  m->core_map = map(SpmiCore, m->core_size);\n"
        "  m->cnfg_map = map(cnfg_base, m->cnfg_size);\n"
        "  if (!m->core_map || !m->cnfg_map) return 1;\n"
        "  m->a.core = m->core_map;\n"
        "  m->a.cnfg = (volatile uint32_t *)((volatile uint8_t *)m->cnfg_map + cnfg_off);\n"
        "  m->find = br_find(&m->a, &m->f);\n"
        "  if (m->find) return 2;\n"
        "  m->obs_size = boot_reset_page_round((uint64_t)BR_OBS_APID_STRIDE * ((uint64_t)m->f.apid + 1));\n"
        "  m->obs = map(SpmiObsrvr, m->obs_size);\n"
        "  if (!m->obs) return 3;\n"
        "  if (want_write) {\n"
        "    m->chn_size = boot_reset_page_round((uint64_t)BR_CHNL_APID_STRIDE * ((uint64_t)m->f.apid + 1));\n"
        "    m->chn = map(SpmiChnls, m->chn_size);\n"
        "    if (!m->chn) return 4;\n"
        "  }\n"
        "  return 0;\n"
        "}",
    ),
]

BOOT_LOG_BOOTLOADER_MARK_REPLS: list[tuple[str, str]] = [
    (
        "static char boot_log_reset_probe_text[240], boot_log_reset_result[120], boot_log_reset_mark[64], boot_log_reset_watchdog[120];",
        "static char boot_log_reset_probe_text[240], boot_log_reset_result[120], boot_log_reset_mark[64];\n"
        "char boot_log_reset_watchdog[120];",
    ),
    (
        "  if (boot_log_reset_probe_text[0]) {\n"
        "    at = put(out, at, cap, \"[reset]\", 8);\n"
        "    at = put(out, at, cap, boot_log_reset_probe_text, sizeof boot_log_reset_probe_text);",
        "  if (boot_log_reset_probe_text[0] || boot_log_reset_watchdog[0]) {\n"
        "    at = put(out, at, cap, \"[reset]\", 8);\n"
        "    if (boot_log_reset_probe_text[0]) at = put(out, at, cap, boot_log_reset_probe_text, sizeof boot_log_reset_probe_text);",
    ),
    (
        "  if ((autoreset || inherited) && &boot_reset_probe &&\n"
        "      boot_reset_probe(boot_log_reset_probe_text, sizeof boot_log_reset_probe_text) == 0) {\n"
        "    if (&boot_reset_mark_bootloader) boot_reset_mark_bootloader(boot_log_reset_mark, sizeof boot_log_reset_mark);\n"
        "    if (&boot_reset_watchdog) boot_reset_watchdog(autoreset ? autoreset + 30 : 0, boot_log_reset_watchdog, sizeof boot_log_reset_watchdog);\n"
        "  }",
        "  /* Only take over an inherited Gunyah EL2 watchdog when boot_reset_probe() succeeds\n"
        "   * AND uefi-watchdog=1 is explicitly requested (SM8475 yudi QHEE has no Gunyah WDT);\n"
        "   * keep SDAM bootloader marking autoreset-only so normal reboots never bounce to Fastboot. */\n"
        "  if ((autoreset || inherited) && &boot_reset_probe &&\n"
        "      boot_reset_probe(boot_log_reset_probe_text, sizeof boot_log_reset_probe_text) == 0) {\n"
        "    if (autoreset && &boot_reset_mark_bootloader) boot_reset_mark_bootloader(boot_log_reset_mark, sizeof boot_log_reset_mark);\n"
        "    if (inherited && &boot_reset_watchdog) {\n"
        "      boot_reset_watchdog(autoreset ? autoreset + 30 : 0, boot_log_reset_watchdog, sizeof boot_log_reset_watchdog);\n"
        "      IOLog(\"[YUDI-WDT] arm autoreset=%u inherited=%u -> %s\\n\", autoreset, inherited, boot_log_reset_watchdog);\n"
        "    }\n"
        "  }",
    ),
]

ADSP_PROBE_16K_REPLS: list[tuple[str, str]] = [
    (
        "bool mapWindow(Window &w, uint64_t base, uint64_t size, IOOptionBits cache = kIOMapInhibitCache) {\n"
        "    IODeviceMemory *memory = IODeviceMemory::withRange(base, size);\n"
        "    w.map = memory ? memory->map(kIOMapAnywhere | cache) : nullptr;\n"
        "    if (memory) memory->release();\n"
        "    w.va = w.map ? reinterpret_cast<volatile uint8_t *>(w.map->getVirtualAddress()) : nullptr;\n"
        "    return w.va != nullptr;\n"
        "}",
        "bool mapWindow(Window &w, uint64_t base, uint64_t size, IOOptionBits cache = kIOMapInhibitCache) {\n"
        "    const uint64_t granule = PAGE_SIZE;\n"
        "    const uint64_t offset = base & (granule - 1u);\n"
        "    const uint64_t span = (size + offset + granule - 1u) & ~(granule - 1u);\n"
        "    IODeviceMemory *memory = IODeviceMemory::withRange(base - offset, span);\n"
        "    w.map = memory ? memory->map(kIOMapAnywhere | cache) : nullptr;\n"
        "    if (memory) memory->release();\n"
        "    w.va = w.map ? reinterpret_cast<volatile uint8_t *>(w.map->getVirtualAddress() + offset) : nullptr;\n"
        "    return w.va != nullptr;\n"
        "}",
    ),
]

DISPLAY_TIMING_16K_REPLS: list[tuple[str, str]] = [
    (
        "    IODeviceMemory *memory = IODeviceMemory::withRange(kMdp, kMdpBytes);\n"
        "    IOMemoryMap *map = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;\n"
        "    if (memory) memory->release();\n"
        "    if (!map) {native_dpu_stats[0] = uint32_t(-1); return;}\n"
        "    volatile uint32_t *mdp = reinterpret_cast<volatile uint32_t *>(map->getVirtualAddress());",
        "    const uint64_t pageMask = uint64_t(PAGE_SIZE) - 1u;\n"
        "    const uint64_t offset = kMdp & pageMask;\n"
        "    const uint64_t span = (kMdpBytes + offset + pageMask) & ~pageMask;\n"
        "    IODeviceMemory *memory = IODeviceMemory::withRange(kMdp - offset, span);\n"
        "    IOMemoryMap *map = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;\n"
        "    if (memory) memory->release();\n"
        "    if (!map) {native_dpu_stats[0] = uint32_t(-1); return;}\n"
        "    volatile uint32_t *mdp = reinterpret_cast<volatile uint32_t *>(map->getVirtualAddress() + offset);",
    ),
]

GPU_DCVS_POLICY_REPLS: list[tuple[str, str]] = [
    ("    SHENG_GPU_TOP = 8u,", "    SHENG_GPU_TOP = 11u,"),
    (
        "static const uint32_t sheng_gpu_mhz[SHENG_GPU_TOP + 1u] SHENG_GPU_RO_CONST = {0u, 220u, 295u, 348u, 401u, 475u, 550u, 615u, 680u};",
        "static const uint32_t sheng_gpu_mhz[SHENG_GPU_TOP + 1u] SHENG_GPU_RO_CONST = {0u, 220u, 317u, 439u, 515u, 580u, 645u, 710u, 765u, 815u, 862u, 900u};",
    ),
    (
        "    if (thermal_level >= 1u) {\n"
        "        cfg.display_wake = false;",
        "    if (thermal_level >= 1u) {\n"
        "        /* Keep explicit SHENG_GPU_DISPLAY_WAKE_ALWAYS active during CPU Moderate/Heavy (level 1-2)\n"
        "         * while GPU die itself is cool (<90 C); still disable at Trapping/Sleeping (level >= 3). */\n"
        "        if (cfg.display_wake_mode != SHENG_GPU_DISPLAY_WAKE_ALWAYS || thermal_level >= 3u) cfg.display_wake = false;",
    ),
]

# SM8475 Adreno 730v3 + 14-inch aluminum chassis thermal/DCVS tuning for UniXNU-sheng@632d260 ThermalPolicy.h:
# - Cap sustained GPU ceiling at OPP 8 (765 MHz, cx-level=0x100 NOM, 12.5% faster than SM8550 680 MHz):
#   capep.dts requires ACD (0x882b5ffd) + CX TURBO_L2 (0x1a0) above OPP 8 (815..900 MHz), and OPP 11 + ACV=8
#   starved DPU VIG0/VIG1 scanout during App Store/Safari 3600x2100 video rendering, whereas OPP 8 is 100% stable!
# - Preserve progressive GPU thermal safety at 88/92/96 C (8 -> 7 -> 6 -> 4) and SLEEPING (4) -> 1 (220 MHz)
# - Lower GPU turbo jump busy threshold 85% -> 70% for snappier 765 MHz boost
# - Uncap A510 E-cluster (d0) framing throttle on 14-inch tablet unless d2 is severely clipped (full 2.02 GHz XPC/app launch)
THERMAL_POLICY_REPLS: list[tuple[str, str]] = [
    (
        "static const uint8_t kTierCap[4] SHENG_THERMAL_RO_CONST = {8u, 7u, 6u, 4u};",
        "static const uint8_t kTierCap[4] SHENG_THERMAL_RO_CONST = {8u, 7u, 6u, 4u};",
    ),
    (
        "if (sum_ns && (sum_busy * 100ull > sum_ns * 85ull || run_ns >= 32000000ull || display_bound)) {",
        "if (sum_ns && (sum_busy * 100ull > sum_ns * 70ull || run_ns >= 32000000ull || display_bound)) {",
    ),
    (
        "    uint32_t cap = 1344000u;\n"
        "    if (d2_severe_clip) cap = 902400u;\n"
        "    else if (d2_clipped || p_lmh_active) cap = 1017600u;",
        "    if (!d2_severe_clip) return non_turbo_max_khz;\n"
        "    uint32_t cap = 1344000u;",
    ),
]

BOOT_DIAG_EXPORT_C = """\
#include <sys/param.h>
#include <sys/systm.h>
#include <sys/errno.h>
#include <sys/kauth.h>
#include <sys/sysctl.h>
#include <IOKit/IOLib.h>
#include <stdint.h>
#include <string.h>
#include "AksDiagExport.h"
#include "NextStart.h"
#include "YudiPanelRefresh.h"

volatile uint32_t boot_diag_files = 0;
volatile uint32_t boot_diag_alloc = 0;
volatile uint32_t boot_diag_skipped = 0;
volatile uint32_t boot_diag_errors = 0;
uint64_t boot_diag_scan(uint64_t budget) { (void)budget; return 0; }
int boot_diag_stream(int (*emit)(const void *, uint32_t, void *), void *ctx) { (void)emit; (void)ctx; return 0; }
void boot_diag_shot_tick(unsigned sec) { (void)sec; }

SYSCTL_DECL(_kern);
SYSCTL_DECL(_hw);
#define YUDI_LOAD32(sym) (&(sym) ? __atomic_load_n(&(sym), __ATOMIC_RELAXED) : 0u)
extern _Bool native_aks_state_enabled(void) __attribute__((weak_import));
extern uint32_t native_aks_lock_state(void) __attribute__((weak_import));
extern int native_aks_per_user_not_found(void) __attribute__((weak_import));
extern volatile uint32_t native_keyevents_stage __attribute__((weak_import));
extern volatile uint32_t native_keyevents_refused_opens __attribute__((weak_import));
extern volatile uint32_t native_aks_opens __attribute__((weak_import));
extern volatile uint32_t native_aks_calls __attribute__((weak_import));
extern volatile uint32_t native_aks_user_calls __attribute__((weak_import));
extern volatile uint32_t native_aks_overflow_calls __attribute__((weak_import));
extern volatile uint32_t native_aks_last_overflow_sel __attribute__((weak_import));
extern volatile uint32_t native_aks_sel_count[SHENG_AKS_DIAG_SELECTORS] __attribute__((weak_import));
extern volatile int32_t native_aks_sel_rc[SHENG_AKS_DIAG_SELECTORS] __attribute__((weak_import));
extern volatile uint32_t native_aks_user_sel_count[SHENG_AKS_DIAG_SELECTORS] __attribute__((weak_import));
extern volatile int32_t native_aks_user_sel_rc[SHENG_AKS_DIAG_SELECTORS] __attribute__((weak_import));
extern volatile uint32_t native_aks_ring_seq __attribute__((weak_import));
extern struct sheng_aks_ring_entry native_aks_ring[SHENG_AKS_DIAG_RING] __attribute__((weak_import));

static int unixnu_aks_diag SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  struct sheng_aks_diag *diag = IOMallocData(sizeof *diag);
  char *text = IOMallocData(SHENG_AKS_DIAG_TEXT);
  int error = ENOMEM;
  if (diag && text) {
    memset(diag, 0, sizeof *diag);
    diag->enabled = &native_aks_state_enabled ? (uint32_t)native_aks_state_enabled() : 0u;
    diag->stage = YUDI_LOAD32(native_keyevents_stage);
    diag->lock_state = &native_aks_lock_state ? native_aks_lock_state() : 0u;
    diag->per_user_not_found = &native_aks_per_user_not_found ? (uint32_t)(native_aks_per_user_not_found() > 0) : 0u;
    diag->opens = YUDI_LOAD32(native_aks_opens);
    diag->refused_opens = YUDI_LOAD32(native_keyevents_refused_opens);
    diag->calls = YUDI_LOAD32(native_aks_calls);
    diag->user_calls = YUDI_LOAD32(native_aks_user_calls);
    diag->overflow_calls = YUDI_LOAD32(native_aks_overflow_calls);
    diag->last_overflow_sel = YUDI_LOAD32(native_aks_last_overflow_sel);
    for (unsigned s = 0; s < SHENG_AKS_DIAG_SELECTORS; ++s) {
      if (&native_aks_sel_count) diag->count[s] = __atomic_load_n(&native_aks_sel_count[s], __ATOMIC_RELAXED);
      if (&native_aks_sel_rc) diag->last_rc[s] = __atomic_load_n(&native_aks_sel_rc[s], __ATOMIC_RELAXED);
      if (&native_aks_user_sel_count) diag->user_count[s] = __atomic_load_n(&native_aks_user_sel_count[s], __ATOMIC_RELAXED);
      if (&native_aks_user_sel_rc) diag->last_user_rc[s] = __atomic_load_n(&native_aks_user_sel_rc[s], __ATOMIC_RELAXED);
    }
    if (&native_aks_ring_seq && &native_aks_ring) {
      diag->ring_seq = __atomic_load_n(&native_aks_ring_seq, __ATOMIC_ACQUIRE);
      for (unsigned i = 0; i < SHENG_AKS_DIAG_RING; ++i) {
        const uint32_t seq = __atomic_load_n(&native_aks_ring[i].seq, __ATOMIC_ACQUIRE);
        struct sheng_aks_ring_entry copy = {
            .pid = __atomic_load_n(&native_aks_ring[i].pid, __ATOMIC_RELAXED),
            .selector = __atomic_load_n(&native_aks_ring[i].selector, __ATOMIC_RELAXED),
            .in_count = __atomic_load_n(&native_aks_ring[i].in_count, __ATOMIC_RELAXED),
            .in0_i32 = __atomic_load_n(&native_aks_ring[i].in0_i32, __ATOMIC_RELAXED),
            .rc = __atomic_load_n(&native_aks_ring[i].rc, __ATOMIC_RELAXED),
        };
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        if (seq && __atomic_load_n(&native_aks_ring[i].seq, __ATOMIC_RELAXED) == seq) {
          copy.seq = seq;
          diag->ring[i] = copy;
        }
      }
    }
    const size_t length = sheng_aks_diag_text(diag, text, SHENG_AKS_DIAG_TEXT);
    error = SYSCTL_OUT(req, text, length);
  }
  if (diag) IOFreeData(diag, sizeof *diag);
  if (text) IOFreeData(text, SHENG_AKS_DIAG_TEXT);
  return error;
}
SYSCTL_PROC(_kern, OID_AUTO, unixnu_aks_diag, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0, unixnu_aks_diag, "A",
            "AppleKeyStoreState selector, per-user handle and recent-call telemetry");

extern uint8_t *volatile boot_log_prev __attribute__((weak_import));
extern volatile uint32_t boot_log_prev_bytes __attribute__((weak_import));
static int unixnu_prev_log SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  if (!&boot_log_prev || !&boot_log_prev_bytes) return ENOENT;
  const uint8_t *blob = __atomic_load_n(&boot_log_prev, __ATOMIC_ACQUIRE);
  if (!blob) return ENOENT;
  return SYSCTL_OUT(req, blob, __atomic_load_n(&boot_log_prev_bytes, __ATOMIC_RELAXED));
}
SYSCTL_PROC(_kern, OID_AUTO, unixnu_prev_log, CTLTYPE_OPAQUE | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0, unixnu_prev_log, "S",
            "Previous run UFS boot/panic log snapshot");

extern volatile int sheng_launchd_view_status __attribute__((weak_import));
extern volatile int sheng_launchd_view_served __attribute__((weak_import));
extern volatile int sheng_launchd_view_labels __attribute__((weak_import));
extern volatile int sheng_launchd_user_files __attribute__((weak_import));
static int unixnu_launchd_lists SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  if (!&sheng_launchd_view_status) return ENOTSUP;
  char text[96];
  const int len = snprintf(text, sizeof(text), "error=%d served=%d labels=%d user_files=%d",
                           sheng_launchd_view_status, sheng_launchd_view_served,
                           sheng_launchd_view_labels, sheng_launchd_user_files);
  return SYSCTL_OUT(req, text, (size_t)len + 1);
}
SYSCTL_PROC(_kern, OID_AUTO, unixnu_launchd_lists, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0, unixnu_launchd_lists, "A",
            "launchd RemovableServices view status and disabled label counts");

extern int sheng_cpufreq_snapshot_text(char *buf, size_t cap) __attribute__((weak_import));
extern volatile uint32_t native_gpu_perf_vote[2] __attribute__((weak_import));
extern volatile uint32_t native_gpu_dcvs[6] __attribute__((weak_import));
extern volatile uint32_t native_adreno_cp_aperture[4] __attribute__((weak_import));
extern volatile uint32_t native_adreno_table_switches[8] __attribute__((weak_import));
extern volatile uint64_t native_adreno_submit_us[8] __attribute__((weak_import));
extern volatile uint64_t native_adreno_fence_wake[8] __attribute__((weak_import));
extern volatile uint32_t native_adreno_wptr_fence[4] __attribute__((weak_import));
extern volatile uint32_t native_gpu_preempt[8] __attribute__((weak_import));
extern volatile int32_t native_thermal_now[8] __attribute__((weak_import));
extern volatile uint32_t native_thermal_info[9] __attribute__((weak_import));
extern volatile uint32_t native_vmm_hide_hits __attribute__((weak_import));
extern volatile int32_t yudi_dpu81_stats[16] __attribute__((weak_import));
extern volatile uint32_t yudi_dpu81_ubwc_diag[10] __attribute__((weak_import));
extern volatile int32_t native_dpu9_ubwc_mode __attribute__((weak_import));
extern _Bool native_dpu_ubwc_ready(void) __attribute__((weak_import));
extern volatile uint32_t native_legacy_panel_off __attribute__((weak_import));
extern volatile uint32_t native_legacy_vsync_eff_hz __attribute__((weak_import));
extern volatile uint32_t yudi_dpu_vblank_refresh_mhz __attribute__((weak_import));
extern volatile uint32_t native_legacy_panel_refresh_mhz __attribute__((weak_import));
extern volatile uint32_t yudi_dpu_timing_refresh_mhz __attribute__((weak_import));
extern volatile uint32_t native_hid_sensor_stats[4] __attribute__((weak_import));
extern volatile int32_t native_backlight_stats[16] __attribute__((weak_import));
extern volatile int32_t native_buttons_stats[10] __attribute__((weak_import));
extern volatile uint32_t yudi_panel_standby_stats[8] __attribute__((weak_import));
extern volatile uint32_t yudi_panel_ulps_stats[4] __attribute__((weak_import));
extern int yudi_screen_wait(uint32_t seen, uint32_t timeout_ms, uint32_t *out_state) __attribute__((weak_import));
extern volatile int32_t sheng_sleep_stats[8] __attribute__((weak_import));
struct yudi_armcpu_sleep_stats_abi {
  uint32_t phase, entries, spurious, last_intid, last_reason, cpu_off_failures;
  uint64_t asleep_ticks;
  uint32_t masked, ticks, unarmed;
};
extern volatile struct yudi_armcpu_sleep_stats_abi armcpu_sleep_stats __attribute__((weak_import));
extern volatile int32_t native_yudi_wifi_stats[16] __attribute__((weak_import));
extern volatile uint32_t yudi_cdc_stats[4] __attribute__((weak_import));
extern volatile uint32_t native_heat_limit_pm[4] __attribute__((weak_import));
extern volatile uint32_t sheng_power_mode __attribute__((weak_import));
extern void sheng_power_policy_set_mode(uint32_t mode, int from_userspace) __attribute__((weak_import));
extern volatile int32_t yudi_charge_limit_pct_cfg __attribute__((weak_import));
extern volatile int32_t yudi_charge_bypass_cfg __attribute__((weak_import));
extern void sheng_battery_set_charge_control(int limit_pct, int bypass) __attribute__((weak_import));
extern int boot_reset_mark_bootloader(char *text, size_t cap) __attribute__((weak_import));
extern volatile int32_t boot_reset_wdt_stats[4] __attribute__((weak_import));
extern char boot_log_reset_watchdog[120] __attribute__((weak_import));
extern size_t yudi_turnip_describe(char *out, size_t cap) __attribute__((weak_import));
extern _Bool yudi_turnip_active(void) __attribute__((weak_import));
extern uint32_t yudi_turnip_submit_count(void) __attribute__((weak_import));

extern volatile int32_t native_video_stats[24] __attribute__((weak_import));
extern volatile uint32_t vt_paravirt_stage __attribute__((weak_import));
extern uint32_t yudi_h264_ok __attribute__((weak_import));
extern uint32_t yudi_h264_err __attribute__((weak_import));
extern uint32_t yudi_h264_sessions __attribute__((weak_import));
extern uint32_t yudi_h264_active __attribute__((weak_import));
extern uint32_t yudi_hevc_ok __attribute__((weak_import));
extern uint32_t yudi_hevc_err __attribute__((weak_import));
extern uint32_t yudi_hevc_sessions __attribute__((weak_import));
extern uint32_t yudi_hevc_active __attribute__((weak_import));
extern uint32_t yudi_vp9_ok __attribute__((weak_import));
extern uint32_t yudi_vp9_err __attribute__((weak_import));
extern uint32_t yudi_vp9_sessions __attribute__((weak_import));
extern uint32_t yudi_vp9_active __attribute__((weak_import));
extern uint32_t yudi_h264_enc_ok __attribute__((weak_import));
extern uint32_t yudi_h264_enc_err __attribute__((weak_import));
extern uint32_t yudi_h264_enc_sessions __attribute__((weak_import));
extern uint32_t yudi_h264_enc_active __attribute__((weak_import));
extern uint32_t yudi_hevc_enc_ok __attribute__((weak_import));
extern uint32_t yudi_hevc_enc_err __attribute__((weak_import));
extern uint32_t yudi_hevc_enc_sessions __attribute__((weak_import));
extern uint32_t yudi_hevc_enc_active __attribute__((weak_import));

/* Probe readiness precedes firmware boot. Count visible pictures returned by
 * Iris for H.264, HEVC and VP9, and expose failures even if VT could not register. */
static int yudi_video_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  char buf[512];
  const volatile int32_t *v = native_video_stats;
  int n = snprintf(buf, sizeof(buf),
      "vpu=%d rc=%d vt=%u h264_ok=%u h264_err=%u h264_sessions=%u h264_active=%u "
      "hevc_ok=%u hevc_err=%u hevc_sessions=%u hevc_active=%u "
      "vp9_ok=%u vp9_err=%u vp9_sessions=%u vp9_active=%u "
      "core=%d last_error=%d recoveries=%d "
      "h264_enc=%u/%u/%u/%u hevc_enc=%u/%u/%u/%u",
      v ? v[0] : 0, v ? v[1] : 0, YUDI_LOAD32(vt_paravirt_stage),
      YUDI_LOAD32(yudi_h264_ok), YUDI_LOAD32(yudi_h264_err),
      YUDI_LOAD32(yudi_h264_sessions), YUDI_LOAD32(yudi_h264_active),
      YUDI_LOAD32(yudi_hevc_ok), YUDI_LOAD32(yudi_hevc_err),
      YUDI_LOAD32(yudi_hevc_sessions), YUDI_LOAD32(yudi_hevc_active),
      YUDI_LOAD32(yudi_vp9_ok), YUDI_LOAD32(yudi_vp9_err),
      YUDI_LOAD32(yudi_vp9_sessions), YUDI_LOAD32(yudi_vp9_active),
      v ? v[5] : 0, v ? v[6] : 0, v ? v[7] : 0,
      YUDI_LOAD32(yudi_h264_enc_ok), YUDI_LOAD32(yudi_h264_enc_err),
      YUDI_LOAD32(yudi_h264_enc_sessions), YUDI_LOAD32(yudi_h264_enc_active),
      YUDI_LOAD32(yudi_hevc_enc_ok), YUDI_LOAD32(yudi_hevc_enc_err),
      YUDI_LOAD32(yudi_hevc_enc_sessions), YUDI_LOAD32(yudi_hevc_enc_active));
  if (n < 0 || (size_t)n >= sizeof(buf)) return EOVERFLOW;
  return SYSCTL_OUT(req, buf, (size_t)n + 1);
}
SYSCTL_PROC(_kern, OID_AUTO, yudi_video, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0,
            yudi_video_sysctl, "A", "Yudi Venus and VideoToolbox status and H.264/HEVC/VP9 decoder output counts");

extern int yudi_fp_status_text(char *out, size_t cap) __attribute__((weak_import));

static int yudi_fingerprint_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  char buf[256];
  int n;
  if (&yudi_fp_status_text) {
    n = yudi_fp_status_text(buf, sizeof(buf));
  } else {
    n = snprintf(buf, sizeof(buf), "sensor=goodix stage=0 powered=0 ta_ready=0 spi=tz-blocked");
  }
  if (n < 0 || (size_t)n >= sizeof(buf)) return EOVERFLOW;
  return SYSCTL_OUT(req, buf, (size_t)n + 1);
}
SYSCTL_PROC(_kern, OID_AUTO, yudi_fingerprint, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0,
            yudi_fingerprint_sysctl, "A", "Yudi Goodix fingerprint REE probe status (fail-closed)");

extern int yudi_camera_status_text(char *out, size_t cap) __attribute__((weak_import));

static int yudi_camera_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  char buf[512];
  int n;
  if (&yudi_camera_status_text) {
    n = yudi_camera_status_text(buf, sizeof(buf));
  } else {
    n = snprintf(buf, sizeof(buf), "enabled=0 stage=0 front=0 rear=0");
  }
  if (n < 0 || (size_t)n >= sizeof(buf)) return EOVERFLOW;
  return SYSCTL_OUT(req, buf, (size_t)n + 1);
}
SYSCTL_PROC(_kern, OID_AUTO, yudi_camera, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0,
            yudi_camera_sysctl, "A", "Yudi Titan 680 camera probe and Virtual UVC status (fail-closed)");

static int unixnu_require_root(const struct sysctl_req *req) {
  if (!req->newptr) return 0;
  return kauth_cred_getuid(kauth_cred_get()) == 0 ? 0 : EPERM;
}

extern int nw_wifi_awdl_diag_text(char *out, size_t cap) __attribute__((weak_import));
extern int nw_wifi_awdl_rxcfg(int set, int val) __attribute__((weak_import));

static int yudi_awdl_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  char buf[640];
  buf[0] = 0;
  if (&nw_wifi_awdl_diag_text) {
    (void)nw_wifi_awdl_diag_text(buf, sizeof(buf));
  } else {
    snprintf(buf, sizeof(buf), "en=0 (unavailable)");
  }
  return SYSCTL_OUT(req, buf, strlen(buf) + 1);
}
SYSCTL_PROC(_kern, OID_AUTO, yudi_awdl, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0,
            yudi_awdl_sysctl, "A", "Yudi WCN6855 software AWDL diagnostic snapshot");

static int yudi_awdl_rxcfg_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(arg1, arg2)
  if (!&nw_wifi_awdl_rxcfg) return ENOTSUP;
  int value = nw_wifi_awdl_rxcfg(0, 0);
  const int error = sysctl_handle_int(oidp, &value, 0, req);
  if (error || !req->newptr) return error;
  const int auth = unixnu_require_root(req);
  if (auth) return auth;
  (void)nw_wifi_awdl_rxcfg(1, value);
  return 0;
}
SYSCTL_PROC(_kern, OID_AUTO, yudi_awdl_rxcfg, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, NULL, 0,
            yudi_awdl_rxcfg_sysctl, "I", "Yudi WCN6855 software AWDL RX filter config");

static int yudi_reboot_fastboot_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  int value = 0;
  const int error = sysctl_handle_int(oidp, &value, 0, req);
  if (error || !req->newptr) return error;
  const int auth = unixnu_require_root(req);
  if (auth) return auth;
  if (value != 1) return EINVAL;
  if (!&boot_reset_mark_bootloader) return ENOTSUP;
  char msg[64] = {};
  const int rc = boot_reset_mark_bootloader(msg, sizeof(msg));
  IOLog("[YUDI-REBOOT] mark bootloader rc=%d (%s)\\n", rc, msg);
  return rc ? EIO : 0;
}
SYSCTL_PROC(_kern, OID_AUTO, yudi_reboot_fastboot, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, NULL, 0,
            yudi_reboot_fastboot_sysctl, "I", "Root-only: arm PMK8350 SDAM48 fastboot cookie so next reboot enters Fastboot");

static int yudi_turnip_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  const size_t cap = 4096;
  char *buf = IOMallocData(cap);
  if (!buf) return ENOMEM;
  size_t len = 0;
  if (&yudi_turnip_describe) {
    len = yudi_turnip_describe(buf, cap);
  }
  if (!len) {
    int n = snprintf(buf, cap, "turnip active=0\\n");
    len = (n > 0 && (size_t)n < cap) ? (size_t)n : 0;
  }
  buf[len < cap ? len : cap - 1] = 0;
  int err = SYSCTL_OUT(req, buf, len + 1);
  IOFreeData(buf, cap);
  return err;
}
SYSCTL_PROC(_kern, OID_AUTO, yudi_turnip, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0,
            yudi_turnip_sysctl, "A", "TurnipMetal Adreno 730 live GpuDevice status and submission latency histograms");

static int unixnu_power_mode_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  int value = &sheng_power_mode ? (int)__atomic_load_n(&sheng_power_mode, __ATOMIC_ACQUIRE) : 0;
  const int error = sysctl_handle_int(oidp, &value, 0, req);
  if (error || !req->newptr) return error;
  const int auth = unixnu_require_root(req);
  if (auth) return auth;
  if (value < 0 || value > 1) return EINVAL;
  if (&sheng_power_policy_set_mode) sheng_power_policy_set_mode((uint32_t)value, 1);
  return 0;
}
SYSCTL_PROC(_kern, OID_AUTO, unixnu_power_mode, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, NULL, 0,
            unixnu_power_mode_sysctl, "I", "macOS Low Power Mode hint for SM8475 CPU/GPU frequency caps (0=normal, 1=low power)");

static int yudi_charge_limit_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  int value = &yudi_charge_limit_pct_cfg ? (int)__atomic_load_n(&yudi_charge_limit_pct_cfg, __ATOMIC_ACQUIRE) : 100;
  const int error = sysctl_handle_int(oidp, &value, 0, req);
  if (error || !req->newptr) return error;
  const int auth = unixnu_require_root(req);
  if (auth) return auth;
  if (value != 0 && value != 100 && (value < 60 || value > 95)) return EINVAL;
  if (!&sheng_battery_set_charge_control) return ENOTSUP;
  const int bp = &yudi_charge_bypass_cfg ? (int)__atomic_load_n(&yudi_charge_bypass_cfg, __ATOMIC_ACQUIRE) : 0;
  sheng_battery_set_charge_control(value == 100 ? 0 : value, bp);
  return 0;
}
SYSCTL_PROC(_kern, OID_AUTO, yudi_charge_limit_pct, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, NULL, 0,
            yudi_charge_limit_sysctl, "I", "Hardware smart charge limit percent (0/100=full, 60..95=cap via XM_PROP_SMART_CHG)");

static int yudi_charge_bypass_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  int value = &yudi_charge_bypass_cfg ? (int)__atomic_load_n(&yudi_charge_bypass_cfg, __ATOMIC_ACQUIRE) : 0;
  const int error = sysctl_handle_int(oidp, &value, 0, req);
  if (error || !req->newptr) return error;
  const int auth = unixnu_require_root(req);
  if (auth) return auth;
  if (value < 0 || value > 1) return EINVAL;
  if (!&sheng_battery_set_charge_control) return ENOTSUP;
  const int lim = &yudi_charge_limit_pct_cfg ? (int)__atomic_load_n(&yudi_charge_limit_pct_cfg, __ATOMIC_ACQUIRE) : 0;
  sheng_battery_set_charge_control(lim == 100 ? 0 : lim, value);
  return 0;
}
SYSCTL_PROC(_kern, OID_AUTO, yudi_charge_bypass, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, NULL, 0,
            yudi_charge_bypass_sysctl, "I", "Immediate AC charge bypass toggle (0=off, 1=hold battery at current SoC)");

SYSCTL_NODE(_kern, OID_AUTO, yudi, CTLFLAG_RW | CTLFLAG_LOCKED, 0, "Xiaomi Pad 6 Max 14 (yudi) power and sleep controls");

static int yudi_screen_wait_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  if (!&yudi_screen_wait) return ENOTSUP;
  uint32_t ask[2] = {~0u, 1u};
  if (req->newptr) {
    if (req->newlen != sizeof(ask)) return EINVAL;
    const int in_err = SYSCTL_IN(req, ask, sizeof(ask));
    if (in_err) return in_err;
  }
  uint32_t state = 0u;
  const int rc = yudi_screen_wait(ask[0], ask[1], &state);
  if (rc) return rc;
  return SYSCTL_OUT(req, &state, sizeof(state));
}
SYSCTL_PROC(_kern_yudi, OID_AUTO, screen_wait, CTLTYPE_OPAQUE | CTLFLAG_RW | CTLFLAG_LOCKED, NULL, 0,
            yudi_screen_wait_sysctl, "I", "Zero-polling block until screen/standby state changes ({seen,timeout_ms} -> state)");

static int yudi_sleep_status_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  char text[192];
  const int32_t stage = &sheng_sleep_stats ? sheng_sleep_stats[0] : 0;
  const int32_t sleeps = &sheng_sleep_stats ? sheng_sleep_stats[1] : 0;
  const int32_t lid_w = &sheng_sleep_stats ? sheng_sleep_stats[2] : 0;
  const int32_t pwr_w = &sheng_sleep_stats ? sheng_sleep_stats[3] : 0;
  const uint32_t phase = &armcpu_sleep_stats ? armcpu_sleep_stats.phase : 0u;
  const uint32_t entries = &armcpu_sleep_stats ? armcpu_sleep_stats.entries : 0u;
  const uint32_t spur = &armcpu_sleep_stats ? armcpu_sleep_stats.spurious : 0u;
  const uint32_t ulps_n = &yudi_panel_ulps_stats ? yudi_panel_ulps_stats[1] : 0u;
  const int len = snprintf(text, sizeof(text),
                           "stage=%d sleeps=%d lid=%d pwr=%d phase=%u entries=%u spurious=%u ulps=%u",
                           stage, sleeps, lid_w, pwr_w, phase, entries, spur, ulps_n);
  return SYSCTL_OUT(req, text, (size_t)len + 1);
}
SYSCTL_PROC(_kern_yudi, OID_AUTO, sleep_status, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0,
            yudi_sleep_status_sysctl, "A", "SM8475 platform s2idle sleep readiness and wake source counters");

extern int boot_reset_next(int target, char *text, size_t cap) __attribute__((weak_import));
extern int boot_reset_next_read(void) __attribute__((weak_import));
extern volatile uint32_t yudi_ufs_boot_layout __attribute__((weak_import));

static const char *yudi_next_start_name(int v) {
  switch (v) {
    case NS_NONE:     return "none";
    case NS_MACOS:    return "macos";
    case NS_ANDROID:  return "android";
    case NS_SETUP:    return "setup";
    case NS_MENU:     return "menu";
    case NS_FASTBOOT: return "fastboot";
    default:          return "unknown";
  }
}

static int yudi_next_start_parse(const char *s) {
  if (!s || !s[0]) return -1;
  if (!strcmp(s, "none") || !strcmp(s, "0")) return NS_NONE;
  if (!strcmp(s, "macos") || !strcmp(s, "1")) return NS_MACOS;
  if (!strcmp(s, "android") || !strcmp(s, "2")) return NS_ANDROID;
  if (!strcmp(s, "setup") || !strcmp(s, "3")) return NS_SETUP;
  if (!strcmp(s, "menu") || !strcmp(s, "4")) return NS_MENU;
  if (!strcmp(s, "fastboot") || !strcmp(s, "5")) return NS_FASTBOOT;
  return -1;
}

static int yudi_next_start_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  char buf[32];
  const int cur = &boot_reset_next_read ? boot_reset_next_read() : NS_NONE;
  snprintf(buf, sizeof(buf), "%s", yudi_next_start_name(cur));
  if (!req->newptr) {
    return SYSCTL_OUT(req, buf, strlen(buf) + 1);
  }
  const int auth = unixnu_require_root(req);
  if (auth) return auth;
  if (req->newlen == 0 || req->newlen >= sizeof(buf)) return EINVAL;
  memset(buf, 0, sizeof(buf));
  const int in_err = SYSCTL_IN(req, buf, req->newlen);
  if (in_err) return in_err;
  buf[sizeof(buf) - 1] = 0;
  size_t n = strlen(buf);
  while (n > 0 && (buf[n - 1] == '\\n' || buf[n - 1] == '\\r' || buf[n - 1] == ' ')) buf[--n] = 0;
  const int target = yudi_next_start_parse(buf);
  if (target < 0) return EINVAL;
  if (!&boot_reset_next) return ENOTSUP;
  char msg[96];
  msg[0] = 0;
  const int rc = boot_reset_next(target, msg, sizeof(msg));
  IOLog("[YUDI-NEXTSTART] set %s (%d) rc=%d (%s)\\n", yudi_next_start_name(target), target, rc, msg);
  return rc ? EIO : 0;
}
SYSCTL_PROC(_kern_yudi, OID_AUTO, next_start, CTLTYPE_STRING | CTLFLAG_RW | CTLFLAG_LOCKED, NULL, 0,
            yudi_next_start_sysctl, "A", "Root-only: set PMK8350 SDAM NextStart target (none|macos|android|setup|menu|fastboot)");

static int yudi_boot_layout_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  const uint32_t lv = &yudi_ufs_boot_layout ? __atomic_load_n(&yudi_ufs_boot_layout, __ATOMIC_ACQUIRE) : 0u;
  const char *label = lv == 2u ? "dualboot" : (lv == 1u ? "single" : "unknown");
  return SYSCTL_OUT(req, label, strlen(label) + 1);
}
SYSCTL_PROC(_kern_yudi, OID_AUTO, boot_layout, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0,
            yudi_boot_layout_sysctl, "A", "Detected UFS root layout (dualboot|single|unknown)");

extern int yudi_audio_set_rotation(uint32_t degrees) __attribute__((weak_import));
extern uint32_t yudi_audio_get_rotation(void) __attribute__((weak_import));

static int yudi_speaker_rotation_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(arg1, arg2)
  if (!&yudi_audio_get_rotation) return ENOTSUP;
  int value = (int)yudi_audio_get_rotation();
  const int error = sysctl_handle_int(oidp, &value, 0, req);
  if (error || !req->newptr) return error;
  const int auth = unixnu_require_root(req);
  if (auth) return auth;
  if (value < 0 || value > 270) return EINVAL;
  if (!&yudi_audio_set_rotation) return ENOTSUP;
  if (yudi_audio_set_rotation((uint32_t)value) != 0) return EINVAL;
  return 0;
}
SYSCTL_PROC(_kern_yudi, OID_AUTO, speaker_rotation, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, NULL, 0,
            yudi_speaker_rotation_sysctl, "I", "CS35L43 8-speaker stereo rotation angle in degrees (0|90|180|270)");

static int unixnu_dpu_ubwc_scanout SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  const _Bool ready = &native_dpu_ubwc_ready && native_dpu_ubwc_ready();
  int value = (ready && &native_dpu9_ubwc_mode)
      ? (int)__atomic_load_n(&native_dpu9_ubwc_mode, __ATOMIC_ACQUIRE)
      : 0;
  const int error = sysctl_handle_int(oidp, &value, 0, req);
  if (error || !req->newptr) return error;
  const int auth = unixnu_require_root(req);
  if (auth) return auth;
  if (value < 0 || value > 2) return EINVAL;
  if (value && !ready) return ENOTSUP;
  if (!&native_dpu9_ubwc_mode) return ENOTSUP;
  __atomic_store_n(&native_dpu9_ubwc_mode, (int32_t)value, __ATOMIC_RELEASE);
  return 0;
}
SYSCTL_PROC(_hw, OID_AUTO, unixnu_dpu_ubwc_scanout, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, NULL, 0,
            unixnu_dpu_ubwc_scanout, "I", "Enable SM8475 DPU 8.1 UBWC 4.0 direct scanout (0=off, 1=apps, 2=all)");

static int yudi_telemetry SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
  const size_t cap = 3072;
  char *buf = IOMallocData(cap);
  if (!buf) return ENOMEM;
  size_t off = 0;
  if (&native_vmm_hide_hits) {
    int n = snprintf(buf + off, cap - off, "vmm_hide_hits=%u\\n",
                     __atomic_load_n(&native_vmm_hide_hits, __ATOMIC_RELAXED));
    if (n > 0 && (size_t)n < cap - off) off += (size_t)n;
  }
  if (&boot_reset_wdt_stats) {
    int n = snprintf(buf + off, cap - off, "wdt st=%d prep=%d en=%d pings=%d text=%s\\n",
                     boot_reset_wdt_stats[0], boot_reset_wdt_stats[1],
                     boot_reset_wdt_stats[2], boot_reset_wdt_stats[3],
                     &boot_log_reset_watchdog ? boot_log_reset_watchdog : "");
    if (n > 0 && (size_t)n < cap - off) off += (size_t)n;
  }
  {
    const uint32_t poff = &native_legacy_panel_off ? __atomic_load_n(&native_legacy_panel_off, __ATOMIC_ACQUIRE) : 0u;
    const int32_t bl = &native_backlight_stats ? native_backlight_stats[2] : -1;
    const int32_t bst = &native_buttons_stats ? native_buttons_stats[0] : -1;
    const int32_t brep = &native_buttons_stats ? native_buttons_stats[2] : 0;
    const int32_t bmask = &native_buttons_stats ? native_buttons_stats[3] : 0;
    const int32_t bwake = &native_buttons_stats ? native_buttons_stats[6] : 0;
    const int32_t bslp = &native_buttons_stats ? native_buttons_stats[9] : 0;
    const uint32_t sst = &yudi_panel_standby_stats ? yudi_panel_standby_stats[0] : 0u;
    const uint32_t sslp = &yudi_panel_standby_stats ? yudi_panel_standby_stats[1] : 0u;
    const uint32_t swk = &yudi_panel_standby_stats ? yudi_panel_standby_stats[2] : 0u;
    const uint32_t sfl = &yudi_panel_standby_stats ? yudi_panel_standby_stats[3] : 0u;
    const uint32_t sclk = &yudi_panel_standby_stats ? yudi_panel_standby_stats[6] : 0u;
    const uint32_t sulps = &yudi_panel_ulps_stats ? yudi_panel_ulps_stats[1] : 0u;
    const uint32_t eff_hz = &native_legacy_vsync_eff_hz ? __atomic_load_n(&native_legacy_vsync_eff_hz, __ATOMIC_RELAXED) : 120u;
    const uint32_t panel_mhz = yudi_resolve_panel_refresh_mhz(
        &yudi_dpu_vblank_refresh_mhz ? __atomic_load_n(&yudi_dpu_vblank_refresh_mhz, __ATOMIC_ACQUIRE) : 0u,
        &native_legacy_panel_refresh_mhz ? __atomic_load_n(&native_legacy_panel_refresh_mhz, __ATOMIC_ACQUIRE) : 0u,
        &yudi_dpu_timing_refresh_mhz ? __atomic_load_n(&yudi_dpu_timing_refresh_mhz, __ATOMIC_ACQUIRE) : 0u);
    const int32_t wst = &native_yudi_wifi_stats ? native_yudi_wifi_stats[0] : -1;
    const int32_t wmsi = &native_yudi_wifi_stats ? native_yudi_wifi_stats[4] : 0;
    const int32_t wps = &native_yudi_wifi_stats ? native_yudi_wifi_stats[10] : 0;
    const uint32_t ccfg = &yudi_cdc_stats ? yudi_cdc_stats[0] : 0u;
    const uint32_t cev = &yudi_cdc_stats ? yudi_cdc_stats[1] : 0u;
    const uint32_t cdtr = &yudi_cdc_stats ? yudi_cdc_stats[2] : 0u;
    const uint32_t clnk = &yudi_cdc_stats ? yudi_cdc_stats[3] : 0u;
    int n = snprintf(buf + off, cap - off,
                     "pm panel_off=%u vsync_hz=%u panel_mhz=%u bl=%d buttons=(st=%d rep=%d mask=0x%x wk=%d slp=%d) standby=(st=%u slp=%u wk=%u fail=%u clk=%u ulps=%u) wifi=(st=%d msi=%d ps=%d) cdc=(cfg=%u ev=%u dtr=0x%x lnk=%u)\\n",
                     poff, eff_hz, panel_mhz, bl, bst, brep, (unsigned)bmask, bwake, bslp, sst, sslp, swk, sfl, sclk, sulps, wst, wmsi, wps, ccfg, cev, cdtr, clnk);
    if (n > 0 && (size_t)n < cap - off) off += (size_t)n;
  }
  if (&native_hid_sensor_stats) {
    int n = snprintf(buf + off, cap - off,
                     "hid_sensors pub=%u temp_ev=%u pwr_ev=%u null_ev=%u\\n",
                     __atomic_load_n(&native_hid_sensor_stats[0], __ATOMIC_ACQUIRE),
                     __atomic_load_n(&native_hid_sensor_stats[1], __ATOMIC_RELAXED),
                     __atomic_load_n(&native_hid_sensor_stats[2], __ATOMIC_RELAXED),
                     __atomic_load_n(&native_hid_sensor_stats[3], __ATOMIC_RELAXED));
    if (n > 0 && (size_t)n < cap - off) off += (size_t)n;
  }
  if (&native_thermal_now && &native_thermal_info) {
    int n = snprintf(buf + off, cap - off,
                     "thermal st=%u samp=%u d0=%d d1=%d d2=%d cpuss=%d gpu=%d other=%d\\n",
                     native_thermal_info[0], native_thermal_info[1],
                     native_thermal_now[0], native_thermal_now[1], native_thermal_now[2],
                     native_thermal_now[3], native_thermal_now[4], native_thermal_now[6]);
    if (n > 0 && (size_t)n < cap - off) off += (size_t)n;
  }
  if (&native_heat_limit_pm) {
    const uint32_t lpm = &sheng_power_mode ? __atomic_load_n(&sheng_power_mode, __ATOMIC_ACQUIRE) : 0u;
    int n = snprintf(buf + off, cap - off,
                     "heat_limit d0=%u d1=%u d2=%u gpu=%u lpm=%u\\n",
                     __atomic_load_n(&native_heat_limit_pm[0], __ATOMIC_ACQUIRE),
                     __atomic_load_n(&native_heat_limit_pm[1], __ATOMIC_ACQUIRE),
                     __atomic_load_n(&native_heat_limit_pm[2], __ATOMIC_ACQUIRE),
                     __atomic_load_n(&native_heat_limit_pm[3], __ATOMIC_ACQUIRE),
                     lpm);
    if (n > 0 && (size_t)n < cap - off) off += (size_t)n;
  }
  if (&native_gpu_perf_vote) {
    static const uint32_t kMHz[12] = {0, 220, 317, 439, 515, 580, 645, 710, 765, 815, 862, 900};
    const uint32_t opp = native_gpu_perf_vote[0];
    const uint32_t dcvs_on = &native_gpu_dcvs ? native_gpu_dcvs[0] : 0u;
    const uint32_t dcvs_lvl = &native_gpu_dcvs ? native_gpu_dcvs[1] : opp;
    const uint32_t dcvs_busy = &native_gpu_dcvs ? native_gpu_dcvs[4] : 0u;
    const uint32_t mhz = (dcvs_lvl < 12u) ? kMHz[dcvs_lvl] : 0u;
    const uint32_t turnip_on = (&yudi_turnip_active && yudi_turnip_active()) ? 1u : 0u;
    const uint32_t turnip_sub = (&yudi_turnip_submit_count && turnip_on) ? yudi_turnip_submit_count() : 0u;
    int n = snprintf(buf + off, cap - off,
                     "gpu opp=%u bw=%u dcvs_on=%u dcvs_lvl=%u mhz=%u busy=%u turnip=%u tsub=%u\\n",
                     opp, native_gpu_perf_vote[1], dcvs_on, dcvs_lvl, mhz, dcvs_busy, turnip_on, turnip_sub);
    if (n > 0 && (size_t)n < cap - off) off += (size_t)n;
  }
  if (&native_adreno_cp_aperture || &native_adreno_table_switches || &native_adreno_submit_us) {
    const uint32_t ap0 = &native_adreno_cp_aperture ? native_adreno_cp_aperture[0] : 0u;
    const uint32_t ap1 = &native_adreno_cp_aperture ? native_adreno_cp_aperture[1] : 0u;
    const uint32_t ap2 = &native_adreno_cp_aperture ? native_adreno_cp_aperture[2] : 0u;
    const uint32_t ap3 = &native_adreno_cp_aperture ? native_adreno_cp_aperture[3] : 0u;
    const uint32_t tsCp = &native_adreno_table_switches ? native_adreno_table_switches[0] : 0u;
    const uint32_t tsCpu = &native_adreno_table_switches ? native_adreno_table_switches[1] : 0u;
    const uint32_t prOn = &native_gpu_preempt ? native_gpu_preempt[0] : 0xffu;
    const uint32_t prIrq = &native_gpu_preempt ? native_gpu_preempt[1] : 0u;
    const uint64_t subN = &native_adreno_submit_us ? native_adreno_submit_us[0] : 0ull;
    const uint64_t subVal = &native_adreno_submit_us ? native_adreno_submit_us[1] : 0ull;
    const uint64_t subWc = &native_adreno_submit_us ? native_adreno_submit_us[2] : 0ull;
    const uint64_t subMnt = &native_adreno_submit_us ? native_adreno_submit_us[3] : 0ull;
    const uint64_t subRng = &native_adreno_submit_us ? native_adreno_submit_us[5] : 0ull;
    const uint64_t subTot = &native_adreno_submit_us ? native_adreno_submit_us[6] : 0ull;
    const uint64_t fwIrq = &native_adreno_fence_wake ? native_adreno_fence_wake[0] : 0ull;
    const uint64_t fwWoke = &native_adreno_fence_wake ? native_adreno_fence_wake[3] : 0ull;
    const uint64_t fwSw = &native_adreno_fence_wake ? native_adreno_fence_wake[7] : 0ull;
    const uint32_t wpWr = &native_adreno_wptr_fence ? native_adreno_wptr_fence[0] : 0u;
    const uint32_t wpDrp = &native_adreno_wptr_fence ? native_adreno_wptr_fence[1] : 0u;
    int n = snprintf(buf + off, cap - off,
                     "gpu_prof ap=(%x,%x,%x,m=%u) ttbr=(cp=%u,cpu=%u) preempt=(on=%x,sw=%u,pass_sw=%llu) sub=(n=%llu,val=%llu,wc=%llu,mnt=%llu,rng=%llu,tot=%llu) wake=(irq=%llu,woke=%llu) wptr=(%u,drop=%u)\\n",
                     ap0, ap1, ap2, ap3, tsCp, tsCpu, prOn, prIrq, (unsigned long long)fwSw,
                     (unsigned long long)subN, (unsigned long long)subVal, (unsigned long long)subWc,
                     (unsigned long long)subMnt, (unsigned long long)subRng, (unsigned long long)subTot,
                     (unsigned long long)fwIrq, (unsigned long long)fwWoke, wpWr, wpDrp);
    if (n > 0 && (size_t)n < cap - off) off += (size_t)n;
  }
  if (&yudi_dpu81_stats && &yudi_dpu81_ubwc_diag) {
    const int32_t mode = &native_dpu9_ubwc_mode ? __atomic_load_n(&native_dpu9_ubwc_mode, __ATOMIC_ACQUIRE) : 0;
    int n = snprintf(buf + off, cap - off,
                     "dpu81 reg=%d pres=%d fast=%d full=%d lat=%d ml=%d ubwc_rdy=%u mode=%d dec=0x%x m144=0x%x c2=%u pr=%u hbb=%u fl=%u err=%u ent=%u\\n",
                     yudi_dpu81_stats[0], yudi_dpu81_stats[1], yudi_dpu81_stats[2],
                     yudi_dpu81_stats[3], yudi_dpu81_stats[4], yudi_dpu81_stats[7],
                     yudi_dpu81_ubwc_diag[0], mode, yudi_dpu81_ubwc_diag[1],
                     yudi_dpu81_ubwc_diag[2], yudi_dpu81_ubwc_diag[3], yudi_dpu81_ubwc_diag[4],
                     yudi_dpu81_ubwc_diag[9], yudi_dpu81_ubwc_diag[5], yudi_dpu81_ubwc_diag[6],
                     yudi_dpu81_ubwc_diag[8]);
    if (n > 0 && (size_t)n < cap - off) off += (size_t)n;
    n = snprintf(buf + off, cap - off,
                 "dpu81_motion cur=%d shared=%d vid=%d vm=%d wake=%d mmio_drop=%d ul=%d\\n",
                 yudi_dpu81_stats[9], yudi_dpu81_stats[10], yudi_dpu81_stats[11],
                 yudi_dpu81_stats[12], yudi_dpu81_stats[13], yudi_dpu81_stats[14],
                 yudi_dpu81_stats[15]);
    if (n > 0 && (size_t)n < cap - off) off += (size_t)n;
  }
  if (&sheng_cpufreq_snapshot_text) {
    int n = sheng_cpufreq_snapshot_text(buf + off, cap - off);
    if (n > 0) {
      size_t used = strlen(buf + off);
      off += used;
    }
  }
  buf[off < cap ? off : cap - 1] = 0;
  int err = SYSCTL_OUT(req, buf, off + 1);
  IOFreeData(buf, cap);
  return err;
}
SYSCTL_PROC(_kern, OID_AUTO, yudi_telemetry, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, NULL, 0, yudi_telemetry, "A",
            "SM8475 live TSENS thermal (CPU/GPU/SoC mC), Adreno 730 DCVS, and EPSS CPU cluster clocks");
"""

DIAG_STUBS_PY = """\
#!/usr/bin/env python3
\"\"\"Provide weak stubs for multi-line weak_import diagnostic counters in BootLog.c.\"\"\"
import argparse, json, subprocess
from pathlib import Path

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", default=".")
    args, _ = ap.parse_known_args()
    out = Path(args.tree).resolve() / "build" / "yudi-diag-stubs"
    out.mkdir(parents=True, exist_ok=True)
    src = out / "YudiDiagStubs.c"
    obj = out / "YudiDiagStubs.o"
    arc = out / "libYudiDiagStubs.a"
    src.write_text(
        "#include <stdint.h>\\n#include <stddef.h>\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void sheng_touch_trace_freeze(void) {}\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void boot_cache_input_capture(void) {}\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) int native_gpu_role_thread(void) { return 0; }\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) int nw_awdl_diag_rxcfg(void) { return 0; }\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) uint64_t *native_legacy_vsync_ring = 0;\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void sheng_thermal_level_probe(void) {}\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void sheng_board_clock_probe(void) {}\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void sheng_wifi_probe(void) {}\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void sheng_adsp_probe(void) {}\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void sheng_battery_probe(void) {}\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void sheng_audio_probe(void) {}\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) int boot_kthread_report_nth(const char *p, unsigned n, char *nm, unsigned ns, char *o, unsigned s) { (void)p;(void)n;(void)nm;(void)ns;(void)o;(void)s; return -1; }\\n"
        "static volatile uint32_t yudi_apps_smmu_held;\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) _Bool sm8550_apps_smmu_lock(void) { return __atomic_exchange_n(&yudi_apps_smmu_held, 1u, __ATOMIC_ACQUIRE) == 0; }\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void sm8550_apps_smmu_unlock(void) { __atomic_store_n(&yudi_apps_smmu_held, 0u, __ATOMIC_RELEASE); }\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) _Bool sm8550_gcc_update32(volatile uint32_t *reg, uint32_t clear, uint32_t set) { *reg = (*reg & ~clear) | set; __asm__ volatile(\\"dsb sy\\" ::: \\"memory\\"); return 1; }\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void sheng_battery_keyboard_attached(int on) { (void)on; }\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) int sheng_devauth_offline_token(const uint8_t *u, const uint8_t *c, uint8_t *t) { (void)u;(void)c;(void)t; return -1; }\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) void sheng_thermal_level_tick(void) {}\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) volatile uint32_t sheng_thermal_pressure_level = 0;\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) unsigned sheng_wifi_tx_room(void) { return 32; }\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) uint64_t cs_native4k_read_ticks = 0;\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) uint64_t cs_native4k_hash_ticks = 0;\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) uint64_t cs_native4k_bytes = 0;\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) unsigned long cs_native4k_ready_blobs = 0;\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) uint64_t cs_native4k_digest_wall[2] = {0, 0};\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) uint64_t cs_native4k_digest_cpu[2] = {0, 0};\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) uint64_t cs_native4k_digest_bytes[2] = {0, 0};\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) uint64_t cs_native4k_chunk_ticks = 0;\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) uint64_t cs_native4k_record_ticks = 0;\\n"
        "__attribute__((weak, visibility(\\"hidden\\"))) unsigned long cs_native4k_chunks_made = 0;\\n",
        encoding="utf-8",
    )
    rc_path = Path(args.tree).resolve() / "build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/startup.o.json"
    if rc_path.is_file():
        rc = json.loads(rc_path.read_text().strip().rstrip(","))
        cmd, cargs, idx = [], rc["arguments"], 0
        while idx < len(cargs):
            val = cargs[idx]
            if val == rc["file"]:
                cmd.append(str(src))
            elif val in ("-o", "-MF", "-MT", "-MJ"):
                if val == "-o":
                    cmd += ["-o", str(obj)]
                idx += 1
            elif val == "-Xclang" and idx + 1 < len(cargs) and cargs[idx + 1].startswith("-W"):
                idx += 1
            elif not val.startswith("-W"):
                cmd.append(val)
            idx += 1
        subprocess.check_call(cmd, cwd=rc["directory"])
    else:
        clang = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--find", "clang"], text=True).strip()
        sdk = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
        subprocess.check_call([clang, "-target", "arm64e-apple-ios27.0", "-mkernel", "-mbranch-protection=bti", "-isysroot", sdk, "-ffreestanding", "-fno-stack-protector", "-Os", "-c", str(src), "-o", str(obj)])
    ar = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--find", "ar"], text=True).strip()
    arc.unlink(missing_ok=True)
    subprocess.check_call([ar, "rcs", str(arc), str(obj)])
    print(f"Built {arc}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
"""

FEEDS_TOML = """\
# xnu-12377 patch base (SM8550 GPU/Wi-Fi stay off on yudi; UFS 0x1d84000 + VROOTB01 + RamBlock enabled).
[[source]]
name = "sm8550"
kind = "soc"
git = "https://github.com/UniXNU/UniXNU-sm8550-common.git"
commit = "2dc650ca76ae38715cd0712e60a44b14fe251745"
"""

BOARD_TOML = """\
schema_version = 2

[board]
name = "yudi"
soc = "SM8475"
kit = "sheng"
soc_source = "sm8550"
os_profile = "macos-27.3-26C5035r"
description = "Xiaomi Pad 6 Max 14 (yudi, SM8475 / CapeP 0x213): XNU 12377.121.6 macOS 27.3 with Adreno 730v3 Metal, SM8475 EPSS CpuFreq (4+3+1), NT36532 Touch, Buttons, Dual KTZ8866 Backlight, QcomDwc3 USB-C, Native Rotation, WCN6855 ath11k Wi-Fi"

[components]
include = ["ArmDTPlatform", "ArmCpu", "XnuPrelink", "ShengUfs", "RamBlock", "GopFramebuffer", "AppleKeyStoreState", "SoftwareAES", "Adreno740", "AdrenoMetal", "VerifiedRoot"]

[userdata]
first_lba = 3413504
last_lba = 61731834
lba_bytes = 4096

[kernel]
defconfig = "yudi_macos27_defconfig"
config_fragments = ["arch:configs/common.config", "os:configs/macos.config"]
patch_series = ["arch:patches/xnu/series", "soc:patches/xnu-12377/series", "os:patches/xnu/series", "device:patches/xnu-12377/series"]
archives = [
  "build-corecrypto-14.py",
  "build-corecrypto-14.py --namespace",
  "component:ArmDTPlatform",
  "component:ArmCpu",
  "build-libpthread-kernel.py",
  "component:ShengUfs",
  "build-sheng-source-storage.py --policy-dir scripts/policies/macos-27.3-26C5035r",
  "component:RamBlock",
  "component:Adreno740",
  "build-yudi-adreno730-kits.py",
  "build-adreno740-accelerator.py",
  "component:SoftwareAES",
  "component:AppleKeyStoreState",
  "build-yudi-legacy-display-27.py",
  "build-yudi-diag-stubs.py"
]

[adt.defaults.u32]
"no-effaceable-storage" = 1
"""

DEFCONFIG_TXT = """\
# Xiaomi Pad 6 Max 14 (yudi) XNU 12377.121.6 macOS 27.3 (26C5035r) defconfig
# Security red line: NO signature/AMFI relaxation; CONFIG_XNU_NATIVE_AES stays unset.
CONFIG_XNU_BUILD_ARCHIVES=y
CONFIG_XNU_CRYPTO_BOOTSTRAP="source"
CONFIG_XNU_DT_PANIC_REGION=y
CONFIG_XNU_ARMVIRT_PLATFORM=n
CONFIG_XNU_EXTRA_LD_ARCHIVES="-Wl,-force_load,{tree}/build/sheng-source-storage/libShengSourceStorage.a -Wl,-force_load,{tree}/build/yudi-diag-stubs/libYudiDiagStubs.a"
CONFIG_XNU_KERNEL_CHAINED_FIXUPS=y
CONFIG_XNU_SOURCE_STORAGE_TABLES="userdata"
CONFIG_XNU_SOURCE_STORAGE=y
CONFIG_XNU_OWNER_ROOT_AUDIT=y
CONFIG_XNU_OWNER_ROOT_TRUST=y
CONFIG_XNU_NATIVE_RAM_BLOCK=y
CONFIG_XNU_OWNER_CACHE_MOUNT=y
CONFIG_XNU_OWNER_CACHE_STARTUP=y
CONFIG_XNU_OWNER_BOOT_MANIFEST=y
CONFIG_XNU_OWNER_DATA_MOUNT=y
CONFIG_XNU_OWNER_UNION_SYSTEMOS=y
CONFIG_XNU_OWNER_DATA_VOLUME_UUID="79157BD4-6A8C-45D6-A0EB-11FEA89BDE46"
CONFIG_XNU_NATIVE_LEGACY_DISPLAY=y
CONFIG_XNU_NATIVE_ADRENO=y
CONFIG_XNU_ARMCPU_NO_PLATFORM_SLEEP=y
"""


DEFCONFIG_16K_TXT = """\
# Xiaomi Pad 6 Max 14 (yudi) XNU 12377.121.6 macOS 27.3 (26C5035r) 16K-page hybrid defconfig
# CPU uses 16 KiB pages (eliminates 4K cs_native4k SHA-256 boot overhead), GPU/SMMU keep 4 KiB pages.
# Security red line: NO signature/AMFI relaxation; CONFIG_XNU_NATIVE_AES stays unset.
CONFIG_XNU_BUILD_ARCHIVES=y
CONFIG_XNU_ARM64_16K_PAGES=y
CONFIG_XNU_NATIVE_CS_HASH_CACHE=n
CONFIG_XNU_CRYPTO_BOOTSTRAP="source"
CONFIG_XNU_DT_PANIC_REGION=y
CONFIG_XNU_ARMVIRT_PLATFORM=n
CONFIG_XNU_EXTRA_LD_ARCHIVES="-Wl,-force_load,{tree}/build/sheng-source-storage/libShengSourceStorage.a -Wl,-force_load,{tree}/build/yudi-diag-stubs/libYudiDiagStubs.a"
CONFIG_XNU_KERNEL_CHAINED_FIXUPS=y
CONFIG_XNU_SOURCE_STORAGE_TABLES="userdata"
CONFIG_XNU_SOURCE_STORAGE=y
CONFIG_XNU_OWNER_ROOT_AUDIT=y
CONFIG_XNU_OWNER_ROOT_TRUST=y
CONFIG_XNU_NATIVE_RAM_BLOCK=y
CONFIG_XNU_OWNER_CACHE_MOUNT=y
CONFIG_XNU_OWNER_CACHE_STARTUP=y
CONFIG_XNU_OWNER_BOOT_MANIFEST=y
CONFIG_XNU_OWNER_DATA_MOUNT=y
CONFIG_XNU_OWNER_UNION_SYSTEMOS=y
CONFIG_XNU_OWNER_DATA_VOLUME_UUID="79157BD4-6A8C-45D6-A0EB-11FEA89BDE46"
CONFIG_XNU_NATIVE_LEGACY_DISPLAY=y
CONFIG_XNU_NATIVE_ADRENO=y
CONFIG_XNU_ARMCPU_NO_PLATFORM_SLEEP=y
"""


BRINGUP_PATCH_REPLS: list[tuple[str, str]] = [
    (
        "@@ -173,8 +180,14 @@ stack_init(void)\n"
        " \t\t    (void *) kernel_stack_size, PAGE_SIZE);\n"
        " \t}\n"
        " \n"
        "-\tstack_addr_mask = roundup_pow2(kernel_stack_size) - 1;\n"
        "+\t/*\n"
        "+\t * Align the whole allocation (two guard pages below the stack, one above) rather than the stack size alone:\n"
        "+\t * with 4 KiB pages the stack then starts at least 8 KiB above an aligned address, so sp & stack_addr_mask\n"
        "+\t * never comes near zero inside a stack (see unixnu_kernel_stack_shift).\n"
        "+\t */\n"
        "+\tstack_addr_mask = roundup_pow2(kernel_stack_size + ptoa(3)) - 1;\n",
        "@@ -173,8 +180,18 @@ stack_init(void)\n"
        " \t\t    (void *) kernel_stack_size, PAGE_SIZE);\n"
        " \t}\n"
        " \n"
        "-\tstack_addr_mask = roundup_pow2(kernel_stack_size) - 1;\n"
        "+#if !__ARM_16K_PG__\n"
        "+\t/*\n"
        "+\t * Align the whole allocation (two guard pages below the stack, one above) rather than the stack size alone:\n"
        "+\t * with 4 KiB pages the stack then starts at least 8 KiB above an aligned address, so sp & stack_addr_mask\n"
        "+\t * never comes near zero inside a stack (see unixnu_kernel_stack_shift).\n"
        "+\t */\n"
        "+\tstack_addr_mask = roundup_pow2(kernel_stack_size + ptoa(3)) - 1;\n"
        "+#else\n"
        "+\tstack_addr_mask = roundup_pow2(kernel_stack_size) - 1;\n"
        "+#endif\n",
    ),
    (
        "@@ -4407,6 +4411,15 @@ native_sandbox_grant(IOService * service)\n"
        " \treturn false;\n"
        " }\n"
        " \n"
        "+/* The kobject filter grant (osfmk/device/iokit_rpc.c native_kobj_map_grant): the native GPU driver's user client only. */\n"
        "+extern \"C\" boolean_t native_adreno_connect_granted(io_object_t obj);\n"
        "+extern \"C\" boolean_t\n"
        "+native_adreno_connect_granted(io_object_t obj)\n"
        "+{\n"
        "+\tIOUserClient * client = OSDynamicCast(IOUserClient, (OSObject *) obj);\n"
        "+\treturn client && 0 == strcmp(client->getMetaClass()->getClassName(), \"AGXDeviceUserClient\");\n"
        "+}\n"
        "+\n"
        " kern_return_t\n"
        " is_io_service_open_extended(\n"
        " \tio_object_t _service,\n"
        "@@ -6925,7 +6938,8 @@ native_mobile_graphics_client_probe(void)\n",
        "@@ -4407,6 +4411,18 @@ native_sandbox_grant(IOService * service)\n"
        " \treturn false;\n"
        " }\n"
        " \n"
        "+/* The kobject filter grant (osfmk/device/iokit_rpc.c native_kobj_map_grant): the native GPU driver's user client only. */\n"
        "+extern \"C\" boolean_t native_adreno_connect_granted(io_object_t obj);\n"
        "+extern \"C\" boolean_t\n"
        "+native_adreno_connect_granted(io_object_t obj)\n"
        "+{\n"
        "+\tIOUserClient * client = OSDynamicCast(IOUserClient, (OSObject *) obj);\n"
        "+\tconst char * cname = client ? client->getMetaClass()->getClassName() : NULL;\n"
        "+\treturn cname && (0 == strcmp(cname, \"AGXDeviceUserClient\") ||\n"
        "+\t    0 == strcmp(cname, \"TurnipDeviceUserClient\") ||\n"
        "+\t    0 == strcmp(cname, \"GpuWindowClient\"));\n"
        "+}\n"
        "+\n"
        " kern_return_t\n"
        " is_io_service_open_extended(\n"
        " \tio_object_t _service,\n"
        "@@ -6925,7 +6941,8 @@ native_mobile_graphics_client_probe(void)\n",
    ),
]


def apply_replacements(path: Path, repls: list[tuple[str, str]], label: str) -> bool:
    """Apply exact 1:1 replacements idempotently; returns True if modified."""
    txt = path.read_text(encoding="utf-8")
    changed = False
    for old, new in repls:
        if new in txt:
            continue
        if old not in txt:
            raise AssertionError(f"{label} ({path}) missing anchor: {old[:120]!r}")
        txt = txt.replace(old, new, 1)
        changed = True
    if changed:
        path.write_text(txt, encoding="utf-8")
    return changed


def patch_gpu_sources(yudi_dev: Path, unixnu_dir: Path | None = None) -> None:
    apply_replacements(yudi_dev / "package" / "GpuPowerBoard.h", GPU_POWER_BOARD_REPLS, "GpuPowerBoard.h")
    apply_replacements(yudi_dev / "package" / "GpuPowerProbe.cpp", GPU_POWER_PROBE_REPLS, "GpuPowerProbe.cpp")
    dcvs_h = yudi_dev / "package" / "GpuDcvsPolicy.h"
    if dcvs_h.is_file():
        apply_replacements(dcvs_h, GPU_DCVS_POLICY_REPLS, "GpuDcvsPolicy.h")
    # Stage 149: Adreno 730 (gen7_0_0) requires SP_NC_MODE_CNTL (0x0000ae02) in the
    # preemption/context-reset pwrup list (`gen7_0_0_pwrup_reglist[]`), not IFPC-only.
    ifpc_h = yudi_dev / "package" / "GpuIfpc.h"
    if ifpc_h.is_file():
        apply_replacements(
            ifpc_h,
            [
                (
                    "#define SHENG_A740_IFPC_REG_COUNT 58u\n"
                    "#define SHENG_A740_PWRUP_REG_COUNT 16u",
                    "#define SHENG_A740_IFPC_REG_COUNT 57u\n"
                    "#define SHENG_A740_PWRUP_REG_COUNT 17u",
                ),
                (
                    "    0x0000b604u, /* TPL1_NC_MODE_CNTL */\n"
                    "    0x0000ae02u, /* SP_NC_MODE_CNTL */\n",
                    "    0x0000b604u, /* TPL1_NC_MODE_CNTL */\n",
                ),
                (
                    "    0x00008e08u,              /* RB_NC_MODE_CNTL */\n",
                    "    0x00008e08u,              /* RB_NC_MODE_CNTL */\n"
                    "    0x0000ae02u,              /* SP_NC_MODE_CNTL (gen7_0_0 A730 preemption restore) */\n",
                ),
            ],
            "GpuIfpc.h",
        )
    therm_pol_h = yudi_dev / "package" / "ThermalPolicy.h"
    if therm_pol_h.is_file():
        apply_replacements(therm_pol_h, THERMAL_POLICY_REPLS, "ThermalPolicy.h")
    if unixnu_dir is not None:
        vm_cpp = unixnu_dir / "drivers" / "Adreno740" / "NativeAdrenoVm.cpp"
        if vm_cpp.is_file():
            apply_replacements(
                vm_cpp,
                [(
                    "static bool coherentMapping(unsigned writeback) {return writeback && native_adreno_io_coherent;}",
                    "static bool maintainAll();\nstatic bool coherentMapping(unsigned writeback) {return writeback && native_adreno_io_coherent && !maintainAll();}",
                )],
                "NativeAdrenoVm.cpp",
            )
        patch_armdt_platform_nvram_options(unixnu_dir)


def patch_armdt_platform_nvram_options(unixnu_dir: Path) -> bool:
    """Exclude /options from IODTPlatformExpert generic nub creation so XNU's
    IONVRAMV3Handler publishes /options (MLB/ROM) without collision.

    CRLF-safe, idempotent, fail-closed on upstream drift, and invalidates cached
    libArmDTPlatform.a archives only on an actual state transition.
    """
    src = unixnu_dir / "drivers" / "ArmDTPlatform" / "ArmDTPlatform.cpp"
    if not src.is_file():
        return False
    raw = src.read_bytes()
    eol = b"\r\n" if b"\r\n" in raw else b"\n"
    norm = raw.decode("utf-8").replace("\r\n", "\n")

    del_pat = re.compile(
        r'const\s+char\s*\*\s*ArmDTPlatform::deleteList\s*\(\s*(?:void)?\s*\)\s*\{\s*return\s+"([^"]*)"\s*;\s*\}'
    )
    del_m = del_pat.search(norm)
    if del_m is None or del_m.group(1) != "()":
        raise RuntimeError(
            f"ArmDTPlatform.cpp ({src}) deleteList() unexpected or missing; refusing to patch"
        )

    excl_pat = re.compile(
        r'(const\s+char\s*\*\s*ArmDTPlatform::excludeList\s*\(\s*(?:void)?\s*\)\s*\{\s*return\s+)"([^"]*)"(\s*;\s*\})'
    )
    excl_m = excl_pat.search(norm)
    if excl_m is None:
        raise RuntimeError(
            f"ArmDTPlatform.cpp ({src}) excludeList() not found; refusing to patch"
        )
    if excl_m.group(2) == "('options')":
        return False
    if excl_m.group(2) != "()":
        raise RuntimeError(
            f"ArmDTPlatform.cpp ({src}) excludeList() drifted to {excl_m.group(2)!r}; refusing to patch"
        )

    updated = (
        norm[: excl_m.start()]
        + excl_m.group(1)
        + "\"('options')\""
        + excl_m.group(3)
        + norm[excl_m.end() :]
    )
    del_after = del_pat.search(updated)
    if del_after is None or del_after.group(1) != "()":
        raise RuntimeError(f"ArmDTPlatform.cpp ({src}) deleteList() invariant violated")

    out_bytes = updated.encode("utf-8")
    if eol == b"\r\n":
        out_bytes = out_bytes.replace(b"\n", b"\r\n")
    src.write_bytes(out_bytes)

    out_dir = unixnu_dir / "out"
    if out_dir.is_dir():
        for arc in list(out_dir.rglob("libArmDTPlatform.a")):
            shutil.rmtree(arc.parent, ignore_errors=True)
    print(f"Patched {src}: ArmDTPlatform::excludeList() -> \"('options')\"")
    return True


def copy_tree_contents(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        target = dst / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)


def stage_device(
    ws_root: Path,
    yudi_lab: Path,
    sheng_dir: Path,
    unixnu_dir: Path,
    linux_ath11k: Path | None,
    build_ath11k: bool = True,
    github_env: Path | None = None,
    page_size: str = "4k",
    turnip_dir: Path | None = None,
) -> Path:
    yudi_dev = ws_root / "yudi-device"
    if yudi_dev.exists():
        shutil.rmtree(yudi_dev)
    for sub in (
        "configs",
        "scripts/policies/macos-27.3-26C5035r",
        "package",
        "patches/xnu-12377",
        "drivers",
        "firmware/novatek",
    ):
        (yudi_dev / sub).mkdir(parents=True, exist_ok=True)

    copy_tree_contents(sheng_dir / "package", yudi_dev / "package")
    copy_tree_contents(sheng_dir / "patches" / "xnu-12377", yudi_dev / "patches" / "xnu-12377")
    (yudi_dev / "patches" / "xnu-12377" / "sheng-wifi-association-event.patch").unlink(missing_ok=True)
    series = yudi_dev / "patches" / "xnu-12377" / "series"
    if series.is_file():
        lines = [ln for ln in series.read_text().splitlines() if "sheng-wifi-association-event.patch" not in ln]
        # Copy yudi's board-level XNU patches (e.g. sheng-launchd-removable-view.patch from UniXNU-sheng#296)
        yudi_xnu_patches = yudi_lab / "patches" / "xnu-12377"
        if yudi_xnu_patches.is_dir():
            for pf in sorted(yudi_xnu_patches.glob("*.patch")):
                shutil.copy2(pf, yudi_dev / "patches" / "xnu-12377" / pf.name)
                if pf.name not in lines:
                    lines.append(pf.name)
        series.write_text("\n".join(lines) + "\n")

    # Backport upstream UniXNU-sheng c04659c8: guard 4K-only stack.c ptoa(3) alignment padding
    # with #if !__ARM_16K_PG__ so 16K kernels keep native 16 KiB kernel_stack_size alignment.
    bringup_patch = yudi_dev / "patches" / "xnu-12377" / "zzzz-sheng-ipados27-bringup.patch"
    if bringup_patch.is_file():
        apply_replacements(bringup_patch, BRINGUP_PATCH_REPLS, "zzzz-sheng-ipados27-bringup.patch")

    cam_sub = sheng_dir / "drivers" / "QcomCamera"
    if not (cam_sub / "include" / "QcomCamPipeline.h").is_file():
        cam_cache = ws_root / ".cache-qcom-camera"
        if not (cam_cache / "include" / "QcomCamPipeline.h").is_file():
            if cam_cache.exists():
                shutil.rmtree(cam_cache)
            subprocess.run(
                ["git", "clone", "https://github.com/UniXNU/QcomCamera.git", str(cam_cache)],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(cam_cache), "checkout", "--force", "e84684dd850a3c9e4bd5dd3c1ed680af861c92af"],
                check=True,
            )
        cam_sub = cam_cache

    # Always prefer the pinned QcomIris cache (3944d59 + verified Linux v7.3.3 iris sources) over
    # UniXNU-sheng@632d260's older vendored drivers/QcomIris (which lacks deps/linux and newer fixes).
    iris_cache = ws_root / ".cache-qcom-iris"
    iris_linux_rel = Path("deps/linux/drivers/media/platform/qcom/iris/iris_vpu_buffer.c")
    if (iris_cache / "include" / "QcomIrisDevice.h").is_file() and (iris_cache / iris_linux_rel).is_file():
        iris_sub = iris_cache
    else:
        iris_sub = sheng_dir / "drivers" / "QcomIris"
        if not ((iris_sub / "include" / "QcomIrisDevice.h").is_file() and (iris_sub / iris_linux_rel).is_file()):
            if not (iris_cache / "include" / "QcomIrisDevice.h").is_file():
                if iris_cache.exists():
                    shutil.rmtree(iris_cache)
                subprocess.run(
                    ["git", "clone", "https://github.com/UniXNU/QcomIris.git", str(iris_cache)],
                    check=True,
                )
                subprocess.run(
                    ["git", "-C", str(iris_cache), "checkout", "--force", "3944d59"],
                    check=True,
                )
            if not (iris_cache / iris_linux_rel).is_file():
                subprocess.run(["python3", str(iris_cache / "tools" / "fetch-sources.py")], check=True)
            iris_sub = iris_cache

    for drv in ("ShengHidInput", "QcomDwc3", "QcaBluetooth"):
        src_drv = sheng_dir / "drivers" / drv
        if src_drv.is_dir():
            shutil.copytree(src_drv, yudi_dev / "drivers" / drv, dirs_exist_ok=True)
    if (cam_sub / "include" / "QcomCamPipeline.h").is_file():
        shutil.copytree(cam_sub, yudi_dev / "drivers" / "QcomCamera", dirs_exist_ok=True)
    if (iris_sub / "include" / "QcomIrisDevice.h").is_file():
        shutil.copytree(iris_sub, yudi_dev / "drivers" / "QcomIris", dirs_exist_ok=True)

    # Stage TurnipMetal kernel core (patched for 16 KiB XNU + TurnipDeviceUserClient + C++17)
    tm_src = turnip_dir if (turnip_dir and (turnip_dir / "kernel" / "GpuDevice.cpp").is_file()) else (ws_root / "TurnipMetal")
    if not ((tm_src / "kernel" / "GpuDevice.cpp").is_file() and (tm_src / "gpu_abi.h").is_file()):
        raise RuntimeError(
            f"Missing TurnipMetal kernel core at {tm_src} (pass --turnip-dir or clone TurnipMetal into {ws_root / 'TurnipMetal'})"
        )
    tm_dst = yudi_dev / "drivers" / "TurnipMetal"
    tm_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(tm_src / "gpu_abi.h", tm_dst / "gpu_abi.h")
    shutil.copytree(tm_src / "kernel", tm_dst / "kernel", dirs_exist_ok=True)
    subprocess.run(
        [sys.executable, str(yudi_lab / "scripts" / "patch_turnipmetal_a730.py"), "--dir", str(tm_dst), "--mode", "kernel"],
        check=True,
    )
    print(f"Staged TurnipMetal kernel core at {tm_dst}")

    pol_src = yudi_lab / "policies" / "macos-27.3-26C5035r"
    if pol_src.is_dir():
        copy_tree_contents(pol_src, yudi_dev / "scripts" / "policies" / "macos-27.3-26C5035r")

    for js in (
        "legacy-display-26C5035r.json",
        "software-aes-26C5035r.json",
        "net-ether-26C5035r.json",
        "hid-device-26C5035r.json",
        "usb-xdci-26C5035r.json",
        "usb-xhci-26C5035r.json",
    ):
        shutil.copy2(sheng_dir / "scripts" / js, yudi_dev / "scripts" / js)
    for cam_sc in ("usb-uvc-26C5035r.json", "hid-event-service-26C5035r.json", "build-qcom-camera.py", "build-sheng-uvc.py"):
        src_sc = (yudi_lab / "scripts" / cam_sc) if (yudi_lab / "scripts" / cam_sc).is_file() else (sheng_dir / "scripts" / cam_sc)
        dst_sc = yudi_dev / "scripts" / cam_sc
        shutil.copy2(src_sc, dst_sc)
        if cam_sc.endswith(".py"):
            dst_sc.chmod(dst_sc.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    pkg_src = yudi_lab / "package"
    for pat in ("Yudi*.c", "Yudi*.cpp", "Yudi*.h"):
        for f in pkg_src.glob(pat):
            shutil.copy2(f, yudi_dev / "package" / f.name)
    for extra in (
        "AksDiagExport.h",
        "BootResetCore.h",
        "NextStart.h",
        "FairPlayIdentity.cpp",
        "FairPlayIdentity.h",
        "BootWatchdogPolicy.c",
        "LaunchdJobLists.h",
        "ShengVirtualUvc.cpp",
        "ShengUvcProto.h",
        "PortRole.h",
        "QcomUcsi.h",
        "ShengDpCore.h",
        "ShengDp.h",
        "ShengDp.cpp",
        "ShengExternalDisplay.cpp",
        "ShengBattmgr.h",
        "ShengBattmgr.c",
        "ShengChargeAuth.h",
        "ShengChargeAuth.c",
        "ShengChargeThermal.h",
        "ShengEthernet.cpp",
        "WifiAwdl.cpp",
        "WifiAwdl.h",
        "WifiAwdlCore.h",
        "WifiAwdlIoucRing.h",
        "WifiLink.h",
        "YudiAwdlAbi.h",
        "ShengScm.h",
        "ShengScm.c",
        "YudiFingerprint.h",
        "YudiFingerprintProbe.cpp",
    ):
        shutil.copy2(pkg_src / extra, yudi_dev / "package" / extra)
    # Drop sheng FPC1020 probe sources so the yudi Goodix path cannot pick them up.
    for stale in ("FingerprintProbe.cpp", "ShengFingerprint.h"):
        stale_path = yudi_dev / "package" / stale
        if stale_path.is_file():
            stale_path.unlink()
    ntid_src = yudi_lab / "drivers" / "NativeTouchID"
    if ntid_src.is_dir():
        shutil.copytree(ntid_src, yudi_dev / "drivers" / "NativeTouchID", dirs_exist_ok=True)

    shutil.copytree(yudi_lab / "drivers" / "YudiAth11k", yudi_dev / "drivers" / "YudiAth11k", dirs_exist_ok=True)

    disp_overlay_src = yudi_lab / "package" / "display"
    if disp_overlay_src.is_dir():
        shutil.copytree(disp_overlay_src, yudi_dev / "package" / "display", dirs_exist_ok=True)

    for sc in ("build-yudi-legacy-display-27.py", "yudi_dpu81_frontend.py", "build-yudi-adreno730-kits.py", "build-yudi-ath11k.py"):
        dst = yudi_dev / "scripts" / sc
        shutil.copy2(yudi_lab / "scripts" / sc, dst)
        dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    shutil.copytree(yudi_lab / "scripts" / "yudi_patches", yudi_dev / "scripts" / "yudi_patches", dirs_exist_ok=True)

    patch_gpu_sources(yudi_dev, unixnu_dir)

    # Upstream 16K page-alignment fixes (UniXNU-sheng main) for BootReset.c, AdspProbe.cpp,
    # and DisplayTimingProbe.cpp so ml_io_unmap and IODeviceMemory::withRange work on both 4K and 16K.
    for rel, repls in (
        ("package/BootReset.c", BOOT_RESET_16K_REPLS),
        ("package/BootLog.c", BOOT_LOG_BOOTLOADER_MARK_REPLS),
        ("package/AdspProbe.cpp", ADSP_PROBE_16K_REPLS),
        ("package/DisplayTimingProbe.cpp", DISPLAY_TIMING_16K_REPLS),
    ):
        p = yudi_dev / rel
        if p.is_file():
            apply_replacements(p, repls, rel)

    # Branding: report WCN6855 (SM8475 ath11k) instead of upstream sheng's WCN7850,
    # gate the 10-second 13-line wifi-net traffic dump behind log-wifi=1, port upstream
    # UniXNU-sheng PR #328 (post APPLE80211_M_SCAN_CACHE_UPDATED=15 after non-empty kScanResult
    # iteration so CoreWiFi delivers CWScanCacheDidUpdateNotification to locationd), and apply
    # Wave 4 Wi-Fi RX/TX throughput optimizations (64-mbuf bulk RX alloc, 128-pkt RX coalescing,
    # 512/64 TX credits, and QCA6490 hardware RX IPv4 TCP/UDP checksum offload).
    for rel, old_s, new_s in (
        ("package/WifiAwdlCore.h", 'static const char kHwVer[] SHENG_AWDL_DC = "WCN7850";', 'static const char kHwVer[] SHENG_AWDL_DC = "WCN6855";'),
        (
            "package/WifiScan.h",
            '#define SHENG_WIFI_CAP_NAMED_SCAN 22u\n'
            '#define SHENG_WIFI_CAP_SCAN_DONE_EVENT 46u\n\n'
            'static inline void sheng_wifi_caps_fill(uint8_t caps[SHENG_WIFI_CAPS_BYTES])\n'
            '{\n'
            '    static const uint8_t has[] = {2, 3, 6, 9, 10, 14, 17, 19, SHENG_WIFI_CAP_NAMED_SCAN, SHENG_WIFI_CAP_SCAN_DONE_EVENT};',
            '#define SHENG_WIFI_CAP_NAMED_SCAN 22u\n'
            '#define SHENG_WIFI_CAP_SCAN_DONE_EVENT 46u\n'
            '#define SHENG_WIFI_CAP_MFP_CAPABLE 48u\n'
            '#define SHENG_WIFI_CAP_MFP_REQUIRED 49u\n'
            '#define SHENG_WIFI_CAP_SAE 75u\n'
            '#define SHENG_WIFI_CAP_SAE_SHA256 76u\n\n'
            'static inline void sheng_wifi_caps_fill(uint8_t caps[SHENG_WIFI_CAPS_BYTES])\n'
            '{\n'
            '    static const uint8_t has[] = {\n'
            '        2, 3, 6, 9, 10, 14, 17, 19, SHENG_WIFI_CAP_NAMED_SCAN, SHENG_WIFI_CAP_SCAN_DONE_EVENT,\n'
            '        SHENG_WIFI_CAP_MFP_CAPABLE, SHENG_WIFI_CAP_MFP_REQUIRED,\n'
            '        SHENG_WIFI_CAP_SAE, SHENG_WIFI_CAP_SAE_SHA256,\n'
            '    };',
        ),
        (
            "package/WifiNet.cpp",
            'if (a.key_length && !((a.key_cipher == 6 && a.key_length == 32) ||\n'
            '                            (a.key_cipher == 10 && a.key_length >= 8 && a.key_length <= 63))) return EINVAL;',
            'if (a.key_length && !((a.key_cipher == 6 && a.key_length == 32) ||\n'
            '                            (a.key_cipher == 10 && a.key_length >= 8 && a.key_length <= 63))) {\n'
            '        log(4, "wifi-net: join rejected unsupported key_cipher=%u key_length=%u", a.key_cipher, a.key_length);\n'
            '        return EINVAL;\n'
            '      }',
        ),
        ("package/WifiNet.cpp", 'type == kDriverVersion ? "nativewifi 1" : "WCN7850";', 'type == kDriverVersion ? "nativewifi 1" : "WCN6855";'),
        (
            "package/WifiNet.cpp",
            'static const uint16_t known[] = { 2412, 2417, 2422, 2427, 2432, 2437, 2442, 2447, 2452, 2457, 2462, 5180, 5200, 5220, 5240, 5745, 5765, 5785, 5805, 5825 };',
            'static const uint16_t known[] = { 2412, 2417, 2422, 2427, 2432, 2437, 2442, 2447, 2452, 2457, 2462, 5180, 5200, 5220, 5240, 5260, 5280, 5300, 5320, 5500, 5520, 5540, 5560, 5580, 5600, 5620, 5640, 5660, 5680, 5700, 5720, 5745, 5765, 5785, 5805, 5825 };',
        ),
        (
            "package/WifiNet.cpp",
            'enum { kEvPowerChanged = 1, kEvSsidChanged = 2, kEvBssidChanged = 3, kEvLinkChanged = 4, kEvAssocDone = 9, kEvScanDone = 10 };',
            'enum { kEvPowerChanged = 1, kEvSsidChanged = 2, kEvBssidChanged = 3, kEvLinkChanged = 4, kEvAssocDone = 9, kEvScanDone = 10, kEvScanCacheUpdated = 15 };',
        ),
        (
            "package/WifiNet.cpp",
            'if (code != kEvScanDone || error) log(6, "wifi-net: event %u bytes %u -> %d", code, static_cast<unsigned>(length), error);',
            'if ((code != kEvScanDone && code != kEvScanCacheUpdated) || error) log(6, "wifi-net: event %u bytes %u -> %d", code, static_cast<unsigned>(length), error);',
        ),
        (
            "package/WifiNet.cpp",
            'if (gScanCursor >= static_cast<unsigned>(count) || nw_wifi_bss_get(static_cast<int>(gScanCursor), &b)) { gScanCursor = 0; return EIO; }   // after the last record',
            'if (gScanCursor >= static_cast<unsigned>(count) || nw_wifi_bss_get(static_cast<int>(gScanCursor), &b)) { const bool hadResults = gScanCursor > 0; gScanCursor = 0; if (hadResults) post_event(kEvScanCacheUpdated, nullptr, 0); return EIO; }   // after the last record',
        ),
        ("package/WifiNet.cpp", 'check_input(); if (second % 10 == 0) log_traffic();', 'check_input(); if (diagnostics && second % 10 == 0) log_traffic();'),
        ("package/WifiNet.cpp", 'if (!mbuf_allocpacket_list(16, MBUF_DONTWAIT, 2048, &chunks, &gRxSpare)) gRxBulkAllocations++;', 'if (!mbuf_allocpacket_list(64, MBUF_DONTWAIT, 2048, &chunks, &gRxSpare)) gRxBulkAllocations++;'),
        ("package/WifiNet.cpp", 'constexpr unsigned kTxLimit = 256, kTxBatch = 32;\nstatic_assert(kTxLimit * 2000 <= 512 * 1024, "frame credits fit the byte limit");', 'constexpr unsigned kTxLimit = 1024, kTxBatch = 64;\nstatic_assert(kTxLimit * 2000 <= 2 * 1024 * 1024, "frame credits fit the byte limit");'),
        (
            "package/WifiNet.cpp",
            'extern "C" unsigned sheng_receive_ethernet_batch(mbuf_t packets);',
            'extern "C" unsigned sheng_receive_ethernet_batch(mbuf_t packets);\n'
            'extern "C" int nw_wifi_take_rx_csum_valid(void) __attribute__((weak_import));\n'
            'extern "C" void sheng_wifi_awdl_radio_power(int on) __attribute__((weak_import));',
        ),
        (
            "package/WifiNet.cpp",
            'nw_wifi_power(gPower); sheng_wifi_wake();',
            'nw_wifi_power(gPower); if (&sheng_wifi_awdl_radio_power) sheng_wifi_awdl_radio_power(gPower ? 1 : 0); sheng_wifi_wake();',
        ),
        (
            "package/WifiNet.cpp",
            '  const uint8_t *frame = static_cast<const uint8_t *>(mbuf_data(m)); const size_t held = mbuf_len(m);\n  note_frame(frame, held, false);',
            '  const uint8_t *frame = static_cast<const uint8_t *>(mbuf_data(m)); const size_t held = mbuf_len(m);\n'
            '  note_frame(frame, held, false);\n'
            '  if (&nw_wifi_take_rx_csum_valid && nw_wifi_take_rx_csum_valid() && held >= 34u) {\n'
            '    const unsigned ethType = (static_cast<unsigned>(frame[12]) << 8) | frame[13];\n'
            '    if (ethType == 0x0800u) {\n'
            '      const uint8_t *ip = frame + 14;\n'
            '      const unsigned ihl = static_cast<unsigned>(ip[0] & 0x0fu) * 4u;\n'
            '      const unsigned frag = (static_cast<unsigned>(ip[6]) << 8) | ip[7];\n'
            '      if ((ip[0] >> 4) == 4u && ihl >= 20u && (frag & 0x3fffu) == 0u && (ip[9] == 6u || ip[9] == 17u) && length >= 14u + ihl + 8u) {\n'
            '        mbuf_set_csum_performed(m, MBUF_CSUM_DID_IP | MBUF_CSUM_IP_GOOD | MBUF_CSUM_DID_DATA | MBUF_CSUM_PSEUDO_HDR, 0xffffu);\n'
            '      }\n'
            '    }\n'
            '  }',
        ),
    ):
        p = yudi_dev / rel
        if p.is_file():
            apply_replacements(p, [(old_s, new_s)], rel)

    (yudi_dev / "package" / "BootDiagExport.c").write_text(BOOT_DIAG_EXPORT_C, encoding="utf-8")
    diag_py = yudi_dev / "scripts" / "build-yudi-diag-stubs.py"
    diag_py.write_text(DIAG_STUBS_PY, encoding="utf-8")
    diag_py.chmod(diag_py.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    (yudi_dev / "feeds.toml").write_text(FEEDS_TOML, encoding="utf-8")
    board_txt = BOARD_TOML
    if page_size == "16k":
        board_txt = board_txt.replace(
            'defconfig = "yudi_macos27_defconfig"',
            'defconfig = "yudi_macos27_16k_defconfig"',
            1,
        )
    (yudi_dev / "board.toml").write_text(board_txt, encoding="utf-8")
    (yudi_dev / "configs" / "yudi_macos27_defconfig").write_text(DEFCONFIG_TXT, encoding="utf-8")
    (yudi_dev / "configs" / "yudi_macos27_16k_defconfig").write_text(DEFCONFIG_16K_TXT, encoding="utf-8")

    if build_ath11k:
        assert linux_ath11k is not None, "--linux-ath11k required when building YudiAth11k"
        ath_out = ws_root / "build-ath11k"
        if ath_out.exists():
            shutil.rmtree(ath_out)
        subprocess.run(
            [
                sys.executable,
                str(yudi_lab / "scripts" / "build-yudi-ath11k.py"),
                "--linux", str(linux_ath11k),
                "--shared", str(sheng_dir / "drivers" / "Ath12kWifi"),
                "--output-dir", str(ath_out),
            ],
            check=True,
        )
        obj = ath_out / "YudiAth11k-linked.o"
        inc = sheng_dir / "drivers" / "Ath12kWifi" / "include"
        dest_inc = yudi_dev / "drivers" / "Ath12kWifi" / "include"
        dest_inc.mkdir(parents=True, exist_ok=True)
        shutil.copy2(inc / "nw_abi.h", dest_inc / "nw_abi.h")
        if github_env is not None:
            with github_env.open("a", encoding="utf-8") as fh:
                fh.write(f"YUDI_ATH11K_OBJ={obj}\n")
                fh.write(f"YUDI_ATH12K_INC={inc}\n")
        print(f"Built YudiAth11k: {obj}")

    print(f"Staged yudi-device cleanly at {yudi_dev}")
    return yudi_dev


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ws-root", type=Path, default=Path.cwd())
    ap.add_argument("--yudi-lab", type=Path, default=None)
    ap.add_argument("--sheng", type=Path, default=None)
    ap.add_argument("--unixnu", type=Path, default=None)
    ap.add_argument("--linux-ath11k", type=Path, default=None)
    ap.add_argument("--turnip-dir", type=Path, default=None)
    ap.add_argument("--skip-ath11k", action="store_true")
    ap.add_argument("--page-size", choices=("4k", "16k"), default="4k")
    args = ap.parse_args()

    ws = args.ws_root.resolve()
    gh_env_str = os.environ.get("GITHUB_ENV")
    stage_device(
        ws_root=ws,
        yudi_lab=(args.yudi_lab or ws / "yudi-port-lab").resolve(),
        sheng_dir=(args.sheng or ws / "UniXNU-sheng").resolve(),
        unixnu_dir=(args.unixnu or ws / "UniXNU").resolve(),
        linux_ath11k=(args.linux_ath11k or ws / "linux-ath11k").resolve() if not args.skip_ath11k else None,
        build_ath11k=not args.skip_ath11k,
        github_env=Path(gh_env_str) if gh_env_str else None,
        page_size=args.page_size,
        turnip_dir=args.turnip_dir.resolve() if args.turnip_dir else None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
