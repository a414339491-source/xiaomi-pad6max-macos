"""SoC-level (SM8475 / yudi) Venus / Iris2 VPU 2.0 clock controller, platform, and VideoToolbox builder.

All register offsets and sequences verified verbatim against Linux mainline:
- drivers/clk/qcom/gcc-sm8450.c (GCC_VIDEO_AHB=0x42004, XO=0x42028, AXI0=0x42018)
- drivers/clk/qcom/videocc-sm8450.c (sm8475_video_cc_pll0_config / pll1_config = Lucid OLE;
  Mvs0cGdscr=0x804c, Mvs0cCbcr=0x8064, Mvs0cDiv=0x806c, Mvs0Gdscr=0x809c, Mvs0Cbcr=0x80b0,
  Mvs0Div=0x80b8, AhbCbcr=0x80e4, XoCbcr=0x8114, SleepCbcr=0x8130; GDSCs poll PWR_ON bit 31
  at gdscr+0x0 rather than SM8550's POLL_CFG_GDSCR at gdscr+0x4)
- drivers/media/platform/qcom/iris/iris_vpu2.c & iris_vpu_common.c:
  * set_hwmode pulses CPU_CS_AHB_BRIDGE_SYNC_RESET (0xa0160: 3 -> 2 -> 0) before MVS0 HW mode
  * power_off_hw disables MVS0 HW mode + clock + GDSC directly without VPU3-only 0x1f000 NOC reset
- Stock yudi capep.dts (qcom,msm-vidc-iris2 @ 0x0aa00000+0xf0000, video_cc @ 0x0aaf0000, SPI 174,
  PAS ID 9, vpu20_4v.mbn, CMD_DB 0x80860000, carveout 0x85700000/7 MiB, Active TCS 4,
  non_secure_cb SID 0x2180/0x400 + non_secure_pixel_cb SID 0x2187/0x400 -> {0x2180, 0x2187, 0x2580, 0x2587})
- VPU 2.0 hardware codecs: H.264 (avc1), HEVC 8/10-bit (hvc1/hev1), VP9 (vp09); AV1 disabled by
  default on VPU 2.0 so macOS VideoToolbox uses AV1DecoderSW.bundle cleanly.
"""
from __future__ import annotations

from pathlib import Path

from . import apply_replacements
from .video_delivery import VTHOST_DELIVERY_REPLS

VIDEO_CC_REPLS = [
    (
        '    GccVideoAhbCbcr = 0x32004, GccVideoXoCbcr = 0x32030, GccVideoAxi0Cbcr = 0x32018,',
        '    GccVideoAhbCbcr = 0x42004, GccVideoXoCbcr = 0x42028, GccVideoAxi0Cbcr = 0x42018,',
    ),
    (
        '    Mvs0cGdscr = 0x804c, Mvs0Gdscr = 0x80a4,\n'
        '    Mvs0cCbcr = 0x8064, Mvs0cDiv = 0x8070,\n'
        '    Mvs0Cbcr = 0x80b8, Mvs0Div = 0x80c4,\n'
        '    AhbCbcr = 0x80f4, XoCbcr = 0x8124, SleepCbcr = 0x8140,',
        '    Mvs0cGdscr = 0x804c, Mvs0Gdscr = 0x809c,\n'
        '    Mvs0cCbcr = 0x8064, Mvs0cDiv = 0x806c,\n'
        '    Mvs0Cbcr = 0x80b0, Mvs0Div = 0x80b8,\n'
        '    AhbCbcr = 0x80e4, XoCbcr = 0x8114, SleepCbcr = 0x8130,',
    ),
    (
        'static const uint32_t mvs0_rates[] = {720000000u, 1014000000u, 1098000000u, 1332000000u, 1600000000u};',
        'static const uint32_t mvs0_rates[] = {576000000u, 720000000u, 1014000000u, 1098000000u, 1332000000u};',
    ),
    # SM8450/SM8475 videocc-sm8450.c: dual-reset AHB2AXI bridge (GCC_VIDEO_AXI0 + MVS0C ARES) on both controller on & off.
    (
        '/* qcom_reset assert/deassert of a CBCR ARES bit with its udelay. */\n'
        'static void ares_pulse(const struct sm8550_video_cc_io *io, enum sm8550_video_cc_window w, uint32_t cbcr, unsigned us)\n'
        '{\n'
        '    update(io, w, cbcr, CBCR_ARES, CBCR_ARES);\n'
        '    io->delay_us(io->context, us);\n'
        '    update(io, w, cbcr, CBCR_ARES, 0);\n'
        '    io->delay_us(io->context, us);\n'
        '}',
        '/* SM8450/SM8475 (iris_vpu2.c / videocc-sm8450.c): assert both GCC_VIDEO_AXI0 and MVS0C ARES, then deassert both. */\n'
        'static void reset_ahb2axi_bridge(const struct sm8550_video_cc_io *io)\n'
        '{\n'
        '    update(io, Sm8550VideoGcc, GccVideoAxi0Cbcr, CBCR_ARES, CBCR_ARES);\n'
        '    io->delay_us(io->context, 1000);\n'
        '    update(io, Sm8550VideoCc, Mvs0cCbcr, CBCR_ARES, CBCR_ARES);\n'
        '    io->delay_us(io->context, 1000);\n'
        '    update(io, Sm8550VideoCc, Mvs0cCbcr, CBCR_ARES, 0);\n'
        '    update(io, Sm8550VideoGcc, GccVideoAxi0Cbcr, CBCR_ARES, 0);\n'
        '    io->delay_us(io->context, 10);\n'
        '}',
    ),
    (
        '    if (!gdsc_on(io, Mvs0cGdscr)) return fail(s, Sm8550VideoStepMvs0cGdsc, rd(io, Sm8550VideoCc, Mvs0cGdscr + GDSC_CFG));\n'
        '    ares_pulse(io, Sm8550VideoGcc, GccVideoAxi0Cbcr, 1000);',
        '    if (!gdsc_on(io, Mvs0cGdscr)) return fail(s, Sm8550VideoStepMvs0cGdsc, rd(io, Sm8550VideoCc, Mvs0cGdscr + GDSC_CFG));\n'
        '    reset_ahb2axi_bridge(io);',
    ),
    (
        '    branch(io, Sm8550VideoCc, Mvs0cCbcr, false, false, false);\n'
        '    branch(io, Sm8550VideoGcc, GccVideoAxi0Cbcr, false, true, true);\n'
        '    rcg_park(io, Mvs0Rcg);',
        '    branch(io, Sm8550VideoCc, Mvs0cCbcr, false, false, false);\n'
        '    branch(io, Sm8550VideoGcc, GccVideoAxi0Cbcr, false, true, true);\n'
        '    reset_ahb2axi_bridge(io);\n'
        '    rcg_park(io, Mvs0Rcg);',
    ),
    # SM8450/SM8475 videocc-sm8450.c GDSCs do NOT set POLL_CFG_GDSCR: poll PWR_ON (bit 31) at gdscr+0x0.
    (
        '/* gdsc_check_status with POLL_CFG_GDSCR */\n'
        'static bool gdsc_poll(const struct sm8550_video_cc_io *io, uint32_t gdscr, bool on)\n'
        '{\n'
        '    const uint32_t bit = on ? GDSC_POWER_UP_COMPLETE : GDSC_POWER_DOWN_COMPLETE;\n'
        '    for (unsigned i = 0; i < GDSC_POLL_US; ++i) {\n'
        '        if (rd(io, Sm8550VideoCc, gdscr + GDSC_CFG) & bit) return true;\n'
        '        io->delay_us(io->context, 1);\n'
        '    }\n'
        '    return (rd(io, Sm8550VideoCc, gdscr + GDSC_CFG) & bit) != 0;\n'
        '}',
        '/* SM8450/SM8475 gdsc_check_status (no POLL_CFG_GDSCR: poll GDSCR bit 31 PWR_ON) */\n'
        'static bool gdsc_poll(const struct sm8550_video_cc_io *io, uint32_t gdscr, bool on)\n'
        '{\n'
        '    for (unsigned i = 0; i < GDSC_POLL_US; ++i) {\n'
        '        const bool pwr_on = (rd(io, Sm8550VideoCc, gdscr) & (1u << 31)) != 0;\n'
        '        if (pwr_on == on) return true;\n'
        '        io->delay_us(io->context, 1);\n'
        '    }\n'
        '    return ((rd(io, Sm8550VideoCc, gdscr) & (1u << 31)) != 0) == on;\n'
        '}',
    ),
    # SM8475: wait for GCC_VIDEO_AHB_CLK / GCC_VIDEO_XO_CLK to un-halt before touching 0x0aaf0000 (VIDEO_CC)
    (
        '    /* gcc-sm8550 probe: qcom_branch_set_clk_en for the critical video branches */\n'
        '    update(io, Sm8550VideoGcc, GccVideoAhbCbcr, CBCR_ENABLE, CBCR_ENABLE);\n'
        '    update(io, Sm8550VideoGcc, GccVideoXoCbcr, CBCR_ENABLE, CBCR_ENABLE);',
        '    /* SM8475 gcc-sm8450: enable and wait for GCC_VIDEO_AHB/XO before touching 0x0aaf0000 */\n'
        '    (void)branch(io, Sm8550VideoGcc, GccVideoAhbCbcr, true, false, false);\n'
        '    (void)branch(io, Sm8550VideoGcc, GccVideoXoCbcr, true, false, false);\n'
        '    io->delay_us(io->context, 10);',
    ),
]

APPS_SMMU_REPLS = [
    # SM8475 (yudi): EL1-writable SMR slots < 120 and EL1-writable translating context banks are 21..27
    # (banks 0..20 and >= 28 are TZ/HYP-protected on CapeP; Wi-Fi uses 21, CDSP uses 22, CDC uses 24).
    (
        '    for (unsigned i = 0; i < slots; ++i) {',
        '    const unsigned el1_slots = slots > 120 ? 120 : slots;\n'
        '    for (unsigned i = 0; i < el1_slots; ++i) {',
    ),
    (
        '    unsigned bank = banks;\n'
        '    for (unsigned i = 1; i < banks; ++i) {\n'
        '        if (used[i]) continue;\n'
        '        d->unused_banks++;\n'
        '        const unsigned cb = (pages + i) * 4096;\n'
        '        if (rd(io, 0x1000 + i * 4) || rd(io, 0x1800 + i * 4) || (rd(io, cb) & 1) || (rd(io, cb + 0x58) & 0xc00001feu)) continue;\n'
        '        bank = i;\n'
        '        break;\n'
        '    }',
        '    unsigned bank = banks;\n'
        '    static const unsigned kEl1Banks[] = {25, 26, 27, 23, 21, 22, 24};\n'
        '    for (unsigned idx = 0; idx < sizeof(kEl1Banks) / sizeof(kEl1Banks[0]); ++idx) {\n'
        '        const unsigned i = kEl1Banks[idx];\n'
        '        if (i >= banks || used[i]) continue;\n'
        '        d->unused_banks++;\n'
        '        const unsigned cb = (pages + i) * 4096;\n'
        '        if (rd(io, 0x1000 + i * 4) || rd(io, 0x1800 + i * 4) || (rd(io, cb) & 1) || (rd(io, cb + 0x58) & 0xc00001feu)) continue;\n'
        '        bank = i;\n'
        '        break;\n'
        '    }',
    ),
]

VIDEO_PROBE_REPLS = [
    (
        'constexpr uint64_t kVpu = QCOM_IRIS_BASE, kRsc = 0x17a20000, kCmdDb = 0x81c60000, kCarveout = 0x9bb00000;',
        'constexpr uint64_t kVpu = QCOM_IRIS_BASE, kRsc = 0x17a20000, kCmdDb = 0x80860000, kCarveout = 0x85700000;',
    ),
    (
        'constexpr unsigned kOwnedTcs = 2;                 // shared with USB and the microphone rail, under the apps SMMU lock',
        'constexpr unsigned kOwnedTcs = 4;                 // SM8475 Active TCS 4 (shared under AppsSmmuLock; TCS 2 is WAKE on CapeP)',
    ),
    (
        'constexpr uint16_t kSids[2] = {0x1940, 0x1947};',
        'constexpr uint16_t kSids[4] = {0x2180, 0x2187, 0x2580, 0x2587};',
    ),
    (
        '        int rc = sm8550_apps_smmu_pick(&io, kSids, 2, &v.domain);',
        '        int rc = sm8550_apps_smmu_pick(&io, kSids, 4, &v.domain);',
    ),
    (
        'const char kFirmware[] = "/private/var/ngpu/firmware/qcom/sm8550/sheng/vpu30_4v.mbn";',
        'const char kFirmware[] = "/private/var/ngpu/firmware/qcom/sm8475/yudi/vpu20_4v.mbn";\n'
        'const char kFirmwareUser[] = "/Users/yudi/.yudi-firmware/qcom/sm8475/yudi/vpu20_4v.mbn";\n'
        'const char kFirmwareModem[] = "modem:vpu20_4v";',
    ),
    # VPU 2.0 (iris_vpu2.c -> iris_vpu_set_hwmode): pulse CPU_CS_AHB_BRIDGE_SYNC_RESET (0xa0160) before MVS0 HW mode
    (
        'int setHwmode(void *) {return sm8550_video_cc_hardware_mode(&v.ccIo, &v.cc, true) ? 0 : -EIO;}',
        'int setHwmode(void *)\n'
        '{\n'
        '    wr(v.vpu, 0xa0160u, 3u);\n'
        '    wr(v.vpu, 0xa0160u, 2u);\n'
        '    wr(v.vpu, 0xa0160u, 0u);\n'
        '    return sm8550_video_cc_hardware_mode(&v.ccIo, &v.cc, true) ? 0 : -EIO;\n'
        '}',
    ),
    # Concise one-shot start() summary log
    (
        '    __atomic_store_n(&v.ready, true, __ATOMIC_RELEASE);\n'
        '    native_video_stats[0] = StReady;\n'
        '    return true;',
        '    __atomic_store_n(&v.ready, true, __ATOMIC_RELEASE);\n'
        '    native_video_stats[0] = StReady;\n'
        '    IOLog("[YUDI-VID] SM8475 Venus/Iris2 VPU 2.0 ready: bank=%u asid=%u oas=%u uc=0x%x\\n", v.domain.bank, v.domain.asid, (unsigned)v.mmu.arena.config.output_bits, v.uc.iova);\n'
        '    return true;',
    ),
    # 3-path firmware lookup: /private/var/ngpu -> /Users/yudi/.yudi-firmware -> modem:vpu20_4v
    (
        'int loadFirmwareImage()\n'
        '{\n'
        '    if (native_gpu_addon_stage < 1) return -EAGAIN;\n'
        '    void *file = nullptr;\n'
        '    uint64_t size = 0;\n'
        '    int rc = sheng_fw_open(kFirmware, &file, &size);\n'
        '    if (rc) return -rc;',
        'static void videoCopyToDevice(volatile uint8_t *dst, const uint8_t *src, size_t n)\n'
        '{\n'
        '    size_t i = 0;\n'
        '    while (i < n && (((uintptr_t)(dst + i)) & 7u)) { dst[i] = src[i]; ++i; }\n'
        '    for (; i + 8u <= n; i += 8u) {\n'
        '        uint64_t w = 0;\n'
        '        memcpy(&w, src + i, 8u);\n'
        '        *reinterpret_cast<volatile uint64_t *>(dst + i) = w;\n'
        '    }\n'
        '    for (; i < n; ++i) dst[i] = src[i];\n'
        '}\n'
        'static void videoZeroDevice(volatile uint8_t *dst, size_t n)\n'
        '{\n'
        '    size_t i = 0;\n'
        '    while (i < n && (((uintptr_t)(dst + i)) & 7u)) { dst[i] = 0; ++i; }\n'
        '    for (; i + 8u <= n; i += 8u) *reinterpret_cast<volatile uint64_t *>(dst + i) = 0;\n'
        '    for (; i < n; ++i) dst[i] = 0;\n'
        '}\n'
        'int loadFirmwareImage()\n'
        '{\n'
        '    void *file = nullptr;\n'
        '    uint64_t size = 0;\n'
        '    int rc = sheng_fw_open(kFirmware, &file, &size);\n'
        '    if (rc) rc = sheng_fw_open(kFirmwareUser, &file, &size);\n'
        '    if (rc) rc = sheng_fw_open(kFirmwareModem, &file, &size);\n'
        '    if (rc) return (native_gpu_addon_stage < 1) ? -EAGAIN : -rc;',
    ),
    # XNU ARM64 kIOMapWriteCombineCache maps as Device-GRE: memcpy/bzero (stp q / dc zva) panics with Alignment Fault!
    (
        '        uint8_t *to = const_cast<uint8_t *>(region.va) + at;\n'
        '        for (uint64_t done = 0; !rc && done < s.file_size;) {\n'
        '            const size_t n = s.file_size - done < kChunk ? (size_t)(s.file_size - done) : kChunk;\n'
        '            if (sheng_fw_read(file, s.file_offset + done, bounce, n)) {rc = -EIO; break;}\n'
        '            memcpy(to + done, bounce, n);\n'
        '            done += n;\n'
        '        }\n'
        '        if (!rc && s.memory_size > s.file_size) bzero(to + s.file_size, (size_t)(s.memory_size - s.file_size));',
        '        volatile uint8_t *to = region.va + at;\n'
        '        for (uint64_t done = 0; !rc && done < s.file_size;) {\n'
        '            const size_t n = s.file_size - done < kChunk ? (size_t)(s.file_size - done) : kChunk;\n'
        '            if (sheng_fw_read(file, s.file_offset + done, bounce, n)) {rc = -EIO; break;}\n'
        '            videoCopyToDevice(to + done, bounce, n);\n'
        '            done += n;\n'
        '        }\n'
        '        if (!rc && s.memory_size > s.file_size) videoZeroDevice(to + s.file_size, (size_t)(s.memory_size - s.file_size));',
    ),
    # Backport cache-clean after bzero in QcomIrisDeviceAllocate and start() (v.uc) so stale zero lines never overwrite VPU DMA
    (
        '    if (const IOReturn wired = memory->prepare(); wired != kIOReturnSuccess) {refused(2, (int)wired); memory->release(); return -ENOMEM;}\n'
        '    bzero(memory->getBytesNoCopy(), (size_t)bytes);\n'
        '    uint32_t iova = 0;',
        '    if (const IOReturn wired = memory->prepare(); wired != kIOReturnSuccess) {refused(2, (int)wired); memory->release(); return -ENOMEM;}\n'
        '    bzero(memory->getBytesNoCopy(), (size_t)bytes);\n'
        '    cleanToPoc(memory->getBytesNoCopy(), (size_t)bytes);\n'
        '    uint32_t iova = 0;',
    ),
    (
        '        if (!memory || memory->prepare() != kIOReturnSuccess) {if (memory) memory->release(); fail(StQueues, -ENOMEM); return false;}\n'
        '        bzero(memory->getBytesNoCopy(), region);\n'
        '        uint32_t iova = 0;',
        '        if (!memory || memory->prepare() != kIOReturnSuccess) {if (memory) memory->release(); fail(StQueues, -ENOMEM); return false;}\n'
        '        bzero(memory->getBytesNoCopy(), region);\n'
        '        cleanToPoc(memory->getBytesNoCopy(), region);\n'
        '        uint32_t iova = 0;',
    ),
    # Dump VPU 2.0 SFR failure text whenever iris: system error fires (even with log-video=0)
    (
        '        IOLog("[video] %s\\n", text);\n'
        '    }\n'
        '}',
        '        IOLog("[video] %s\\n", text);\n'
        '        if (!strcmp(text, "iris: system error") && v.uc.cpu) {\n'
        '            volatile uint8_t *sfrBase = static_cast<volatile uint8_t *>(v.uc.cpu) + QCOM_IRIS_QUEUE_BYTES;\n'
        '            cleanToPoc(sfrBase, 4096);\n'
        '            char sfrMsg[256];\n'
        '            size_t si = 0;\n'
        '            for (; si + 1 < sizeof(sfrMsg); ++si) {\n'
        '                const uint8_t ch = sfrBase[4 + si];\n'
        '                if (!ch) break;\n'
        '                sfrMsg[si] = (ch >= 0x20 && ch < 0x7f) ? static_cast<char>(ch) : \' \';\n'
        '            }\n'
        '            sfrMsg[si] = \'\\0\';\n'
        '            if (si > 0) IOLog("[video-sfr] %s\\n", sfrMsg);\n'
        '        }\n'
        '    }\n'
        '}',
    ),
]

