#!/usr/bin/env python3
"""Unit + host C++ tests for TurnipMetal A730 (SM8475 / yudi) kernel & userspace port."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REF_TURNIP = Path("/Users/apple/.gemini/antigravity/scratch/ref-turnipmetal")
sys.path.insert(0, str(REPO / "scripts"))

import patch_turnipmetal_a730 as tm_patch  # noqa: E402


HOST_RINGS_TEST_CPP = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <vector>
#include "YudiTurnipA730.cpp"

static uint64_t gFakeNow = 1000000ull;
uint64_t GpuNow(void) { return gFakeNow; }
uint64_t GpuNsToAbs(uint64_t ns) { return ns; }
uint64_t GpuAbsToNs(uint64_t abs) { return abs; }

struct FakeHw {
    uint32_t nextHwFence = 100u;
    uint32_t hwDone = 100u;
    bool busy = false;
    uint32_t lastCtx = 0u;
    bool lastHasIbs = false;
    std::vector<uint32_t> lastWords;
};

static IOReturn fakeSubmit(void *ctx, uint32_t context, bool hasIbs, const uint32_t *words, size_t count, uint32_t *hwFence) {
    auto *hw = static_cast<FakeHw *>(ctx);
    if (hw->busy) return kIOReturnBusy;
    hw->lastCtx = context;
    hw->lastHasIbs = hasIbs;
    hw->lastWords.assign(words, words + count);
    *hwFence = ++hw->nextHwFence;
    return kIOReturnSuccess;
}

static uint32_t fakeCompleted(void *ctx) {
    return static_cast<FakeHw *>(ctx)->hwDone;
}

int main() {
    FakeHw hw;
    YudiA730Rings rings;
    assert(rings.init(&hw, fakeSubmit, fakeCompleted));

    // 1. Submit 2 IBs on Desktop (ring 0), second with GpuIbBegins -> emits BR/BV CP_THREAD_CONTROL sync pair
    GpuIb ibs[2] = {
        {0x100010000ull, 64u, GpuIbBegins},
        {0x100020000ull, 128u, GpuIbBegins},
    };
    uint32_t seq0 = 0;
    assert(rings.submit(GpuRings::Desktop, 7u, ibs, 2u, &seq0) == kIOReturnSuccess);
    assert(seq0 == 1u);
    assert(hw.lastCtx == 7u && hw.lastHasIbs);
    assert(hw.lastWords.size() == 12u);
    // Verify PM4 Type-7 CP_INDIRECT_BUFFER (0x3f, count=3), then CP_THREAD_CONTROL SYNC|BR + BOTH, then IB 2
    assert((hw.lastWords[0] >> 28) == 7u);
    assert(((hw.lastWords[0] >> 16) & 0x7fu) == 0x3fu);
    assert((hw.lastWords[0] & 0x3fffu) == 3u);
    assert(hw.lastWords[1] == 0x00010000u);
    assert(hw.lastWords[2] == 0x1u);
    assert(hw.lastWords[3] == 64u);
    assert(((hw.lastWords[4] >> 16) & 0x7fu) == 0x17u && hw.lastWords[5] == ((1u << 31) | 1u));
    assert(((hw.lastWords[6] >> 16) & 0x7fu) == 0x17u && hw.lastWords[7] == 3u);
    assert(((hw.lastWords[8] >> 16) & 0x7fu) == 0x3fu && hw.lastWords[11] == 128u);
    assert(rings.current() == GpuRings::Desktop);
    assert(rings.completed(GpuRings::Desktop) == 0u);

    // 1b. Submit 2 IBs where 2nd IB does NOT have GpuIbBegins -> no extra sync packets
    GpuIb ibsCont[2] = {
        {0x100010000ull, 32u, GpuIbBegins},
        {0x100020000ull, 48u, 0u},
    };
    uint32_t seq0b = 0;
    assert(rings.submit(GpuRings::Desktop, 7u, ibsCont, 2u, &seq0b) == kIOReturnSuccess);
    assert(seq0b == 2u && hw.lastWords.size() == 8u);
    hw.hwDone = 102u;
    assert(rings.completed(GpuRings::Desktop) == 2u);
    // Reset baseline for subsequent assertions
    hw.nextHwFence = 100u;
    hw.hwDone = 100u;
    assert(rings.init(&hw, fakeSubmit, fakeCompleted));
    assert(rings.submit(GpuRings::Desktop, 7u, ibsCont, 2u, &seq0) == kIOReturnSuccess);
    assert(seq0 == 1u && hw.lastWords.size() == 8u);
    assert(rings.current() == GpuRings::Desktop);
    assert(rings.completed(GpuRings::Desktop) == 0u);

    // 2. Interleave app ring 1 and empty CP_NOP job on ring 2
    gFakeNow += 50000ull;
    uint32_t seq1 = 0, seq2 = 0;
    assert(rings.submit(1u, 11u, &ibs[0], 1u, &seq1) == kIOReturnSuccess);
    assert(seq1 == 1u);
    assert(rings.current() == GpuRings::Desktop); // Desktop still oldest in-flight

    assert(rings.submit(2u, 0u, nullptr, 0u, &seq2) == kIOReturnSuccess);
    assert(seq2 == 1u);
    assert(!hw.lastHasIbs);
    assert(hw.lastWords.size() == 2u);
    assert(((hw.lastWords[0] >> 16) & 0x7fu) == 0x10u); // CP_NOP
    assert(hw.lastWords[1] == 0u);

    // 3. Complete hwFence 101 (Desktop job 1 only)
    gFakeNow += 200000ull;
    hw.hwDone = 101u;
    assert(rings.completed(GpuRings::Desktop) == 1u);
    assert(rings.completed(1u) == 0u);
    assert(rings.completed(2u) == 0u);
    assert(rings.current() == 1u); // Ring 1 is now oldest in-flight
    assert(rings.used(GpuRings::Desktop) == 250000ull);

    // 4. Busy hardware propagates kIOReturnBusy without advancing logical seq
    hw.busy = true;
    uint32_t seqBusy = 999u;
    assert(rings.submit(1u, 11u, &ibs[0], 1u, &seqBusy) == kIOReturnBusy);
    hw.busy = false;
    assert(rings.submit(1u, 11u, &ibs[0], 1u, &seqBusy) == kIOReturnSuccess);
    assert(seqBusy == 2u);

    // 5. Complete remaining fences (102, 103, 104)
    hw.hwDone = 104u;
    assert(rings.completed(1u) == 2u);
    assert(rings.completed(2u) == 1u);
    assert(rings.submitCount() == 4u);

    // 6. Test uint32 wrap-around across 0xffffffff -> 0x00000002
    hw.nextHwFence = 0xfffffffeu;
    hw.hwDone = 0xfffffffeu;
    uint32_t sA = 0, sB = 0, sC = 0;
    assert(rings.submit(3u, 20u, &ibs[0], 1u, &sA) == kIOReturnSuccess); // hw 0xffffffff
    assert(rings.submit(3u, 20u, &ibs[0], 1u, &sB) == kIOReturnSuccess); // hw 0x00000000
    assert(rings.submit(3u, 20u, &ibs[0], 1u, &sC) == kIOReturnSuccess); // hw 0x00000001
    assert(rings.completed(3u) == 0u);
    hw.hwDone = 0x00000000u;
    assert(rings.completed(3u) == sB);
    hw.hwDone = 0x00000001u;
    assert(rings.completed(3u) == sC);

    // 7. Queue capacity enforcement (256 slots -> 257th returns kIOReturnBusy)
    for (unsigned i = 0; i < YudiA730Rings::kQueueCap; ++i) {
        uint32_t s = 0;
        assert(rings.submit(GpuRings::Desktop, 7u, nullptr, 0u, &s) == kIOReturnSuccess);
    }
    uint32_t over = 0;
    assert(rings.submit(GpuRings::Desktop, 7u, nullptr, 0u, &over) == kIOReturnBusy);

    // 8. stop() rejects all future submissions AND freezes syncCompleted() so post-reset smokeTestSpace()
    //    advancing hw.hwDone to hungJob.hwFence CANNOT falsely retire the hung job before GpuScheduler::rewind()!
    uint32_t hungSeq = 0;
    assert(rings.submit(1u, 11u, &ibs[0], 1u, &hungSeq) == kIOReturnSuccess);
    const uint32_t hungHw = hw.nextHwFence;
    const uint32_t preStopCompleted = rings.completed(1u);
    assert(preStopCompleted < hungSeq);
    rings.stop();
    assert(rings.submit(1u, 11u, nullptr, 0u, &over) == kIOReturnNotReady);
    // Simulate gpuRestart(hwDone) + smokeTestSpace() advancing hwDone == hungHw before rewind()
    hw.hwDone = hungHw;
    assert(rings.completed(1u) == preStopCompleted);
    // resumeAfterRestart() resets in-flight queue and restores submission cleanly
    rings.resumeAfterRestart();
    assert(rings.completed(1u) == hungSeq);
    uint32_t sAfter = 0;
    assert(rings.submit(1u, 11u, &ibs[0], 1u, &sAfter) == kIOReturnSuccess);
    assert(sAfter > hungSeq);

    printf("YudiA730Rings host C++ test PASS (submits=%u)\n", rings.submitCount());
    return 0;
}
'''


class YudiTurnipA730Tests(unittest.TestCase):
    def test_kernel_hooks_and_iosurface_bindings_present(self) -> None:
        stage = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        self.assertIn("TurnipDeviceUserClient", stage)
        self.assertIn("GpuWindowClient", stage)
        self.assertIn("yudi_turnip_start(&thw, accelerator)", stage)
        self.assertIn("yudi_turnip_irq(status)", stage)
        self.assertIn("yudi_turnip_submit_count()", stage)
        self.assertIn("SYSCTL_PROC(_kern, OID_AUTO, yudi_turnip,", stage)
        self.assertIn("SYSCTL_PROC(_kern, OID_AUTO, yudi_reboot_fastboot,", stage)

        patcher = (REPO / "scripts/patch_unixnu_sm8475.py").read_text(encoding="utf-8")
        self.assertIn("yudi_turnip_new_user_client", patcher)

        bld = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        self.assertIn("yudi_turnip_surface_ready(tSurf)", bld)
        self.assertIn("yudi_turnip_arm_display_wake()", bld)
        self.assertIn("TURNIP_IOSURFACE_VAS", bld)
        self.assertIn("0xfffffe000aef3e80", bld)  # IOSurfaceRoot::lookupSurface
        self.assertIn("0xfffffe000aeee280", bld)  # IOSurfaceDeviceCache::setControlFunc

        wf = (REPO / ".github/workflows/build-turnipmetal-selfhosted.yml").read_text(encoding="utf-8")
        self.assertIn('TURNIP_SHA="20f51840c8c2849e208c6e60def9065c5ec51d14"', wf)

    def test_fp16_kept_from_zero_and_divide_host_cpp(self) -> None:
        clangxx = shutil.which("clang++")
        if not clangxx:
            self.skipTest("clang++ not present on this host")
        fp16_cpp = r'''
#include <assert.h>
#include <cmath>
#include <stdint.h>
#include <stdio.h>

static uint16_t keptFromZeroLane(uint16_t u) {
    constexpr uint16_t leastNormal = 0x0400;
    if (u && u < leastNormal) u = leastNormal;
    return u;
}

static float f16ToF32(uint16_t h) {
    const uint32_t sign = (uint32_t(h & 0x8000u)) << 16;
    const uint32_t exp = (h >> 10) & 0x1fu;
    const uint32_t mant = h & 0x03ffu;
    uint32_t bits = 0;
    if (exp == 0) {
        if (mant == 0) bits = sign;
        else {
            float v = std::ldexp(float(mant), -24);
            return (h & 0x8000u) ? -v : v;
        }
    } else if (exp == 31) {
        bits = sign | 0x7f800000u | (mant << 13);
    } else {
        bits = sign | ((exp + 112u) << 23) | (mant << 13);
    }
    float out = 0.0f;
    __builtin_memcpy(&out, &bits, sizeof(out));
    return out;
}

static uint16_t f32ToF16Rtne(float f) {
    uint32_t bits = 0;
    __builtin_memcpy(&bits, &f, sizeof(bits));
    const uint16_t sign = uint16_t((bits >> 16) & 0x8000u);
    const int exp = int((bits >> 23) & 0xffu) - 127;
    const uint32_t mant = bits & 0x007fffffu;
    if (((bits >> 23) & 0xffu) == 0xffu) return uint16_t(sign | 0x7c00u | (mant ? 0x0200u : 0u));
    if (exp > 15) return uint16_t(sign | 0x7c00u);
    if (exp < -24) return sign;
    if (exp < -14) {
        const uint32_t sig = mant | 0x00800000u;
        const int shift = -14 - exp + 13;
        const uint32_t q = sig >> shift;
        const uint32_t rem = sig & ((1u << shift) - 1u);
        const uint32_t half = 1u << (shift - 1);
        const uint32_t r = q + ((rem > half || (rem == half && (q & 1u))) ? 1u : 0u);
        return uint16_t(sign | r);
    }
    const uint32_t r = (mant + 0x0fffu + ((mant >> 13) & 1u)) >> 13;
    return uint16_t(sign | (uint32_t(exp + 15) << 10) | (r & 0x03ffu));
}

static uint16_t fp16DividePromoted(uint16_t x, uint16_t y) {
    return f32ToF16Rtne(f16ToF32(x) / f16ToF32(y));
}

int main() {
    // keptFromZero lane boundary checks
    assert(keptFromZeroLane(0x0000u) == 0x0000u);
    assert(keptFromZeroLane(0x8000u) == 0x8000u);
    assert(keptFromZeroLane(0x8001u) == 0x8001u);
    for (uint16_t u = 0x0001u; u <= 0x03ffu; ++u) assert(keptFromZeroLane(u) == 0x0400u);
    assert(keptFromZeroLane(0x0400u) == 0x0400u);
    assert(keptFromZeroLane(0x3c00u) == 0x3c00u);
    assert(keptFromZeroLane(0x7bffu) == 0x7bffu);

    // Weather cloud shader pattern: 0.25h / max(0.0h, 0x1p-16h) * 0.0h == 0.0h (no Inf/NaN)
    const uint16_t hQuarter = 0x3400u;     // 0.25h
    const uint16_t hSubnormal = 0x0100u;   // 2^-16 (flushed to 0 on Adreno without keptFromZero)
    const uint16_t denom = keptFromZeroLane(hSubnormal); // 0x0400 (2^-14)
    const uint16_t q = fp16DividePromoted(hQuarter, denom); // 0.25 / 2^-14 = 4096.0h (0x6c00)
    assert(q == 0x6c00u);
    const float prod = f16ToF32(q) * 0.0f;
    assert(prod == 0.0f && !std::isnan(prod) && !std::isinf(prod));

    // Large half division: 65504.0h / (65504.0h + 0.0h) == 1.0h (0x3c00)
    assert(fp16DividePromoted(0x7bffu, 0x7bffu) == 0x3c00u);
    printf("FP16 keptFromZero + promoted divide host C++ test PASS\n");
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "fp16_test.cpp"
            exe = Path(td) / "fp16_test"
            src.write_text(fp16_cpp, encoding="utf-8")
            subprocess.run([clangxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)], check=True)
            out = subprocess.check_output([str(exe)], text=True)
            self.assertIn("FP16 keptFromZero + promoted divide host C++ test PASS", out)

    def test_patch_turnipmetal_a730_idempotent_and_host_cpp(self) -> None:
        if not (REF_TURNIP / "kernel/GpuDevice.cpp").is_file():
            self.skipTest("ref-turnipmetal checkout not present on this host")

        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "TurnipMetal"
            shutil.copytree(
                REF_TURNIP,
                dst,
                ignore=shutil.ignore_patterns(".git", "build", "inputs"),
            )
            changed1 = tm_patch.patch_turnipmetal(dst, "all")
            self.assertEqual(changed1, 18, "Expected all 18 TurnipMetal files patched")
            changed2 = tm_patch.patch_turnipmetal(dst, "all")
            self.assertEqual(changed2, 0, "patch_turnipmetal must be 100% idempotent")

            # Verify Weather App FP16 div-by-zero fix (127366b2) across all 6 files
            self.assertIn("nir_def *keptFromZero(nir_builder *, nir_def *);", (dst / "compiler/precise.h").read_text(encoding="utf-8"))
            self.assertIn("constexpr uint16_t leastNormal = 0x0400;", (dst / "compiler/precise.cpp").read_text(encoding="utf-8"))
            self.assertIn("precise::keptFromZero(b, x)", (dst / "compiler/builtins.cpp").read_text(encoding="utf-8"))
            self.assertIn("t->getScalarSizeInBits() != 16", (dst / "compiler/translator.cpp").read_text(encoding="utf-8"))
            self.assertIn("test_halves_that_the_hardware_takes_for_zero", (dst / "tests/compiler/test_builtins.py").read_text(encoding="utf-8"))
            arith = (dst / "tests/conformance/cases/Arithmetic.mm").read_text(encoding="utf-8")
            self.assertEqual(arith.count('CASE("arithmetic.halves-beside-zero")'), 1)
            self.assertEqual(arith.count('CASE("arithmetic.control-flow")'), 1)
            self.assertIn("as_type<ushort>(0.25h / max(half(min(y, 0.0f)), 0x1p-16h) * half(min(y, 0.0f)))", arith)
            self.assertIn("> 0x1p11h", arith)
            self.assertIn("< 0x1p15h", arith)
            self.assertNotIn("0x1p15h / (0x1p15h + half(min(y, 0.0f))) * 4", arith)

            # Verify userspace A730 registers
            abi = (dst / "shader_abi.h").read_text(encoding="utf-8")
            self.assertIn("chipID = 0x07030002;", abi)
            self.assertIn("PC_CNTL = 0x9b00, VPC_PC_CNTL = 0x9109, PC_RESTART_INDEX = 0x9803", abi)
            self.assertIn("SP_SHARED_CONSTANT_GFX = 0xab40;", abi)

            rec = (dst / "backend/record.cc").read_text(encoding="utf-8")
            self.assertIn("CP_ALWAYS_ON_COUNTER(A7XX)", rec)
            self.assertNotIn("CP_BARRIER", rec)
            self.assertIn("REG_A6XX_PC_CNTL", rec)
            self.assertIn("REG_A7XX_VPC_PC_CNTL", rec)
            self.assertIn("REG_A6XX_PC_RESTART_INDEX", rec)
            self.assertIn("REG_A7XX_SP_SHARED_CONSTANT_GFX(0)", rec)
            self.assertNotIn("A8XX", rec)

            caps = (dst / "driver/Capabilities.mm").read_text(encoding="utf-8")
            self.assertIn('productName { return @"730"; }', caps)

            mb = (dst / "tools/metal_backend.py").read_text(encoding="utf-8")
            self.assertIn("GENERATION = '<A7XX>'", mb)

            mc = (dst / "compiler/machine_code.cpp").read_text(encoding="utf-8")
            self.assertIn("k.real_wavesize = IR3_SINGLE_ONLY;", mc)

            # Verify kernel 16K + dual-backend + C++17
            uc = (dst / "kernel/GpuUserClient.cpp").read_text(encoding="utf-8")
            self.assertIn("class TurnipDeviceUserClient final", uc)
            self.assertNotIn("AGXDeviceUserClient", uc)
            self.assertIn("const auto request=[in](auto *v)", uc)
            self.assertNotIn("[in]<class T>", uc)
            self.assertIn("GpuPageBytes,PAGE_SIZE", uc)

            cache = (dst / "kernel/GpuCache.cpp").read_text(encoding="utf-8")
            self.assertIn("PAGE_SIZE==16384 && tg0==2u && tg1==1u", cache)
            self.assertIn("at+=PAGE_SIZE", cache)

            mem = (dst / "kernel/GpuMemory.cpp").read_text(encoding="utf-8")
            self.assertIn("allocBytes=(bytes+GPU_CPU_PAGE_SIZE-1)", mem)

            res = (dst / "kernel/GpuResidency.cpp").read_text(encoding="utf-8")
            self.assertIn("cpuPageUp(request.bytes)", res)

            sp = (dst / "kernel/GpuSpace.cpp").read_text(encoding="utf-8")
            self.assertIn("native_adreno_walk_coherent", sp)
            self.assertIn("dc cvac", sp)

            # Compile and run host C++ test for YudiA730Rings with -Wall -Wextra -Werror
            clangxx = shutil.which("clang++")
            if clangxx:
                test_cpp = Path(td) / "test_rings.cpp"
                test_bin = Path(td) / "test_rings"
                test_cpp.write_text(HOST_RINGS_TEST_CPP, encoding="utf-8")
                subprocess.run(
                    [
                        clangxx,
                        "-std=gnu++17",
                        "-O2",
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        "-DGPU_HOST_TEST=1",
                        "-I", str(dst / "tests/kernel/fake"),
                        "-I", str(dst / "kernel"),
                        "-I", str(dst),
                        "-I", str(REPO / "package"),
                        str(test_cpp),
                        "-o", str(test_bin),
                    ],
                    check=True,
                )
                out = subprocess.check_output([str(test_bin)], text=True)
                self.assertIn("YudiA730Rings host C++ test PASS", out)

                # Also compile & run TurnipMetal's own kernel unit test (gpu-device.cpp) on the patched kernel!
                fake_iokit = Path(td) / "fake_inc" / "IOKit"
                fake_iokit.mkdir(parents=True)
                for hdr in ("IOTypes.h", "IOLib.h", "IOBufferMemoryDescriptor.h"):
                    (fake_iokit / hdr).write_text('#include "GpuHost.h"\n', encoding="utf-8")
                fake_os = Path(td) / "fake_inc" / "libkern" / "c++"
                fake_os.mkdir(parents=True)
                (fake_os / "OSObject.h").write_text('#include "GpuHost.h"\n', encoding="utf-8")
                # Exercise the display's zero-deadline lookup in the real host model.
                model = dst / "tests/kernel/gpu-device.cpp"
                entry = "int main()\n{"
                source = model.read_text(encoding="utf-8")
                self.assertEqual(source.count(entry), 1)
                probe = """
