#!/usr/bin/env python3
"""ASan+UBSan and boundary tests for Audio macOS 2 ms mic period & 64B Hexagon DMA alignment."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class TestYudiAudioPeriodPolicy(unittest.TestCase):
    def test_period_policy_alignment_and_clamping_asan_ubsan(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-audio-policy-") as td:
            tdp = Path(td)
            harness = tdp / "audio_policy_test.c"
            harness.write_text(
                r'''
#include <assert.h>
#include <stdio.h>
#include "YudiAudioPeriodPolicy.h"

int main(void) {
    YudiAudioTiming t;

    /* 1. macOS playback-only (mode=1): 1 ms, 48 frames, 192 B, in_flight=2, lead=6ms, in_lead=5ms */
    yudi_audio_compute_timing(true, 1u, false, 0, false, 0, false, 0, false, 0, false, &t);
    assert(t.period_ms == 1u);
    assert(t.period_frames == 48u);
    assert(t.period_bytes == 192u);
    assert(t.in_flight == 2u);
    assert(t.lead_ms == 6u && t.lead_frames == 288u);
    assert(t.in_lead_ms == 5u && t.in_lead_frames == 240u);
    assert(t.odd_mic_rounded == 0u);
    assert(t.self_test_periods == 400u);

    /* 2. macOS mic-enabled (mode=5): 2 ms, 96 frames, 192 B mono capture (192 % 64 == 0) */
    yudi_audio_compute_timing(true, 5u, false, 0, false, 0, false, 0, false, 0, false, &t);
    assert(t.period_ms == 2u);
    assert(t.period_frames == 96u);
    assert(t.period_bytes == 384u);
    assert(t.cap_bytes == 192u && (t.cap_bytes % 64u) == 0u);
    assert(t.in_flight == 2u);
    assert(t.lead_ms == 6u && t.in_lead_ms == 5u);
    assert(t.self_test_periods == 200u);
    assert(t.odd_mic_rounded == 0u);

    /* 3. Non-macOS (iOS/iPadOS): 10 ms, 480 frames, in_flight=4, lead=300ms, in_lead=20ms */
    yudi_audio_compute_timing(false, 5u, false, 0, false, 0, false, 0, false, 0, false, &t);
    assert(t.period_ms == 10u);
    assert(t.period_frames == 480u);
    assert(t.cap_bytes == 960u && (t.cap_bytes % 64u) == 0u);
    assert(t.in_flight == 4u);
    assert(t.lead_ms == 300u && t.in_lead_ms == 20u);
    assert(t.self_test_periods == 60u);

    /* 4. Odd audio-period-ms (1,3,5,7,9) with mic enabled rounds up to even ms for 64B Hexagon alignment */
    const uint32_t odds[] = {1u, 3u, 5u, 7u, 9u};
    for (size_t i = 0; i < sizeof(odds) / sizeof(odds[0]); ++i) {
        yudi_audio_compute_timing(true, 4u, true, odds[i], false, 0, false, 0, false, 0, false, &t);
        assert(t.period_ms == odds[i] + 1u);
        assert(t.odd_mic_rounded == 1u);
        assert((t.cap_bytes % 64u) == 0u);

        /* Explicit opt-in audio-odd-mic-period=1 preserves odd ms */
        yudi_audio_compute_timing(true, 4u, true, odds[i], false, 0, false, 0, false, 0, true, &t);
        assert(t.period_ms == odds[i]);
        assert(t.odd_mic_rounded == 0u);
    }

    /* 5. Extreme clamping & DMA slot bounds across all combinations */
    yudi_audio_compute_timing(true, 5u, true, 0u, true, 0u, true, 0u, true, 0u, false, &t);
    assert(t.period_ms == 2u && t.in_flight == 2u && t.lead_ms == 2u && t.in_lead_ms == 1u);
    assert(8u * t.period_bytes <= 32768u && 8u * t.cap_bytes <= 32768u);

    yudi_audio_compute_timing(true, 5u, true, 999u, true, 99u, true, 999u, true, 999u, false, &t);
    assert(t.period_ms == 10u && t.in_flight == 6u && t.lead_ms == 300u && t.in_lead_ms == 100u);
    assert(8u * t.period_bytes <= 32768u && 8u * t.cap_bytes <= 32768u);

    puts("audio_policy_test: PASS");
    return 0;
}
''',
                encoding="utf-8",
            )
            exe = tdp / "audio_policy_test"
            subprocess.run(
                [
                    "clang", "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    f"-I{REPO / 'package'}", str(harness), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_audio_probe_wires_policy_and_preserves_smmu_guard(self) -> None:
        probe = (REPO / "package/YudiAudioProbe.cpp").read_text(encoding="utf-8")
        for sym in (
            '#include "YudiAudioPeriodPolicy.h"',
            "#include <kern/sched.h>",
            "#undef MAXPRI",
            'extern "C" kern_return_t kernel_thread_start_priority(thread_continue_t, void *, integer_t, thread_t *);',
            "c->in_lead_frames = gAudio.timing.in_lead_frames;",
            "#if SHENG_AUDIO_VERSION >= 2u",
            "BASEPRI_PREEMPT_HIGH",
            'PE_parse_boot_argn("audio-period-ms"',
            'PE_parse_boot_argn("audio-inflight"',
            'PE_parse_boot_argn("audio-lead-ms"',
            'PE_parse_boot_argn("audio-in-lead-ms"',
            'PE_parse_boot_argn("audio-odd-mic-period"',
            "static_assert((kCapOffset % 64u) == 0u",
            "0x1801u",
            "if (!gAudio.smmuApproved)",
        ):
            self.assertIn(sym, probe)
        # Ensure #if SHENG_AUDIO_VERSION >= 2u guards both in_lead_frames and zero_period_frames
        v2_idx = probe.index("#if SHENG_AUDIO_VERSION >= 2u")
        self.assertLess(v2_idx, probe.index("c->in_lead_frames = gAudio.timing.in_lead_frames;"))
        self.assertLess(v2_idx, probe.index("c->zero_period_frames = "))

    def test_audio_probe_arm64e_compiles_with_abi_v1_and_v2(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-audio-arm64e-") as td:
            for ver in (1, 2):
                inc = Path(td) / f"inc_v{ver}"
                for d in ("IOKit", "libkern", "mach", "kern", "pexpert", "sys"):
                    (inc / d).mkdir(parents=True)
                (inc / "mach/vm_param.h").write_text("#pragma once\n#include <stdint.h>\n#define PAGE_SIZE 16384u\n", encoding="utf-8")
                (inc / "mach/kmod.h").write_text("#pragma once\ntypedef struct { char name[64]; } kmod_info_t;\n", encoding="utf-8")
                (inc / "libkern/OSKextLib.h").write_text("#pragma once\n", encoding="utf-8")
                (inc / "kern/sched.h").write_text("#pragma once\n#define MAXPRI 127\n#define BASEPRI_PREEMPT_HIGH 95\n", encoding="utf-8")
                (inc / "kern/clock.h").write_text(
                    "#pragma once\n#include <stdint.h>\n"
                    "typedef struct { uint32_t numer; uint32_t denom; } mach_timebase_info_data_t;\n"
                    'extern "C" uint64_t mach_absolute_time(void);\n'
                    'extern "C" void clock_timebase_info(mach_timebase_info_data_t *);\n'
                    'extern "C" void nanoseconds_to_absolutetime(uint64_t, uint64_t *);\n'
                    'extern "C" void absolutetime_to_nanoseconds(uint64_t, uint64_t *);\n'
                    'extern "C" void clock_interval_to_deadline(uint32_t, uint32_t, uint64_t *);\n'
                    "#define NSEC_PER_MSEC 1000000u\n#define NSEC_PER_USEC 1000u\n"
                    "#define kMillisecondScale 1000000u\n#define kMicrosecondScale 1000u\n",
                    encoding="utf-8",
                )
                (inc / "kern/thread.h").write_text(
                    "#pragma once\n#include <stdint.h>\n"
                    "typedef void *thread_t;\ntypedef void (*thread_continue_t)(void *, int);\n"
                    "typedef int kern_return_t;\ntypedef int integer_t;\ntypedef int wait_result_t;\ntypedef void *event_t;\n"
                    "#define KERN_SUCCESS 0\n"
                    "enum { THREAD_UNINT = 0, THREAD_ABORTSAFE = 1, THREAD_AWAKENED = 0, THREAD_TIMED_OUT = 1 };\n"
                    'extern "C" thread_t current_thread(void);\n'
                    'extern "C" void thread_set_thread_name(thread_t, const char *);\n'
                    'extern "C" kern_return_t kernel_thread_start(thread_continue_t, void *, thread_t *);\n'
                    'extern "C" void thread_deallocate(thread_t);\n'
                    'extern "C" kern_return_t thread_terminate(thread_t);\n'
                    'extern "C" wait_result_t assert_wait(event_t, int);\n'
                    'extern "C" wait_result_t assert_wait_deadline(event_t, int, uint64_t);\n'
                    'extern "C" wait_result_t thread_block(void *);\n'
                    'extern "C" void thread_wakeup(event_t);\n'
                    "#define THREAD_CONTINUE_NULL ((void *)0)\n",
                    encoding="utf-8",
                )
                (inc / "pexpert/pexpert.h").write_text(
                    '#pragma once\nextern "C" int PE_parse_boot_argn(const char *, void *, int);\n',
                    encoding="utf-8",
                )
                (inc / "sys/systm.h").write_text(
                    '#pragma once\n#include <stddef.h>\nextern "C" int snprintf(char *, size_t, const char *, ...);\n',
                    encoding="utf-8",
                )
                (inc / "IOKit/IOLib.h").write_text(
                    "#pragma once\n#include <stddef.h>\n#include <stdint.h>\n"
                    "typedef int32_t IOReturn;\ntypedef uint32_t IOOptionBits;\n"
                    "typedef uint64_t IOPhysicalAddress;\ntypedef uint64_t IOByteCount;\ntypedef uint64_t IOVirtualAddress;\n"
                    "struct IOLock;\nstruct IOSimpleLock;\ntypedef uint32_t IOInterruptState;\n"
                    "enum { kIOReturnSuccess = 0, kIODirectionInOut = 0, kIOMapInhibitCache = 0x400, "
                    "kIOMapWriteCombineCache = 0x200, kIOMapAnywhere = 1, kIOMemoryPhysicallyContiguous = 0x10, "
                    "kIOMemoryKernelUserShared = 0x1000 };\n"
                    'extern "C" void IOLog(const char *, ...);\n'
                    'extern "C" void IOSleep(unsigned);\n'
                    'extern "C" void IODelay(unsigned);\n'
                    'extern "C" void *IOMallocData(size_t);\n'
                    'extern "C" void IOFreeData(void *, size_t);\n'
                    'extern "C" IOLock *IOLockAlloc(void);\n'
                    'extern "C" void IOLockLock(IOLock *);\n'
                    'extern "C" void IOLockUnlock(IOLock *);\n'
                    'extern "C" void IOLockWakeup(IOLock *, void *, bool);\n'
                    'extern "C" int IOLockSleepDeadline(IOLock *, void *, uint64_t, uint32_t);\n'
                    'extern "C" IOSimpleLock *IOSimpleLockAlloc(void);\n'
                    'extern "C" void IOSimpleLockLock(IOSimpleLock *);\n'
                    'extern "C" void IOSimpleLockUnlock(IOSimpleLock *);\n',
                    encoding="utf-8",
                )
                (inc / "IOKit/IOMemoryDescriptor.h").write_text(
                    "#pragma once\n#include <IOKit/IOLib.h>\n"
                    "class IOMemoryMap { public: IOVirtualAddress getVirtualAddress(); void release(); };\n"
                    "class IOMemoryDescriptor { public:\n"
                    "  static IOMemoryDescriptor *withPhysicalAddress(IOPhysicalAddress, IOByteCount, IOOptionBits);\n"
                    "  IOMemoryMap *map(IOOptionBits = 0);\n"
                    "  IOMemoryMap *createMappingInTask(void *, IOVirtualAddress, IOOptionBits, IOByteCount = 0, IOByteCount = 0);\n"
                    "  void retain();\n"
                    "  void release();\n"
                    "};\nextern void *kernel_task;\n",
                    encoding="utf-8",
                )
                (inc / "IOKit/IOBufferMemoryDescriptor.h").write_text(
                    "#pragma once\n#include <IOKit/IOMemoryDescriptor.h>\n"
                    "class IOBufferMemoryDescriptor : public IOMemoryDescriptor { public:\n"
                    "  static IOBufferMemoryDescriptor *inTaskWithPhysicalMask(void *, IOOptionBits, IOByteCount, uint64_t);\n"
                    "  static IOBufferMemoryDescriptor *inTaskWithOptions(void *, IOOptionBits, IOByteCount, IOByteCount);\n"
                    "  void *getBytesNoCopy();\n"
                    "  IOPhysicalAddress getPhysicalAddress();\n"
                    "  IOReturn prepare();\n"
                    "};\n",
                    encoding="utf-8",
                )
                (inc / "IOKit/IODeviceMemory.h").write_text(
                    "#pragma once\n#include <IOKit/IOMemoryDescriptor.h>\n"
                    "class IODeviceMemory : public IOMemoryDescriptor { public:\n"
                    "  static IODeviceMemory *withRange(IOPhysicalAddress, IOByteCount);\n"
                    "};\n",
                    encoding="utf-8",
                )
                (inc / "IOKit/IOService.h").write_text(
                    "#pragma once\n#include <IOKit/IOLib.h>\n"
                    "class OSObject {};\n"
                    "class OSMetaClass { public: static void *preModLoad(const char *); static int postModLoad(void *); };\n"
                    "class IOService : public OSObject { public:\n"
                    "  virtual bool start(IOService *);\n"
                    "  virtual void stop(IOService *);\n"
                    "  void registerService();\n"
                    "};\n"
                    "#define OSDeclareDefaultStructors(cls) public: cls();\n"
                    "#define OSDefineMetaClassAndStructors(cls, sup) cls::cls() {}\n",
                    encoding="utf-8",
                )
                (inc / "AppsSmmuLock.h").write_text(
                    "#pragma once\n"
                    'extern "C" bool sm8550_apps_smmu_lock(void) __attribute__((weak_import));\n'
                    'extern "C" void sm8550_apps_smmu_unlock(void) __attribute__((weak_import));\n'
                    "class AppsSmmuLock { bool held; public:\n"
                    "  AppsSmmuLock():held(sm8550_apps_smmu_lock && sm8550_apps_smmu_unlock && sm8550_apps_smmu_lock()) {}\n"
                    "  ~AppsSmmuLock(){if(held)sm8550_apps_smmu_unlock();}\n"
                    "  bool transfer(){bool o=held;held=false;return o;}\n"
                    "  bool ready() const {return held || !sm8550_apps_smmu_lock;}\n"
                    "};\n",
                    encoding="utf-8",
                )
                (inc / "ShengAdsp.h").write_text(
                    "#pragma once\n#include <stdint.h>\n"
                    "#define SHENG_ADSP_MAX_MESSAGE 1200u\n"
                    "typedef struct ShengAdspChannel ShengAdspChannel;\n"
                    "typedef struct { void (*state)(void *, int); void (*receive)(void *, const uint8_t *, uint32_t); } ShengAdspClient;\n",
                    encoding="utf-8",
                )
                (inc / "ShengGpr.h").write_text(
                    "#pragma once\n#include <stddef.h>\n#include <stdint.h>\n"
                    "#define GPR_HEADER_BYTES 24u\n#define GPR_VERSION 0u\n"
                    "#define GPR_DOMAIN_ADSP 2u\n#define GPR_DOMAIN_APPS 3u\n#define GPR_PORT_APM 1u\n"
                    "#define GPR_OP_BASIC_RESULT 0x02001005u\n#define GPR_OP_APM_GET_SPF_STATE 0x01001021u\n"
                    "#define GPR_OP_APM_SPF_STATE 0x02001007u\n#define GPR_MAX_PACKET 512u\n"
                    "typedef struct { uint32_t version, header_bytes, size, dst_domain, src_domain, src_port, dst_port, token, opcode; const uint8_t *payload; uint32_t payload_bytes; } GprPacket;\n"
                    "enum { GprOk = 0, GprShort = -1 };\n"
                    "uint32_t gpr_encode(uint8_t *, uint32_t, const GprPacket *, const void *, uint32_t);\n"
                    "int gpr_decode(const uint8_t *, uint32_t, GprPacket *);\n"
                    "int gpr_basic_result(const GprPacket *, uint32_t *, uint32_t *);\n"
                    "enum { SpfIgnored = 0, SpfNotReady = 1, SpfIsReady = 2, SpfError = 3, SpfDone = 4 };\n"
                    "typedef struct { uint32_t port, token, state, queries, max_queries, answers, errors, timeouts, ignored, last_status, last_opcode; } GprSpfProbe;\n"
                    "void gpr_spf_init(GprSpfProbe *, uint32_t, uint32_t);\n"
                    "uint32_t gpr_spf_next(GprSpfProbe *, uint8_t[GPR_HEADER_BYTES]);\n"
                    "int gpr_spf_receive(GprSpfProbe *, const uint8_t *, uint32_t);\n"
                    "int gpr_spf_timeout(GprSpfProbe *);\n",
                    encoding="utf-8",
                )
                (inc / "GeniI2c.h").write_text(
                    "#pragma once\n#include <stdint.h>\n"
                    "#define GENI_FW_REVISION 0x68u\n#define GENI_CLK_CFG 0x48u\n#define GENI_SCL_COUNTERS 0x278u\n"
                    "#define GENI_M_IRQ_STATUS 0x610u\n#define GENI_M_IRQ_CLEAR 0x618u\n#define GENI_PROTO_I2C 3u\n"
                    "typedef struct { uint32_t (*read)(void *, uint32_t); void (*write)(void *, uint32_t, uint32_t); void *ctx; } GeniIo;\n"
                    "enum { GeniPending = 0, GeniDone = 1, GeniFailed = 2 };\n"
                    "typedef struct { GeniIo io; uint8_t address, phase, reading, hold, reg, value, error, data; uint32_t rx, error_status; } GeniI2c;\n"
                    "int geni_i2c_prepare(GeniI2c *, const GeniIo *, uint8_t, uint32_t *);\n"
                    "void geni_i2c_recover(GeniI2c *);\n"
                    "int geni_i2c_start_read_bytes(GeniI2c *, const uint8_t *, uint32_t, uint32_t);\n"
                    "int geni_i2c_start_write_bytes(GeniI2c *, const uint8_t *, uint32_t);\n"
                    "int geni_i2c_poll(GeniI2c *);\n"
                    "int geni_i2c_timeout(GeniI2c *);\n",
                    encoding="utf-8",
                )
                (inc / "TouchBoard.h").write_text(
                    "#pragma once\n#include <stdint.h>\n"
                    "#define TB_APPS_SMMU_BASE 0x15000000ULL\n#define TB_APPS_SMMU_SIZE 0xd0000ULL\n"
                    "#define TB_GCC_BASE 0x00100000ULL\n#define TB_DFS_LEVELS 8u\n"
                    "#define TB_RCG_PERF_CFG(l) (0x40u + (l) * 4u)\n"
                    "#define TB_RCG_PERF_M(l) (0x60u + (l) * 4u)\n"
                    "#define TB_RCG_PERF_N(l) (0x80u + (l) * 4u)\n"
                    "static inline uint64_t tb_dfs_level_hz(uint32_t, uint32_t, uint32_t) { return 19200000ULL; }\n",
                    encoding="utf-8",
                )
                (inc / "QcomRpmh.h").write_text(
                    "#pragma once\n#include <stddef.h>\n#include <stdint.h>\n"
                    "typedef struct { uint32_t address; uint16_t levels[16]; unsigned level_count; } QcomRpmhResource;\n"
                    "typedef struct { uint32_t offset, value; } QcomRpmhWrite;\n"
                    "typedef struct { uint32_t tcs_stride, cmd_stride, irq_status, irq_clear, wait_for_cmpl, control, status, cmd_enable, cmd_msgid, cmd_addr, cmd_data; } QcomRscLayout;\n"
                    "int qcom_cmd_db_find(const uint8_t *, size_t, const char *, QcomRpmhResource *);\n"
                    "int qcom_rpmh_level_index(const QcomRpmhResource *, uint32_t, uint32_t *);\n"
                    "QcomRscLayout qcom_rsc_layout(uint32_t);\n"
                    "unsigned qcom_rpmh_active_request(const QcomRscLayout *, unsigned, const uint32_t *, const uint32_t *, unsigned, QcomRpmhWrite *, unsigned);\n"
                    "unsigned qcom_rpmh_finish(const QcomRscLayout *, unsigned, QcomRpmhWrite *, unsigned);\n",
                    encoding="utf-8",
                )
                v2_fields = (
                    "    volatile uint32_t in_lead_frames;\n"
                    "    volatile uint32_t zero_period_frames;\n"
                    if ver >= 2 else ""
                )
                (inc / "ShengAudioAbi.h").write_text(
                    f"#pragma once\n#include <stdint.h>\n"
                    f'#define SHENG_AUDIO_CLASS "ShengAudio"\n'
                    f"#define SHENG_AUDIO_MAGIC 0x53484155u\n"
                    f"#define SHENG_AUDIO_VERSION {ver}u\n"
                    f"#define SHENG_AUDIO_RATE 48000u\n"
                    f"#define SHENG_AUDIO_OUT_CHANNELS 2u\n"
                    f"#define SHENG_AUDIO_IN_CHANNELS 1u\n"
                    f"#define SHENG_AUDIO_PERIOD_FRAMES 480u\n"
                    f"#define SHENG_AUDIO_RING_FRAMES 65536u\n"
                    f"enum {{ ShengAudioMemoryControl = 0, ShengAudioMemoryOutput = 1, ShengAudioMemoryInput = 2 }};\n"
                    f"enum {{ ShengAudioStartOutput = 0, ShengAudioStopOutput = 1, ShengAudioStartInput = 2, ShengAudioStopInput = 3 }};\n"
                    f"enum {{ ShengAudioOutputRunning = 1u << 0, ShengAudioInputRunning = 1u << 1, ShengAudioOutputReady = 1u << 2, ShengAudioInputReady = 1u << 3 }};\n"
                    f"typedef struct {{\n"
                    f"    uint32_t magic, version;\n"
                    f"    uint32_t rate, out_channels, in_channels, period_frames, ring_frames, lead_frames;\n"
                    f"    volatile uint32_t state, effects_mode;\n"
                    f"    uint64_t ticks_per_frame_q32;\n"
                    f"    volatile uint64_t out_anchor_host, in_anchor_host;\n"
                    f"    volatile uint64_t out_frames, in_frames;\n"
                    f"    volatile uint32_t out_late, in_late;\n"
                    f"    volatile uint32_t out_seq, in_seq;\n"
                    f"    volatile uint64_t out_written, in_written, out_written_host;\n"
                    f"    volatile uint32_t out_holes, volume_gain_q24;\n"
                    f"{v2_fields}"
                    f"    volatile uint64_t out_consumed;\n"
                    f"    volatile int32_t base_lead, drift_min, drift_max, play_resyncs;\n"
                    f"    volatile int32_t base_capture, cap_resyncs, dsp_status;\n"
                    f"    volatile uint32_t periods_sent, periods_done, late_drops;\n"
                    f"}} ShengAudioControl;\n"
                    f"#define SHENG_AUDIO_DIAG_OFFSET 2048u\n"
                    f"#define SHENG_AUDIO_DIAG_SLOTS 32u\n"
                    f"typedef struct {{ volatile uint32_t count, loads; volatile uint32_t selector[32], where[32]; volatile uint32_t volume_milli, volume_sets, mix_peak, in_misses; volatile int32_t ahead_min, ahead_max, behind_min, behind_max; volatile uint32_t io_frames, writes, overlaps, overlap_max, frames_total, gaps, gap_frames, interval[6]; volatile uint64_t last_end, last_host; volatile int32_t skew_min, skew_max, io_pri, io_base, io_policy, io_tc, io_pri_min; volatile uint32_t io_period, io_computation, io_constraint, host_clock; volatile int32_t host_clock_result; }} ShengAudioDiag;\n",
                    encoding="utf-8",
                )
                obj = Path(td) / f"YudiAudioProbe_v{ver}.o"
                subprocess.run(
                    [
                        "xcrun", "clang++", "-std=c++17", "-target", "arm64e-apple-macos15",
                        "-O2", "-fno-exceptions", "-fno-rtti", "-mgeneral-regs-only",
                        "-DXNU_TARGET_OS_OSX=1",
                        "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                        "-I", str(inc), "-I", str(REPO / "package"),
                        "-c", str(REPO / "package/YudiAudioProbe.cpp"), "-o", str(obj),
                    ],
                    check=True,
                )


if __name__ == "__main__":
    unittest.main()