QCOM_IRIS_VPU_H_VPU2_REPLS = [
    (
        '/* iris_vpu_set_preset_registers and iris_vpu_interrupt_init */\n'
        'void qcom_iris_vpu_preset(const struct qcom_iris_vpu_io *);',
        '/* SM8450/SM8475 VPU 2.0: clear CTL_AXI_CLK_HALT | CTL_CLK_HALT in WRAPPER_TZ_CTL_AXI_CLOCK_CONFIG (0xc0014) */\n'
        'void qcom_iris_vpu2_unhalt(const struct qcom_iris_vpu_io *);\n'
        '/* iris_vpu_set_preset_registers and iris_vpu_interrupt_init */\n'
        'void qcom_iris_vpu_preset(const struct qcom_iris_vpu_io *);',
    ),
]

IRIS_VPU_VPU2_REPLS = [
    (
        'void qcom_iris_vpu_preset(const struct qcom_iris_vpu_io *io)',
        'void qcom_iris_vpu2_unhalt(const struct qcom_iris_vpu_io *io)\n'
        '{\n'
        '    wr(io, WRAPPER_TZ_CTL_AXI_CLOCK_CONFIG,\n'
        '       rd(io, WRAPPER_TZ_CTL_AXI_CLOCK_CONFIG) & ~(CTL_AXI_CLK_HALT | CTL_CLK_HALT));\n'
        '    io->delay_us(io->context, 20);\n'
        '}\n'
        '\n'
        'void qcom_iris_vpu_preset(const struct qcom_iris_vpu_io *io)',
    ),
    (
        'void qcom_iris_vpu_power_off_controller(const struct qcom_iris_vpu_io *io)\n'
        '{\n'
        '    wr(io, CPU_CS_X2RPMH, MSK_SIGNAL_FROM_TENSILICA | MSK_CORE_POWER_ON);\n'
        '    wr(io, AON_WRAPPER_MVP_NOC_LPI_CONTROL, REQ_POWER_DOWN_PREP);\n'
        '    if (!poll(io, AON_WRAPPER_MVP_NOC_LPI_STATUS, 1, 1, 200, 2000)) return;\n'
        '    wr(io, WRAPPER_IRIS_CPU_NOC_LPI_CONTROL, REQ_POWER_DOWN_PREP);\n'
        '    if (!poll(io, WRAPPER_IRIS_CPU_NOC_LPI_STATUS, 1, 1, 200, 2000)) return;\n'
        '    wr(io, WRAPPER_DEBUG_BRIDGE_LPI_CONTROL, 0);\n'
        '    if (!poll(io, WRAPPER_DEBUG_BRIDGE_LPI_STATUS, 0xffffffffu, 0, 200, 2000)) return;\n'
        '    wr(io, WRAPPER_TZ_CTL_AXI_CLOCK_CONFIG, CTL_AXI_CLK_HALT | CTL_CLK_HALT);\n'
        '    wr(io, WRAPPER_TZ_QNS4PDXFIFO_RESET, RESET_HIGH);\n'
        '    wr(io, WRAPPER_TZ_QNS4PDXFIFO_RESET, 0);\n'
        '    wr(io, WRAPPER_TZ_CTL_AXI_CLOCK_CONFIG, 0);\n'
        '}',
        'void qcom_iris_vpu_power_off_controller(const struct qcom_iris_vpu_io *io)\n'
        '{\n'
        '    /* SM8450/SM8475 VPU 2.0: run full LPI sequence without early-aborting on poll timeouts,\n'
        '     * pulse DEBUG_BRIDGE_LPI_CONTROL 7 -> 0, and omit NEO-only 0xc0018 QNS4PDXFIFO_RESET. */\n'
        '    wr(io, CPU_CS_X2RPMH, MSK_SIGNAL_FROM_TENSILICA | MSK_CORE_POWER_ON);\n'
        '    wr(io, AON_WRAPPER_MVP_NOC_LPI_CONTROL, REQ_POWER_DOWN_PREP);\n'
        '    (void)poll(io, AON_WRAPPER_MVP_NOC_LPI_STATUS, 1, 1, 200, 2000);\n'
        '    wr(io, WRAPPER_IRIS_CPU_NOC_LPI_CONTROL, REQ_POWER_DOWN_PREP);\n'
        '    (void)poll(io, WRAPPER_IRIS_CPU_NOC_LPI_STATUS, 1, 1, 200, 2000);\n'
        '    wr(io, WRAPPER_DEBUG_BRIDGE_LPI_CONTROL, 7u);\n'
        '    (void)poll(io, WRAPPER_DEBUG_BRIDGE_LPI_STATUS, 7u, 7u, 200, 2000);\n'
        '    wr(io, WRAPPER_DEBUG_BRIDGE_LPI_CONTROL, 0u);\n'
        '    (void)poll(io, WRAPPER_DEBUG_BRIDGE_LPI_STATUS, 0xffffffffu, 0u, 200, 2000);\n'
        '    wr(io, WRAPPER_TZ_CTL_AXI_CLOCK_CONFIG, CTL_AXI_CLK_HALT | CTL_CLK_HALT);\n'
        '    io->delay_us(io->context, 20);\n'
        '    wr(io, WRAPPER_TZ_CTL_AXI_CLOCK_CONFIG, 0u);\n'
        '}',
    ),
]

IRIS_CORE_VPU2_REPLS = [
    # VPU 2.0: unhalt CTL_AXI_CLOCK_CONFIG (0xc0014) right before WRAPPER_PRESET on every power_on()
    (
        '    qcom_iris_vpu_preset(&c->vpu);',
        '    qcom_iris_vpu2_unhalt(&c->vpu);\n'
        '    qcom_iris_vpu_preset(&c->vpu);',
    ),
    # VPU 2.0 (iris_vpu2.c): power_off_hw calls iris_vpu_power_off_hw (no VPU3-only 0x1f000 AON NOC reset)
    (
        '    qcom_iris_vpu3_power_off_hardware(&c->vpu, c->num_vpp_pipe);\n'
        '    c->ops->power_off_hardware(c->ops->context);',
        '    /* SM8475 VPU 2.0 (iris_vpu2.c): power_off_hw skips VPU3-only 0x1f000 AON NOC reset. */\n'
        '    c->ops->power_off_hardware(c->ops->context);',
    ),
]

QCOM_IRIS_SESSION_H_VPU2_REPLS = [
    (
        '    bool color_described;',
        '    bool color_described;\n'
        '    bool enc_speed_first;',
    ),
]

IRIS_SESSION_VPU2_REPLS = [
    # Iris2 receives the COMV buffer itself via CMD_BUFFER. The separate
    # VPU3 count property (0x03000193) is absent from the SM8475 HFI ABI for ALL sessions.
    (
        '    if (type == QcomIrisBufComv && !release) {',
        '    if (false && type == QcomIrisBufComv && !release) {',
    ),
    # SM8475 VPU 2.0 (msm_vidc_set_level): send HFI_LEVEL_NONE (0xffffffffu) when client did not set level.
    (
        '    case SetLevel: {\n'
        '        const enum qcom_iris_cap l = h264(s) ? QcomIrisCapLevelH264 : QcomIrisCapLevelHevc;\n'
        '        return property_u32(s, s->caps[l].hfi_id, port, HFI_PAYLOAD_U32_ENUM, cap_value(s, l));\n'
        '    }',
        '    case SetLevel: {\n'
        '        const enum qcom_iris_cap l = h264(s) ? QcomIrisCapLevelH264 : QcomIrisCapLevelHevc;\n'
        '        return property_u32(s, s->caps[l].hfi_id, port, HFI_PAYLOAD_U32_ENUM,\n'
        '                            client_set(s, l) ? cap_value(s, l) : 0xffffffffu /* HFI_LEVEL_NONE */);\n'
        '    }',
    ),
    # SM8475 vidc/src/msm_vdec.c (oppo-source @ 80bbee035abb): AVC uses the
    # default 8-bit depth. HEVC/VP9 still need the bit-depth PSC property.
    (
        'static const uint32_t dec_in_default[] = {HFI_PROP_BITSTREAM_RESOLUTION, HFI_PROP_CROP_OFFSETS, HFI_PROP_LUMA_CHROMA_BIT_DEPTH,',
        'static const uint32_t dec_in_default[] = {HFI_PROP_BITSTREAM_RESOLUTION, HFI_PROP_CROP_OFFSETS,',
    ),
    # Linear decoder output on Iris2: no VPU3 OPB_ENABLE. Keep the two
    # packed stride words in their original order, but use the VPU2 wire
    # types (U32 for the pixel format, U64 for the pair). Leave encode alone.
    (
        'static const uint32_t dec_out[] = {HFI_PROP_OPB_ENABLE, HFI_PROP_COLOR_FORMAT, HFI_PROP_LINEAR_STRIDE_SCANLINE, HFI_PROP_UBWC_STRIDE_SCANLINE};',
        'static const uint32_t dec_out[] = {HFI_PROP_COLOR_FORMAT, HFI_PROP_LINEAR_STRIDE_SCANLINE, HFI_PROP_BUFFER_HOST_MAX_COUNT};',
    ),
    # The input cap is sent before the settings change. Announce the video
    # output limit separately on RAW at start_output, after the stride.
    (
        '    case HFI_PROP_OPB_ENABLE: return property_u32(s, type, port, HFI_PAYLOAD_U32, 1);   /* NV12 output: split mode */',
        '    case HFI_PROP_BUFFER_HOST_MAX_COUNT: return property_u32(s, type, port, HFI_PAYLOAD_U32, 64u);',
    ),
    (
        'return property_u32(s, type, port, HFI_PAYLOAD_U32_ENUM,\n'
        '                            !s->encoder && s->caps[QcomIrisCapBitDepth].value == BIT_DEPTH_10',
        'return property_u32(s, type, port, s->encoder ? HFI_PAYLOAD_U32_ENUM : HFI_PAYLOAD_U32,\n'
        '                            !s->encoder && s->caps[QcomIrisCapBitDepth].value == BIT_DEPTH_10',
    ),
    (
        '        return property(s, type, port, HFI_PAYLOAD_64_PACKED, payload, 8);\n'
        '    }\n'
        '    case HFI_PROP_UBWC_STRIDE_SCANLINE:',
        '        return property(s, type, port, s->encoder ? HFI_PAYLOAD_64_PACKED : HFI_PAYLOAD_U64, payload, 8);\n'
        '    }\n'
        '    case HFI_PROP_UBWC_STRIDE_SCANLINE:',
    ),
    # SM8475 VPU 2.0 (vpu20_4v.mbn / msm_vdec.c line 1315): HFI_CMD_RESUME takes HFI_PAYLOAD_NONE, NULL, 0
    # (SM8550 VPU 3.0's HFI_PAYLOAD_U32 triggers vCmd_ParseC2Command(1439): Error in HFI_CMD_RESUME on VPU 2.0).
    (
        'static int resume(struct qcom_iris_session *s, bool input, uint32_t what)\n'
        '{\n'
        '    return command(s, HFI_CMD_RESUME, HFI_HOST_FLAGS_RESPONSE_REQUIRED | HFI_HOST_FLAGS_INTR_REQUIRED, port_of(s, input), HFI_PAYLOAD_U32, &what, 4);\n'
        '}',
        'static int resume(struct qcom_iris_session *s, bool input, uint32_t what)\n'
        '{\n'
        '    (void)what;\n'
        '    return command(s, HFI_CMD_RESUME, HFI_HOST_FLAGS_RESPONSE_REQUIRED | HFI_HOST_FLAGS_INTR_REQUIRED, port_of(s, input), HFI_PAYLOAD_NONE, NULL, 0);\n'
        '}',
    ),
    # SM8475 VPU 2.0 (msm_vdec.c line 2358 -> venus_hfi_session_command): HFI_CMD_DRAIN uses RESPONSE_REQUIRED | INTR_REQUIRED
    (
        'int qcom_iris_decoder_drain(struct qcom_iris_session *s)\n'
        '{\n'
        '    if (s->encoder || !input_streaming(s) || (s->sub_state & QcomIrisSubDrain)) return -EINVAL_;\n'
        '    const int r = command(s, HFI_CMD_DRAIN, HFI_HOST_FLAGS_RESPONSE_REQUIRED | HFI_HOST_FLAGS_INTR_REQUIRED | HFI_HOST_FLAGS_NON_DISCARDABLE,\n'
        '                          port_of(s, true), HFI_PAYLOAD_NONE, NULL, 0);\n'
        '    if (!r) change_sub_state(s, 0, QcomIrisSubDrain);\n'
        '    return r;\n'
        '}',
        'int qcom_iris_decoder_drain(struct qcom_iris_session *s)\n'
        '{\n'
        '    if (s->encoder || !input_streaming(s) || (s->sub_state & QcomIrisSubDrain)) return -EINVAL_;\n'
        '    const int r = command(s, HFI_CMD_DRAIN, HFI_HOST_FLAGS_RESPONSE_REQUIRED | HFI_HOST_FLAGS_INTR_REQUIRED,\n'
        '                          port_of(s, true), HFI_PAYLOAD_NONE, NULL, 0);\n'
        '    if (!r) change_sub_state(s, 0, QcomIrisSubDrain);\n'
        '    return r;\n'
        '}',
    ),
    # SM8475 VPU 2.0 (msm_vdec.c line 2385): DRAIN_LAST pauses ONLY INPUT_PORT (BITSTREAM); resuming OUTPUT_PORT (RAW)
    # triggers HFI_SYS_ERROR_FATAL (0x05000003) in vpu20_4v.mbn. Clear OutputPause without sending HFI_CMD_RESUME on RAW.
    (
        '    } else if ((s->sub_state & QcomIrisSubDrain) && (s->sub_state & QcomIrisSubDrainLast)) {\n'
        '        clear = QcomIrisSubDrain | QcomIrisSubDrainLast;\n'
        '        if (s->sub_state & QcomIrisSubInputPause) {r = resume(s, true, HFI_CMD_DRAIN); if (r) return r; clear |= QcomIrisSubInputPause;}\n'
        '        if (s->sub_state & QcomIrisSubOutputPause) {r = resume(s, false, HFI_CMD_DRAIN); if (r) return r; clear |= QcomIrisSubOutputPause;}\n'
        '    } else {',
        '    } else if ((s->sub_state & QcomIrisSubDrain) && (s->sub_state & QcomIrisSubDrainLast)) {\n'
        '        clear = QcomIrisSubDrain | QcomIrisSubDrainLast;\n'
        '        if (s->sub_state & QcomIrisSubInputPause) {r = resume(s, true, HFI_CMD_DRAIN); if (r) return r; clear |= QcomIrisSubInputPause;}\n'
        '        if (s->sub_state & QcomIrisSubOutputPause) {clear |= QcomIrisSubOutputPause;}\n'
        '    } else {',
    ),
    # SM8475 VPU 2.0 (msm_venc.c lines 22-35): INPUT_PORT must NOT send HFI_PROP_CROP_OFFSETS
    # (triggers venc_c2SetProperty(4061): Error in SetProperty HFI_PROP_CROP_OFFSETS in vpu20_4v.mbn).
    (
        'static const uint32_t enc_in[] = {HFI_PROP_COLOR_FORMAT, HFI_PROP_RAW_RESOLUTION, HFI_PROP_CROP_OFFSETS, HFI_PROP_LINEAR_STRIDE_SCANLINE,\n'
        '    HFI_PROP_SIGNAL_COLOR_INFO};',
        'static const uint32_t enc_in[] = {HFI_PROP_COLOR_FORMAT, HFI_PROP_RAW_RESOLUTION, HFI_PROP_LINEAR_STRIDE_SCANLINE,\n'
        '    HFI_PROP_SIGNAL_COLOR_INFO};',
    ),
    # SM8475 VPU 2.0 (msm_venc.c): apply encoder caps per-port so OUT-port caps are set only on start_output
    # (after BITSTREAM_RESOLUTION), and send HFI_PROP_QUALITY_MODE (0x03000148) strictly AFTER enc_output_internal.
    (
        'static int set_properties(struct qcom_iris_session *s, bool input)\n'
        '{\n'
        '    const int r = config_params(s, input);\n'
        '    if (r) return r;\n'
        '    apply_caps(s);\n'
        '    return 0;\n'
        '}',
        'static int set_properties(struct qcom_iris_session *s, bool input)\n'
        '{\n'
        '    const int r = config_params(s, input);\n'
        '    if (r) return r;\n'
        '    if (s->encoder) {\n'
        '        if (input) (void)apply_setter(s, QcomIrisCapInputBufHostMaxCount);\n'
        '        else apply_caps(s);\n'
        '    } else {\n'
        '        apply_caps(s);\n'
        '    }\n'
        '    return 0;\n'
        '}',
    ),
    (
        '/* iris_venc_streamon_output */\n'
        'int qcom_iris_encoder_start_output(struct qcom_iris_session *s)\n'
        '{\n'
        '    if (!s->encoder || (s->state != QcomIrisInit && s->state != QcomIrisInputStreaming)) return -EINVAL_;\n'
        '    int r = set_properties(s, false);\n'
        '    if (!r) r = persist(s, QcomIrisBufArp);\n'
        '    if (!r) r = create_and_queue(s, enc_output_internal, COUNT(enc_output_internal));\n'
        '    if (!r) r = session_start(s, false);',
        'static int set_quality_mode(struct qcom_iris_session *s)\n'
        '{\n'
        '    const uint32_t mbpf = ((s->crop_width + 15u) / 16u) * ((s->crop_height + 15u) / 16u);\n'
        '    uint32_t mode = 2u; /* POWER_SAVE_MODE */\n'
        '    if (!s->enc_speed_first && (!cap_value(s, QcomIrisCapGopSize) || (mbpf <= 8160u && mbpf * s->frame_rate <= 489600u)))\n'
        '        mode = 1u; /* MAX_QUALITY_MODE */\n'
        '    return property_u32(s, 0x03000148u /* HFI_PROP_QUALITY_MODE */, HFI_PORT_BITSTREAM, HFI_PAYLOAD_U32_ENUM, mode);\n'
        '}\n'
        '\n'
        '/* iris_venc_streamon_output */\n'
        'int qcom_iris_encoder_start_output(struct qcom_iris_session *s)\n'
        '{\n'
        '    if (!s->encoder || (s->state != QcomIrisInit && s->state != QcomIrisInputStreaming)) return -EINVAL_;\n'
        '    int r = set_properties(s, false);\n'
        '    if (!r) r = persist(s, QcomIrisBufArp);\n'
        '    if (!r) r = create_and_queue(s, enc_output_internal, COUNT(enc_output_internal));\n'
        '    if (!r) r = set_quality_mode(s);\n'
        '    if (!r) r = session_start(s, false);',
    ),
    # SM8475/SM8550 firmware ends an encoder HFI_CMD_DRAIN with flags == 0 (msm_vidc handle_session_drain accepts either).
    (
        '    case HFI_CMD_DRAIN:\n'
        '        if (!(p->flags & HFI_FW_FLAGS_SUCCESS)) {fail(s, HFI_ERROR_FATAL); break;}',
        '    case HFI_CMD_DRAIN:\n'
        '        if (!s->encoder && !(p->flags & HFI_FW_FLAGS_SUCCESS)) {fail(s, HFI_ERROR_FATAL); break;}',
    ),
    # SM8475 VPU 2.0 (msm_venc.c line 925 -> venus_hfi_session_command): encoder HFI_CMD_DRAIN matches decoder flags
    (
        'int qcom_iris_encoder_drain(struct qcom_iris_session *s)\n'
        '{\n'
        '    if (!s->encoder || !input_streaming(s) || (s->sub_state & QcomIrisSubDrain)) return -EINVAL_;\n'
        '    const int r = command(s, HFI_CMD_DRAIN, HFI_HOST_FLAGS_RESPONSE_REQUIRED | HFI_HOST_FLAGS_INTR_REQUIRED | HFI_HOST_FLAGS_NON_DISCARDABLE,\n'
        '                          port_of(s, true), HFI_PAYLOAD_NONE, NULL, 0);\n'
        '    if (!r) change_sub_state(s, 0, QcomIrisSubDrain);\n'
        '    return r;\n'
        '}',
        'int qcom_iris_encoder_drain(struct qcom_iris_session *s)\n'
        '{\n'
        '    if (!s->encoder || !input_streaming(s) || (s->sub_state & QcomIrisSubDrain)) return -EINVAL_;\n'
        '    const int r = command(s, HFI_CMD_DRAIN, HFI_HOST_FLAGS_RESPONSE_REQUIRED | HFI_HOST_FLAGS_INTR_REQUIRED,\n'
        '                          port_of(s, true), HFI_PAYLOAD_NONE, NULL, 0);\n'
        '    if (!r) change_sub_state(s, 0, QcomIrisSubDrain);\n'
        '    return r;\n'
        '}',
    ),
    # SM8475 Iris2 decode ceiling is 4096x4096 at 60 fps. The SM8550 8K
    # macroblock budget would size bitstream buffers past VPU 2.0.
    (
        '    q.max_mbpf = (8192 * 4352) / 256;',
        '    q.max_mbpf = (4096 * 4096) / 256;',
    ),
    (
        '    s->frame_rate = 30;\n'
        '    s->operating_rate = 30;',
        '    s->frame_rate = encoder ? 30 : 60;\n'
        '    s->operating_rate = encoder ? 30 : 60;',
    ),
]