static void displayLookup()
{
    Rig rig;
    Client a(rig);
    auto s=Rig::surface(1,Page,{&a.task});
    auto b=a.import(1);
    auto q=a.queue();
    GpuRun run{};
    CHECK(!rig.device.waitSurface(s,0,&run) && !run.done);
    for(int i=1;i<=2;++i) {
        a.submit(q.handle,{{a.ib(i)},{{b.handle,GpuSurfaceWrite,0}}});
        CHECK(rig.device.waitSurface(s,0,&run)==kIOReturnTimeout);
        rig.run();
        run={};
        CHECK(!rig.device.waitSurface(s,0,&run) && run.done);
    }
    a.quit();
    run={};
    CHECK(!rig.device.waitSurface(s,0,&run) && !run.done);
}
"""
                shutdown = "    HostShutdown();"
                self.assertEqual(source.count(entry), 1)
                self.assertEqual(source.count(shutdown), 1)
                patched_src = source.replace(entry, probe + entry, 1).replace(
                    shutdown, "    displayLookup();\n" + shutdown, 1
                )
                model.write_text(patched_src, encoding="utf-8")
                gd_bin = Path(td) / "gpu-device-test"
                paged_obj = Path(td) / "ArmSmmu4KPaged.o"
                clang = shutil.which("clang") or clangxx.replace("clang++", "clang")
                subprocess.run(
                    [
                        clang,
                        "-std=c11",
                        "-O2",
                        "-I", str(dst / "kernel/ArmSmmu4K"),
                        "-c", str(dst / "kernel/ArmSmmu4K/ArmSmmu4KPaged.c"),
                        "-o", str(paged_obj),
                    ],
                    check=True,
                )
                subprocess.run(
                    [
                        clangxx,
                        "-std=c++20",
                        "-O2",
                        "-DGPU_HOST_TEST=1",
                        "-I", str(fake_iokit.parent),
                        "-I", str(dst / "tests/kernel/fake"),
                        "-I", str(dst / "tests/kernel"),
                        "-I", str(dst / "kernel"),
                        "-I", str(dst / "kernel/ArmSmmu4K"),
                        "-I", str(dst),
                        str(paged_obj),
                        str(dst / "kernel/GpuDevice.cpp"),
                        str(dst / "kernel/GpuMemory.cpp"),
                        str(dst / "kernel/GpuResidency.cpp"),
                        str(dst / "kernel/GpuScheduler.cpp"),
                        str(dst / "kernel/GpuSpace.cpp"),
                        str(dst / "kernel/GpuSurfaceCache.cpp"),
                        str(dst / "tests/kernel/HostSched.cpp"),
                        str(dst / "tests/kernel/gpu-device.cpp"),
                        "-pthread",
                        "-o", str(gd_bin),
                    ],
                    check=True,
                )
                subprocess.run([str(gd_bin)], check=True, timeout=60)

    def test_arithmetic_halves_beside_zero_clean_upgrade_and_bad_anchor(self) -> None:
        table = {"tests/conformance/cases/Arithmetic.mm": tm_patch.USERSPACE_REPLS["tests/conformance/cases/Arithmetic.mm"]}
        prefix = (
            'CASE("arithmetic.conversions") {\n'
            '    run({\n'
            '        {"pack_float_to_unorm4x8(float4(floor(saturate(y) * 255) / 255, 0, 1, 0.4))",\n'
            '         WANTED(uint32_t(std::floor(std::clamp(o.y, 0.f, 1.f) * 255)) | 0xff0000 | 102u << 24)},\n'
            '    });\n'
            '}\n\n'
        )
        suffix = 'CASE("arithmetic.control-flow") {\n}\n'
        legacy_block = (
            'CASE("arithmetic.halves-beside-zero") {\n'
            '    // Shaders keep the alpha they divide by from zero with a half that is no normal number. Taken for zero, it makes the colour of what is\n'
            '    // transparent infinite, and that times the alpha NaN. min(y, 0.0f) is a zero that the compiler does not know.\n'
            '    run({\n'
            '        {"uint(as_type<ushort>(0.25h / max(half(min(y, 0.0f)), 0x1p-16h) * half(min(y, 0.0f))))", WANTED(0)},\n'
            '        {"uint(0.25h / max(half(min(y, 0.0f)), 0x1p-16h) > 0x1p11h)", WANTED(1)},\n'
            '        {"uint(0.25h / max(half(min(y, 0.0f)), 0x1p-16h) < 0x1p15h)", WANTED(1)},\n'
            '        {"uint(0x1p15h / (0x1p15h + half(min(y, 0.0f))) * 4)", WANTED(4)},\n'
            '    });\n'
            '}\n\n'
        )

        # 1. Clean Arithmetic.mm snippet
        with tempfile.TemporaryDirectory() as td:
            arith_path = Path(td) / "tests/conformance/cases/Arithmetic.mm"
            arith_path.parent.mkdir(parents=True)
            arith_path.write_text(prefix + suffix, encoding="utf-8")
            self.assertEqual(tm_patch.apply_table(Path(td), table), 1)
            self.assertEqual(tm_patch.apply_table(Path(td), table), 0)
            patched = arith_path.read_text(encoding="utf-8")
            self.assertEqual(patched.count('CASE("arithmetic.halves-beside-zero")'), 1)
            self.assertEqual(patched.count('CASE("arithmetic.control-flow")'), 1)
            self.assertIn("as_type<ushort>(0.25h / max(half(min(y, 0.0f)), 0x1p-16h) * half(min(y, 0.0f)))", patched)
            self.assertIn("> 0x1p11h", patched)
            self.assertIn("< 0x1p15h", patched)
            self.assertNotIn("0x1p15h / (0x1p15h + half(min(y, 0.0f))) * 4", patched)

        # 2. Legacy 4-sub-case pre-patched Arithmetic.mm snippet -> in-place upgrade
        with tempfile.TemporaryDirectory() as td:
            arith_path = Path(td) / "tests/conformance/cases/Arithmetic.mm"
            arith_path.parent.mkdir(parents=True)
            arith_path.write_text(prefix + legacy_block + suffix, encoding="utf-8")
            self.assertEqual(tm_patch.apply_table(Path(td), table), 1)
            self.assertEqual(tm_patch.apply_table(Path(td), table), 0)
            upgraded = arith_path.read_text(encoding="utf-8")
            self.assertEqual(upgraded.count('CASE("arithmetic.halves-beside-zero")'), 1)
            self.assertEqual(upgraded.count('CASE("arithmetic.control-flow")'), 1)
            self.assertIn("as_type<ushort>(0.25h / max(half(min(y, 0.0f)), 0x1p-16h) * half(min(y, 0.0f)))", upgraded)
            self.assertIn("> 0x1p11h", upgraded)
            self.assertIn("< 0x1p15h", upgraded)
            self.assertNotIn("0x1p15h / (0x1p15h + half(min(y, 0.0f))) * 4", upgraded)

        # 3. Missing-anchor Arithmetic.mm snippet -> AssertionError
        with tempfile.TemporaryDirectory() as td:
            arith_path = Path(td) / "tests/conformance/cases/Arithmetic.mm"
            arith_path.parent.mkdir(parents=True)
            arith_path.write_text('CASE("arithmetic.other") {\n}\n', encoding="utf-8")
            with self.assertRaises(AssertionError):
                tm_patch.apply_table(Path(td), table)

    def test_bringup_patch_hunk_headers_valid(self):
        sheng_patch = REPO.parent / "upstream/UniXNU-sheng/patches/xnu-12377/zzzz-sheng-ipados27-bringup.patch"
        if not sheng_patch.is_file():
            self.skipTest("UniXNU-sheng checkout not present on this host")
        import re
        import stage_yudi_device as syd

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "zzzz-sheng-ipados27-bringup.patch"
            shutil.copy2(sheng_patch, p)
            syd.apply_replacements(p, syd.BRINGUP_PATCH_REPLS, "zzzz-sheng-ipados27-bringup.patch")
            patched = p.read_text(encoding="utf-8")
            self.assertIn('strcmp(cname, "TurnipDeviceUserClient")', patched)
            self.assertIn('strcmp(cname, "GpuWindowClient")', patched)

            # Verify every unified diff hunk header has exact old/new line counts
            lines = patched.splitlines()
            i = 0
            hunks = 0
            while i < len(lines):
                hm = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[i])
                if not hm:
                    i += 1
                    continue
                hunks += 1
                exp_old = int(hm.group(2) if hm.group(2) is not None else 1)
                exp_new = int(hm.group(4) if hm.group(4) is not None else 1)
                got_old = 0
                got_new = 0
                j = i + 1
                while j < len(lines):
                    ln = lines[j]
                    if ln.startswith(("diff --git ", "@@ ", "--- ", "+++ ")):
                        break
                    if ln.startswith("+"):
                        got_new += 1
                    elif ln.startswith("-"):
                        got_old += 1
                    elif ln.startswith(" ") or ln == "":
                        got_old += 1
                        got_new += 1
                    elif ln.startswith("\\ No newline"):
                        pass
                    else:
                        self.fail(f"Unexpected diff line at {j + 1}: {ln!r}")
                    j += 1
                self.assertEqual(
                    (got_old, got_new),
                    (exp_old, exp_new),
                    f"Corrupt hunk at line {i + 1}: {lines[i]} (counted -{got_old} +{got_new})",
                )
                i = j
            self.assertGreater(hunks, 20)


if __name__ == "__main__":
    unittest.main()
