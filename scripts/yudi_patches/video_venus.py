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
        '    IOLog("[YUDI-VID] setHwmode: pulsing 0xa0160 + MVS0 HW_CTRL\\n");\n'
        '    wr(v.vpu, 0xa0160u, 3u);\n'
        '    wr(v.vpu, 0xa0160u, 2u);\n'
        '    wr(v.vpu, 0xa0160u, 0u);\n'
        '    const bool ok = sm8550_video_cc_hardware_mode(&v.ccIo, &v.cc, true);\n'
        '    IOLog("[YUDI-VID] setHwmode -> %d\\n", ok ? 1 : 0);\n'
        '    return ok ? 0 : -EIO;\n'
        '}',
    ),
    # Step-by-step live bringup telemetry for vote / powerOnController / powerOnHardware / loadFirmwareImage / start
    (
        '    v.voted = ok;\n'
        '    return ok;\n'
        '}',
        '    IOLog("[YUDI-VID] vote -> ok=%d found=0x%x\\n", ok ? 1 : 0, (unsigned)native_video_stats[14]);\n'
        '    v.voted = ok;\n'
        '    return ok;\n'
        '}',
    ),
    (
        'int powerOnController(void *)\n'
        '{\n'
        '    if (!vote()) return -EIO;\n'
        '    if (!sm8550_video_cc_configure(&v.ccIo, &v.cc, kMvs0Hz) || !sm8550_video_cc_controller_on(&v.ccIo, &v.cc)) {\n'
        '        native_video_stats[11] = (int32_t)(v.cc.failed_step | v.cc.failed_value << 8);\n'
        '        return -EIO;\n'
        '    }\n'
        '    return 0;\n'
        '}',
        'int powerOnController(void *)\n'
        '{\n'
        '    IOLog("[YUDI-VID] powerOnController: enter\\n");\n'
        '    if (!vote()) return -EIO;\n'
        '    IOLog("[YUDI-VID] powerOnController: video_cc_configure(%u)\\n", kMvs0Hz);\n'
        '    if (!sm8550_video_cc_configure(&v.ccIo, &v.cc, kMvs0Hz)) {\n'
        '        native_video_stats[11] = (int32_t)(v.cc.failed_step | v.cc.failed_value << 8);\n'
        '        IOLog("[YUDI-VID] video_cc_configure FAIL step=%u val=0x%x\\n", v.cc.failed_step, v.cc.failed_value);\n'
        '        return -EIO;\n'
        '    }\n'
        '    IOLog("[YUDI-VID] powerOnController: controller_on (mvs0c_div=%u mvs0_div=%u)\\n", v.cc.mvs0c_div, v.cc.mvs0_div);\n'
        '    if (!sm8550_video_cc_controller_on(&v.ccIo, &v.cc)) {\n'
        '        native_video_stats[11] = (int32_t)(v.cc.failed_step | v.cc.failed_value << 8);\n'
        '        IOLog("[YUDI-VID] controller_on FAIL step=%u val=0x%x\\n", v.cc.failed_step, v.cc.failed_value);\n'
        '        return -EIO;\n'
        '    }\n'
        '    IOLog("[YUDI-VID] powerOnController: OK\\n");\n'
        '    return 0;\n'
        '}',
    ),
    (
        'int powerOnHardware(void *)\n'
        '{\n'
        '    if (sm8550_video_cc_hardware_on(&v.ccIo, &v.cc)) return 0;\n'
        '    native_video_stats[11] = (int32_t)(v.cc.failed_step | v.cc.failed_value << 8);\n'
        '    return -EIO;\n'
        '}',
        'int powerOnHardware(void *)\n'
        '{\n'
        '    IOLog("[YUDI-VID] powerOnHardware: enter\\n");\n'
        '    if (sm8550_video_cc_hardware_on(&v.ccIo, &v.cc)) {\n'
        '        IOLog("[YUDI-VID] powerOnHardware: OK\\n");\n'
        '        return 0;\n'
        '    }\n'
        '    native_video_stats[11] = (int32_t)(v.cc.failed_step | v.cc.failed_value << 8);\n'
        '    IOLog("[YUDI-VID] powerOnHardware FAIL step=%u val=0x%x\\n", v.cc.failed_step, v.cc.failed_value);\n'
        '    return -EIO;\n'
        '}',
    ),
    (
        '    if (!rc && !scmOk(scm(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_AUTH_AND_RESET, 1, QCOM_IRIS_PAS_ID, 0, 0, 0))) rc = -EIO;\n'
        '    // tz_cp_config_vpu3\n'
        '    if (!rc && !scmOk(scm(kSvcMp, kMpVideoVar, 4, 0, 0x25800000, 0x01000000, 0x24800000))) {',
        '    IOLog("[YUDI-VID] loadFw: segs loaded rc=%d -> PAS_AUTH_AND_RESET(9)\\n", rc);\n'
        '    if (!rc && !scmOk(scm(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_AUTH_AND_RESET, 1, QCOM_IRIS_PAS_ID, 0, 0, 0))) rc = -EIO;\n'
        '    IOLog("[YUDI-VID] loadFw: PAS_AUTH rc=%d x0=%d x1=0x%x -> MP_VIDEO_VAR\\n", rc, native_video_stats[12], (unsigned)native_video_stats[13]);\n'
        '    // tz_cp_config_vpu2/vpu3 (identical: 0, 0x25800000, 0x01000000, 0x24800000)\n'
        '    if (!rc && !scmOk(scm(kSvcMp, kMpVideoVar, 4, 0, 0x25800000, 0x01000000, 0x24800000))) {',
    ),
    (
        '    __atomic_store_n(&v.ready, true, __ATOMIC_RELEASE);\n'
        '    native_video_stats[0] = StReady;\n'
        '    return true;',
        '    __atomic_store_n(&v.ready, true, __ATOMIC_RELEASE);\n'
        '    native_video_stats[0] = StReady;\n'
        '    IOLog("[YUDI-VID] start READY: bank=%u asid=%u out_bits=%u uc_iova=0x%x\\n", v.domain.bank, v.domain.asid, (unsigned)v.mmu.arena.config.output_bits, v.uc.iova);\n'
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

    # 1. Stage SM8475-patched IrisCore.c and compile all QcomIris C modules + iris_vpu_buffer.c
    patched_core = video_out / 'IrisCore.c'
    core_txt = apply_replacements((iris_dir / 'src/IrisCore.c').read_text(), IRIS_CORE_VPU2_REPLS, 'IrisCore.c')
    patched_core.write_text(core_txt)

    c_inc = (
        '-Os',
        '-Wno-unused-parameter',
        '-DQCOM_IRIS_HEAP_TABLES=1',
        '-I', str(iris_dir / 'include'),
        '-I', str(iris_dir / 'src'),
        '-I', str(iris_dir / 'shim'),
        '-I', str(iris_linux),
        '-I', str(root_dir / 'kits/ArmSmmu4K'),
    )
    objs: list[Path] = []
    for src in sorted((iris_dir / 'src').glob('*.c')):
        actual = patched_core if src.name == 'IrisCore.c' else src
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

    patched_vthost = video_out / 'VtHost.cpp'
    vthost_txt = apply_replacements((iris_dir / 'kernel/VtHost.cpp').read_text(), VTHOST_VPU2_REPLS, 'VtHost.cpp')
    patched_vthost.write_text(vthost_txt)

    iris_cxx_flags = (
        '-Os',
        '-DXNU_TARGET_OS_OSX=1',
        '-DQCOM_IRIS_HEAP_TABLES=1',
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
        (iris_dir / 'kernel/IrisMedia.cpp', 'IrisMedia'),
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