IRIS_BUFFERS_VPU2_REPLS = [
    (
        '    v->caps.max_frame_width = 8192;   /* platform_inst_cap_sm8550 */\n'
        '    v->caps.max_frame_height = 8192;',
        '    v->caps.max_frame_width = 4096;   /* SM8475 Iris2 / VPU 2.0 */\n'
        '    v->caps.max_frame_height = 4096;',
    ),
    # The +768 persist pad is for vpu30_4v. SM8475 ships vpu20_4v.
    (
        '    if (!q->encoder && q->codec == QcomIrisCodecHevc && type == QcomIrisBufPersist) size = ALIGN(size + NUM_HW_PIC_BUF * 768, DMA_ALIGNMENT);',
        '    /* SM8475 vpu20_4v uses the pinned persist size; the VPU3 768-byte pad is omitted. */',
    ),
    # HEVC encoder bitstream headroom (+25%) to prevent overflow on complex I-frames
    (
        '    if ((!frame_rc || bitrate_mode == V4L2_MPEG_VIDEO_BITRATE_MODE_CQ) && bitstream_size < yuv_size)\n'
        '        bitstream_size = (bitstream_size << 1);\n'
        '    return ALIGN(bitstream_size, 4096);',
        '    if ((!frame_rc || bitrate_mode == V4L2_MPEG_VIDEO_BITRATE_MODE_CQ) && bitstream_size < yuv_size)\n'
        '        bitstream_size = (bitstream_size << 1);\n'
        '    if (inst->codec == V4L2_PIX_FMT_HEVC) bitstream_size += bitstream_size >> 2;\n'
        '    return ALIGN(bitstream_size, 4096);',
    ),
]

# Count hardware callbacks, independently of VT's advertised acceleration
# flag and the shared iris_media_stats (which also counts encoder buffers).
IRIS_MEDIA_VPU2_REPLS = [
    (
        'constexpr uint32_t MinWidth = 96, MinHeight = 96, MaxWidth = 8192, MaxHeight = 4352;   /* platform_inst_cap_sm8550 */',
        'constexpr uint32_t MinWidth = 96, MinHeight = 96, MaxWidth = 4096, MaxHeight = 4096;   /* SM8475 Iris2 */',
    ),
    (
        'extern "C" { extern volatile uint32_t iris_media_stats[14]; }',
        'extern "C" {\n'
        'extern volatile uint32_t iris_media_stats[14];\n'
        'uint32_t yudi_h264_ok, yudi_h264_err, yudi_h264_sessions, yudi_h264_active;\n'
        'uint32_t yudi_hevc_ok, yudi_hevc_err, yudi_hevc_sessions, yudi_hevc_active;\n'
        'uint32_t yudi_vp9_ok, yudi_vp9_err, yudi_vp9_sessions, yudi_vp9_active;\n'
        'uint32_t yudi_h264_enc_ok, yudi_h264_enc_err, yudi_h264_enc_sessions, yudi_h264_enc_active;\n'
        'uint32_t yudi_hevc_enc_ok, yudi_hevc_enc_err, yudi_hevc_enc_sessions, yudi_hevc_enc_active;\n'
        '}',
    ),
    (
        '    iris_media_stats[4] = iris_media_stats[4] + 1;\n'
        '    iris_media_stats[5] = error;\n'
        '    m->failed = true;',
        '    iris_media_stats[4] = iris_media_stats[4] + 1;\n'
        '    iris_media_stats[5] = error;\n'
        '    if (!is->encoder) {\n'
        '        if (is->codec == QcomIrisCodecH264) __atomic_fetch_add(&yudi_h264_err, 1u, __ATOMIC_RELAXED);\n'
        '        else if (is->codec == QcomIrisCodecHevc) __atomic_fetch_add(&yudi_hevc_err, 1u, __ATOMIC_RELAXED);\n'
        '        else if (is->codec == QcomIrisCodecVp9) __atomic_fetch_add(&yudi_vp9_err, 1u, __ATOMIC_RELAXED);\n'
        '    } else {\n'
        '        if (is->codec == QcomIrisCodecH264) __atomic_fetch_add(&yudi_h264_enc_err, 1u, __ATOMIC_RELAXED);\n'
        '        else if (is->codec == QcomIrisCodecHevc) __atomic_fetch_add(&yudi_hevc_enc_err, 1u, __ATOMIC_RELAXED);\n'
        '    }\n'
        '    m->failed = true;',
    ),
    (
        '    if (qcom_iris_session_open(&m->iris)) return Eio;\n'
        '    m->opened = true;',
        '    if (qcom_iris_session_open(&m->iris)) return Eio;\n'
        '    m->opened = true;\n'
        '    if (!m->iris.encoder) {\n'
        '        m->iris.frame_rate = 60;\n'
        '        m->iris.operating_rate = 60;\n'
        '        if (m->iris.codec == QcomIrisCodecH264) {\n'
        '            __atomic_fetch_add(&yudi_h264_active, 1u, __ATOMIC_RELAXED);\n'
        '            __atomic_fetch_add(&yudi_h264_sessions, 1u, __ATOMIC_RELAXED);\n'
        '        } else if (m->iris.codec == QcomIrisCodecHevc) {\n'
        '            __atomic_fetch_add(&yudi_hevc_active, 1u, __ATOMIC_RELAXED);\n'
        '            __atomic_fetch_add(&yudi_hevc_sessions, 1u, __ATOMIC_RELAXED);\n'
        '        } else if (m->iris.codec == QcomIrisCodecVp9) {\n'
        '            __atomic_fetch_add(&yudi_vp9_active, 1u, __ATOMIC_RELAXED);\n'
        '            __atomic_fetch_add(&yudi_vp9_sessions, 1u, __ATOMIC_RELAXED);\n'
        '        }\n'
        '    } else {\n'
        '        if (m->iris.codec == QcomIrisCodecH264) {\n'
        '            __atomic_fetch_add(&yudi_h264_enc_active, 1u, __ATOMIC_RELAXED);\n'
        '            __atomic_fetch_add(&yudi_h264_enc_sessions, 1u, __ATOMIC_RELAXED);\n'
        '        } else if (m->iris.codec == QcomIrisCodecHevc) {\n'
        '            __atomic_fetch_add(&yudi_hevc_enc_active, 1u, __ATOMIC_RELAXED);\n'
        '            __atomic_fetch_add(&yudi_hevc_enc_sessions, 1u, __ATOMIC_RELAXED);\n'
        '        }\n'
        '    }',
    ),
    (
        '        qcom_iris_session_close(&m->iris);\n'
        '        m->opened = false;',
        '        const enum qcom_iris_codec codec = m->iris.codec;\n'
        '        const bool decoder = !m->iris.encoder;\n'
        '        qcom_iris_session_close(&m->iris);\n'
        '        if (decoder && codec == QcomIrisCodecH264) __atomic_fetch_sub(&yudi_h264_active, 1u, __ATOMIC_RELAXED);\n'
        '        else if (decoder && codec == QcomIrisCodecHevc) __atomic_fetch_sub(&yudi_hevc_active, 1u, __ATOMIC_RELAXED);\n'
        '        else if (decoder && codec == QcomIrisCodecVp9) __atomic_fetch_sub(&yudi_vp9_active, 1u, __ATOMIC_RELAXED);\n'
        '        else if (!decoder && codec == QcomIrisCodecH264) __atomic_fetch_sub(&yudi_h264_enc_active, 1u, __ATOMIC_RELAXED);\n'
        '        else if (!decoder && codec == QcomIrisCodecHevc) __atomic_fetch_sub(&yudi_hevc_enc_active, 1u, __ATOMIC_RELAXED);\n'
        '        m->opened = false;',
    ),
    (
        '    const uint32_t dataSize = noshowOnly ? 0 : f->data_size;',
        '    const uint32_t dataSize = noshowOnly ? 0 : f->data_size;\n'
        '    if (!is->encoder) {\n'
        '        uint32_t *ok = nullptr, *err = nullptr;\n'
        '        if (is->codec == QcomIrisCodecH264) { ok = &yudi_h264_ok; err = &yudi_h264_err; }\n'
        '        else if (is->codec == QcomIrisCodecHevc) { ok = &yudi_hevc_ok; err = &yudi_hevc_err; }\n'
        '        else if (is->codec == QcomIrisCodecVp9) { ok = &yudi_vp9_ok; err = &yudi_vp9_err; }\n'
        '        if (ok && err) {\n'
        '            if (f->error) __atomic_fetch_add(err, 1u, __ATOMIC_RELAXED);\n'
        '            else if (dataSize) __atomic_fetch_add(ok, 1u, __ATOMIC_RELAXED);\n'
        '        }\n'
        '    } else {\n'
        '        uint32_t *ok = nullptr, *err = nullptr;\n'
        '        if (is->codec == QcomIrisCodecH264) { ok = &yudi_h264_enc_ok; err = &yudi_h264_enc_err; }\n'
        '        else if (is->codec == QcomIrisCodecHevc) { ok = &yudi_hevc_enc_ok; err = &yudi_hevc_enc_err; }\n'
        '        if (ok && err) {\n'
        '            if (f->error) __atomic_fetch_add(err, 1u, __ATOMIC_RELAXED);\n'
        '            else if (dataSize) __atomic_fetch_add(ok, 1u, __ATOMIC_RELAXED);\n'
        '        }\n'
        '    }',
    ),
    (
        '    if (control[0] == CidForceKeyFrame) return qcom_iris_encoder_request_sync_frame(&m->iris) ? Eio : 0;',
        '    if (control[0] == CidForceKeyFrame) return qcom_iris_encoder_request_sync_frame(&m->iris) ? Eio : 0;\n'
        '    if (control[0] == 0x08000001u /* IrisCidSpeedOverQuality */) { m->iris.enc_speed_first = control[1] != 0; return 0; }',
    ),
    (
        '    else if (f->pixelformat == FourccAv1) m->codec = QcomIrisCodecAv1;\n'
        '    else return Einval;',
        '    else if (f->pixelformat == FourccAv1) return Einval; /* SM8475 Iris2 has no AV1 decoder */\n'
        '    else return Einval;',
    ),
    (
        '    if (sizes[1] != FourccH264 && sizes[1] != FourccHevc && sizes[1] != FourccVp9 && sizes[1] != FourccAv1) return Einval;',
        '    if (sizes[1] != FourccH264 && sizes[1] != FourccHevc && sizes[1] != FourccVp9) return Einval;',
    ),
]

VTHOST_VPU2_REPLS = [
    # SM8475 VPU 2.0 supports H.264, HEVC 8/10-bit, and VP9 in hardware; AV1 is VPU 3.0+ only.
    (
        'bool av1Offered() {\n'
        '    static int offered = -1;\n'
        '    if (offered < 0) {\n'
        '        int value = 1;\n'
        '        PE_parse_boot_argn("vt-av1", &value, sizeof value);\n'
        '        offered = value != 0;\n'
        '    }\n'
        '    return offered != 0;\n'
        '}',
        'bool av1Offered() {\n'
        '    static int offered = -1;\n'
        '    if (offered < 0) {\n'
        '        int value = 0; /* SM8475 VPU 2.0 has no hardware AV1 decoder (override with vt-av1=1) */\n'
        '        PE_parse_boot_argn("vt-av1", &value, sizeof value);\n'
        '        offered = value != 0;\n'
        '    }\n'
        '    return offered != 0;\n'
        '}',
    ),
    # 4K60 HEVC/VP9 DPB needs more in-flight pictures than the SM8550
    # memory-saving default of 6. 12 stays inside MaxCaptureBuffers=32.
    (
        'constexpr unsigned CaptureInFlight = 6;',
        'constexpr unsigned CaptureInFlight = 12; /* SM8475 4K60 DPB */',
    ),
]

