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

IRIS_CORE_VPU2_REPLS = [
    # VPU 2.0 (iris_vpu2.c): power_off_hw calls iris_vpu_power_off_hw (no VPU3-only 0x1f000 AON NOC reset)
    (
        '    qcom_iris_vpu3_power_off_hardware(&c->vpu, c->num_vpp_pipe);\n'
        '    c->ops->power_off_hardware(c->ops->context);',
        '    /* SM8475 VPU 2.0 (iris_vpu2.c): power_off_hw skips VPU3-only 0x1f000 AON NOC reset. */\n'
        '    c->ops->power_off_hardware(c->ops->context);',
    ),
]

IRIS_SESSION_VPU2_REPLS = [
    # Iris2 receives the COMV buffer itself via CMD_BUFFER. The separate
    # VPU3 count property (0x03000193) is absent from the SM8475 HFI ABI.
    (
        '    if (type == QcomIrisBufComv && !release) {',
        '    if (s->encoder && type == QcomIrisBufComv && !release) {',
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
    # SM8475 VPU 2.0 (msm_venc.c): send HFI_PROP_QUALITY_MODE (HFI_MODE_MAX_QUALITY=1) on BITSTREAM port
    # and apply encoder caps per-port so OUT-port caps are set only on start_output (after BITSTREAM_RESOLUTION).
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
        '        if (input) {\n'
        '            (void)apply_setter(s, QcomIrisCapInputBufHostMaxCount);\n'
        '        } else {\n'
        '            apply_caps(s);\n'
        '            (void)property_u32(s, 0x03000148u /* HFI_PROP_QUALITY_MODE */, HFI_PORT_BITSTREAM, HFI_PAYLOAD_U32_ENUM, 1u);\n'
        '        }\n'
        '    } else {\n'
        '        apply_caps(s);\n'
        '    }\n'
        '    return 0;\n'
        '}',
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

# Yudi VideoToolbox low-latency encoder properties + #820 non-blocking dinv/einv retirement.
VTHOST_YUDI_REPLS = [
    # 1. Session fields for non-blocking dinv (#820) and low-latency encoder controls
    (
        '    bool stopping = false, workerRunning = false;',
        '    bool stopping = false, workerRunning = false;\n'
        '    bool invalidating = false, invalidateArmed = false, destroying = false;\n'
        '    uint64_t invalidateRequest = 0;',
    ),
    (
        '    int32_t encProfile = -1, encLevel = -1, encAllowBFrames = 0, encFullRange = -1;',
        '    int32_t encProfile = -1, encLevel = -1, encAllowBFrames = 0, encFullRange = -1;\n'
        '    bool encRealTime = false, encConstantBitRate = false;\n'
        '    uint32_t encMaxKeySec = 0;',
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
    # 5. Low-latency encoder properties in applyEncoderControls + setEncoderProperty
    (
        '    setEncoderCtrl(s, CidBFrames, 0);   // emitEncoded() emits invalid DTS (no frame reordering)\n'
        '    if (s->encBitrate) setEncoderCtrl(s, CidBitrate, s->encBitrate);\n'
        '    if (s->encGopSize) setEncoderCtrl(s, CidGopSize, s->encGopSize);',
        '    setEncoderCtrl(s, CidBFrames, 0);   // emitEncoded() emits invalid DTS (no frame reordering)\n'
        '    if (s->encRealTime || s->encConstantBitRate) {\n'
        '        setEncoderCtrl(s, CidBitrateMode, 1);   // V4L2_MPEG_VIDEO_BITRATE_MODE_CBR\n'
        '        setEncoderCtrl(s, CidPrependSpsPpsToIdr, 1);\n'
        '    }\n'
        '    if (s->encBitrate) setEncoderCtrl(s, CidBitrate, s->encBitrate);\n'
        '    uint32_t gop = s->encGopSize;\n'
        '    if (!gop && s->encMaxKeySec) {\n'
        '        const uint64_t fps = s->encFrameRate ? s->encFrameRate : 30u;\n'
        '        const uint64_t prod = uint64_t(s->encMaxKeySec) * fps;\n'
        '        gop = prod > 0x7fffffffULL ? 0x7fffffffu : uint32_t(prod);\n'
        '    }\n'
        '    if (gop) setEncoderCtrl(s, CidGopSize, gop);',
    ),
    (
        '    } else if (!strcmp(name, "ProfileLevel")) {',
        '    } else if (!strcmp(name, "RealTime") && plistInt(val.value, val.size, iv)) {\n'
        '        s->encRealTime = iv != 0;\n'
        '        if (s->open && !s->outputStreaming && !s->captureStreaming && s->encRealTime) {\n'
        '            setEncoderCtrl(s, CidBitrateMode, 1);\n'
        '            setEncoderCtrl(s, CidPrependSpsPpsToIdr, 1);\n'
        '        }\n'
        '    } else if (!strcmp(name, "ConstantBitRate") && plistInt(val.value, val.size, iv) && iv > 0) {\n'
        '        s->encBitrate = iv > 245000000 ? 245000000u : uint32_t(iv);\n'
        '        s->encConstantBitRate = true;\n'
        '        if (s->open) {\n'
        '            if (!s->outputStreaming && !s->captureStreaming) {\n'
        '                setEncoderCtrl(s, CidBitrateMode, 1);\n'
        '                setEncoderCtrl(s, CidPrependSpsPpsToIdr, 1);\n'
        '            }\n'
        '            setEncoderCtrl(s, CidBitrate, s->encBitrate);\n'
        '        }\n'
        '    } else if (!strcmp(name, "MaxKeyFrameIntervalDuration") && plistInt(val.value, val.size, iv) && iv > 0) {\n'
        '        s->encMaxKeySec = iv > 3600 ? 3600u : uint32_t(iv);\n'
        '        if (s->open && !s->encGopSize) {\n'
        '            const uint64_t fps = s->encFrameRate ? s->encFrameRate : 30u;\n'
        '            const uint64_t prod = uint64_t(s->encMaxKeySec) * fps;\n'
        '            setEncoderCtrl(s, CidGopSize, prod > 0x7fffffffULL ? 0x7fffffffu : uint32_t(prod));\n'
        '        }\n'
        '    } else if (!strcmp(name, "PrioritizeEncodingSpeedOverQuality") && plistInt(val.value, val.size, iv)) {\n'
        '        if (iv != 0) {\n'
        '            s->encRealTime = true;\n'
        '            if (s->open && !s->outputStreaming && !s->captureStreaming) {\n'
        '                setEncoderCtrl(s, CidBitrateMode, 1);\n'
        '                setEncoderCtrl(s, CidPrependSpsPpsToIdr, 1);\n'
        '            }\n'
        '        }\n'
        '    } else if (!strcmp(name, "MaximizePowerEfficiency") || !strcmp(name, "AllowTemporalCompression")) {\n'
        '        (void)iv;\n'
        '    } else if (!strcmp(name, "ProfileLevel")) {',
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

    # 1. Stage SM8475-patched IrisCore.c + IrisSession.c and compile all QcomIris C modules + iris_vpu_buffer.c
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
        '-I', str(iris_dir / 'include'),
        '-I', str(iris_dir / 'src'),
        '-I', str(iris_dir / 'shim'),
        '-I', str(iris_linux),
        '-I', str(root_dir / 'kits/ArmSmmu4K'),
    )
    objs: list[Path] = []
    for src in sorted((iris_dir / 'src').glob('*.c')):
        if src.name == 'IrisCore.c':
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
