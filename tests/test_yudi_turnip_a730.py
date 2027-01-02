#!/usr/bin/env python3
"""Unit + host C++ tests for TurnipMetal v1.3.0 A730 (SM8475 / yudi) kernel & userspace port."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PINNED_TURNIP_SHA = "0ed185c6b13607e8f5697b3bb485465b33c7b031"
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


SURFACE_PIXELS_TEST_CPP = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include "SurfacePixels.h"

struct Mode {
    uint64_t width;
    uint64_t height;
    bool fitsWithTightAlloc;
};

int main() {
    // All 5 yudi 16:10 Retina HiDPI backing resolutions (2.0x of 1024x640..1920x1200)
    const Mode modes[] = {
        {2048, 1280, true},
        {2560, 1600, true},
        {2880, 1800, false},
        {3360, 2100, false},
        {3840, 2400, true},
    };
    const uint32_t compTypes[] = {SurfaceCompressionAgx, SurfaceCompressionUniversal};

    for (uint32_t comp : compTypes) {
        for (const Mode &m : modes) {
            const uint64_t rowBytes = m.width * 4u;
            const uint64_t flagsRow = surfaceAlign(surfaceAlign(m.width, 16) / 16, 64);
            const uint64_t flags = surfaceAlign(flagsRow * surfaceAlign(surfaceAlign(m.height, 4) / 4, 16), 4096);
            const uint64_t ubwcRow = surfaceAlign(rowBytes, 256);
            const uint64_t tiles = surfaceAlign(ubwcRow * surfaceAlign(m.height, 16), 4096);
            const uint64_t allocWithMeta = flags + tiles;

            // Unpatched pixelsOf() passes IOSurfaceGetAllocSize(surface):
            // 1) With standard compressed IOSurface allocation (flags + tiles), UBWC is enabled on all 5 modes.
            SurfacePlane unpatchedFull = {
                .offset = 0,
                .width = m.width,
                .height = m.height,
                .bytesPerRow = rowBytes,
                .bytesPerElement = 4,
                .elementPixels = 1,
                .compressionType = comp,
                .planes = 1,
                .surfaceBytes = allocWithMeta,
            };
            SurfacePixels gotUnpatchedFull = surfacePixels(unpatchedFull);
            assert(gotUnpatchedFull.flagsBytesPerRow != 0);
            assert(gotUnpatchedFull.flagsBytes == flags);
            assert(gotUnpatchedFull.offset == flags);

            // 2) Even with a tight +160 KiB metadata slack over linear size, 2048x1280 / 2560x1600 / 3840x2400
            //    already have 256B-aligned rows & 16-aligned heights so unpatched pixelsOf enables 10-bit UBWC!
            SurfacePlane unpatchedTight = unpatchedFull;
            unpatchedTight.surfaceBytes = rowBytes * m.height + 163840u;
            SurfacePixels gotUnpatchedTight = surfacePixels(unpatchedTight);
            if (m.fitsWithTightAlloc) {
                assert(gotUnpatchedTight.flagsBytesPerRow != 0);
            }

            // Patched pixelsOf() passes .surfaceBytes = 0:
            // Guarantees linear scanout (flagsBytesPerRow == 0) and exact linear bytesPerRow on ALL 5 modes!
            SurfacePlane patched = unpatchedFull;
            patched.surfaceBytes = 0;
            SurfacePixels gotPatched = surfacePixels(patched);
            assert(gotPatched.flagsBytesPerRow == 0);
            assert(gotPatched.flagsBytes == 0);
            assert(gotPatched.offset == 0);
            assert(gotPatched.bytesPerPixel == 4);
            const uint64_t expectedLinearRow = (comp == SurfaceCompressionAgx) ? rowBytes : surfaceAlign(rowBytes, 64);
            assert(gotPatched.bytesPerRow == expectedLinearRow);
        }
    }
    printf("SurfacePixels 5-tier Retina HiDPI boundary test PASS\n");
    return 0;
}
'''


def _turnip_abi_version(root: Path) -> int | None:
    abi_h = root / "gpu_abi.h"
    if not abi_h.is_file():
        return None
    m = re.search(r"GpuAbiVersion\s*=\s*(\d+)", abi_h.read_text(encoding="utf-8"))
    return int(m.group(1)) if m else None


class YudiTurnipA730Tests(unittest.TestCase):
    def _resolve_turnip_v130(self) -> Path:
        env_dir = os.environ.get("TURNIPMETAL_DIR", "").strip()
        if env_dir:
            p = Path(env_dir).resolve()
            if not (p / "kernel/GpuDevice.cpp").is_file():
                self.fail(f"TURNIPMETAL_DIR={p} is set but missing kernel/GpuDevice.cpp")
            abi = _turnip_abi_version(p)
            if abi is None or abi < 3:
                self.fail(f"TURNIPMETAL_DIR={p} has GpuAbiVersion={abi} (< 3; v1.3.0 required)")
            return p

        for cand in (
            REPO.parent / "TurnipMetal",
            Path("/Users/apple/.gemini/antigravity/scratch/ref-turnipmetal"),
        ):
            if (cand / "kernel/GpuDevice.cpp").is_file():
                abi = _turnip_abi_version(cand)
                if abi is not None and abi >= 3:
                    return cand
        self.skipTest("TurnipMetal v1.3.0 (GpuAbiVersion >= 3) checkout not present; set TURNIPMETAL_DIR to enforce")

    def _copy_and_patch_turnip(self, src: Path, dst: Path) -> tuple[int, int]:
        shutil.copytree(
            src,
            dst,
            ignore=shutil.ignore_patterns(".git", "build", "inputs"),
        )
        changed1 = tm_patch.patch_turnipmetal(dst, "all")
        changed2 = tm_patch.patch_turnipmetal(dst, "all")
        return changed1, changed2

    def test_kernel_hooks_iosurface_14_bindings_and_ci_contracts(self) -> None:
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

        # Contract 6a: TURNIP_IOSURFACE_VAS exact 14 entries, no _mach_vm_pressure_level_monitor, -iquote for TURNIP_DIR
        bld = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        self.assertIn("yudi_turnip_surface_ready(tSurf)", bld)
        self.assertIn("yudi_turnip_arm_display_wake()", bld)
        self.assertIn("'-iquote', str(TURNIP_DIR),", bld)
        self.assertNotIn("'-I', str(TURNIP_DIR),", bld)
        self.assertIn("14 IOSurface bindings", bld)

        m_vas = re.search(r"TURNIP_IOSURFACE_VAS\s*=\s*\{(.*?)\}", bld, re.S)
        self.assertIsNotNone(m_vas, "TURNIP_IOSURFACE_VAS dict not found")
        entries = re.findall(r"'([^']+)'\s*:\s*(0x[0-9a-fA-F]+)", m_vas.group(1))
        self.assertEqual(len(entries), 14, f"Expected 14 TURNIP_IOSURFACE_VAS entries, got {len(entries)}")
        vas = {sym: int(addr, 16) for sym, addr in entries}
        self.assertNotIn("_mach_vm_pressure_level_monitor", vas)
        self.assertNotIn("mach_vm_pressure_level_monitor", vas)
        for sym, addr in vas.items():
            self.assertEqual(addr & 0xFFFFFFFFFF000000, 0xFFFFFE000A000000, f"Unexpected VA range for {sym}: {addr:#x}")
        for sym, exp in (
            ("__ZN13IOSurfaceRoot13lookupSurfaceEjP4task", 0xFFFFFE000AEF3E80),
            ("__ZN20IOSurfaceDeviceCache14setControlFuncEPvPFvS0_PS_jyyE", 0xFFFFFE000AEEE280),
            ("__ZN20IOSurfaceSharedEvent14retainFromTaskEP4taskj", 0xFFFFFE000AED74A8),
            ("__ZNK20IOSurfaceSharedEvent17getCompletedValueEv", 0xFFFFFE000AED7584),
            ("__ZN28IOSurfaceSharedEventListener8listenerE22thread_call_priority_t", 0xFFFFFE000AED5354),
            ("__ZN20IOSurfaceSharedEvent14notifyListenerEP28IOSurfaceSharedEventListeneryyP8OSObjectPFvS3_PS_yyE", 0xFFFFFE000AED7D2C),
        ):
            self.assertEqual(vas.get(sym), exp, f"Mismatch for {sym}")

        # Contract 6b: build_turnipmetal_macos.py removes MetalDevice.mm, links libclang_rt.osx.a, stamps driver .o cache
        macos_bld = (REPO / "scripts/build_turnipmetal_macos.py").read_text(encoding="utf-8")
        self.assertNotIn("MetalDevice.mm", macos_bld)
        self.assertIn("libclang_rt.osx.a", macos_bld)
        self.assertIn("-print-resource-dir", macos_bld)
        self.assertIn(".driver-stamp", macos_bld)

        # Contract 6c: all 3 CI workflows pin 0ed185c6b13607e8f5697b3bb485465b33c7b031 and drop stale SHAs
        for wf_rel in (
            ".github/workflows/build-turnipmetal-selfhosted.yml",
            ".github/workflows/build-yudi-selfhosted.yml",
            ".github/workflows/build-yudi-xnu-oss.yml",
        ):
            wf_txt = (REPO / wf_rel).read_text(encoding="utf-8")
            self.assertIn(PINNED_TURNIP_SHA, wf_txt, f"{wf_rel} missing pinned TurnipMetal v1.3.0 SHA")
            self.assertNotIn("20f51840c8c2849e208c6e60def9065c5ec51d14", wf_txt, f"{wf_rel} still has stale v1.0.1 SHA")
            self.assertNotIn("9800a18bd7751120d14d04333ea1735c7b4d87b3", wf_txt, f"{wf_rel} still has stale v1.0.0 SHA")

    def test_patch_turnipmetal_v130_idempotent_anchors_and_version_iquote(self) -> None:
        src = self._resolve_turnip_v130()
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "TurnipMetal"
            changed1, changed2 = self._copy_and_patch_turnip(src, dst)
            self.assertEqual(changed1, 13, "Expected all 13 TurnipMetal v1.3.0 files patched")
            self.assertEqual(changed2, 0, "patch_turnipmetal must be 100% idempotent")

            # Contract 1: full-tree anchor verification against real 0ed185c6
            self.assertTrue((dst / "VERSION").is_file(), "Expected top-level VERSION file in v1.3.0")
            self.assertEqual(_turnip_abi_version(dst), 3)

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

            tex = (dst / "driver/Texture.mm").read_text(encoding="utf-8")
            self.assertIn(".surfaceBytes = 0,", tex)
            self.assertNotIn(".surfaceBytes = IOSurfaceGetAllocSize(surface),", tex)

            # SurfacePixels.h MUST remain untouched byte-for-byte
            self.assertEqual(
                hashlib.sha256((dst / "SurfacePixels.h").read_bytes()).hexdigest(),
                hashlib.sha256((src / "SurfacePixels.h").read_bytes()).hexdigest(),
                "SurfacePixels.h must remain untouched",
            )

            mb = (dst / "tools/metal_backend.py").read_text(encoding="utf-8")
            self.assertIn("GENERATION = '<A7XX>'", mb)

            mc = (dst / "compiler/machine_code.cpp").read_text(encoding="utf-8")
            self.assertIn("k.real_wavesize = IR3_SINGLE_ONLY;", mc)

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

            dev_h = (dst / "kernel/GpuDevice.h").read_text(encoding="utf-8")
            self.assertIn("void clearHintsLocked()", dev_h)

            res = (dst / "kernel/GpuResidency.cpp").read_text(encoding="utf-8")
            self.assertIn("cpuPageUp(request.bytes)", res)
            self.assertEqual(res.count("clearHintsLocked();"), 2, "Both insert and unlink must call clearHintsLocked()")
            self.assertIn("s=surfaceLocked(surface);", res)

            sp = (dst / "kernel/GpuSpace.cpp").read_text(encoding="utf-8")
            self.assertIn("native_adreno_walk_coherent", sp)
            self.assertIn("dc cvac", sp)

            clangxx = shutil.which("clang++")
            if not clangxx:
                self.skipTest("clang++ not available on host")

            # Contract 2: APFS case-insensitive <version> collision regression with VERSION present using -iquote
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
                    "-iquote", str(dst),
                    "-I", str(REPO / "package"),
                    str(test_cpp),
                    "-o", str(test_bin),
                ],
                check=True,
            )
            out = subprocess.check_output([str(test_bin)], text=True)
            self.assertIn("YudiA730Rings host C++ test PASS", out)

            ver_cpp = Path(td) / "test_version_header.cpp"
            ver_obj = Path(td) / "test_version_header.o"
            ver_cpp.write_text('#include <version>\n#include "gpu_abi.h"\nstatic_assert(GpuAbiVersion == 3);\n', encoding="utf-8")
            subprocess.run(
                [
                    clangxx,
                    "-std=c++20",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-iquote", str(dst),
                    "-c", str(ver_cpp),
                    "-o", str(ver_obj),
                ],
                check=True,
            )

            # Contract 5: '&BGA' 5-tier Retina HiDPI display format boundary test (unpatched vs patched .surfaceBytes = 0)
            sp_cpp = Path(td) / "test_surface_pixels.cpp"
            sp_bin = Path(td) / "test_surface_pixels"
            sp_cpp.write_text(SURFACE_PIXELS_TEST_CPP, encoding="utf-8")
            subprocess.run(
                [
                    clangxx,
                    "-std=c++20",
                    "-O1",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all",
                    "-iquote", str(dst),
                    str(sp_cpp),
                    "-o", str(sp_bin),
                ],
                check=True,
            )
            sp_out = subprocess.check_output([str(sp_bin)], text=True)
            self.assertIn("SurfacePixels 5-tier Retina HiDPI boundary test PASS", sp_out)

    def test_patched_v130_kernel_host_model_and_surface_hint_eviction_asan(self) -> None:
        src = self._resolve_turnip_v130()
        clangxx = shutil.which("clang++")
        if not clangxx:
            self.skipTest("clang++ not available on host")
        clang = shutil.which("clang") or clangxx.replace("clang++", "clang")

        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "TurnipMetal"
            self._copy_and_patch_turnip(src, dst)

            fake_iokit = Path(td) / "fake_inc" / "IOKit"
            fake_iokit.mkdir(parents=True)
            for hdr in ("IOTypes.h", "IOReturn.h", "IOLib.h", "IOBufferMemoryDescriptor.h"):
                (fake_iokit / hdr).write_text('#include "GpuHost.h"\n', encoding="utf-8")
            fake_os = Path(td) / "fake_inc" / "libkern" / "c++"
            fake_os.mkdir(parents=True)
            (fake_os / "OSObject.h").write_text('#include "GpuHost.h"\n', encoding="utf-8")

            # On macOS Mach-O, C++ mangling prepends '_' so IOSurfaceDeviceCache::setControlFunc
            # collides with cacheSetControl's literal __asm("__ZN20IOSurfaceDeviceCache14setControlFunc...")
            # inside the host mock header when ASan/UBSan emits the inline member. Disambiguate the mock method name.
            if sys.platform == "darwin":
                ios_model = dst / "tests/kernel/IOSurfaceModel.h"
                ios_txt = ios_model.read_text(encoding="utf-8")
                ios_txt = ios_txt.replace(
                    "void setControlFunc(void *,DeviceCacheControl f)",
                    "void setControlMock(void *,DeviceCacheControl f)",
                    1,
                ).replace(
                    "cache->setControlFunc(context,f);",
                    "cache->setControlMock(context,f);",
                    1,
                )
                ios_model.write_text(ios_txt, encoding="utf-8")

                # On macOS, madvise(MADV_DONTNEED) does not zero heap pages (and ASan fills aligned_alloc with 0xbe).
                # Use anonymous mmap/munmap in the host VM mock so pages are lazily zeroed as on Linux.
                host_h = dst / "tests/kernel/GpuHost.h"
                host_txt = host_h.read_text(encoding="utf-8")
                host_txt = host_txt.replace(
                    "explicit Pages(size_t size):bytes(static_cast<uint8_t *>(std::aligned_alloc(Page,size))),physical(size/Page)\n"
                    "    {\n"
                    "        madvise(bytes,size,MADV_DONTNEED);             /* zeros, and resident only where it is used */",
                    "explicit Pages(size_t size):bytes(static_cast<uint8_t *>(mmap(nullptr,size,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0))),physical(size/Page)\n"
                    "    {\n"
                    "        /* macOS MAP_ANON: lazily zeroed, resident only where touched */",
                    1,
                ).replace(
                    "~Pages() {evict();std::free(bytes);}",
                    "~Pages() {evict();munmap(bytes,physical.size()*Page);}",
                    1,
                )
                host_h.write_text(host_txt, encoding="utf-8")

            # Contract 3: gpu-device.cpp + displayLookup() + negative SurfaceHint eviction UAF test under ASan/UBSan
            model = dst / "tests/kernel/gpu-device.cpp"
            entry = "int main()\n{"
            shutdown = "    HostShutdown();"
            source = model.read_text(encoding="utf-8")
            self.assertEqual(source.count(entry), 1)
            self.assertEqual(source.count(shutdown), 1)
            probe = """