# Yudi VideoToolbox low-latency encoder properties, IOSurface lookup/prepare fixes, & #820 non-blocking dinv/einv retirement.
VTHOST_YUDI_REPLS = [
    # 0. Harden processSurfaceClient (exclude s->surfaces, skip inactive clients, copyProperty+release) & lookupRefused + ~0ULL base guard
    (
        'IOUserClient *processSurfaceClient(int pid) {\n'
        '    IOService *root = surfaceRoot();\n'
        '    OSIterator *clients = root ? root->getClientIterator() : nullptr;\n'
        '    if (!clients) return nullptr;\n'
        '    char prefix[24];\n'
        '    snprintf(prefix, sizeof prefix, "pid %d,", pid);\n'
        '    IOUserClient *found = nullptr;\n'
        '    while (OSObject *object = clients->getNextObject()) {\n'
        '        IOUserClient *client = OSDynamicCast(IOUserClient, object);\n'
        '        OSString *creator = client ? OSDynamicCast(OSString, client->getProperty(kIOUserClientCreatorKey)) : nullptr;\n'
        '        if (creator && !strncmp(creator->getCStringNoCopy(), prefix, strlen(prefix))) {\n'
        '            found = client;\n'
        '            found->retain();\n'
        '            break;\n'
        '        }\n'
        '    }\n'
        '    clients->release();\n'
        '    return found;\n'
        '}',
        'IOUserClient *processSurfaceClient(int pid, const IOUserClient *exclude = nullptr) {\n'
        '    IOService *root = surfaceRoot();\n'
        '    OSIterator *clients = root ? root->getClientIterator() : nullptr;\n'
        '    if (!clients) return nullptr;\n'
        '    char prefix[24];\n'
        '    snprintf(prefix, sizeof prefix, "pid %d,", pid);\n'
        '    IOUserClient *found = nullptr;\n'
        '    while (OSObject *object = clients->getNextObject()) {\n'
        '        IOUserClient *client = OSDynamicCast(IOUserClient, object);\n'
        '        if (!client || client == exclude || client->isInactive()) continue;\n'
        '        OSObject *prop = client->copyProperty(kIOUserClientCreatorKey);\n'
        '        OSString *creator = OSDynamicCast(OSString, prop);\n'
        '        const bool match = creator && !strncmp(creator->getCStringNoCopy(), prefix, strlen(prefix));\n'
        '        if (prop) prop->release();\n'
        '        if (match) {\n'
        '            found = client;\n'
        '            found->retain();\n'
        '            break;\n'
        '        }\n'
        '    }\n'
        '    clients->release();\n'
        '    return found;\n'
        '}',
    ),
    (
        'bool lookupSurface(IOUserClient *client, uint32_t id, SurfaceView &view, IOUserClient *holder = nullptr,\n'
        '                   IOReturn *outStatus = nullptr) {',
        'bool lookupRefused(IOReturn status) { return status == kIOReturnNotPermitted || status == kIOReturnBadArgument; }\n'
        '\n'
        'bool lookupSurface(IOUserClient *client, uint32_t id, SurfaceView &view, IOUserClient *holder = nullptr,\n'
        '                   IOReturn *outStatus = nullptr) {',
    ),
    (
        '        good = view.id == id && view.base && view.size && view.planes == 2;\n'
        '        if (!good) {\n'
        '            failed(40, int32_t(view.planes));\n'
        '            releaseSurface(client, id);\n'
        '        }\n'
        '    } else if (holder || status != kIOReturnNotPermitted) {',
        '        good = view.id == id && view.base && view.base != ~0ULL && view.size && view.planes == 2;\n'
        '        if (!good) {\n'
        '            failed(40, int32_t(view.planes));\n'
        '            releaseSurface(client, id);\n'
        '        }\n'
        '    } else if (holder || !lookupRefused(status)) {',
    ),
    # 1. Session fields for non-blocking dinv/einv (#820) and full EncoderProperties storage
    (
        '    bool stopping = false, workerRunning = false;',
        '    bool stopping = false, workerRunning = false;\n'
        '    bool invalidating = false, invalidateArmed = false, destroying = false;\n'
        '    uint64_t invalidateRequest = 0;',
    ),
    (
        '    uint32_t encBitrate = 0, encGopSize = 0, encFrameRate = 0;\n'
        '    uint32_t encFinishType = cc("ecfr");\n'
        '    int32_t encProfile = -1, encLevel = -1, encAllowBFrames = 0, encFullRange = -1;',
        '    uint32_t encFinishType = cc("ecfr");\n'
        '    int32_t encFullRange = -1;\n'
        '    static constexpr unsigned EncoderPropertyMax = 32;\n'
        '    uint32_t encSet = 0;\n'
        '    int64_t encValue[EncoderPropertyMax] = {};\n'
        '    int32_t encProfile = 0, encLevel = -1;\n'
        '    char encProfileName[40] = "";\n'
        '    bool encFailed = false;',
    ),
    # 2. forgetDemt wakes dinv waiter when sentDemtCount reaches 0; track Demts during invalidation too
    (
        'void forgetDemt(Session *s, uint64_t request) {\n'
        '    IOLockLock(s->lock);\n'
        '    for (unsigned i = 0; i < s->sentDemtCount; ++i)\n'
        '        if (s->sentDemts[i].request == request) { s->sentDemts[i] = s->sentDemts[--s->sentDemtCount]; break; }\n'
        '    IOLockUnlock(s->lock);\n'
        '}',
        'void forgetDemt(Session *s, uint64_t request) {\n'
        '    bool empty = false;\n'
        '    IOLockLock(s->lock);\n'
        '    for (unsigned i = 0; i < s->sentDemtCount; ++i)\n'
        '        if (s->sentDemts[i].request == request) {\n'
        '            s->sentDemts[i] = s->sentDemts[--s->sentDemtCount];\n'
        '            empty = s->sentDemtCount == 0;\n'
        '            break;\n'
        '        }\n'
        '    IOLockUnlock(s->lock);\n'
        '    if (empty) IOLockWakeup(s->lock, &s->sentDemtCount, false);\n'
        '}',
    ),
    (
        '        if (s->decodeOrder && s->sentDemtCount < 32) s->sentDemts[s->sentDemtCount++] = {request, mach_absolute_time()};',
        '        if ((s->decodeOrder || s->invalidating) && s->sentDemtCount < 32) s->sentDemts[s->sentDemtCount++] = {request, mach_absolute_time()};',
    ),
    # 3. retireHeldForInvalidate + claimInvalidateReply + resetSessionState forward decl
    (
        'void closeDevice(Session *s);\n'
        'void forgetStartMessage(Session *s);',
        'void closeDevice(Session *s);\n'
        'void resetSessionState(Session *s, bool clearSentDemts = true);\n'
        'void forgetStartMessage(Session *s);\n'
        '\n'
        'bool claimInvalidateReply(Session *s, Header &h) {\n'
        '    bool send = false;\n'
        '    IOLockLock(s->lock);\n'
        '    if (s->invalidating) {\n'
        '        s->invalidating = false;\n'
        '        s->invalidateArmed = false;\n'
        '        h.type = s->encoder ? cc("einv") : cc("dinv");\n'
        '        memcpy(h.uuid, s->uuid, 16);\n'
        '        h.request = s->invalidateRequest;\n'
        '        s->invalidateRequest = 0;\n'
        '        send = true;\n'
        '    }\n'
        '    IOLockUnlock(s->lock);\n'
        '    return send;\n'
        '}\n'
        '\n'
        'void retireHeldForInvalidate(Session *s) {\n'
        '    Session::SyncReply held[MaxSyncReplies];\n'
        '    unsigned heldCount = 0;\n'
        '    IOLockLock(s->lock);\n'
        '    heldCount = s->syncReplyCount;\n'
        '    for (unsigned i = 0; i < heldCount; ++i) {\n'
        '        held[i] = s->syncReplies[i];\n'
        '        for (unsigned j = 0; j < s->outstandingCount; ++j)\n'
        '            if (s->outstanding[j] == held[i].frame) {\n'
        '                s->outstanding[j] = s->outstanding[--s->outstandingCount];\n'
        '                break;\n'
        '            }\n'
        '    }\n'
        '    s->syncReplyCount = 0;\n'
        '    IOLockUnlock(s->lock);\n'
        '    for (unsigned i = 0; i < heldCount; ++i) {\n'
        '        if (!held[i].async) {\n'
        '            answerRequest(s, held[i].request, -12903, false);\n'
        '        } else {\n'
        '            answerRequest(s, held[i].request, 0, true);\n'
        '            uint8_t message[160];\n'
        '            const uint64_t request = __atomic_fetch_add(&s->nextHostRequest, 1, __ATOMIC_RELAXED);\n'
        '            Writer e(message, sizeof message);\n'
        '            e.header(cc("Demt"), FlagHostRequest, s->uuid, request);\n'
        '            e.s64(cc(",frm"), held[i].frame);\n'
        '            e.s32(cc(",err"), 0);\n'
        '            e.u32(cc(",inf"), 1 | 2);\n'
        '            if (sendDemt(s, e, message, request, held[i].frame, false, false))\n'
        '                vt_host_frames_dropped = vt_host_frames_dropped + 1;\n'
        '            ++s->statDropped;\n'
        '        }\n'
        '    }\n'
        '}',
    ),
    # 4. workerMain exit: complete async dinv retirement + bounded 500ms Demt ACK wait + cleanup + deferred dinv reply
    (
        '    s->workerRunning = false;\n'
        '    IOLockUnlock(s->lock);\n'
        '    IOLockWakeup(s->lock, &s->workerRunning, false);\n'
        '    thread_terminate(current_thread());\n'
        '}\n'
        '\n'
        '// --- The encoder',
        '    if (s->invalidating) {\n'
        '        const bool finish = s->finishWanted;\n'
        '        Header finH;\n'
        '        finH.type = cc("dfin");\n'
        '        memcpy(finH.uuid, s->uuid, 16);\n'
        '        finH.request = s->finishRequest;\n'
        '        s->finishWanted = s->draining = false;\n'
        '        discardInputs(s, nullptr, 0);\n'
        '        s->pendingFrames = 0;\n'
        '        IOLockUnlock(s->lock);\n'
        '        if (finish) replyStatus(s->client, finH, 0);\n'
        '        retireHeldForInvalidate(s);\n'
        '        dropOutstanding(s);\n'
        '        IOLockLock(s->lock);\n'
        '        if (s->sentDemtCount > 0 && !s->destroying) {\n'
        '            AbsoluteTime deadline;\n'
        '            clock_interval_to_deadline(500, kMillisecondScale, &deadline);\n'
        '            while (s->sentDemtCount > 0 && !s->destroying)\n'
        '                if (IOLockSleepDeadline(s->lock, &s->sentDemtCount, deadline, THREAD_UNINT) == THREAD_TIMED_OUT) break;\n'
        '        }\n'
        '        IOLockUnlock(s->lock);\n'
        '        resetSessionState(s);\n'
        '        Header dinvH;\n'
        '        if (claimInvalidateReply(s, dinvH)) replyStatus(s->client, dinvH, 0);\n'
        '        IOLockLock(s->lock);\n'
        '        s->stopping = false;\n'
        '    }\n'
        '    s->workerRunning = false;\n'
        '    IOLockWakeup(s->lock, &s->workerRunning, false);\n'
        '    IOLockUnlock(s->lock);\n'
        '    thread_terminate(current_thread());\n'
        '}\n'
        '\n'
        '// --- The encoder',
    ),
    # 5. Full EncoderProperties, 4-byte float plist, emul/ecop, profileLevel, encoderGop, delayed startEncoderQueues, failEncoder, feedFrame prepare() guard
    (
        '    CidH264Level = 0x00990a67, CidH264Profile = 0x00990a6b,\n'
        '    CidHevcProfile = 0x00990b67, CidHevcLevel = 0x00990b68,\n'
        '    CidPrependSpsPpsToIdr = 0x00990b84,',
        '    CidH264MinQp = 0x00990a61, CidH264MaxQp = 0x00990a62, CidH264EntropyMode = 0x00990a65,\n'
        '    CidH264Level = 0x00990a67, CidH264Profile = 0x00990a6b,\n'
        '    CidHevcMinQp = 0x00990b58, CidHevcMaxQp = 0x00990b59,\n'
        '    CidHevcProfile = 0x00990b67, CidHevcLevel = 0x00990b68,\n'
        '    CidPrependSpsPpsToIdr = 0x00990b84,\n'
        '    IrisCidSpeedOverQuality = 0x08000001,',
    ),
    (
        'bool plistNodeInt(const uint8_t *p, uint32_t n, uint64_t off, int64_t &out) {\n'
        '    const uint8_t m = p[off];\n'
        '    if (m == 0x08) { out = 0; return true; }\n'
        '    if (m == 0x09) { out = 1; return true; }\n'
        '    if ((m & 0xf0) == 0x10) {\n'
        '        const uint32_t bytes = 1u << (m & 0x0f);\n'
        '        if (bytes > 8 || off + 1 + bytes > n - 32) return false;\n'
        '        out = int64_t(plistReadBE(p + off + 1, bytes));\n'
        '        return true;\n'
        '    }\n'
        '    if ((m & 0xf0) == 0x20) {\n'
        '        const uint32_t bytes = 1u << (m & 0x0f);\n'
        '        if (bytes != 8 || off + 9 > n - 32) return false;\n'
        '        const uint64_t bits = be64(p + off + 1);\n'
        '        const int exp = int((bits >> 52) & 0x7ffu) - 1023;\n'
        '        if (exp < 0) { out = 0; return true; }\n'
        '        if (exp > 62) return false;\n'
        '        const uint64_t mant = (bits & ((1ULL << 52) - 1)) | (1ULL << 52);\n'
        '        const uint64_t mag = exp >= 52 ? (mant << (exp - 52)) : (mant >> (52 - exp));\n'
        '        out = (bits >> 63) ? -int64_t(mag) : int64_t(mag);\n'
        '        return true;\n'
        '    }\n'
        '    return false;\n'
        '}\n'
        '\n'
        'bool plistInt(const uint8_t *p, uint32_t n, int64_t &out) {\n'
        '    uint32_t offsetSize, refSize; uint64_t objects, top, table, off;\n'
        '    if (!plistMeta(p, n, offsetSize, refSize, objects, top, table)) return false;\n'
        '    if (!plistObjOffset(p, n, offsetSize, objects, table, top, off)) return false;\n'
        '    return plistNodeInt(p, n, off, out);\n'
        '}\n'
        '\n'
        'bool plistDictBool(const uint8_t *p, uint32_t n, const char *key, bool &out) {\n'
        '    uint32_t offsetSize, refSize; uint64_t objects, top, table, off;\n'
        '    if (!plistMeta(p, n, offsetSize, refSize, objects, top, table)) return false;\n'
        '    if (!plistObjOffset(p, n, offsetSize, objects, table, top, off)) return false;\n'
        '    if ((p[off] & 0xf0) != 0xd0) return false;\n'
        '    uint64_t at = off + 1, count = 0;\n'
        '    if (!plistLength(p, n, at, p[off], count)) return false;\n'
        '    if (count > (n - 32 - at) / (2 * refSize)) return false;\n'
        '    const size_t keyLen = strlen(key);\n'
        '    for (uint64_t i = 0; i < count; ++i) {\n'
        '        const uint64_t kRef = plistReadBE(p + at + i * refSize, refSize);\n'
        '        const uint64_t vRef = plistReadBE(p + at + (count + i) * refSize, refSize);\n'
        '        uint64_t kOff, vOff;\n'
        '        if (!plistObjOffset(p, n, offsetSize, objects, table, kRef, kOff) ||\n'
        '            !plistObjOffset(p, n, offsetSize, objects, table, vRef, vOff)) continue;\n'
        '        if ((p[kOff] & 0xf0) != 0x50) continue;\n'
        '        uint64_t kAt = kOff + 1, kLen = 0;\n'
        '        if (!plistLength(p, n, kAt, p[kOff], kLen) || kAt + kLen > n - 32) continue;\n'
        '        if (kLen != keyLen || memcmp(p + kAt, key, keyLen)) continue;\n'
        '        int64_t iv = 0;\n'
        '        if (!plistNodeInt(p, n, vOff, iv)) return false;\n'
        '        out = iv != 0;\n'
        '        return true;\n'
        '    }\n'
        '    return false;\n'
        '}\n'
        '\n'
        'void setEncoderCtrl(Session *s, uint32_t cid, uint32_t val) {\n'
        '    uint32_t control[2] = {cid, val};\n'
        '    (void)ioctl(s, IocSCtrl, control, sizeof control, sizeof control);\n'
        '}\n'
        '\n'
        'void applyEncoderControls(Session *s) {\n'
        '    if (s->encFrameRate) {\n'
        '        uint32_t parm[51] = {};\n'
        '        parm[0] = TypeOutputMplane;\n'
        '        parm[3] = 1;\n'
        '        parm[4] = s->encFrameRate;\n'
        '        (void)ioctl(s, IocSParm, parm, sizeof parm, sizeof parm);\n'
        '    }\n'
        '    if (s->encProfile >= 0) setEncoderCtrl(s, hevcSession(s) ? CidHevcProfile : CidH264Profile, uint32_t(s->encProfile));\n'
        '    if (s->encLevel >= 0) setEncoderCtrl(s, hevcSession(s) ? CidHevcLevel : CidH264Level, uint32_t(s->encLevel));\n'
        '    setEncoderCtrl(s, CidBFrames, 0);   // emitEncoded() emits invalid DTS (no frame reordering)\n'
        '    if (s->encBitrate) setEncoderCtrl(s, CidBitrate, s->encBitrate);\n'
        '    if (s->encGopSize) setEncoderCtrl(s, CidGopSize, s->encGopSize);\n'
        '}\n'
        '\n'
        'void setEncoderProperty(Session *s, const uint8_t *m, uint32_t n) {\n'
        '    if (!s || !s->encoder) return;\n'
        '    Param key, val;\n'
        '    char name[96] = "";\n'
        '    if (!param(m, n, cc(",key"), key) || !plistString(key.value, key.size, name, sizeof name)) return;\n'
        '    if (!param(m, n, cc(",val"), val)) return;\n'
        '    int64_t iv = 0;\n'
        '    if (!strcmp(name, "AverageBitRate") && plistInt(val.value, val.size, iv) && iv > 0) {\n'
        '        s->encBitrate = iv > 245000000 ? 245000000u : uint32_t(iv);\n'
        '        if (s->open) setEncoderCtrl(s, CidBitrate, s->encBitrate);\n'
        '    } else if (!strcmp(name, "MaxKeyFrameInterval") && plistInt(val.value, val.size, iv) && iv > 0) {\n'
        '        s->encGopSize = iv > 0x7fffffff ? 0x7fffffffu : uint32_t(iv);\n'
        '        if (s->open) setEncoderCtrl(s, CidGopSize, s->encGopSize);\n'
        '    } else if (!strcmp(name, "ExpectedFrameRate") && plistInt(val.value, val.size, iv) && iv > 0) {\n'
        '        s->encFrameRate = iv > 240 ? 240u : uint32_t(iv);\n'
        '    } else if (!strcmp(name, "AllowFrameReordering") && plistInt(val.value, val.size, iv)) {\n'
        '        // emitEncoded() always sends invalid DTS (no reordering); force B-frames off even when requested.\n'
        '        (void)iv;\n'
        '        s->encAllowBFrames = 0;\n'
        '        if (s->open && !s->outputStreaming && !s->captureStreaming) setEncoderCtrl(s, CidBFrames, 0);\n'
        '    } else if (!strcmp(name, "ProfileLevel")) {\n'
        '        char prof[64] = "";\n'
        '        if (plistString(val.value, val.size, prof, sizeof prof)) {\n'
        '            if (!hevcSession(s)) {\n'
        '                if (!strncmp(prof, "H264_Baseline", 13)) s->encProfile = 0;\n'
        '                else if (!strncmp(prof, "H264_Main", 9)) s->encProfile = 2;\n'
        '                else if (!strncmp(prof, "H264_High", 9)) s->encProfile = 4;\n'
        '            } else if (!strncmp(prof, "HEVC_Main10", 11) || !strncmp(prof, "HEVC_Main", 9)) {\n'
        '                // Clamp HEVC_Main10 to HEVC_Main (0) until 10-bit P010 encoder input is wired,\n'
        '                // keeping hvcC (bit_depth=8), HFI_COLOR_FMT_NV12, and feedFrame() consistent.\n'
        '                s->encProfile = 0;\n'
        '            }\n'
        '            if (s->open && !s->outputStreaming && !s->captureStreaming && s->encProfile >= 0)\n'
        '                setEncoderCtrl(s, hevcSession(s) ? CidHevcProfile : CidH264Profile, uint32_t(s->encProfile));\n'
        '        }\n'
        '    }\n'
        '}',
        'bool hevcSession(const Session *s);\n'
        '\n'
        '// Number or bool with 16 fraction bits: CFNumbers arrive as integers or 4-byte (0x22) / 8-byte (0x23) reals.\n'
        'bool plistNodeFixed(const uint8_t *p, uint32_t n, uint64_t off, int64_t &out) {\n'
        '    const uint8_t m = p[off];\n'
        '    if (m == 0x08 || m == 0x09) { out = m == 0x09 ? (1LL << 16) : 0; return true; }\n'
        '    const uint32_t bytes = 1u << (m & 0x0f);\n'
        '    if (((m & 0xf0) != 0x10 && (m & 0xf0) != 0x20) || (m & 0x0f) > 3 || off + 1 + bytes > n - 32) return false;\n'
        '    const uint64_t bits = plistReadBE(p + off + 1, bytes);\n'
        '    if ((m & 0xf0) == 0x10) {\n'
        '        const int64_t v = int64_t(bits);\n'
        '        if (v > (1LL << 46) || v < -(1LL << 46)) return false;\n'
        '        out = v * (1LL << 16);\n'
        '        return true;\n'
        '    }\n'
        '    if (bytes != 4 && bytes != 8) return false;\n'
        '    const int fraction = bytes == 8 ? 52 : 23, width = bytes == 8 ? 11 : 8;\n'
        '    const int exponent = int((bits >> fraction) & ((1u << width) - 1)) - ((1 << (width - 1)) - 1);\n'
        '    if (exponent > 45) return false;\n'
        '    const uint64_t mantissa = (bits & ((1ULL << fraction) - 1)) | (1ULL << fraction);\n'
        '    const int shift = exponent - fraction + 16;\n'
        '    const uint64_t magnitude = shift >= 0 ? (mantissa << shift) : (shift > -64 ? (mantissa >> -shift) : 0);\n'
        '    out = (bits >> (bytes * 8 - 1)) ? -int64_t(magnitude) : int64_t(magnitude);\n'
        '    return true;\n'
        '}\n'
        '\n'
        'bool plistNodeInt(const uint8_t *p, uint32_t n, uint64_t off, int64_t &out) {\n'
        '    int64_t fixed = 0;\n'
        '    if (!plistNodeFixed(p, n, off, fixed)) return false;\n'
        '    out = fixed >= 0 ? (fixed >> 16) : -((-fixed) >> 16);\n'
        '    return true;\n'
        '}\n'
        '\n'
        'bool plistNodeString(const uint8_t *p, uint32_t n, uint64_t off, char *out, uint32_t outSize) {\n'
        '    if ((p[off] & 0xf0) != 0x50) return false;\n'
        '    uint64_t at = off + 1, length = 0;\n'
        '    if (!plistLength(p, n, at, p[off], length) || at + length > n - 32 || length >= outSize) return false;\n'
        '    memcpy(out, p + at, length);\n'
        '    out[length] = 0;\n'
        '    return true;\n'
        '}\n'
        '\n'
        'template <typename Visit> bool plistEachEntry(const uint8_t *p, uint32_t n, Visit visit) {\n'
        '    uint32_t offsetSize, refSize; uint64_t objects, top, table, off;\n'
        '    if (!plistMeta(p, n, offsetSize, refSize, objects, top, table)) return false;\n'
        '    if (!plistObjOffset(p, n, offsetSize, objects, table, top, off)) return false;\n'
        '    if ((p[off] & 0xf0) != 0xd0) return false;\n'
        '    uint64_t at = off + 1, count = 0;\n'
        '    if (!plistLength(p, n, at, p[off], count)) return false;\n'
        '    if (count > (n - 32 - at) / (2 * refSize)) return false;\n'
        '    for (uint64_t i = 0; i < count; ++i) {\n'
        '        const uint64_t kRef = plistReadBE(p + at + i * refSize, refSize);\n'
        '        const uint64_t vRef = plistReadBE(p + at + (count + i) * refSize, refSize);\n'
        '        uint64_t kOff, vOff;\n'
        '        char name[64];\n'
        '        if (plistObjOffset(p, n, offsetSize, objects, table, kRef, kOff) &&\n'
        '            plistObjOffset(p, n, offsetSize, objects, table, vRef, vOff) &&\n'
        '            plistNodeString(p, n, kOff, name, sizeof name))\n'
        '            visit(static_cast<const char *>(name), vOff);\n'
        '    }\n'
        '    return true;\n'
        '}\n'
        '\n'
        'bool plistTop(const uint8_t *p, uint32_t n, uint64_t &off) {\n'
        '    uint32_t offsetSize, refSize; uint64_t objects, top, table;\n'
        '    return plistMeta(p, n, offsetSize, refSize, objects, top, table) && plistObjOffset(p, n, offsetSize, objects, table, top, off);\n'
        '}\n'
        '\n'
        'constexpr struct { const char *name; char type; } EncoderProperties[] = {\n'
        '    {"AverageBitRate", \'n\'}, {"ConstantBitRate", \'n\'}, {"ExpectedFrameRate", \'n\'}, {"MaxKeyFrameInterval", \'n\'},\n'
        '    {"MaxKeyFrameIntervalDuration", \'n\'}, {"AllowFrameReordering", \'b\'}, {"AllowOpenGOP", \'b\'}, {"AllowTemporalCompression", \'b\'},\n'
        '    {"MinAllowedFrameQP", \'n\'}, {"MaxAllowedFrameQP", \'n\'}, {"PrioritizeEncodingSpeedOverQuality", \'b\'}, {"ProfileLevel", \'e\'},\n'
        '    {"H264EntropyMode", \'e\'}, {"RealTime", \'b\'},\n'
        '    // Accepted cleanly with no hardware stream change\n'
        '    {"MaximizePowerEfficiency", \'b\'}, {"Priority", \'n\'}, {"InputPixelFormat", \'n\'}, {"MaximumRealTimeFrameRate", \'n\'},\n'
        '    {"RelaxAverageBitRateTarget", \'b\'}, {"MinimizeMemoryUsage", \'b\'}, {"SourceFrameCount", \'n\'},\n'
        '    {"QuantizationScalingMatrixPreset", \'n\'}, {"BaseLayerFrameRate", \'n\'},\n'
        '};\n'
        'enum : unsigned {\n'
        '    PropAverageBitRate, PropConstantBitRate, PropExpectedFrameRate, PropMaxKeyFrameInterval, PropMaxKeyFrameIntervalDuration,\n'
        '    PropAllowFrameReordering, PropAllowOpenGOP, PropAllowTemporalCompression, PropMinAllowedFrameQP, PropMaxAllowedFrameQP,\n'
        '    PropSpeedOverQuality, PropProfileLevel, PropH264EntropyMode, PropRealTime,\n'
        '    PropCount = sizeof EncoderProperties / sizeof EncoderProperties[0],\n'
        '};\n'
        'static_assert(PropCount <= Session::EncoderPropertyMax);\n'
        'constexpr uint32_t DefaultBitRate = 20000000, DefaultGop = 2 * 30 - 1;\n'
        '\n'
        'bool encSet(const Session *s, unsigned property) { return (s->encSet >> property & 1u) != 0; }\n'
        '\n'
        'void setEncoderCtrl(Session *s, uint32_t cid, uint32_t val) {\n'
        '    uint32_t control[2] = {cid, val};\n'
        '    (void)ioctl(s, IocSCtrl, control, sizeof control, sizeof control);\n'
        '}\n'
        '\n'
        'uint32_t encoderGop(const Session *s) {\n'
        '    if (encSet(s, PropAllowTemporalCompression) && !s->encValue[PropAllowTemporalCompression]) return 0;\n'
        '    int64_t period = encSet(s, PropMaxKeyFrameInterval) ? (s->encValue[PropMaxKeyFrameInterval] >> 16) : 0;\n'
        '    if (encSet(s, PropMaxKeyFrameIntervalDuration) && s->encValue[PropMaxKeyFrameIntervalDuration] > 0) {\n'
        '        int64_t duration = s->encValue[PropMaxKeyFrameIntervalDuration];\n'
        '        if (duration > (3600LL << 16)) duration = 3600LL << 16;\n'
        '        int64_t rate = (encSet(s, PropExpectedFrameRate) && s->encValue[PropExpectedFrameRate] > 0)\n'
        '                           ? s->encValue[PropExpectedFrameRate] : (30LL << 16);\n'
        '        if (rate > (240LL << 16)) rate = 240LL << 16;\n'
        '        const int64_t frames = (rate * duration + (1LL << 31)) >> 32;\n'
        '        if (!period || frames < period) period = frames ? frames : 1;\n'
        '    }\n'
        '    if (period <= 0) return DefaultGop;\n'
        '    return period > 0x7fffffff ? 0x7fffffffu : uint32_t(period - 1);\n'
        '}\n'
        '\n'
        'void pushEncoderProperty(Session *s, unsigned property) {\n'
        '    const bool hevc = hevcSession(s);\n'
        '    const int64_t value = s->encValue[property];\n'
        '    switch (property) {\n'
        '    case PropRealTime:\n'
        '        if (value != 0 && !s->outputStreaming && !s->captureStreaming) {\n'
        '            setEncoderCtrl(s, CidBitrateMode, 1);\n'
        '            setEncoderCtrl(s, CidPrependSpsPpsToIdr, 1);\n'
        '        }\n'
        '        break;\n'
        '    case PropConstantBitRate:\n'
        '        if (!s->outputStreaming && !s->captureStreaming) {\n'
        '            setEncoderCtrl(s, CidBitrateMode, value > 0 ? 1 : 0);\n'
        '            if (value > 0) setEncoderCtrl(s, CidPrependSpsPpsToIdr, 1);\n'
        '        }\n'
        '        [[fallthrough]];\n'
        '    case PropAverageBitRate:\n'
        '        if (value > 0) setEncoderCtrl(s, CidBitrate, (value >> 16) > 245000000 ? 245000000u : uint32_t(value >> 16));\n'
        '        break;\n'
        '    case PropExpectedFrameRate: {\n'
        '        if (value > 0) {\n'
        '            const int64_t rounded = (value >= (240LL << 16)) ? 240 : ((value + (1LL << 15)) >> 16);\n'
        '            const uint32_t fps = rounded > 240 ? 240u : uint32_t(rounded);\n'
        '            if (fps) {\n'
        '                uint32_t parm[51] = {};\n'
        '                parm[0] = TypeOutputMplane;\n'
        '                parm[3] = 1;\n'
        '                parm[4] = fps;\n'
        '                (void)ioctl(s, IocSParm, parm, sizeof parm, sizeof parm);\n'
        '            }\n'
        '        }\n'
        '        [[fallthrough]];\n'
        '    }\n'
        '    case PropMaxKeyFrameInterval: case PropMaxKeyFrameIntervalDuration: case PropAllowTemporalCompression:\n'
        '        setEncoderCtrl(s, CidGopSize, encoderGop(s));\n'
        '        break;\n'
        '    case PropMinAllowedFrameQP: case PropMaxAllowedFrameQP: {\n'
        '        const int64_t qp = (value >> 16) < 1 ? 1 : (value >> 16) > 51 ? 51 : (value >> 16);\n'
        '        setEncoderCtrl(s, property == PropMinAllowedFrameQP ? (hevc ? CidHevcMinQp : CidH264MinQp) : (hevc ? CidHevcMaxQp : CidH264MaxQp), uint32_t(qp));\n'
        '        break;\n'
        '    }\n'
        '    case PropSpeedOverQuality:\n'
        '        setEncoderCtrl(s, IrisCidSpeedOverQuality, value != 0);\n'
        '        break;\n'
        '    case PropProfileLevel:\n'
        '        setEncoderCtrl(s, hevc ? CidHevcProfile : CidH264Profile, uint32_t(s->encProfile));\n'
        '        if (s->encLevel >= 0) setEncoderCtrl(s, hevc ? CidHevcLevel : CidH264Level, uint32_t(s->encLevel));\n'
        '        break;\n'
        '    case PropH264EntropyMode:\n'
        '        if (!hevc) setEncoderCtrl(s, CidH264EntropyMode, value != 0);\n'
        '        break;\n'
        '    default: break;\n'
        '    }\n'
        '}\n'
        '\n'
        'void applyEncoderControls(Session *s) {\n'
        '    setEncoderCtrl(s, CidBFrames, 0);\n'
        '    for (unsigned i = 0; i < PropCount; ++i) if (encSet(s, i)) pushEncoderProperty(s, i);\n'
        '}\n'
        '\n'
        'bool profileLevel(const Session *s, const char *name, int32_t &profile, int32_t &level) {\n'
        '    static const struct { const char *name; bool hevc; int32_t profile; } profiles[] = {\n'
        '        {"H264_ConstrainedBaseline_", false, 1}, {"H264_Baseline_", false, 0}, {"H264_Main_", false, 2},\n'
        '        {"H264_ConstrainedHigh_", false, 17}, {"H264_High_", false, 4}, {"HEVC_Main_", true, 0},\n'
        '        {"HEVC_Main10_", true, 0},\n'
        '    };\n'
        '    static const char *const h264Levels[] = {\n'
        '        "1_0", "1B", "1_1", "1_2", "1_3", "2_0", "2_1", "2_2", "3_0", "3_1", "3_2",\n'
        '        "4_0", "4_1", "4_2", "5_0", "5_1", "5_2", "6_0",\n'
        '    };\n'
        '    for (const auto &p : profiles) {\n'
        '        const size_t length = strlen(p.name);\n'
        '        if (p.hevc != hevcSession(s) || strncmp(name, p.name, length)) continue;\n'
        '        profile = p.profile;\n'
        '        level = -1;\n'
        '        if (!strcmp(name + length, "AutoLevel")) return true;\n'
        '        if (!p.hevc)\n'
        '            for (unsigned i = 0; i < sizeof h264Levels / sizeof h264Levels[0]; ++i)\n'
        '                if (!strcmp(name + length, h264Levels[i])) { level = int32_t(i); return true; }\n'
        '        return false;\n'
        '    }\n'
        '    return false;\n'
        '}\n'
        '\n'
        'int setEncoderProperty(Session *s, const char *name, const uint8_t *p, uint32_t n, uint64_t off) {\n'
        '    unsigned property = 0;\n'
        '    while (property < PropCount && strcmp(EncoderProperties[property].name, name)) ++property;\n'
        '    if (property == PropCount) return -12900;\n'
        '    char text[sizeof s->encProfileName];\n'
        '    int64_t value = 0;\n'
        '    if (property == PropProfileLevel) {\n'
        '        int32_t profile, level;\n'
        '        if (!plistNodeString(p, n, off, text, sizeof text) || !profileLevel(s, text, profile, level)) return -12902;\n'
        '        s->encProfile = profile;\n'
        '        s->encLevel = level;\n'
        '        memcpy(s->encProfileName, text, sizeof s->encProfileName);\n'
        '        s->encProfileName[sizeof s->encProfileName - 1] = 0;\n'
        '    } else if (property == PropH264EntropyMode) {\n'
        '        if (!plistNodeString(p, n, off, text, sizeof text)) return -12902;\n'
        '        value = strcmp(text, "CAVLC") ? (1LL << 16) : 0;\n'
        '    } else if (!plistNodeFixed(p, n, off, value) || value < 0) {\n'
        '        if (property <= PropRealTime) return -12902;\n'
        '        value = 0;\n'
        '    }\n'
        '    s->encValue[property] = value;\n'
        '    s->encSet |= 1u << property;\n'
        '    if (s->open) pushEncoderProperty(s, property);\n'
        '    return 0;\n'
        '}\n'
        '\n'
        'int setEncoderProperty(Session *s, const uint8_t *m, uint32_t n) {\n'
        '    Param key, val;\n'
        '    char name[64] = "";\n'
        '    uint64_t off;\n'
        '    if (!param(m, n, cc(",key"), key) || !plistString(key.value, key.size, name, sizeof name)) return -12902;\n'
        '    if (!param(m, n, cc(",val"), val)) {\n'
        '        for (unsigned i = 0; i < PropCount; ++i) if (!strcmp(EncoderProperties[i].name, name)) s->encSet &= ~(1u << i);\n'
        '        return 0;\n'
        '    }\n'
        '    return plistTop(val.value, val.size, off) ? setEncoderProperty(s, name, val.value, val.size, off) : -12902;\n'
        '}\n'
        '\n'
        'int setEncoderProperties(Session *s, const uint8_t *m, uint32_t n) {\n'
        '    Param pro;\n'
        '    int error = 0;\n'
        '    if (!param(m, n, cc(",pro"), pro)) return -12902;\n'
        '    plistEachEntry(pro.value, pro.size, [&](const char *name, uint64_t off) {\n'
        '        const int e = setEncoderProperty(s, name, pro.value, pro.size, off);\n'
        '        if (e) trace("encoder property %s: %d", name, e);\n'
        '        if (!error) error = e;\n'
        '    });\n'
        '    return error;\n'
        '}\n'
        '\n'
        'int encoderProperty(const Session *s, const char *name, Plist &p) {\n'
        '    unsigned property = 0;\n'
        '    while (property < PropCount && strcmp(EncoderProperties[property].name, name)) ++property;\n'
        '    if (property == PropCount) return -1;\n'
        '    if (!encSet(s, property)) switch (property) {\n'
        '    case PropAverageBitRate: return p.integer(DefaultBitRate);\n'
        '    case PropExpectedFrameRate: return p.integer(30);\n'
        '    case PropMaxKeyFrameInterval: return p.integer(DefaultGop + 1);\n'
        '    case PropAllowFrameReordering: case PropAllowOpenGOP: case PropSpeedOverQuality: case PropRealTime: return p.boolean(false);\n'
        '    case PropAllowTemporalCompression: return p.boolean(true);\n'
        '    case PropProfileLevel: return p.string(hevcSession(s) ? "HEVC_Main_AutoLevel" : "H264_High_AutoLevel");\n'
        '    case PropH264EntropyMode: return hevcSession(s) ? -1 : p.string("CABAC");\n'
        '    default: return -1;\n'
        '    }\n'
        '    if (property == PropProfileLevel) return p.string(s->encProfileName);\n'
        '    if (property == PropH264EntropyMode) return p.string(s->encValue[property] ? "CABAC" : "CAVLC");\n'
        '    return EncoderProperties[property].type == \'b\' ? p.boolean(s->encValue[property] != 0)\n'
        '                                                   : p.integer((s->encValue[property] + (1LL << 15)) >> 16);\n'
        '}',
    ),
    # 5b. Delayed startEncoderQueues + failEncoder (with unfed surface release) + feedFrame prepare() guard (both branches)
    (
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        'void retireFrame(Session *s, Session::Frame *f);\n'
        '#endif\n'
        '// The oldest frame not yet fed, into a free OUTPUT buffer as tightly packed NV12 (the lock held, released for the copy).\n'
        'bool feedFrame(Session *s) {',
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        'void retireFrame(Session *s, Session::Frame *f);\n'
        '\n'
        'int startEncoderQueues(Session *s, uint32_t format) {\n'
        '    const uint32_t width = s->width, height = s->height;\n'
        '    V4l2Format f = {};\n'
        '    f.type = TypeOutputMplane;\n'
        '    f.width = width;\n'
        '    f.height = height;\n'
        '    f.pixelformat = cc("21VN");\n'
        '    f.num_planes = 1;\n'
        '    f.quantization = format == cc("420f") ? QuantizationFullRange : QuantizationLimRange;\n'
        '    int r = ioctl(s, IocSFmt, &f, sizeof f, sizeof f);\n'
        '    if (r) { failed(92, r); return r; }\n'
        '    s->encStride = f.planes[0].bytesperline ? f.planes[0].bytesperline : width;\n'
        '    s->encScanline = f.height ? f.height : height;\n'
        '    s->encFullRange = format == cc("420f") ? 1 : 0;\n'
        '    applyEncoderControls(s);\n'
        '    uint32_t request[5] = {OutputBuffers, TypeOutputMplane, MemoryUserPtr, 0, 0};\n'
        '    r = ioctl(s, IocReqbufs, request, sizeof request, sizeof request);\n'
        '    if (r || request[0] < OutputBuffers) { failed(93, r ? r : int32_t(request[0])); return r ? r : 12; }\n'
        '    for (unsigned i = 0; i < OutputBuffers; ++i)\n'
        '        if (!mapBuffer(s, TypeOutputMplane, i, s->output[i])) return 12;\n'
        '    uint32_t captures[5] = {6, TypeCaptureMplane, MemoryUserPtr, 0, 0};\n'
        '    r = ioctl(s, IocReqbufs, captures, sizeof captures, sizeof captures);\n'
        '    if (r || !captures[0]) { failed(94, r); return r ? r : 12; }\n'
        '    s->captureCount = captures[0] < MaxCaptureBuffers ? captures[0] : MaxCaptureBuffers;\n'
        '    for (unsigned i = 0; i < s->captureCount; ++i) {\n'
        '        if (!mapBuffer(s, TypeCaptureMplane, i, s->capture[i])) return 12;\n'
        '        requeueCapture(s, i);\n'
        '    }\n'
        '    uint32_t type = TypeOutputMplane;\n'
        '    r = ioctl(s, IocStreamon, &type, 4, 0);\n'
        '    if (r) { failed(95, r); return r; }\n'
        '    s->outputStreaming = true;\n'
        '    type = TypeCaptureMplane;\n'
        '    r = ioctl(s, IocStreamon, &type, 4, 0);\n'
        '    if (r) { failed(96, r); return r; }\n'
        '    s->captureStreaming = true;\n'
        '    trace("encoder %u streams: %c%c%c%c, properties %#x", s->v4l2, format >> 24, format >> 16, format >> 8, format, s->encSet);\n'
        '    return 0;\n'
        '}\n'
        '\n'
        'void failEncoder(Session *s) {\n'
        '    s->encFailed = true;\n'
        '    while (s->frameTail != s->frameHead) {\n'
        '        if (s->stopping) break;\n'
        '        const Session::Frame f = s->frames[s->frameTail++ % 64];\n'
        '        if (f.frame == INT64_MIN) continue;\n'
        '        IOLockUnlock(s->lock);\n'
        '        if (!f.fed && f.releaseAfterFeed) {\n'
        '            IOLockLock(s->surfaceLock);\n'
        '            if (s->surfaces) releaseSurface(s->surfaces, f.view.id);\n'
        '            IOLockUnlock(s->surfaceLock);\n'
        '        }\n'
        '        emitEncoded(s, f, nullptr, 0, false, -12912);\n'
        '        IOLockLock(s->lock);\n'
        '    }\n'
        '}\n'
        '#endif\n'
        '// The oldest frame not yet fed, into a free OUTPUT buffer as tightly packed NV12 (the lock held, released for the copy).\n'
        'bool feedFrame(Session *s) {\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    if (s->encFailed) return false;\n'
        '    if (!s->outputStreaming) {\n'
        '        if (s->stopping || s->frameHead == s->frameTail) return false;\n'
        '        const uint32_t format = s->frames[s->frameTail % 64].view.format;\n'
        '        IOLockUnlock(s->lock);\n'
        '        const int r = startEncoderQueues(s, format);\n'
        '        IOLockLock(s->lock);\n'
        '        if (s->stopping) return false;\n'
        '        if (r) failEncoder(s);\n'
        '        return true;\n'
        '    }\n'
        '#endif',
    ),
    (
        '        IOMemoryDescriptor *memory = IOMemoryDescriptor::withAddressRange(view.base, view.size, kIODirectionInOut, s->client->task);\n'
        '        IOMemoryMap *map = memory && memory->prepare() == kIOReturnSuccess ? memory->createMappingInTask(kernel_task, 0, kIOMapAnywhere) : nullptr;\n'
        '        const uint8_t *surface = map ? reinterpret_cast<const uint8_t *>(map->getVirtualAddress()) : nullptr;\n'
        '        if (surface) {\n'
        '            for (uint32_t y = 0; y < yRows; ++y) {\n'
        '                uint8_t *dst = out.bytes + uint64_t(y) * stride;\n'
        '                memcpy(dst, surface + view.plane[0].offset + y * view.plane[0].bytesPerRow, w);\n'
        '                if (stride > w) memset(dst + w, 0, stride - w);\n'
        '            }\n'
        '            if (scanline > yRows) memset(out.bytes + uint64_t(yRows) * stride, 0, uint64_t(scanline - yRows) * stride);\n'
        '            for (uint32_t y = 0; y < uvInRows; ++y) {\n'
        '                uint8_t *dst = out.bytes + yBytes + uint64_t(y) * stride;\n'
        '                memcpy(dst, surface + view.plane[1].offset + y * view.plane[1].bytesPerRow, w);\n'
        '                if (stride > w) memset(dst + w, 0x80, stride - w);\n'
        '            }\n'
        '            if (uvRows > uvInRows) memset(out.bytes + yBytes + uint64_t(uvInRows) * stride, 0x80, uint64_t(uvRows - uvInRows) * stride);\n'
        '            copied = true;\n'
        '        }\n'
        '        OSSafeReleaseNULL(map);\n'
        '        if (memory) { memory->complete(); memory->release(); }',
        '        IOMemoryDescriptor *memory = IOMemoryDescriptor::withAddressRange(view.base, view.size, kIODirectionInOut, s->client->task);\n'
        '        const bool prepared = memory && memory->prepare() == kIOReturnSuccess;\n'
        '        IOMemoryMap *map = prepared ? memory->createMappingInTask(kernel_task, 0, kIOMapAnywhere) : nullptr;\n'
        '        const uint8_t *surface = map ? reinterpret_cast<const uint8_t *>(map->getVirtualAddress()) : nullptr;\n'
        '        if (surface) {\n'
        '            for (uint32_t y = 0; y < yRows; ++y) {\n'
        '                uint8_t *dst = out.bytes + uint64_t(y) * stride;\n'
        '                memcpy(dst, surface + view.plane[0].offset + y * view.plane[0].bytesPerRow, w);\n'
        '                if (stride > w) memset(dst + w, 0, stride - w);\n'
        '            }\n'
        '            if (scanline > yRows) memset(out.bytes + uint64_t(yRows) * stride, 0, uint64_t(scanline - yRows) * stride);\n'
        '            for (uint32_t y = 0; y < uvInRows; ++y) {\n'
        '                uint8_t *dst = out.bytes + yBytes + uint64_t(y) * stride;\n'
        '                memcpy(dst, surface + view.plane[1].offset + y * view.plane[1].bytesPerRow, w);\n'
        '                if (stride > w) memset(dst + w, 0x80, stride - w);\n'
        '            }\n'
        '            if (uvRows > uvInRows) memset(out.bytes + yBytes + uint64_t(uvInRows) * stride, 0x80, uint64_t(uvRows - uvInRows) * stride);\n'
        '            copied = true;\n'
        '        }\n'
        '        OSSafeReleaseNULL(map);\n'
        '        if (prepared) memory->complete();\n'
        '        OSSafeReleaseNULL(memory);',
    ),
    (
        '    IOMemoryDescriptor *memory = IOMemoryDescriptor::withAddressRange(view.base, view.size, kIODirectionInOut, s->client->task);\n'
        '    IOMemoryMap *map = memory && memory->prepare() == kIOReturnSuccess ? memory->createMappingInTask(kernel_task, 0, kIOMapAnywhere) : nullptr;\n'
        '    const uint8_t *surface = map ? reinterpret_cast<const uint8_t *>(map->getVirtualAddress()) : nullptr;\n'
        '    if (surface && need <= out.length) {\n'
        '        for (uint32_t y = 0; y < h && y < view.plane[0].height; ++y)\n'
        '            memcpy(out.bytes + uint64_t(y) * w, surface + view.plane[0].offset + y * view.plane[0].bytesPerRow, w);\n'
        '        for (uint32_t y = 0; y < h / 2 && y < view.plane[1].height; ++y)\n'
        '            memcpy(out.bytes + uint64_t(w) * h + uint64_t(y) * w, surface + view.plane[1].offset + y * view.plane[1].bytesPerRow, w);\n'
        '    } else {\n'
        '        failed(84, int32_t(need));\n'
        '    }\n'
        '    OSSafeReleaseNULL(map);\n'
        '    if (memory) { memory->complete(); memory->release(); }',
        '    IOMemoryDescriptor *memory = IOMemoryDescriptor::withAddressRange(view.base, view.size, kIODirectionInOut, s->client->task);\n'
        '    const bool prepared = memory && memory->prepare() == kIOReturnSuccess;\n'
        '    IOMemoryMap *map = prepared ? memory->createMappingInTask(kernel_task, 0, kIOMapAnywhere) : nullptr;\n'
        '    const uint8_t *surface = map ? reinterpret_cast<const uint8_t *>(map->getVirtualAddress()) : nullptr;\n'
        '    if (surface && need <= out.length) {\n'
        '        for (uint32_t y = 0; y < h && y < view.plane[0].height; ++y)\n'
        '            memcpy(out.bytes + uint64_t(y) * w, surface + view.plane[0].offset + y * view.plane[0].bytesPerRow, w);\n'
        '        for (uint32_t y = 0; y < h / 2 && y < view.plane[1].height; ++y)\n'
        '            memcpy(out.bytes + uint64_t(w) * h + uint64_t(y) * w, surface + view.plane[1].offset + y * view.plane[1].bytesPerRow, w);\n'
        '    } else {\n'
        '        failed(84, int32_t(need));\n'
        '    }\n'
        '    OSSafeReleaseNULL(map);\n'
        '    if (prepared) memory->complete();\n'
        '    OSSafeReleaseNULL(memory);',
    ),
    # 5c. encoderWorkerMain: BufFlagError + MediaEvtError -> failEncoder(s)
    (
        '            if (e.bytesused && !(e.flags & BufFlagError)) handleCoded(s, e.index, e.bytesused, e.flags, e.sec);\n'
        '            if (e.flags & BufFlagLast) endEncodeDrain(s);\n'
        '            requeueCapture(s, e.index);\n'
        '        } else if (e.kind == MediaEvtEvent && e.type == EventEos) {\n'
        '            endEncodeDrain(s);\n'
        '        } else if (e.kind == MediaEvtError) {\n'
        '            failed(89, 0);\n'
        '        }',
        '            if (e.bytesused && !(e.flags & BufFlagError)) handleCoded(s, e.index, e.bytesused, e.flags, e.sec);\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '            else if (e.flags & BufFlagError) {\n'
        '                IOLockLock(s->lock);\n'
        '                Session::Frame *f = findFrame(s, e.sec);\n'
        '                const Session::Frame gone = f ? *f : Session::Frame();\n'
        '                IOLockUnlock(s->lock);\n'
        '                if (f) { emitEncoded(s, gone, nullptr, 0, false, -12912); retireFrame(s, f); }\n'
        '            }\n'
        '#endif\n'
        '            if (e.flags & BufFlagLast) endEncodeDrain(s);\n'
        '            requeueCapture(s, e.index);\n'
        '        } else if (e.kind == MediaEvtEvent && e.type == EventEos) {\n'
        '            endEncodeDrain(s);\n'
        '        } else if (e.kind == MediaEvtError) {\n'
        '            failed(89, 0);\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '            IOLockLock(s->lock);\n'
        '            failEncoder(s);\n'
        '            IOLockUnlock(s->lock);\n'
        '#endif\n'
        '        }',
    ),
    # 5d. startEncoder delays startEncoderQueues until first efrm; queueEncodeFrame checks workerRunning, encFailed, lookupRefused, inactive holder, ,fpr+,prp
    (
        '    r = ioctl(s, IocSFmt, &f, sizeof f, sizeof f);\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    if (r) { failed(91, r); return refuse(-12911); }\n'
        '#else\n'
        '    if (r) { failed(91, r); return -12911; }\n'
        '#endif\n'
        '    f = {};\n'
        '    f.type = TypeOutputMplane;\n'
        '    f.width = width;\n'
        '    f.height = height;\n'
        '    f.pixelformat = cc("21VN");   // V4L2_PIX_FMT_NV12\n'
        '    f.num_planes = 1;\n'
        '    f.planes[0].bytesperline = width;\n'
        '    f.planes[0].sizeimage = width * height * 3 / 2;\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    f.quantization = QuantizationLimRange;   // default \'420v\' limited range; reconfigured if \'420f\' arrives\n'
        '#endif\n'
        '    r = ioctl(s, IocSFmt, &f, sizeof f, sizeof f);\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    if (r) { failed(92, r); return refuse(-12911); }\n'
        '    s->encStride = f.planes[0].bytesperline ? f.planes[0].bytesperline : width;\n'
        '    s->encScanline = f.height ? f.height : height;\n'
        '    s->encFullRange = 0;\n'
        '    applyEncoderControls(s);\n'
        '#else\n'
        '    if (r) { failed(92, r); return -12911; }\n'
        '#endif\n'
        '    uint32_t request[5] = {OutputBuffers, TypeOutputMplane, MemoryUserPtr, 0, 0};\n'
        '    r = ioctl(s, IocReqbufs, request, sizeof request, sizeof request);\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    if (r || request[0] < OutputBuffers) { failed(93, r ? r : int32_t(request[0])); return refuse(-12904); }\n'
        '    for (unsigned i = 0; i < OutputBuffers; ++i)\n'
        '        if (!mapBuffer(s, TypeOutputMplane, i, s->output[i])) return refuse(-12904);\n'
        '    uint32_t captures[5] = {6, TypeCaptureMplane, MemoryUserPtr, 0, 0};\n'
        '    r = ioctl(s, IocReqbufs, captures, sizeof captures, sizeof captures);\n'
        '    if (r || !captures[0]) { failed(94, r); return refuse(-12904); }\n'
        '    s->captureCount = captures[0] < MaxCaptureBuffers ? captures[0] : MaxCaptureBuffers;\n'
        '    for (unsigned i = 0; i < s->captureCount; ++i) {\n'
        '        if (!mapBuffer(s, TypeCaptureMplane, i, s->capture[i])) return refuse(-12904);\n'
        '        requeueCapture(s, i);\n'
        '    }\n'
        '    uint32_t type = TypeOutputMplane;\n'
        '    r = ioctl(s, IocStreamon, &type, 4, 0);\n'
        '    if (r) { failed(95, r); return refuse(-12911); }\n'
        '    s->outputStreaming = true;\n'
        '    type = TypeCaptureMplane;\n'
        '    r = ioctl(s, IocStreamon, &type, 4, 0);\n'
        '    if (r) { failed(96, r); return refuse(-12911); }\n'
        '    s->captureStreaming = true;\n'
        '    s->stopping = false;\n'
        '    s->workerRunning = true;\n'
        '    if (kernel_thread_start(encoderWorkerMain, s, &s->worker) != KERN_SUCCESS) { s->workerRunning = false; return refuse(-12904); }\n'
        '#else\n'
        '    if (r || request[0] < OutputBuffers) { failed(93, r ? r : int32_t(request[0])); return -12904; }\n'
        '    for (unsigned i = 0; i < OutputBuffers; ++i)\n'
        '        if (!mapBuffer(s, TypeOutputMplane, i, s->output[i])) return -12904;\n'
        '    uint32_t captures[5] = {6, TypeCaptureMplane, MemoryUserPtr, 0, 0};\n'
        '    r = ioctl(s, IocReqbufs, captures, sizeof captures, sizeof captures);\n'
        '    if (r || !captures[0]) { failed(94, r); return -12904; }\n'
        '    s->captureCount = captures[0] < MaxCaptureBuffers ? captures[0] : MaxCaptureBuffers;\n'
        '    for (unsigned i = 0; i < s->captureCount; ++i) {\n'
        '        if (!mapBuffer(s, TypeCaptureMplane, i, s->capture[i])) return -12904;\n'
        '        requeueCapture(s, i);\n'
        '    }\n'
        '    uint32_t type = TypeOutputMplane;\n'
        '    r = ioctl(s, IocStreamon, &type, 4, 0);\n'
        '    if (r) { failed(95, r); return -12911; }\n'
        '    s->outputStreaming = true;\n'
        '    type = TypeCaptureMplane;\n'
        '    r = ioctl(s, IocStreamon, &type, 4, 0);\n'
        '    if (r) { failed(96, r); return -12911; }\n'
        '    s->captureStreaming = true;\n'
        '    s->stopping = false;\n'
        '    s->workerRunning = true;\n'
        '    if (kernel_thread_start(encoderWorkerMain, s, &s->worker) != KERN_SUCCESS) { s->workerRunning = false; return -12904; }\n'
        '#endif',
        '    r = ioctl(s, IocSFmt, &f, sizeof f, sizeof f);\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    if (r) { failed(91, r); return refuse(-12912); }\n'
        '    s->stopping = false;\n'
        '    s->workerRunning = true;\n'
        '    if (kernel_thread_start(encoderWorkerMain, s, &s->worker) != KERN_SUCCESS) { s->workerRunning = false; return refuse(-12904); }\n'
        '#else\n'
        '    if (r) { failed(91, r); return -12912; }\n'
        '    s->stopping = false;\n'
        '    s->workerRunning = true;\n'
        '    if (kernel_thread_start(encoderWorkerMain, s, &s->worker) != KERN_SUCCESS) { s->workerRunning = false; return -12904; }\n'
        '#endif',
    ),
    (
        '    if (!s->outputStreaming || !surfaceCount || !paramS64(m, n, cc(",frm"), frame) || !param(m, n, cc(",pts"), pts) || pts.size < 24 ||\n'
        '        !param(m, n, cc(",uui"), uuid) || uuid.size < 16) return -12902;\n'
        '    SurfaceView view;\n'
        '    bool surface = false;\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    bool releaseAfterFeed = false;',
        '    if (!s->workerRunning || !surfaceCount || !paramS64(m, n, cc(",frm"), frame) || !param(m, n, cc(",pts"), pts) || pts.size < 24 ||\n'
        '        !param(m, n, cc(",uui"), uuid) || uuid.size < 16) return -12902;\n'
        '    SurfaceView view;\n'
        '    bool surface = false;\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    if (s->encFailed) return -12912;\n'
        '    bool releaseAfterFeed = false;',
    ),
    (
        '        if (!surface && s->surfaces && lookupErr == kIOReturnNotPermitted) {\n'
        '            if (!s->holder) s->holder = processSurfaceClient(s->client->pid);\n'
        '            surface = s->holder && lookupSurface(s->surfaces, surfaces[0], view, s->holder);\n'
        '        }',
        '        if (!surface && s->surfaces && lookupRefused(lookupErr)) {\n'
        '            if (s->holder && s->holder->isInactive()) OSSafeReleaseNULL(s->holder);\n'
        '            if (!s->holder) s->holder = processSurfaceClient(s->client->pid, s->surfaces);\n'
        '            surface = s->holder && lookupSurface(s->surfaces, surfaces[0], view, s->holder);\n'
        '        }',
    ),
    (
        '    bool forceKey = false;\n'
        '    Param props;\n'
        '    if (param(m, n, cc(",prp"), props)) (void)plistDictBool(props.value, props.size, "ForceKeyFrame", forceKey);',
        '    bool forceKey = false;\n'
        '    Param props;\n'
        '    if (param(m, n, cc(",fpr"), props))\n'
        '        plistEachEntry(props.value, props.size, [&](const char *name, uint64_t off) {\n'
        '            int64_t value = 0;\n'
        '            if (!strcmp(name, "EncoderForceKeyframe") && plistNodeFixed(props.value, props.size, off, value)) forceKey = value != 0;\n'
        '        });\n'
        '    if (!forceKey && param(m, n, cc(",prp"), props))\n'
        '        plistEachEntry(props.value, props.size, [&](const char *name, uint64_t off) {\n'
        '            int64_t value = 0;\n'
        '            if ((!strcmp(name, "ForceKeyFrame") || !strcmp(name, "EncoderForceKeyframe")) && plistNodeFixed(props.value, props.size, off, value))\n'
        '                forceKey = value != 0;\n'
        '        });',
    ),
    (
        '    IOLockLock(s->lock);\n'
        '    if (s->frameHead - s->frameTail >= 64) {',
        '    IOLockLock(s->lock);\n'
        '    if (s->encFailed || s->stopping || s->invalidating) {\n'
        '        const int err = s->encFailed ? -12912 : -12903;\n'
        '        IOLockUnlock(s->lock);\n'
        '        if (releaseAfterFeed) {\n'
        '            IOLockLock(s->surfaceLock);\n'
        '            if (s->surfaces) releaseSurface(s->surfaces, view.id);\n'
        '            IOLockUnlock(s->surfaceLock);\n'
        '        }\n'
        '        return err;\n'
        '    }\n'
        '    if (s->frameHead - s->frameTail >= 64) {',
    ),
    # 5e. answerEncodeFinish timeout must release unfed releaseAfterFeed surfaces under s->surfaceLock (P1-2)
    (
        '        if (f.frame == INT64_MIN) continue;\n'
        '        IOLockUnlock(s->lock);\n'
        '        emitEncoded(s, f, nullptr, 0, false, -12911);\n'
        '        IOLockLock(s->lock);',
        '        if (f.frame == INT64_MIN) continue;\n'
        '        IOLockUnlock(s->lock);\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '        if (!f.fed && f.releaseAfterFeed) {\n'
        '            IOLockLock(s->surfaceLock);\n'
        '            if (s->surfaces) releaseSurface(s->surfaces, f.view.id);\n'
        '            IOLockUnlock(s->surfaceLock);\n'
        '        }\n'
        '#endif\n'
        '        emitEncoded(s, f, nullptr, 0, false, -12911);\n'
        '        IOLockLock(s->lock);',
    ),
    (
        '        if (!s->surfaces) s->surfaces = openSurfaceClient(s->client->task);\n'
        '        if (!s->holder) s->holder = processSurfaceClient(s->client->pid);\n'
        '        surface = s->surfaces && s->holder && lookupSurface(s->surfaces, surfaces[0], view, s->holder);',
        '        if (!s->surfaces) s->surfaces = openSurfaceClient(s->client->task);\n'
        '        if (s->holder && s->holder->isInactive()) OSSafeReleaseNULL(s->holder);\n'
        '        if (!s->holder) s->holder = processSurfaceClient(s->client->pid, s->surfaces);\n'
        '        surface = s->surfaces && s->holder && lookupSurface(s->surfaces, surfaces[0], view, s->holder);',
    ),
    # 6. sendDroppedEncoded + encoderWorkerMain exit: non-blocking Eemt retirement + 500ms ACK wait + einv reply
    (
        'void encoderWorkerMain(void *argument, wait_result_t) {',
        'void sendDroppedEncoded(Session *s, const Session::Frame &f) {\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    if (!f.fed && f.releaseAfterFeed) {\n'
        '        IOLockLock(s->surfaceLock);\n'
        '        if (s->surfaces) releaseSurface(s->surfaces, f.view.id);\n'
        '        IOLockUnlock(s->surfaceLock);\n'
        '    }\n'
        '#endif\n'
        '    uint8_t message[192];\n'
        '    const uint64_t request = __atomic_fetch_add(&s->nextHostRequest, 1, __ATOMIC_RELAXED);\n'
        '    Writer w(message, sizeof message);\n'
        '    w.header(cc("Eemt"), FlagHostRequest, s->uuid, request);\n'
        '    w.s64(cc(",frm"), f.frame);\n'
        '    w.s32(cc(",err"), -12903);\n'
        '    w.u32(cc(",efl"), 3);   // kVTEncodeInfo_Asynchronous | FrameDropped\n'
        '    w.uuid(cc(",uui"), f.uuid);\n'
        '    IOLockLock(s->lock);\n'
        '    if (s->invalidating && s->sentDemtCount < 32)\n'
        '        s->sentDemts[s->sentDemtCount++] = {request, mach_absolute_time()};\n'
        '    IOLockUnlock(s->lock);\n'
        '    if (!sendToGuest(s->client, w, message)) forgetDemt(s, request);\n'
        '}\n'
        '\n'
        'void encoderWorkerMain(void *argument, wait_result_t) {',
    ),
    (
        '    s->workerRunning = false;\n'
        '    IOLockUnlock(s->lock);\n'
        '    IOLockWakeup(s->lock, &s->workerRunning, false);\n'
        '    thread_terminate(current_thread());\n'
        '}\n'
        '\n'
        '// Epba:',
        '    while (s->frameTail != s->frameHead) {\n'
        '        Session::Frame f = s->frames[s->frameTail % 64];\n'
        '        ++s->frameTail;\n'
        '        if (f.frame == INT64_MIN) continue;\n'
        '        IOLockUnlock(s->lock);\n'
        '        sendDroppedEncoded(s, f);\n'
        '        IOLockLock(s->lock);\n'
        '    }\n'
        '    if (s->finishWanted) {\n'
        '        Header finH;\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '        finH.type = s->encFinishType;\n'
        '#else\n'
        '        finH.type = cc("ecfr");\n'
        '#endif\n'
        '        memcpy(finH.uuid, s->uuid, 16);\n'
        '        finH.request = s->finishRequest;\n'
        '        s->finishWanted = false;\n'
        '        IOLockUnlock(s->lock);\n'
        '        replyStatus(s->client, finH, 0);\n'
        '        IOLockLock(s->lock);\n'
        '    }\n'
        '    if (s->invalidating) {\n'
        '        if (s->sentDemtCount > 0 && !s->destroying) {\n'
        '            AbsoluteTime deadline;\n'
        '            clock_interval_to_deadline(500, kMillisecondScale, &deadline);\n'
        '            while (s->sentDemtCount > 0 && !s->destroying)\n'
        '                if (IOLockSleepDeadline(s->lock, &s->sentDemtCount, deadline, THREAD_UNINT) == THREAD_TIMED_OUT) break;\n'
        '        }\n'
        '        IOLockUnlock(s->lock);\n'
        '        resetSessionState(s, true);\n'
        '        Header invH;\n'
        '        if (claimInvalidateReply(s, invH)) replyStatus(s->client, invH, 0);\n'
        '        IOLockLock(s->lock);\n'
        '        s->stopping = false;\n'
        '    }\n'
        '    s->workerRunning = false;\n'
        '    IOLockWakeup(s->lock, &s->workerRunning, false);\n'
        '    IOLockUnlock(s->lock);\n'
        '    thread_terminate(current_thread());\n'
        '}\n'
        '\n'
        '// Epba:',
    ),
    # 7. Split teardown into worker stop + resetSessionState so workerMain/dinv cleanup is idempotent & lock-safe
    (
        'void teardown(Session *s) {\n'
        '    if (s->workerRunning) {\n'
        '        IOLockLock(s->lock);\n'
        '        s->stopping = true;\n'
        '        IOLockWakeup(s->lock, &s->events, false);\n'
        '        IOLockWakeup(s->lock, &s->replied, false);\n'
        '        while (s->workerRunning) IOLockSleep(s->lock, &s->workerRunning, THREAD_UNINT);\n'
        '        IOLockUnlock(s->lock);\n'
        '        s->stopping = false;\n'
        '    }\n'
        '    closeDevice(s);\n'
        '    s->decodeOrder = false;\n'
        '    s->sentDemtCount = 0;',
        'void resetSessionState(Session *s, bool clearSentDemts) {\n'
        '    closeDevice(s);\n'
        '    IOLockLock(s->lock);\n'
        '    s->decodeOrder = false;\n'
        '    if (clearSentDemts) s->sentDemtCount = 0;',
    ),
    (
        '    s->finishWanted = s->draining = false;\n'
        '    if (s->surfaces) {\n'
        '        IOLockLock(s->surfaceLock);\n'
        '        s->surfaces->clientClose();\n'
        '        OSSafeReleaseNULL(s->surfaces);\n'
        '        s->knownCount = 0;\n'
        '        IOLockUnlock(s->surfaceLock);\n'
        '    }\n'
        '    OSSafeReleaseNULL(s->holder);\n'
        '}\n'
        '\n'
        '// dsup/esup:',
        '    s->finishWanted = s->draining = false;\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    s->encFailed = false;\n'
        '#endif\n'
        '    IOLockUnlock(s->lock);\n'
        '    IOLockLock(s->surfaceLock);\n'
        '    if (s->surfaces) {\n'
        '        s->surfaces->clientClose();\n'
        '        OSSafeReleaseNULL(s->surfaces);\n'
        '        s->knownCount = 0;\n'
        '    }\n'
        '    OSSafeReleaseNULL(s->holder);\n'
        '    IOLockUnlock(s->surfaceLock);\n'
        '}\n'
        '\n'
        'void teardown(Session *s) {\n'
        '    IOLockLock(s->lock);\n'
        '    if (s->workerRunning) {\n'
        '        s->stopping = true;\n'
        '        s->destroying = true;\n'
        '        IOLockWakeup(s->lock, &s->events, false);\n'
        '        IOLockWakeup(s->lock, &s->replied, false);\n'
        '        IOLockWakeup(s->lock, &s->sentDemtCount, false);\n'
        '        while (s->workerRunning) IOLockSleep(s->lock, &s->workerRunning, THREAD_UNINT);\n'
        '        s->stopping = false;\n'
        '        s->destroying = false;\n'
        '    }\n'
        '    IOLockUnlock(s->lock);\n'
        '    resetSessionState(s, true);\n'
        '}\n'
        '\n'
        '// dsup/esup:',
    ),
    # 7b. supportedProperties (full EncoderProperties in esup, <=160 Plist nodes, IOMallocZero(8192)/IOFree)
    (
        'void supportedProperties(Client *c, const Header &h) {\n'
        '    Plist *p = new Plist();\n'
        '    uint8_t buffer[384];\n'
        '    if (!p) return;\n'
        '    const int typeKeys[2] = {p->string("PropertyType"), p->string("ReadWriteStatus")};\n'
        '    const int typeValues[2] = {p->string("Boolean"), p->string("ReadOnly")};\n'
        '    const int names[1] = {p->string(h.type == cc("dsup") ? "UsingHardwareAcceleratedVideoDecoder" : "UsingHardwareAcceleratedVideoEncoder")};\n'
        '    const int values[1] = {p->dict(typeKeys, typeValues, 2)};\n'
        '    const int supported = p->dict(names, values, 1);\n'
        '    Writer w(buffer, sizeof buffer);\n'
        '    w.header(h.type, FlagReply, h.uuid, h.request);\n'
        '    w.s32(cc(",err"), 0);\n'
        '    w.plist(cc(",sup"), *p, supported);\n'
        '    sendToGuest(c, w, buffer);\n'
        '    delete p;\n'
        '}',
        'void supportedProperties(Client *c, const Header &h) {\n'
        '    Plist *p = new Plist();\n'
        '    constexpr uint32_t Capacity = 8192;\n'
        '    uint8_t *buffer = static_cast<uint8_t *>(IOMallocZero(Capacity));\n'
        '    if (p && buffer) {\n'
        '        const int typeKeys[3] = {p->string("PropertyType"), p->string("ReadWriteStatus"), p->string("SupportedValueList")};\n'
        '        const int boolean = p->string("Boolean"), readOnly = p->string("ReadOnly");\n'
        '        int names[40], values[40];\n'
        '        uint32_t count = 0;\n'
        '        const int hardware[2] = {boolean, readOnly};\n'
        '        names[count] = p->string(h.type == cc("dsup") ? "UsingHardwareAcceleratedVideoDecoder" : "UsingHardwareAcceleratedVideoEncoder");\n'
        '        values[count++] = p->dict(typeKeys, hardware, 2);\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '        const Session *s = h.type == cc("esup") ? findSession(c, h.uuid) : nullptr;\n'
        '        if (s && s->encoder) {\n'
        '            const int readWrite = p->string("ReadWrite"), number = p->string("Number"), enumeration = p->string("Enumeration");\n'
        '            const int numberValues[2] = {number, readWrite}, booleanValues[2] = {boolean, readWrite};\n'
        '            const int numbers = p->dict(typeKeys, numberValues, 2), booleans = p->dict(typeKeys, booleanValues, 2);\n'
        '            auto enumerated = [&](const char *const *list, unsigned n) {\n'
        '                int items[40];\n'
        '                for (unsigned i = 0; i < n; ++i) items[i] = p->string(list[i]);\n'
        '                const int v[3] = {enumeration, readWrite, p->array(items, n)};\n'
        '                return p->dict(typeKeys, v, 3);\n'
        '            };\n'
        '            static const char *const h264[] = {\n'
        '                "H264_Baseline_1_3", "H264_Baseline_3_0", "H264_Baseline_3_1", "H264_Baseline_3_2", "H264_Baseline_4_0", "H264_Baseline_4_1",\n'
        '                "H264_Baseline_4_2", "H264_Baseline_5_0", "H264_Baseline_5_1", "H264_Baseline_5_2", "H264_Baseline_AutoLevel",\n'
        '                "H264_ConstrainedBaseline_AutoLevel", "H264_Main_3_0", "H264_Main_3_1", "H264_Main_3_2", "H264_Main_4_0", "H264_Main_4_1",\n'
        '                "H264_Main_4_2", "H264_Main_5_0", "H264_Main_5_1", "H264_Main_5_2", "H264_Main_AutoLevel", "H264_High_3_0", "H264_High_3_1",\n'
        '                "H264_High_3_2", "H264_High_4_0", "H264_High_4_1", "H264_High_4_2", "H264_High_5_0", "H264_High_5_1", "H264_High_5_2",\n'
        '                "H264_High_AutoLevel", "H264_ConstrainedHigh_AutoLevel"};\n'
        '            static const char *const hevc[] = {"HEVC_Main_AutoLevel"};\n'
        '            static const char *const entropy[] = {"CAVLC", "CABAC"};\n'
        '            for (unsigned i = 0; i < PropCount; ++i) {\n'
        '                if (i == PropH264EntropyMode && hevcSession(s)) continue;\n'
        '                names[count] = p->string(EncoderProperties[i].name);\n'
        '                values[count++] = i == PropProfileLevel ? (hevcSession(s) ? enumerated(hevc, sizeof hevc / sizeof hevc[0]) : enumerated(h264, sizeof h264 / sizeof h264[0]))\n'
        '                                  : i == PropH264EntropyMode ? enumerated(entropy, 2)\n'
        '                                  : EncoderProperties[i].type == \'b\' ? booleans : numbers;\n'
        '            }\n'
        '        }\n'
        '#endif\n'
        '        const int supported = p->dict(names, values, count);\n'
        '        Writer w(buffer, Capacity);\n'
        '        w.header(h.type, FlagReply, h.uuid, h.request);\n'
        '        w.s32(cc(",err"), 0);\n'
        '        w.plist(cc(",sup"), *p, supported);\n'
        '        sendToGuest(c, w, buffer);\n'
        '    }\n'
        '    delete p;\n'
        '    if (buffer) IOFree(buffer, Capacity);\n'
        '}',
    ),
    # 7c. Dbuf lookupRefused + inactive holder refresh; eset/emul/ecop handlers
    (
        '                if (!surface && s->surfaces && lookupErr == kIOReturnNotPermitted) {\n'
        '                    if (!s->holder) s->holder = processSurfaceClient(c->pid);\n'
        '                    surface = s->holder && lookupSurface(s->surfaces, surfaces[0], view, s->holder);\n'
        '                }',
        '                if (!surface && s->surfaces && lookupRefused(lookupErr)) {\n'
        '                    if (s->holder && s->holder->isInactive()) OSSafeReleaseNULL(s->holder);\n'
        '                    if (!s->holder) s->holder = processSurfaceClient(c->pid, s->surfaces);\n'
        '                    surface = s->holder && lookupSurface(s->surfaces, surfaces[0], view, s->holder);\n'
        '                }',
    ),
    (
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    case cc("eset"):\n'
        '        setEncoderProperty(s, m, n);\n'
        '        replyStatus(c, h, 0);\n'
        '        break;\n'
        '    case cc("emul"): case cc("epfr"):\n'
        '        replyStatus(c, h, 0);\n'
        '        break;',
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '    case cc("eset"): replyStatus(c, h, s && s->encoder ? setEncoderProperty(s, m, n) : -12903); break;\n'
        '    case cc("emul"): replyStatus(c, h, s && s->encoder ? setEncoderProperties(s, m, n) : -12903); break;\n'
        '    case cc("epfr"): replyStatus(c, h, 0); break;',
    ),
    (
        '            delete p;\n'
        '        } else {\n'
        '            replyStatus(c, h, -12900);\n'
        '        }\n'
        '        break;\n'
        '    }\n'
        '    case cc("dfrm"):',
        '            delete p;\n'
        '            break;\n'
        '        }\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '        if (h.type == cc("ecop") && s && s->encoder) {\n'
        '            Plist *p = new Plist();\n'
        '            uint8_t buffer[256];\n'
        '            const int value = p ? encoderProperty(s, name, *p) : -1;\n'
        '            if (value >= 0) {\n'
        '                Writer w(buffer, sizeof buffer);\n'
        '                w.header(h.type, FlagReply, h.uuid, h.request);\n'
        '                w.s32(cc(",err"), 0);\n'
        '                w.plist(cc(",val"), *p, value);\n'
        '                sendToGuest(c, w, buffer);\n'
        '            }\n'
        '            delete p;\n'
        '            if (value >= 0) break;\n'
        '        }\n'
        '#endif\n'
        '        replyStatus(c, h, -12900);\n'
        '        break;\n'
        '    }\n'
        '    case cc("dfrm"):',
    ),
    # 8. vt_host_client_close + FlagGuestReply + einv + dinv + -dec
    (
        '        teardown(s);\n'
        '        answerAllFrames(s, -12903);',
        '        teardown(s);\n'
        '        Header dinvH;\n'
        '        if (claimInvalidateReply(s, dinvH)) replyStatus(c, dinvH, 0);\n'
        '        answerAllFrames(s, -12903);',
    ),
    (
        '        if (h.type == cc("Demt")) {\n'
        '            answerFrame(s, 0, 0, h.request);   // a dropped frame\'s sent from here (sendDemt)\n'
        '            forgetDemt(s, h.request);\n'
        '            releaseAsync(s);\n'
        '        }',
        '        if (h.type == cc("Demt") || h.type == cc("Eemt")) {\n'
        '            if (h.type == cc("Demt")) answerFrame(s, 0, 0, h.request);   // a dropped frame\'s sent from here (sendDemt)\n'
        '            forgetDemt(s, h.request);\n'
        '            if (h.type == cc("Demt")) releaseAsync(s);\n'
        '            Header invH;\n'
        '            bool replyInv = false;\n'
        '            IOLockLock(s->lock);\n'
        '            if (s->invalidating && s->invalidateArmed && !s->workerRunning && s->sentDemtCount == 0) {\n'
        '                s->invalidating = false;\n'
        '                s->invalidateArmed = false;\n'
        '                invH.type = s->encoder ? cc("einv") : cc("dinv");\n'
        '                memcpy(invH.uuid, s->uuid, 16);\n'
        '                invH.request = s->invalidateRequest;\n'
        '                s->invalidateRequest = 0;\n'
        '                replyInv = true;\n'
        '            }\n'
        '            IOLockUnlock(s->lock);\n'
        '            if (replyInv) replyStatus(c, invH, 0);\n'
        '        }',
    ),
    (
        '    case cc("einv"):\n'
        '        if (s) teardown(s);\n'
        '        replyStatus(c, h, 0);\n'
        '        break;\n'
        '    case cc("-enc"):\n'
        '        if (s) {\n'
        '            teardown(s);',
        '    case cc("einv"):\n'
        '        if (!s) { replyStatus(c, h, 0); break; }\n'
        '        {\n'
        '            Header finH;\n'
        '            bool finish = false, running = false;\n'
        '            IOLockLock(s->lock);\n'
        '            if (s->finishWanted) {\n'
        '                finish = true;\n'
        '#ifdef QCOM_IRIS_ENABLE_ENCODER\n'
        '                finH.type = s->encFinishType;\n'
        '#else\n'
        '                finH.type = cc("ecfr");\n'
        '#endif\n'
        '                memcpy(finH.uuid, s->uuid, 16);\n'
        '                finH.request = s->finishRequest;\n'
        '                s->finishWanted = s->draining = false;\n'
        '            }\n'
        '            s->invalidating = true;\n'
        '            s->invalidateArmed = false;\n'
        '            s->invalidateRequest = h.request;\n'
        '            running = s->workerRunning;\n'
        '            if (running) s->stopping = true;\n'
        '            IOLockUnlock(s->lock);\n'
        '            if (finish) replyStatus(c, finH, 0);\n'
        '            if (running) {\n'
        '                IOLockWakeup(s->lock, &s->events, false);\n'
        '                IOLockWakeup(s->lock, &s->replied, false);\n'
        '            } else {\n'
        '                IOLockLock(s->lock);\n'
        '                while (s->frameTail != s->frameHead) {\n'
        '                    Session::Frame f = s->frames[s->frameTail % 64];\n'
        '                    ++s->frameTail;\n'
        '                    if (f.frame == INT64_MIN) continue;\n'
        '                    IOLockUnlock(s->lock);\n'
        '                    sendDroppedEncoded(s, f);\n'
        '                    IOLockLock(s->lock);\n'
        '                }\n'
        '                IOLockUnlock(s->lock);\n'
        '                resetSessionState(s, false);\n'
        '                Header invH;\n'
        '                bool replyNow = false;\n'
        '                IOLockLock(s->lock);\n'
        '                if (s->invalidating) {\n'
        '                    if (s->sentDemtCount == 0) {\n'
        '                        s->invalidating = false;\n'
        '                        s->invalidateArmed = false;\n'
        '                        invH.type = cc("einv");\n'
        '                        memcpy(invH.uuid, s->uuid, 16);\n'
        '                        invH.request = s->invalidateRequest;\n'
        '                        s->invalidateRequest = 0;\n'
        '                        replyNow = true;\n'
        '                    } else {\n'
        '                        s->invalidateArmed = true;\n'
        '                    }\n'
        '                }\n'
        '                IOLockUnlock(s->lock);\n'
        '                if (replyNow) replyStatus(c, invH, 0);\n'
        '            }\n'
        '        }\n'
        '        break;\n'
        '    case cc("-enc"):\n'
        '        if (s) {\n'
        '            teardown(s);\n'
        '            Header invH;\n'
        '            if (claimInvalidateReply(s, invH)) replyStatus(c, invH, 0);',
    ),
    (
        '    case cc("dinv"):\n'
        '        if (s) logEnd(s, "dinv");\n'
        '        if (s) teardown(s);\n'
        '        if (s) answerAllFrames(s, -12903);   // kVTInvalidSessionErr: never coming (not at startSession\'s teardown: a resume\'s)\n'
        '        replyStatus(c, h, 0);\n'
        '        break;\n'
        '    case cc("-dec"):\n'
        '        if (s) {\n'
        '            logEnd(s, "-dec");\n'
        '            teardown(s);\n'
        '            answerAllFrames(s, -12903);',
        '    case cc("dinv"):\n'
        '        if (!s) { replyStatus(c, h, 0); break; }\n'
        '        logEnd(s, "dinv");\n'
        '        {\n'
        '            Header finH;\n'
        '            bool finish = false, running = false;\n'
        '            IOLockLock(s->lock);\n'
        '            if (s->finishWanted) {\n'
        '                finish = true;\n'
        '                finH.type = cc("dfin");\n'
        '                memcpy(finH.uuid, s->uuid, 16);\n'
        '                finH.request = s->finishRequest;\n'
        '                s->finishWanted = s->draining = false;\n'
        '            }\n'
        '            s->invalidating = true;\n'
        '            s->invalidateArmed = false;\n'
        '            s->invalidateRequest = h.request;\n'
        '            running = s->workerRunning;\n'
        '            if (running) {\n'
        '                s->stopping = true;\n'
        '            } else {\n'
        '                discardInputs(s, nullptr, 0);\n'
        '                s->pendingFrames = 0;\n'
        '            }\n'
        '            IOLockUnlock(s->lock);\n'
        '            if (finish) replyStatus(c, finH, 0);\n'
        '            if (running) {\n'
        '                IOLockWakeup(s->lock, &s->events, false);\n'
        '                IOLockWakeup(s->lock, &s->replied, false);\n'
        '            } else {\n'
        '                retireHeldForInvalidate(s);\n'
        '                dropOutstanding(s);\n'
        '                resetSessionState(s, false);\n'
        '                Header dinvH;\n'
        '                bool replyNow = false;\n'
        '                IOLockLock(s->lock);\n'
        '                if (s->invalidating) {\n'
        '                    if (s->sentDemtCount == 0) {\n'
        '                        s->invalidating = false;\n'
        '                        s->invalidateArmed = false;\n'
        '                        dinvH.type = cc("dinv");\n'
        '                        memcpy(dinvH.uuid, s->uuid, 16);\n'
        '                        dinvH.request = s->invalidateRequest;\n'
        '                        s->invalidateRequest = 0;\n'
        '                        replyNow = true;\n'
        '                    } else {\n'
        '                        s->invalidateArmed = true;\n'
        '                    }\n'
        '                }\n'
        '                IOLockUnlock(s->lock);\n'
        '                if (replyNow) replyStatus(c, dinvH, 0);\n'
        '            }\n'
        '        }\n'
        '        break;\n'
        '    case cc("-dec"):\n'
        '        if (s) {\n'
        '            logEnd(s, "-dec");\n'
        '            teardown(s);\n'
        '            Header dinvH;\n'
        '            if (claimInvalidateReply(s, dinvH)) replyStatus(c, dinvH, 0);\n'
        '            answerAllFrames(s, -12903);',
    ),
]


def build_video_venus(
    *,
    out_root: Path,
    root_dir: Path,
    device_dir: Path,
    kits_dir: Path,
    iris_dir: Path,
    llvm_dir: Path,
    run_fn,
    require_fn,
    compile_c_fn,
    compile_cpp_fn,
) -> list[Path]:
    """Build SM8475 Venus/Iris2 VPU 2.0 + AppleVideoToolboxParavirtualizationDriver objects."""
    require_fn(
        (iris_dir / 'include/QcomIrisDevice.h').is_file()
        and (iris_dir / 'kernel/VtParavirt.cpp').is_file(),
        f'QcomIris module directory missing at {iris_dir}',
    )
    iris_linux = iris_dir / 'deps/linux/drivers/media/platform/qcom/iris'
    require_fn(
        (iris_linux / 'iris_vpu_buffer.c').is_file()
        and (iris_linux / 'iris_hfi_gen2_defines.h').is_file(),
        f'QcomIris Linux iris sources missing under {iris_linux}',
    )

    video_out = out_root / 'yudi-video'
    c_out = video_out / 'c'
    c_out.mkdir(parents=True, exist_ok=True)

    # 1. Stage SM8475-patched QcomIris headers & C modules and compile all QcomIris C modules + iris_vpu_buffer.c
    # Copy all include/*.h into video_out so relative #include "..." inside QcomIrisDevice.h / QcomIrisCore.h
    # resolves patched QcomIrisVpu.h and QcomIrisSession.h from video_out (avoiding struct-layout skew).
    for hdr in (iris_dir / 'include').glob('*.h'):
        (video_out / hdr.name).write_text(hdr.read_text())
    (video_out / 'QcomIrisVpu.h').write_text(
        apply_replacements((iris_dir / 'include/QcomIrisVpu.h').read_text(), QCOM_IRIS_VPU_H_VPU2_REPLS, 'QcomIrisVpu.h'))
    (video_out / 'QcomIrisSession.h').write_text(
        apply_replacements((iris_dir / 'include/QcomIrisSession.h').read_text(), QCOM_IRIS_SESSION_H_VPU2_REPLS, 'QcomIrisSession.h'))

    patched_vpu = video_out / 'IrisVpu.c'
    patched_vpu.write_text(apply_replacements((iris_dir / 'src/IrisVpu.c').read_text(), IRIS_VPU_VPU2_REPLS, 'IrisVpu.c'))

    patched_core = video_out / 'IrisCore.c'
    core_txt = apply_replacements((iris_dir / 'src/IrisCore.c').read_text(), IRIS_CORE_VPU2_REPLS, 'IrisCore.c')
    patched_core.write_text(core_txt)

    patched_sess = video_out / 'IrisSession.c'
    sess_txt = apply_replacements((iris_dir / 'src/IrisSession.c').read_text(), IRIS_SESSION_VPU2_REPLS, 'IrisSession.c')
    patched_sess.write_text(sess_txt)

    c_inc = (
        '-Os',
        '-Wno-unused-parameter',
        '-DQCOM_IRIS_HEAP_TABLES=1',
        '-DQCOM_IRIS_ENABLE_ENCODER=1',
        '-I', str(video_out),
        '-I', str(iris_dir / 'include'),
        '-I', str(iris_dir / 'src'),
        '-I', str(iris_dir / 'shim'),
        '-I', str(iris_linux),
        '-I', str(root_dir / 'kits/ArmSmmu4K'),
    )
    objs: list[Path] = []
    for src in sorted((iris_dir / 'src').glob('*.c')):
        if src.name == 'IrisVpu.c':
            actual = patched_vpu
        elif src.name == 'IrisCore.c':
            actual = patched_core
        elif src.name == 'IrisSession.c':
            actual = patched_sess
        elif src.name == 'IrisBuffers.c':
            patched_buffers = video_out / 'IrisBuffers.c'
            patched_buffers.write_text(apply_replacements(src.read_text(), IRIS_BUFFERS_VPU2_REPLS, 'IrisBuffers.c'))
            actual = patched_buffers
        else:
            actual = src
        obj = c_out / (src.stem + '.o')
        compile_c_fn(actual, obj, extra=c_inc)
        objs.append(obj)
    buf_obj = c_out / 'iris_vpu_buffer.o'
    compile_c_fn(iris_linux / 'iris_vpu_buffer.c', buf_obj, extra=c_inc)
    objs.append(buf_obj)

    # 2. Stage SM8475-patched Sm8550VideoCc.c and compile Sm8550VideoCc.o + Sm8550AppsSmmu.o
    plat_dir = root_dir / 'kits/Sm8550Platform'
    require_fn((plat_dir / 'Sm8550VideoCc.c').is_file() and (plat_dir / 'Sm8550AppsSmmu.c').is_file(),
               f'Sm8550Platform video/smmu sources missing under {plat_dir}')
    patched_vcc = video_out / 'Sm8550VideoCc.c'
    vcc_txt = apply_replacements((plat_dir / 'Sm8550VideoCc.c').read_text(), VIDEO_CC_REPLS, 'Sm8550VideoCc.c')
    patched_vcc.write_text(vcc_txt)
    vcc_obj = video_out / 'Sm8550VideoCc.o'
    compile_c_fn(patched_vcc, vcc_obj, extra=('-Os', '-I', str(plat_dir)))
    objs.append(vcc_obj)

    patched_smmu = video_out / 'Sm8550AppsSmmu.c'
    smmu_txt = apply_replacements((plat_dir / 'Sm8550AppsSmmu.c').read_text(), APPS_SMMU_REPLS, 'Sm8550AppsSmmu.c')
    patched_smmu.write_text(smmu_txt)
    smmu_obj = video_out / 'Sm8550AppsSmmu.o'
    compile_c_fn(patched_smmu, smmu_obj, extra=('-Os', '-I', str(plat_dir)))
    objs.append(smmu_obj)

    # 3. Stage SM8475-patched VideoProbe.cpp + VtHost.cpp and compile C++ QcomIris & VideoToolbox host
    patched_probe = video_out / 'VideoProbe.cpp'
    probe_txt = apply_replacements((kits_dir / 'VideoProbe.cpp').read_text(), VIDEO_PROBE_REPLS, 'VideoProbe.cpp')
    patched_probe.write_text(probe_txt)

    patched_media = video_out / 'IrisMedia.cpp'
    patched_media.write_text(apply_replacements(
        (iris_dir / 'kernel/IrisMedia.cpp').read_text(), IRIS_MEDIA_VPU2_REPLS, 'IrisMedia.cpp'))

    patched_vthost = video_out / 'VtHost.cpp'
    vthost_txt = apply_replacements((iris_dir / 'kernel/VtHost.cpp').read_text(),
                                    VTHOST_VPU2_REPLS + VTHOST_DELIVERY_REPLS + VTHOST_YUDI_REPLS, 'VtHost.cpp')
    patched_vthost.write_text(vthost_txt)

    iris_cxx_flags = (
        '-Os',
        '-DXNU_TARGET_OS_OSX=1',
        '-DQCOM_IRIS_HEAP_TABLES=1',
        '-DQCOM_IRIS_ENABLE_ENCODER=1',
        '-Wno-unused-function',
        '-I', str(video_out),
        '-I', str(kits_dir),
        '-I', str(iris_dir / 'include'),
        '-I', str(iris_dir / 'kernel'),
        '-I', str(iris_dir / 'shim'),
        '-I', str(iris_linux),
        '-I', str(plat_dir),
        '-I', str(root_dir / 'kits/ArmSmmu4K'),
    )
    for src, stem in (
        (patched_probe, 'VideoProbe'),
        (kits_dir / 'VideoToolboxProbe.cpp', 'VideoToolboxProbe'),
        (patched_media, 'IrisMedia'),
        (patched_vthost, 'VtHost'),
        (iris_dir / 'kernel/VtParavirt.cpp', 'VtParavirt'),
    ):
        compile_cpp_fn(src, video_out / f'{stem}.o', iris_cxx_flags)

    vtpv_late = video_out / 'VtParavirt.late.o'
    run_fn([
        llvm_dir / 'llvm-objcopy',
        '--remove-section=__DATA,__mod_init_func',
        '--globalize-symbol=__GLOBAL__sub_I_VtParavirt.cpp',
        video_out / 'VtParavirt.o',
        vtpv_late,
    ])

    objs.extend([
        video_out / 'VideoProbe.o',
        video_out / 'VideoToolboxProbe.o',
        video_out / 'IrisMedia.o',
        video_out / 'VtHost.o',
        vtpv_late,
    ])
    print(f'Video (SM8475 Venus/Iris2 VPU 2.0 + VideoToolbox): {len(objs)} objects (H.264/HEVC/VP9 HW decode)')
    return objs