static void displayLookupAndHintEviction()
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
    // Negative SurfaceHint eviction UAF test: populate all 4 hint slots, close handles,
    // squeeze()/settle() to unlink + destroy(gone), then waitSurface(evicted, 0, &run).
    IOSurface *evicted[4]={};
    GpuBoCreated bos[4]={};
    for(uint32_t k=0;k<4;++k) {
        evicted[k]=Rig::surface(100u+k,Page,{&a.task});
        bos[k]=a.import(100u+k);
        a.submit(q.handle,{{a.ib(10u+k)},{{bos[k].handle,GpuSurfaceWrite,0}}});
        rig.run();
        run={};
        CHECK(!rig.device.waitSurface(evicted[k],0,&run) && run.done);
    }
    for(uint32_t k=0;k<4;++k) {
        CHECK(!rig.device.closeHandle(a.c,bos[k].handle));
    }
    rig.squeeze();
    rig.settle();
    for(uint32_t k=0;k<4;++k) {
        run={};
        CHECK(!rig.device.waitSurface(evicted[k],0,&run) && !run.done);
    }
    a.quit();
    rig.squeeze();
    run={};
    CHECK(!rig.device.waitSurface(s,0,&run) && !run.done);
}
"""
            patched_src = source.replace(entry, probe + entry, 1).replace(
                shutdown, "    displayLookupAndHintEviction();\n" + shutdown, 1
            )
            model.write_text(patched_src, encoding="utf-8")

            san_flags = [
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
            ]
            inc_flags = [
                "-DGPU_HOST_TEST=1",
                "-isystem", str(fake_iokit.parent),
                "-I", str(dst / "tests/kernel/fake"),
                "-I", str(dst / "tests/kernel"),
                "-I", str(dst / "kernel"),
                "-I", str(dst / "kernel/ArmSmmu4K"),
                "-iquote", str(dst),
            ]
            paged_obj = Path(td) / "ArmSmmu4KPaged.o"
            subprocess.run(
                [
                    clang, "-std=c11", *san_flags, *inc_flags,
                    "-c", str(dst / "kernel/ArmSmmu4K/ArmSmmu4KPaged.c"),
                    "-o", str(paged_obj),
                ],
                check=True,
            )
            core_objs = [paged_obj]
            for rel in (
                "kernel/GpuDevice.cpp",
                "kernel/GpuMemory.cpp",
                "kernel/GpuResidency.cpp",
                "kernel/GpuScheduler.cpp",
                "kernel/GpuSpace.cpp",
                "kernel/GpuSurfaceCache.cpp",
                "tests/kernel/HostSched.cpp",
            ):
                obj = Path(td) / (Path(rel).stem + ".o")
                subprocess.run(
                    [clangxx, "-std=c++20", *san_flags, *inc_flags, "-c", str(dst / rel), "-o", str(obj)],
                    check=True,
                )
                core_objs.append(obj)

            run_env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
            for ktest in ("gpu-device.cpp", "sparse-memory.cpp"):
                kt_path = dst / "tests/kernel" / ktest
                if not kt_path.is_file():
                    continue
                kt_bin = Path(td) / kt_path.stem
                subprocess.run(
                    [clangxx, "-std=c++20", *san_flags, *inc_flags, str(kt_path), *map(str, core_objs), "-pthread", "-o", str(kt_bin)],
                    check=True,
                )
                subprocess.run([str(kt_bin)], check=True, env=run_env, timeout=120)

    def test_v130_smmu_paged_boundaries_and_host_tests_asan(self) -> None:
        src = self._resolve_turnip_v130()
        clangxx = shutil.which("clang++")
        if not clangxx:
            self.skipTest("clang++ not available on host")
        clang = shutil.which("clang") or clangxx.replace("clang++", "clang")

        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "TurnipMetal"
            self._copy_and_patch_turnip(src, dst)
            san_flags = [
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
            ]
            run_env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")

            # SMMU 4K paged-boundaries.c
            pb_bin = Path(td) / "paged-boundaries"
            subprocess.run(
                [
                    clang, "-std=c11", *san_flags,
                    "-I", str(dst / "kernel/ArmSmmu4K"),
                    str(dst / "tests/kernel/paged-boundaries.c"),
                    str(dst / "kernel/ArmSmmu4K/ArmSmmu4KPaged.c"),
                    "-o", str(pb_bin),
                ],
                check=True,
            )
            subprocess.run([str(pb_bin)], check=True, env=run_env, timeout=60)

            # v1.3.0 standalone C++20 host tests
            for rel, extra in (
                ("tests/residency.cpp", []),
                ("tests/hazards.cpp", []),
                ("tests/retirement.cpp", ["-pthread"]),
                ("tests/pipeline_variants.cpp", []),
                ("tests/compare.cpp", []),
            ):
                tpath = dst / rel
                if not tpath.is_file():
                    continue
                tbin = Path(td) / tpath.stem
                subprocess.run(
                    [
                        clangxx, "-std=c++20", *san_flags,
                        "-iquote", str(dst),
                        *extra,
                        str(tpath),
                        "-o", str(tbin),
                    ],
                    check=True,
                )
                subprocess.run([str(tbin)], check=True, env=run_env, timeout=60)

    def test_bringup_patch_hunk_headers_valid(self):
        sheng_patch = REPO.parent / "upstream/UniXNU-sheng/patches/xnu-12377/zzzz-sheng-ipados27-bringup.patch"
        if not sheng_patch.is_file():
            self.skipTest("UniXNU-sheng checkout not present on this host")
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
