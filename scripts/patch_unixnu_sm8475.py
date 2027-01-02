#!/usr/bin/env python3
"""Apply SM8475 (Xiaomi Pad 6 Max 14 / yudi) patches idempotently to a UniXNU tree.

Single source of truth shared by both GitHub-hosted (`build-yudi-xnu-oss.yml`)
and self-hosted M1 Pro (`build-yudi-selfhosted.yml`) workflows.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
from pathlib import Path


USB_NCM_ROOTS = (
    '"com.apple.driver.AppleUSBDeviceMux", '
    '"com.apple.driver.usb.networking", '
    '"com.apple.driver.AppleUSBDeviceNCM", '
    '"com.apple.driver.usb.cdc", '
    '"com.apple.driver.usb.cdc.ncm", '
    '"com.apple.driver.usb.cdc.ecm", '
    '"com.apple.driver.usb.ethernet.asix", '
    '"com.apple.driver.usb.realtek8153patcher",'
)

SMBFS_ROOTS = (
    '"com.apple.kec.Compression", '
    '"com.apple.kext.triggers", '
    '"com.apple.filesystems.smbfs",'
)

A730_HWCG_REPLS = [
    ("{0x000b4,0x22022222},", "{0x000b4,0x02022222},"),
    ("{0x000bc,0x003cf3cf},", "{0x000bc,0x0000f3cf},"),
    ("{0x000c8,0x22222222},", "{0x000c8,0x22220222},"),
    ("{0x00110,0x00000444},", "{0x00110,0x00000004},"),
    ("{0x0010f,0x00000222},", "{0x0010f,0x00000002},"),
    ("{0x00111,0x00222222},", "{0x00111,0x00002222},"),
    ("{0x00109,0x00000000},", "{0x00109,0x00004000},"),
    ("{0x00112,0x00000000},", "{0x00112,0x00002222},"),
    ("{0x00260,0x00000222},", "{0x00260,0x00000223},"),
]

SHENG_GMU_REPLS = [
    (
        '#include "ShengGmuSource.h"',
        '#include "ShengGmuSource.h"\nextern void IOLog(const char *format, ...);',
    ),
    (
        "if(now-start>=10000)return ShengGmuTimeout;",
        "if(now-start>=100000)return ShengGmuTimeout;",
    ),
    (
        "    r->phase=1;uint32_t value;",
        '    IOLog("[YUDI-GMU] p1 check\\n");\n    r->phase=1;uint32_t value;',
    ),
    (
        "    for(unsigned i=0;i<SHENG_GMU_RSC_SETUP_COUNT;++i) {",
        '    IOLog("[YUDI-GMU] p2 rsc/pdc\\n");\n    for(unsigned i=0;i<SHENG_GMU_RSC_SETUP_COUNT;++i) {\n        if(i==17)IOLog("[YUDI-GMU] p2 pdc\\n");',
    ),
    (
        "    if(core_write(d,REG_GPU_GMU_CX_GMU_CX_FALNEXT_INTF,1,r) ||",
        '    IOLog("[YUDI-GMU] p2 fal/tcm\\n");\n    if(core_write(d,REG_GPU_GMU_CX_GMU_CX_FALNEXT_INTF,1,r) ||',
    ),
    ("    r->phase=3;", '    IOLog("[YUDI-GMU] p3 fw load\\n");\n    r->phase=3;'),
    ("    r->phase=4;", '    IOLog("[YUDI-GMU] p4 cfg\\n");\n    r->phase=4;'),
    (
        "    for(unsigned i=0;i<4;++i)if(write32(d,ShengGmuGpu,(REG_GBIF_QSB_SIDE0+i)*4,0x71620,r)) {status=ShengGmuIoError;goto failed;}",
        '    IOLog("[YUDI-GMU] p4 gbif_halt=0\\n");\n    if(write32(d,ShengGmuGpu,0x3c45u*4,0,r) || d->io.barrier(d->io.cookie) || read32(d,ShengGmuGpu,0x3c45u*4,&value,r) || value) {status=ShengGmuIoError;goto failed;}',
    ),
    (
        "    if(core_write(d,REG_GMU_CM3_SYSRESET,0,r) || d->io.barrier(d->io.cookie)) {status=ShengGmuIoError;goto failed;}",
        '    IOLog("[YUDI-GMU] p5 reset=0\\n");\n    if(core_write(d,REG_GMU_CM3_SYSRESET,0,r) || d->io.barrier(d->io.cookie)) {status=ShengGmuIoError;goto failed;}',
    ),
    (
        "    r->firmware_ready_observed=1;",
        '    IOLog("[YUDI-GMU] p5 fwok=0x%x\\n", r->firmware_init_result);\n    r->firmware_ready_observed=1;',
    ),
    (
        "    r->hfi_ready_observed=1;r->phase=7;return ShengGmuSuccess;",
        '    IOLog("[YUDI-GMU] p6 hfiok=0x%x\\n", r->hfi_status);\n    r->hfi_ready_observed=1;r->phase=7;return ShengGmuSuccess;',
    ),
]


def patch_profile_toml(unixnu: Path) -> bool:
    prof = unixnu / "profiles" / "os" / "macos-27.3-26C5035r" / "profile.toml"
    txt = prof.read_text(encoding="utf-8")
    changed = False

    mux_anchor = '"com.apple.driver.AppleUSBDeviceMux",'
    assert mux_anchor in txt, f"{prof} missing AppleUSBDeviceMux root"
    if '"com.apple.driver.AppleUSBDeviceNCM"' not in txt:
        txt = txt.replace(mux_anchor, USB_NCM_ROOTS, 1)
        changed = True

    lifs_anchor = '"com.apple.filesystems.lifs",'
    if lifs_anchor in txt and '"com.apple.filesystems.smbfs"' not in txt:
        txt = txt.replace(lifs_anchor, f"{lifs_anchor} {SMBFS_ROOTS}", 1)
        changed = True

    if changed:
        prof.write_text(txt, encoding="utf-8")
        print(f"Patched {prof} (USB NCM/Ethernet + smbfs prelink roots)")
    return changed


def patch_native_ufs_and_smmu(unixnu: Path) -> None:
    ufs_files = list(unixnu.rglob("NativeUfs.cpp"))
    smmu_files = list(unixnu.rglob("SmmuTakeover.h"))
    assert ufs_files and smmu_files, f"ShengUfs not found under {unixnu}"

    for native_ufs in ufs_files:
        txt = native_ufs.read_text(encoding="utf-8")
        modified = False
        # Upstream ShengUfs PR #21 (9e9e055d): use PAGE_SIZE instead of hardcoded 4096
        # in configureVerification() so kmem_alloc/mach_vm_protect stay page-aligned on 16K kernels.
        if "UINT64_MAX - 4096" in txt:
            txt = txt.replace("UINT64_MAX - 4096", "UINT64_MAX - PAGE_SIZE", 1)
            modified = True
        if "verifiedStorageBytes = tableBytes + 4096;" in txt:
            txt = txt.replace(
                "verifiedStorageBytes = tableBytes + 4096;",
                "verifiedStorageBytes = tableBytes + PAGE_SIZE;",
                1,
            )
            modified = True
        # Expand DPU SMMU direct scanout slots from 4 -> 12 (384 MiB @ 0x10000000..0x28000000)
        # so 4-layer DPU + macOS CursorPlane=1 (internalSlotMask 0x0f0f: slots 0..3 & 8..11) maps cleanly.
        if "kDpuSlots = 4," in txt:
            txt = txt.replace("kDpuSlots = 4,", "kDpuSlots = 12,", 1)
            modified = True
        if "gDpuAttrs" in txt:
            if modified:
                native_ufs.write_text(txt, encoding="utf-8")
                print(f"Patched {native_ufs} (16K PAGE_SIZE + 12 DPU SMMU slots)")
            continue
        txt = txt.replace("smmuBypassStream (0x60,", "smmuBypassStream (0xe0,")
        txt = txt.replace("(((smr ^ 0x60U)", "(((smr ^ 0xe0U)")
        assert "const unsigned groups = (idr0 & 255) > 128 ? 128 : (idr0 & 255)" in txt
        txt = txt.replace(
            "const unsigned groups = (idr0 & 255) > 128 ? 128 : (idr0 & 255)",
            "const unsigned groups = (idr0 & 255) > 120 ? 120 : (idr0 & 255)",
            1,
        )
        assert "((smr ^ (0x1c00U + 2 * k)) & 0x7fff & ~mask)" in txt
        txt = txt.replace(
            "((smr ^ (0x1c00U + 2 * k)) & 0x7fff & ~mask)",
            "((smr ^ (0x2800U + 2 * k)) & 0x7fff & ~mask)",
            1,
        )
        assert "static uintptr_t gDpuLiveCb;" in txt
        txt = txt.replace(
            "static uintptr_t gDpuLiveCb;",
            "static uintptr_t gDpuLiveCb;\nstatic uint64_t gDpuAttrs = (1ULL << 10) | (1ULL << 6);",
            1,
        )
        old_en_attrs = (
            "  // Normal non-cacheable (attribute 0 = 0x44), not shareable, access flag, readable and writable at both privilege levels.\n"
            "  const uint64_t attrs = (1ULL << 10) | (1ULL << 6);"
        )
        assert old_en_attrs in txt
        txt = txt.replace(
            old_en_attrs,
            '  uint32_t dpuCoh = 0;\n'
            '  PE_parse_boot_argn ("dpu-coherent", &dpuCoh, sizeof (dpuCoh));\n'
            '  const uint64_t attrs = dpuCoh ? ((1ULL << 10) | (3ULL << 8) | (1ULL << 6)) : ((1ULL << 10) | (1ULL << 6));\n'
            '  gDpuAttrs = attrs;',
            1,
        )
        old_mair = "  write32 (cb, 0x38, 0x44);                           // MAIR attribute 0: normal non-cacheable"
        assert old_mair in txt
        txt = txt.replace(
            old_mair,
            "  write32 (cb, 0x38, dpuCoh ? 0xff : 0x44);           // MAIR attribute 0: NC or WB-RWA (dpu-coherent=1)",
            1,
        )
        v1 = "  const uint64_t attrs = (1ULL << 10) | (1ULL << 6);\n  for (unsigned i = 0; i < kDpuSlotTables * 512; ++i) {"
        v2 = "  const uint64_t attrs = (1ULL << 10) | (1ULL << 6);\n  for (unsigned i = 0; i < count; ++i) {"
        if v1 in txt:
            txt = txt.replace(v1, "  const uint64_t attrs = gDpuAttrs;\n  for (unsigned i = 0; i < kDpuSlotTables * 512; ++i) {", 1)
        elif v2 in txt:
            txt = txt.replace(v2, "  const uint64_t attrs = gDpuAttrs;\n  for (unsigned i = 0; i < count; ++i) {", 1)
        else:
            raise AssertionError(f"{native_ufs} missing native_ufs_dpu_map attrs")
        native_ufs.write_text(txt, encoding="utf-8")
        print(f"Patched {native_ufs}")

    for smmu_h in smmu_files:
        stxt = smmu_h.read_text(encoding="utf-8")
        ntxt = stxt.replace("if (count > 128) count = 128;", "if (count > 120) count = 120;").replace(
            "p.bank = banks - 1 - bankFromTop;",
            "p.bank = (banks > 28) ? (20 + bankFromTop) : (banks - 1 - bankFromTop);",
        )
        if ntxt != stxt:
            smmu_h.write_text(ntxt, encoding="utf-8")
            print(f"Patched {smmu_h}")


def patch_sheng_ufs_dualboot_root_layout(unixnu: Path) -> bool:
    """Idempotently patch ShengUfs/NativeUfs RootLayout.h for dual-boot 'macos' partition discovery.

    When LUN 0 GPT contains a partition named 'macos', selects 'macos' and leaves 'userdata'
    untouched for Android. When 'macos' is absent, falls back to 'userdata' (single-OS compat).
    Rejects duplicate 'macos', duplicate 'userdata', out-of-bounds, or overlapping ranges fail-closed.
    """
    changed = False
    for rl_path in sorted(unixnu.rglob("RootLayout.h")):
        raw = rl_path.read_text(encoding="utf-8")
        crlf = "\r\n" in raw
        txt = raw.replace("\r\n", "\n")
        if 'rootEntryNamed (entry, "macos")' in txt:
            continue
        helper_anchor = (
            "static bool rootEntryUsed (const uint8_t *entry)\n"
            "{\n"
            "  uint8_t used = 0;\n"
            "  for (unsigned i = 0; i < 16; ++i) used |= entry[i];\n"
            "  return used != 0;\n"
            "}\n"
        )
        helper_new = (
            helper_anchor
            + "\n"
            + 'extern "C" volatile uint32_t yudi_ufs_boot_layout __attribute__((weak)) = 0;\n\n'
            + "static bool rootEntryNamed (const uint8_t *entry, const char *wanted)\n"
            + "{\n"
            + "  for (unsigned c = 0; c < 36; ++c) {\n"
            + "    if (entry[56 + 2 * c] != static_cast<uint8_t> (wanted[c]) || entry[57 + 2 * c] != 0) return false;\n"
            + "    if (!wanted[c]) return true;\n"
            + "  }\n"
            + "  return false;\n"
            + "}\n"
        )
        old_scan = (
            '  static const char wanted[] = "userdata";\n'
            "  bool found = false;\n"
            "  for (uint32_t index = 0; index < count; index++) {\n"
            "    const uint8_t *entry = gScratch + index * 128;\n"
            "    if (!rootEntryUsed (entry)) continue;\n"
            "    uint64_t entryFirst = le64 (entry + 32), entryLast = le64 (entry + 40);\n"
            "    if (entryFirst < first || entryLast < entryFirst || entryLast > last) {\n"
            '      *why = "GPT partition bounds";\n'
            "      return false;\n"
            "    }\n"
            "    for (uint32_t prior = 0; prior < index; ++prior) {\n"
            "      const uint8_t *other = gScratch + prior * 128;\n"
            "      if (rootEntryUsed (other) && entryFirst <= le64 (other + 40) && le64 (other + 32) <= entryLast) {\n"
            '        *why = "GPT partition overlap";\n'
            "        return false;\n"
            "      }\n"
            "    }\n"
            "    bool match = true;\n"
            "    for (unsigned c = 0; c < sizeof (wanted); c++) {\n"
            "      if (entry[56 + 2 * c] != static_cast<uint8_t> (wanted[c]) || entry[57 + 2 * c] != 0) {\n"
            "        match = false;\n"
            "        break;\n"
            "      }\n"
            "    }\n"
            "    if (match) {\n"
            "      if (found) {\n"
            '        *why = "duplicate userdata partition";\n'
            "        return false;\n"
            "      }\n"
            "      layout->userdataFirst = le64 (entry + 32);\n"
            "      layout->userdataLast = le64 (entry + 40);\n"
            "      found = true;\n"
            "    }\n"
            "  }\n"
            "  if (!found || layout->userdataLast < layout->userdataFirst) {\n"
            '    *why = "no userdata partition";\n'
            "    return false;\n"
            "  }\n"
        )
        new_scan = (
            '  bool own = false, shared = false;       // "macos", "userdata"\n'
            "  for (uint32_t index = 0; index < count; index++) {\n"
            "    const uint8_t *entry = gScratch + index * 128;\n"
            "    if (!rootEntryUsed (entry)) continue;\n"
            "    uint64_t entryFirst = le64 (entry + 32), entryLast = le64 (entry + 40);\n"
            "    if (entryFirst < first || entryLast < entryFirst || entryLast > last) {\n"
            '      *why = "GPT partition bounds";\n'
            "      return false;\n"
            "    }\n"
            "    for (uint32_t prior = 0; prior < index; ++prior) {\n"
            "      const uint8_t *other = gScratch + prior * 128;\n"
            "      if (rootEntryUsed (other) && entryFirst <= le64 (other + 40) && le64 (other + 32) <= entryLast) {\n"
            '        *why = "GPT partition overlap";\n'
            "        return false;\n"
            "      }\n"
            "    }\n"
            '    const bool isOwn = rootEntryNamed (entry, "macos"), isShared = rootEntryNamed (entry, "userdata");\n'
            "    if (isOwn ? own : isShared && shared) {\n"
            '      *why = isOwn ? "duplicate macos partition" : "duplicate userdata partition";\n'
            "      return false;\n"
            "    }\n"
            "    if (isOwn || (isShared && !own)) {\n"
            "      layout->userdataFirst = entryFirst;\n"
            "      layout->userdataLast = entryLast;\n"
            "    }\n"
            "    own |= isOwn;\n"
            "    shared |= isShared;\n"
            "  }\n"
            "  if ((!own && !shared) || layout->userdataLast < layout->userdataFirst) {\n"
            '    *why = "no userdata partition";\n'
            "    return false;\n"
            "  }\n"
            "  yudi_ufs_boot_layout = own ? 2u : 1u;\n"
        )
        if helper_anchor not in txt or old_scan not in txt:
            continue
        if "static bool rootEntryNamed (" not in txt:
            txt = txt.replace(helper_anchor, helper_new, 1)
        txt = txt.replace(old_scan, new_scan, 1)
        rl_path.write_text(txt.replace("\n", "\r\n") if crlf else txt, encoding="utf-8")
        print(f"Patched {rl_path} (dual-boot 'macos' partition preferred over 'userdata')")
        changed = True
    if changed:
        out_dir = unixnu / "out"
        if out_dir.is_dir():
            for pat in ("libNativeUfs*.a", "libShengUfs*.a"):
                for arc in list(out_dir.rglob(pat)):
                    if arc.parent.exists():
                        shutil.rmtree(arc.parent, ignore_errors=True)
                        print(f"Cleared cached UFS archive dir {arc.parent}")
    return changed


def patch_display_watch(submit: Path) -> None:
    text = submit.read_text(encoding="utf-8")
    end = "\n}\nvoid NativeAdrenoSubmit::checkDisplayWatch(bool forceWake)"
    publish = "    __atomic_fetch_add(&gDisplayWatch.seq,1u,__ATOMIC_RELEASE);"
    tagged = ("#ifdef KERNEL\n"
              "    const uint32_t watchSeq=__atomic_add_fetch(&gDisplayWatch.seq,1u,__ATOMIC_RELEASE);\n"
              "#else\n" + publish + "\n#endif")
    probe = """
#ifdef KERNEL
    // An IRQ before arming can miss the watch while retirement waits for the driver lock.
    // Only request a wake. The display still validates the fence and recovery epoch.
    if(useSurface && __atomic_load_n(&gDisplayWatch.armed,__ATOMIC_ACQUIRE)) {
        uint32_t done[2]={};
        if(!(watchSeq&1u) && native_adreno_ring_done_lockfree(done,nullptr) &&
           displayWatchReached(r0Target,r1Target,globalTarget,true,done,0) &&
           __atomic_load_n(&gDisplayWatch.seq,__ATOMIC_ACQUIRE)==watchSeq)
            fireDisplayWatchIfClaimed();
    }
#endif"""
    if probe + end in text and tagged in text:
        return
    if text.count(end) != 1 or probe in text:
        raise RuntimeError(f"Unexpected display watch implementation in {submit}")
    if text.count(publish) != 1 or tagged in text:
        raise RuntimeError(f"Unexpected display watch sequence in {submit}")
    text = text.replace(publish, tagged)
    submit.write_text(text.replace(end, probe + end), encoding="utf-8")


def patch_retire_ring(submit: Path) -> None:
    text = submit.read_text(encoding="utf-8")
    start = "IOReturn NativeAdrenoSubmit::beginRetireCompleted("
    end = "IOReturn NativeAdrenoSubmit::finishRetireCompleted("
    if text.count(start) != 1 or text.count(end) != 1:
        raise RuntimeError(f"Unexpected retirement boundaries in {submit}")
    first = text.index(start)
    last = text.index(end, first)
    body = text[first:last]
    old = "            NativeAdrenoRing *const r=ringOfFence(job.fence);"
    new = """            // This active job owns the fence. Recovery updates its ring on replay.
            const unsigned index=preemption()?job.ring:0u;
            if(index>=ring_count_ || index>=2u) {any_poisoned=true;break;}
            NativeAdrenoRing *const r=rings_[index];"""
    if body.count(new) == 1 and old not in body:
        return
    if body.count(old) != 1 or new in body:
        raise RuntimeError(f"Unexpected retirement ring lookup in {submit}")
    submit.write_text(text[:first] + body.replace(old, new) + text[last:], encoding="utf-8")


def patch_retire_progress(submit: Path) -> None:
    text = submit.read_text(encoding="utf-8")
    start = "IOReturn NativeAdrenoSubmit::beginRetireCompleted("
    end = "IOReturn NativeAdrenoSubmit::finishRetireCompleted("
    if text.count(start) != 1 or text.count(end) != 1:
        raise RuntimeError(f"Unexpected retirement boundaries in {submit}")
    first = text.index(start)
    last = text.index(end, first)
    body = text[first:last]
    changes = (
        ("        bool any_poisoned=false;", """        bool any_poisoned=false;
        // Only successful observations in this locked pass can cover older fences.
        uint32_t complete[2]={},verify[2]={};"""),
        ("            const NativeAdrenoRingFence state=r?r->observeFence(job.fence,nullptr,0,nullptr):NativeAdrenoRingFenceArgument;",
         """            NativeAdrenoRingFence state=NativeAdrenoRingFenceArgument;
            if(r && job.fence && job.fence<=complete[index]) {
                verify[index]=complete[index];
                state=NativeAdrenoRingFenceComplete;
            } else if(r) {
                uint32_t observed=0;
                state=r->observeFence(job.fence,nullptr,0,&observed);
                if(state==NativeAdrenoRingFenceComplete) {
                    complete[index]=observed;
                    verify[index]=0;
                }
            }"""),
        ("        if(any_poisoned) {", """        // Confirm reused progress before acting on the selection, including blocked rings.
        for(unsigned i=0;i<2 && !any_poisoned;++i) {
            if(verify[i] && rings_[i]->observeFence(verify[i],nullptr,0,nullptr)!=NativeAdrenoRingFenceComplete)
                any_poisoned=true;
        }
        if(any_poisoned) {"""),
    )
    if all(body.count(new) == 1 for _, new in changes):
        return
    for old, new in changes:
        if body.count(old) != 1 or new in body:
            raise RuntimeError(f"Unexpected retirement progress anchor in {submit}")
        body = body.replace(old, new)
    submit.write_text(text[:first] + body + text[last:], encoding="utf-8")


def patch_adreno_and_gmu(unixnu: Path) -> None:
    submit = unixnu / "drivers/Adreno740/NativeAdrenoSubmit.cpp"
    if submit.is_file():
        patch_display_watch(submit)
        patch_retire_ring(submit)
        patch_retire_progress(submit)

    for hwinit in unixnu.rglob("NativeAdrenoA740HwInit.h"):
        htxt = hwinit.read_text(encoding="utf-8")
        ntxt = htxt
        for old, new in A730_HWCG_REPLS:
            ntxt = ntxt.replace(old, new)
        if ntxt != htxt:
            hwinit.write_text(ntxt, encoding="utf-8")
            print(f"Patched {hwinit}")

    # Stage 149 (SM8475 / Adreno 730v3 mosaic root cause):
    # Qualcomm KGSL `adreno_gen7.c` `gen7_0_0_pwrup_reglist[]` includes GEN7_SP_NC_MODE_CNTL
    # (0x0000ae02) in the preemption/context-reset static power-up list on gen7_0_x (A730),
    # whereas A740 (`gen7_2_0`, `NativeAdrenoA740PwrupRegs`) omits it. Without 0x0000ae02 in
    # the pwrup list, `a730_sqe.fw` resets SP_NC_MODE_CNTL back to silicon default HBB=14 on
    # the very first context switch while RB/TPL1 keep HBB=16 — causing 128x16/256x16/512x16
    # bank-swizzle checkerboard mosaic on every CS/FS `stib` write to TILE6_3/UBWC textures
    # with pitch divisible by 1024 B.
    for pwrup_h in unixnu.rglob("NativeAdrenoPwrupRegs.h"):
        ptxt = pwrup_h.read_text(encoding="utf-8")
        if "0x0000ae02" not in ptxt:
            anchor = "    0x00008e08,\n"
            assert anchor in ptxt, f"{pwrup_h} missing 0x00008e08 anchor"
            pwrup_h.write_text(
                ptxt.replace(anchor, "    0x00008e08,\n    0x0000ae02,\n", 1),
                encoding="utf-8",
            )
            print(f"Patched {pwrup_h} (+0x0000ae02 SP_NC_MODE_CNTL for Adreno 730 gen7_0_0)")

    gmu_files = list(unixnu.rglob("ShengGmu.c"))
    assert gmu_files, f"ShengGmu.c not found under {unixnu}"
    for gmu_c in gmu_files:
        gtxt = gmu_c.read_text(encoding="utf-8")
        if "[YUDI-GMU]" in gtxt:
            continue
        for old, new in SHENG_GMU_REPLS:
            assert old in gtxt, f"{gmu_c} missing: {old}"
            gtxt = gtxt.replace(old, new, 1)
        gmu_c.write_text(gtxt, encoding="utf-8")
        print(f"Patched {gmu_c}")

    for gmu_ctx in unixnu.rglob("NativeAdrenoGmuContext.cpp"):
        ctxt = gmu_ctx.read_text(encoding="utf-8")
        old = "        const ArmSmmu4KStream route{slot,sid};\n        status=smmu_.attach(&route,1);"
        new = "        const ArmSmmu4KStream route[2]={{slot,sid},{slot+1,uint16_t(sid|0x400u)}};\n        status=smmu_.attach(route,2);"
        if old in ctxt:
            gmu_ctx.write_text(ctxt.replace(old, new, 1), encoding="utf-8")
            print(f"Patched {gmu_ctx}")

    for gpu_ctx in unixnu.rglob("NativeAdrenoGpuContext.cpp"):
        ctxt = gpu_ctx.read_text(encoding="utf-8")
        old = "        const ArmSmmu4KStream routes[2]={{slots[0],sids[0]},{slots[1],sids[1]}};\n        status=smmu_.attach(routes,2);"
        new = "        const ArmSmmu4KStream routes[4]={{slots[0],sids[0]},{slots[1],sids[1]},{slots[0]+4,uint16_t(sids[0]|0x400u)},{slots[1]+4,uint16_t(sids[1]|0x400u)}};\n        status=smmu_.attach(routes,4);"
        if old in ctxt:
            gpu_ctx.write_text(ctxt.replace(old, new, 1), encoding="utf-8")
            print(f"Patched {gpu_ctx}")

    # Upstream Adreno740 PR #43 (7bc4d61c): disable IFPC (CP_SET_MARKER 0x101) at start of emitPrologue
    # before context reset / SMMU table switch / WFI so GMU cannot collapse GX mid-prologue.
    # Stage 146 opt-in gpu-fast-prologue=1 (default 0): on consecutive same-context submissions (!reset),
    # keep CACHE_INVALIDATE7 (CPU->GPU coherence) while skipping redundant CACHE_FLUSH7 + CP_WAIT_FOR_IDLE
    # so back-to-back command buffers pipeline cleanly without draining the entire GPU.
    for ring_cpp in unixnu.rglob("NativeAdrenoRing.cpp"):
        rtxt = ring_cpp.read_text(encoding="utf-8")
        modified = False
        if "RingPrologueWords = 11," in rtxt and "size_t n=packet(words,0,RingThreadControl,&br,1);" in rtxt:
            rtxt = rtxt.replace("RingPrologueWords = 11,", "RingPrologueWords = 13,", 1)
            rtxt = rtxt.replace(
                "    size_t n=packet(words,0,RingThreadControl,&br,1);",
                "    /* Disable IFPC BEFORE context reset / SMMU table switch / WFI (Adreno740 PR #43). */\n"
                "    size_t n=packet(words,0,RingThreadControl,&both,1);\n"
                "    if(n)n=packet(words,n,RingSetMarker,&marker,1);\n"
                "    if(n)n=packet(words,n,RingThreadControl,&br,1);",
                1,
            )
            rtxt = rtxt.replace(
                "    if(n)n=packet(words,n,RingThreadControl,&both,1);\n"
                "    if(n)n=packet(words,n,RingSetMarker,&marker,1);",
                "    if(n)n=packet(words,n,RingThreadControl,&both,1);",
                1,
            )
            modified = True
        fast_anchor_cnt = (
            "    const uint32_t count=RingPrologueWords+(reset?RingResetWords:0)+(table?RingTableWords+(preempt_?RingTableSnapshotWords:0):0)+(stamps_?RingStampWords:0)+(preempt_?RingPseudoWords:0);"
        )
        fast_anchor_fl = (
            "    const uint32_t flush=RingCacheFlush7,invalidate7=RingCacheInvalidate7;\n"
            "    if(n)n=packet(words,n,RingFenceOpcode,&flush,1);\n"
            "    if(n)n=packet(words,n,RingFenceOpcode,&invalidate7,1);\n"
            "    if(n)n=packet(words,n,RingWaitForIdle,nullptr,0);"
        )
        if "nativeAdrenoFastPrologue" not in rtxt and fast_anchor_cnt in rtxt and fast_anchor_fl in rtxt:
            rtxt = rtxt.replace(
                '#include <IOKit/IOLib.h>',
                '#include <IOKit/IOLib.h>\n'
                'extern "C" boolean_t PE_parse_boot_argn(const char *,void *,int);\n'
                'static bool nativeAdrenoFastPrologue() {\n'
                '    static int mode=-1;\n'
                '    if(mode<0) { uint32_t v=0; PE_parse_boot_argn("gpu-fast-prologue",&v,sizeof v); mode=v?1:0; }\n'
                '    return mode!=0;\n'
                '}',
                1,
            )
            rtxt = rtxt.replace(
                fast_anchor_cnt,
                "    const bool fastP=!reset && nativeAdrenoFastPrologue();\n"
                "    const uint32_t count=(RingPrologueWords-(fastP?3u:0u))+(reset?RingResetWords:0)+(table?RingTableWords+(preempt_?RingTableSnapshotWords:0):0)+(stamps_?RingStampWords:0)+(preempt_?RingPseudoWords:0);",
                1,
            )
            rtxt = rtxt.replace(
                fast_anchor_fl,
                "    const uint32_t flush=RingCacheFlush7,invalidate7=RingCacheInvalidate7;\n"
                "    if(!fastP && n)n=packet(words,n,RingFenceOpcode,&flush,1);\n"
                "    if(n)n=packet(words,n,RingFenceOpcode,&invalidate7,1);\n"
                "    if(!fastP && n)n=packet(words,n,RingWaitForIdle,nullptr,0);",
                1,
            )
            modified = True
        if modified:
            ring_cpp.write_text(rtxt, encoding="utf-8")
            print(f"Patched {ring_cpp} (PR #43 IFPC-off + opt-in gpu-fast-prologue)")

    # Stage 138: throttle gpu-mailbox 1000 Hz poller to 40 Hz (25 ms) while display is off.
    for pub_cpp in unixnu.rglob("NativeAdrenoPublish.cpp"):
        ptxt = pub_cpp.read_text(encoding="utf-8")
        old_mb = (
            'void nativeAdrenoMailboxPoller(void *,wait_result_t)\n'
            '{\n'
            '    thread_set_thread_name(current_thread(),"gpu-mailbox");\n'
            '    uint32_t last=0;\n'
            '    for(;;) {\n'
            '        /* A request is a store into the shared page, so nothing can signal it; the page being mapped can. */\n'
            '        if(!gMailboxMapped) {\n'
            '            IOLockLock(g.lock);\n'
            '            while(!gMailboxMapped)IOLockSleep(g.lock,&gMailboxMapped,THREAD_UNINT);\n'
            '            IOLockUnlock(g.lock);\n'
            '        }\n'
            '        IOSleep(1);'
        )
        new_mb = (
            'extern "C" volatile uint32_t native_legacy_panel_off __attribute__((weak_import));\n'
            'void nativeAdrenoMailboxPoller(void *,wait_result_t)\n'
            '{\n'
            '    thread_set_thread_name(current_thread(),"gpu-mailbox");\n'
            '    uint32_t last=0;\n'
            '    unsigned yudiStandby=1u; (void)PE_parse_boot_argn("yudi-standby",&yudiStandby,sizeof yudiStandby);\n'
            '    const uint32_t standbyMs=yudiStandby?250u:100u;\n'
            '    for(;;) {\n'
            '        /* A request is a store into the shared page, so nothing can signal it; the page being mapped can. */\n'
            '        if(!gMailboxMapped) {\n'
            '            IOLockLock(g.lock);\n'
            '            while(!gMailboxMapped)IOLockSleep(g.lock,&gMailboxMapped,THREAD_UNINT);\n'
            '            IOLockUnlock(g.lock);\n'
            '        }\n'
            '        const bool panelOff=(&native_legacy_panel_off &&\n'
            '            __atomic_load_n(&native_legacy_panel_off,__ATOMIC_ACQUIRE)!=0u);\n'
            '        IOSleep(panelOff?standbyMs:1u);'
        )
        legacy_mb = (
            'extern "C" volatile uint32_t native_legacy_panel_off __attribute__((weak_import));\n'
            'void nativeAdrenoMailboxPoller(void *,wait_result_t)\n'
            '{\n'
            '    thread_set_thread_name(current_thread(),"gpu-mailbox");\n'
            '    uint32_t last=0;\n'
            '    for(;;) {\n'
            '        /* A request is a store into the shared page, so nothing can signal it; the page being mapped can. */\n'
            '        if(!gMailboxMapped) {\n'
            '            IOLockLock(g.lock);\n'
            '            while(!gMailboxMapped)IOLockSleep(g.lock,&gMailboxMapped,THREAD_UNINT);\n'
            '            IOLockUnlock(g.lock);\n'
            '        }\n'
            '        const bool panelOff=(&native_legacy_panel_off &&\n'
            '            __atomic_load_n(&native_legacy_panel_off,__ATOMIC_ACQUIRE)!=0u);\n'
            '        IOSleep(panelOff?100u:1u);'
        )
        if "const uint32_t standbyMs=" in ptxt:
            pass
        elif old_mb in ptxt and "native_legacy_panel_off" not in ptxt:
            pub_cpp.write_text(ptxt.replace(old_mb, new_mb, 1), encoding="utf-8")
            print(f"Patched {pub_cpp} (gpu-mailbox panel_off standby throttle)")
        elif legacy_mb in ptxt:
            pub_cpp.write_text(ptxt.replace(legacy_mb, new_mb, 1), encoding="utf-8")
            print(f"Upgraded {pub_cpp} (gpu-mailbox panel_off 100 ms -> standbyMs)")

    # Dual-backend Metal dispatch: when gpu-turnip=1 is active, route AGXAccelerator::newUserClient
    # to TurnipMetal's TurnipDeviceUserClient / GpuWindowClient instead of NativeAdrenoMetal.
    for acc_cpp in unixnu.rglob("NativeAdrenoAccelerator.cpp"):
        atxt = acc_cpp.read_text(encoding="utf-8")
        if "yudi_turnip_new_user_client" in atxt:
            continue
        old_decl = 'extern "C" IOReturn native_adreno_new_user_client(IOService *,task_t,void *,UInt32,OSDictionary *,IOUserClient **,unsigned);'
        new_decl = (
            'extern "C" IOReturn native_adreno_new_user_client(IOService *,task_t,void *,UInt32,OSDictionary *,IOUserClient **,unsigned);\n'
            'extern "C" bool yudi_turnip_active(void) __attribute__((weak_import));\n'
            'extern "C" IOReturn yudi_turnip_new_user_client(IOService *,task_t,void *,UInt32,OSDictionary *,IOUserClient **) __attribute__((weak_import));'
        )
        old_body = '    unsigned limit=0;   /* gpu-metal-opens: connections granted to each process name (0 = unlimited, as on Apple GPUs) */'
        new_body = (
            '    if(&yudi_turnip_active && yudi_turnip_active() && &yudi_turnip_new_user_client)\n'
            '        return yudi_turnip_new_user_client(this,owningTask,securityID,type,properties,handler);\n'
            '    unsigned limit=0;   /* gpu-metal-opens: connections granted to each process name (0 = unlimited, as on Apple GPUs) */'
        )
        if old_decl in atxt and old_body in atxt:
            acc_cpp.write_text(atxt.replace(old_decl, new_decl, 1).replace(old_body, new_body, 1), encoding="utf-8")
            print(f"Patched {acc_cpp} (dual-backend TurnipMetal newUserClient dispatch)")


def patch_bootstrap_and_sectalign(unixnu: Path) -> None:
    for bp in (
        unixnu / "patches" / "xnu-12377" / "native-4k-bootstrap-capacity.patch",
        unixnu / "patches" / "xnu" / "native-4k-bootstrap-capacity.patch",
    ):
        if bp.is_file():
            btxt = bp.read_text(encoding="utf-8")
            if "ARM_PGBYTES * 16" in btxt:
                bp.write_text(btxt.replace("ARM_PGBYTES * 16", "ARM_PGBYTES * 32"), encoding="utf-8")
                print(f"Patched {bp}: 16 -> 32 pages")

    out_dir = unixnu / "out"
    if out_dir.is_dir():
        for pmap_h in out_dir.rglob("osfmk/arm/pmap/pmap.h"):
            ptxt = pmap_h.read_text(encoding="utf-8")
            if "ARM_PGBYTES * 16" in ptxt:
                pmap_h.write_text(ptxt.replace("ARM_PGBYTES * 16", "ARM_PGBYTES * 32"), encoding="utf-8")
                print(f"Patched cached {pmap_h}: 16 -> 32 pages")

    bx_candidates = [unixnu / "scripts" / "build-xnu-4k-baseline.sh"]
    if out_dir.is_dir():
        bx_candidates.extend(out_dir.rglob("build-xnu-4k-baseline.sh"))
    anchor = '  EXTRA_MAKE_ARGS+=("LD_KERNEL_ARCHIVES=$KERNEL_EXTRA_ARCHIVES")'
    fix = (
        '  KERNEL_EXTRA_ARCHIVES="$KERNEL_EXTRA_ARCHIVES '
        '-Wl,-sectalign,__TEXT,__copyio_vectors,0x8 -Wl,-sectalign,__TEXT,__fips_hmacs,0x8"\n'
        + anchor
    )
    for bx in bx_candidates:
        if bx.is_file():
            btxt = bx.read_text(encoding="utf-8")
            if anchor in btxt and "__copyio_vectors,0x8" not in btxt:
                bx.write_text(btxt.replace(anchor, fix, 1), encoding="utf-8")
                print(f"Patched {bx}: 8-byte sectalign")


def patch_prepare_xnu_source_mirrors(unixnu: Path) -> None:
    """Allow prepare-xnu-source.py to fetch raw.githubusercontent.com via CN mirrors when direct resets."""
    candidates = [unixnu / "scripts" / "prepare-xnu-source.py"]
    out_dir = unixnu / "out"
    if out_dir.is_dir():
        candidates.extend(out_dir.rglob("prepare-xnu-source.py"))
    old = """def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'unixnu-prepare-xnu-source'})
    if TOKEN and urllib.parse.urlsplit(url).hostname in ('api.github.com', 'raw.githubusercontent.com'):
        request.add_header('Authorization', f'Bearer {TOKEN}')
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                return response.read()
        except (OSError, EOFError, http.client.IncompleteRead) as error:
            if isinstance(error, urllib.error.HTTPError) and error.code not in (429, 500, 502, 503, 504):
                raise
            if attempt == 2:
                raise
            time.sleep(attempt + 1)"""
    new = """def fetch(url):
    urls = [url]
    if url.startswith(('https://raw.githubusercontent.com/', 'https://codeload.github.com/')):
        urls = [
            'https://gh-proxy.org/' + url,
            'https://ghfast.top/' + url,
            'https://hk.gh-proxy.com/' + url,
            url,
        ]
    last_err = None
    for candidate in urls:
        request = urllib.request.Request(candidate, headers={'User-Agent': 'unixnu-prepare-xnu-source'})
        if TOKEN and urllib.parse.urlsplit(candidate).hostname in ('api.github.com', 'raw.githubusercontent.com'):
            request.add_header('Authorization', f'Bearer {TOKEN}')
        for attempt in range(2):
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    return response.read()
            except (OSError, EOFError, http.client.IncompleteRead) as error:
                last_err = error
                if isinstance(error, urllib.error.HTTPError) and error.code not in (429, 500, 502, 503, 504):
                    break
                time.sleep(attempt + 1)
    raise last_err"""
    for p in candidates:
        if p.is_file():
            txt = p.read_text(encoding="utf-8")
            if old in txt:
                p.write_text(txt.replace(old, new, 1), encoding="utf-8")
                print(f"Patched {p}: CN mirror fallback for raw.githubusercontent.com")


def patch_outside_window_cache_sync(unixnu: Path) -> None:
    """Apply UniXNU PR #388: synchronize adopted outside-window RAM pages by VA instead of single-CPU set/way flush."""
    patch_dir = unixnu / "profiles" / "os" / "macos-27.3-26C5035r" / "patches"
    pfile = patch_dir / "xnu-12377" / "window-outside-page-cache-sync.patch"
    series = patch_dir / "xnu" / "series"
    if pfile.parent.is_dir() and not pfile.is_file():
        pfile.write_text(
            "Synchronize adopted outside-window pages by address (UniXNU PR #388).\n\n"
            "diff --git a/osfmk/arm/caches.c b/osfmk/arm/caches.c\n"
            "--- a/osfmk/arm/caches.c\n"
            "+++ b/osfmk/arm/caches.c\n"
            "@@ -314,7 +314,7 @@\n"
            " {\n"
            " \tpmap_paddr_t    paddr = ptoa(pp);\n"
            " \n"
            "-\tif (isphysmem(paddr)) {\n"
            "+\tif (isphysmem(paddr) || pmap_valid_page(pp)) {\n"
            " \t\tvm_offset_t     vaddr = phystokv(paddr);\n"
            " \t\tInvalidatePoU_IcacheRegion(vaddr, PAGE_SIZE);\n"
            " \t} else {\n",
            encoding="utf-8",
        )
        print(f"Created {pfile}")
    if series.is_file():
        stxt = series.read_text(encoding="utf-8")
        anchor = "../xnu-12377/window-outside-memory-adoption.patch"
        entry = "../xnu-12377/window-outside-page-cache-sync.patch"
        if anchor in stxt and entry not in stxt:
            series.write_text(stxt.replace(anchor, f"{anchor}\n{entry}", 1), encoding="utf-8")
            print(f"Updated {series} with {entry}")
    # Also patch any already-extracted incremental XNU build tree in out/
    out_dir = unixnu / "out"
    if out_dir.is_dir():
        old_c = "\tif (isphysmem(paddr)) {\n\t\tvm_offset_t     vaddr = phystokv(paddr);\n\t\tInvalidatePoU_IcacheRegion(vaddr, PAGE_SIZE);"
        new_c = "\tif (isphysmem(paddr) || pmap_valid_page(pp)) {\n\t\tvm_offset_t     vaddr = phystokv(paddr);\n\t\tInvalidatePoU_IcacheRegion(vaddr, PAGE_SIZE);"
        for caches_c in out_dir.rglob("osfmk/arm/caches.c"):
            ctxt = caches_c.read_text(encoding="utf-8")
            if old_c in ctxt:
                caches_c.write_text(ctxt.replace(old_c, new_c, 1), encoding="utf-8")
                print(f"Patched cached {caches_c} (UniXNU PR #388 by-address cache sync)")


AKS_PINNED_SHA = "25b0619fcd700be9e3d0289c7a6b7404a6f69df5"


def _patch_aks_components_toml(unixnu: Path) -> bool:
    comp_toml = unixnu / "components.toml"
    if not comp_toml.is_file():
        return False
    text = comp_toml.read_text(encoding="utf-8")
    pattern = re.compile(
        r'(id\s*=\s*"AppleKeyStoreState"[\s\S]*?\brevision\s*=\s*")([0-9a-f]{40})(")',
        re.MULTILINE,
    )
    m = pattern.search(text)
    if not m or m.group(2) == AKS_PINNED_SHA:
        return False
    new_text = pattern.sub(rf'\g<1>{AKS_PINNED_SHA}\g<3>', text, count=1)
    comp_toml.write_text(new_text, encoding="utf-8")
    print(f"Pinned {comp_toml} AppleKeyStoreState revision {m.group(2)[:8]} -> {AKS_PINNED_SHA[:8]}")
    return True


def _patch_build_arm_driver_frame_guard(unixnu: Path) -> bool:
    drv_py = unixnu / "scripts" / "build-arm-driver.py"
    if not drv_py.is_file():
        return False
    text = drv_py.read_text(encoding="utf-8")
    if "NativeKeyStoreEvents" in text and "-Wframe-larger-than=1024" in text:
        return False
    anchor = "if component=='NativeOfflineGPU':"
    guard_block = (
        "if component == 'NativeKeyStoreEvents':\n"
        "    command += ['-Wframe-larger-than=1024']\n"
    )
    if anchor in text:
        new_text = text.replace(anchor, guard_block + anchor, 1)
    else:
        anchor2 = "(out / 'compile-command.json').write_text("
        if anchor2 not in text:
            return False
        new_text = text.replace(anchor2, guard_block + anchor2, 1)
    drv_py.write_text(new_text, encoding="utf-8")
    print(f"Patched {drv_py} with -Wframe-larger-than=1024 guard for NativeKeyStoreEvents")
    return True


def patch_apple_keystore_pr10(unixnu: Path) -> None:
    """Pin UniXNU/AppleKeyStoreState@25b0619f, enforce stack-frame guard, and apply patches 02..05.

    - Pins components.toml AppleKeyStoreState revision to AKS_PINNED_SHA (25b0619f).
    - Enforces -Wframe-larger-than=1024 on NativeKeyStoreEvents in build-arm-driver.py.
    - Applies 02-keybag-offstack-slot-io.patch, 03-biometric-acm-match.patch,
      04-bio-unlock-keybag.patch, and 05-software-securetoken.patch idempotently.
    """
    applied_any = False
    if _patch_aks_components_toml(unixnu):
        applied_any = True
    if _patch_build_arm_driver_frame_guard(unixnu):
        applied_any = True

    aks_dir = unixnu / "drivers" / "AppleKeyStoreState"
    kb_h = aks_dir / "NativeKeyStoreKeybag.h"
    if not kb_h.is_file():
        return

    # If drivers/AppleKeyStoreState is a git checkout on an older SHA (e.g. f08daaa),
    # advance it cleanly to AKS_PINNED_SHA (never clobbering a dirty worktree).
    if (aks_dir / ".git").exists():
        head_proc = subprocess.run(
            ["git", "-C", str(aks_dir), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False,
        )
        head = head_proc.stdout.strip() if head_proc.returncode == 0 else ""
        if head and head != AKS_PINNED_SHA:
            dirty_proc = subprocess.run(
                ["git", "-C", str(aks_dir), "status", "--porcelain"],
                capture_output=True, text=True, check=True,
            )
            if dirty_proc.stdout.strip():
                raise RuntimeError(
                    f"{aks_dir} is at {head[:12]} (expected {AKS_PINNED_SHA[:12]}) with local modifications; "
                    "refusing to reset dirty tree."
                )
            has_commit = subprocess.run(
                ["git", "-C", str(aks_dir), "cat-file", "-e", f"{AKS_PINNED_SHA}^{{commit}}"],
                capture_output=True, check=False,
            )
            if has_commit.returncode != 0:
                fetch_rc = subprocess.run(
                    ["git", "-C", str(aks_dir), "fetch", "--depth=1", "origin", AKS_PINNED_SHA],
                    capture_output=True, text=True, check=False,
                )
                if fetch_rc.returncode != 0:
                    raise RuntimeError(
                        f"AppleKeyStoreState commit {AKS_PINNED_SHA} not present in {aks_dir} and fetch failed: "
                        f"{fetch_rc.stderr.strip()}"
                    )
            subprocess.run(["git", "-C", str(aks_dir), "checkout", "--detach", AKS_PINNED_SHA], check=True)
            applied_any = True
            print(f"Checked out {aks_dir} at {AKS_PINNED_SHA[:12]}")

    patch_dir = Path(__file__).resolve().parents[1] / "patches" / "applekeystore"
    kbf_h = aks_dir / "NativeKeyStoreKeybagFile.h"
    ev_cpp = aks_dir / "NativeKeyStoreEvents.cpp"
    st_h = aks_dir / "NativeKeyStoreSecureToken.h"

    def _is_applied(name: str) -> bool:
        kb_txt = kb_h.read_text(encoding="utf-8")
        kbf_txt = kbf_h.read_text(encoding="utf-8") if kbf_h.is_file() else ""
        ev_txt = ev_cpp.read_text(encoding="utf-8") if ev_cpp.is_file() else ""
        if name == "02-keybag-offstack-slot-io.patch":
            return (
                "class ScopedSlotImage" in kb_txt
                and "IOMallocData(unixnu::aks_keybag::kSlotSize)" in kbf_txt
                and "kRefKeyWorkScratchBytes" in ev_txt
            )
        if name == "03-biometric-acm-match.patch":
            return "yudi_fp_consume_acm_match" in ev_txt and "verifyPasswordCall" in ev_txt
        if name == "04-bio-unlock-keybag.patch":
            return "!isAllZero(bioMasterKey_, kKeyBytes)" in kb_txt
        if name == "05-software-securetoken.patch":
            return st_h.is_file() and "native_aks_sync_passcode_from_securetoken" in ev_txt
        return False

    patch_names = (
        "02-keybag-offstack-slot-io.patch",
        "03-biometric-acm-match.patch",
        "04-bio-unlock-keybag.patch",
        "05-software-securetoken.patch",
    )
    for name in patch_names:
        patch_path = patch_dir / name
        assert patch_path.is_file(), f"Missing AKS patch: {patch_path}"
        if _is_applied(name):
            continue
        chk = subprocess.run(
            ["git", "apply", "--check", str(patch_path)],
            cwd=str(aks_dir), capture_output=True, text=True, check=False,
        )
        if chk.returncode == 0:
            subprocess.run(["git", "apply", str(patch_path)], cwd=str(aks_dir), check=True)
            applied_any = True
            print(f"Patched {aks_dir} with {name}")
        else:
            raise RuntimeError(
                f"AppleKeyStoreState patch {name} failed to apply cleanly:\n"
                f"{chk.stderr.strip()}"
            )

    if applied_any:
        # Invalidate cached AppleKeyStoreState/NativeLegacyDisplay archives, objects, and staged trees under out/.
        out_dir = unixnu / "out"
        if out_dir.is_dir():
            for arc_pat in ("libAppleKeyStoreState.a", "libNativeLegacyDisplay*.a"):
                for arc in list(out_dir.rglob(arc_pat)):
                    if arc.parent.exists():
                        shutil.rmtree(arc.parent, ignore_errors=True)
                        print(f"Cleared cached AKS archive dir {arc.parent}")
            for pattern in ("KeyStoreProbe.o", "NativeKeyStoreEvents*.o"):
                for obj in list(out_dir.rglob(pattern)):
                    if obj.exists() and obj.is_file():
                        obj.unlink()
                        print(f"Cleared cached AKS object {obj}")
            for tree_aks in list(out_dir.glob("**/tree/drivers/AppleKeyStoreState")):
                if tree_aks.is_dir():
                    shutil.rmtree(tree_aks, ignore_errors=True)
                    print(f"Cleared cached AKS staged tree {tree_aks}")


def patch_vmm_hide_1024_and_plus_space(unixnu: Path) -> None:
    """Enlarge vmm_hide buffer from 256 -> 1024 B and match '+' to ' ' for 'App Store'."""
    pfile = (
        unixnu
        / "profiles"
        / "os"
        / "macos-27.3-26C5035r"
        / "patches"
        / "xnu-12377"
        / "macos-vmm-present-proc-filter.patch"
    )
    old_p_h2 = (
        "@@ -132,6 +134,31 @@ sysctl_get_bootsessionuuid(__unused struct sysctl_oid *oidp,\n"
        " \treturn SYSCTL_OUT(req, &uuid, sizeof(uuid));\n"
        " }\n"
        " \n"
        "+extern const char *proc_best_name(proc_t p);\n"
        "+volatile uint32_t native_vmm_hide_hits = 0;\n"
        "+\n"
        "+static bool\n"
        "+native_vmm_present_hidden_in_list(const char *list, const char *pname)\n"
        "+{\n"
        "+\tif (list == NULL || pname == NULL || pname[0] == '\\0' ||\n"
        "+\t    list[0] == '\\0' || strcmp(list, \"0\") == 0 || strcmp(list, \"none\") == 0) {\n"
        "+\t\treturn false;\n"
        "+\t}\n"
        "+\tsize_t plen = strlen(pname);\n"
        "+\tfor (const char *item = list; *item != '\\0';) {\n"
        "+\t\tconst char *comma = strchr(item, ',');\n"
        "+\t\tsize_t len = comma != NULL ? (size_t)(comma - item) : strlen(item);\n"
        "+\t\tif (len == plen && strncmp(item, pname, len) == 0) {\n"
        "+\t\t\treturn true;\n"
        "+\t\t}\n"
    )
    new_p_h2 = (
        "@@ -132,6 +134,37 @@ sysctl_get_bootsessionuuid(__unused struct sysctl_oid *oidp,\n"
        " \treturn SYSCTL_OUT(req, &uuid, sizeof(uuid));\n"
        " }\n"
        " \n"
        "+extern const char *proc_best_name(proc_t p);\n"
        "+volatile uint32_t native_vmm_hide_hits = 0;\n"
        "+\n"
        "+static bool\n"
        "+native_vmm_present_hidden_in_list(const char *list, const char *pname)\n"
        "+{\n"
        "+\tif (list == NULL || pname == NULL || pname[0] == '\\0' ||\n"
        "+\t    list[0] == '\\0' || strcmp(list, \"0\") == 0 || strcmp(list, \"none\") == 0) {\n"
        "+\t\treturn false;\n"
        "+\t}\n"
        "+\tsize_t plen = strlen(pname);\n"
        "+\tfor (const char *item = list; *item != '\\0';) {\n"
        "+\t\tconst char *comma = strchr(item, ',');\n"
        "+\t\tsize_t len = comma != NULL ? (size_t)(comma - item) : strlen(item);\n"
        "+\t\tif (len == plen) {\n"
        "+\t\t\tsize_t k = 0;\n"
        "+\t\t\twhile (k < len && (item[k] == pname[k] || (item[k] == '+' && pname[k] == ' '))) {\n"
        "+\t\t\t\tk++;\n"
        "+\t\t\t}\n"
        "+\t\t\tif (k == len) {\n"
        "+\t\t\t\treturn true;\n"
        "+\t\t\t}\n"
        "+\t\t}\n"
    )
    old_p_h3 = (
        "@@ -147,6 +174,38 @@ sysctl_vmm_present(__unused struct sysctl_oid *oidp,\n"
        " #endif\n"
        " \n"
        " \tvmm_present = !!vmm_present;\n"
        "+\tif (vmm_present != 0 && req != NULL && req->p != NULL) {\n"
        "+\t\tstatic char vmm_hide[256];\n"
        "+\t\tstatic int vmm_hide_state; /* 0 unread, 1 reading, 2 absent, 3 present */\n"
        "+\t\tint state = __atomic_load_n(&vmm_hide_state, __ATOMIC_ACQUIRE);\n"
        "+\t\tconst char *active_list = NULL;\n"
        "+\t\tchar fallback[256];\n"
        "+\t\tif (state < 2) {\n"
        "+\t\t\tint expected = 0;\n"
        "+\t\t\tif (__atomic_compare_exchange_n(&vmm_hide_state, &expected, 1, false,\n"
        "+\t\t\t    __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {\n"
        "+\t\t\t\tbool has_arg = PE_parse_boot_arg_str(\"vmm-hide\", vmm_hide, sizeof(vmm_hide));\n"
        "+\t\t\t\tvmm_hide[sizeof(vmm_hide) - 1] = '\\0';\n"
        "+\t\t\t\tstate = has_arg ? 3 : 2;\n"
        "+\t\t\t\t__atomic_store_n(&vmm_hide_state, state, __ATOMIC_RELEASE);\n"
        "+\t\t\t} else if (expected < 2) {\n"
        "+\t\t\t\tif (PE_parse_boot_arg_str(\"vmm-hide\", fallback, sizeof(fallback))) {\n"
        "+\t\t\t\t\tfallback[sizeof(fallback) - 1] = '\\0';\n"
        "+\t\t\t\t\tactive_list = fallback;\n"
        "+\t\t\t\t}\n"
        "+\t\t\t} else {\n"
        "+\t\t\t\tstate = expected;\n"
        "+\t\t\t}\n"
        "+\t\t}\n"
    )
    new_p_h3 = (
        "@@ -147,6 +180,33 @@ sysctl_vmm_present(__unused struct sysctl_oid *oidp,\n"
        " #endif\n"
        " \n"
        " \tvmm_present = !!vmm_present;\n"
        "+\tif (vmm_present != 0 && req != NULL && req->p != NULL) {\n"
        "+\t\tstatic char vmm_hide[1024];\n"
        "+\t\tstatic int vmm_hide_state; /* 0 unread, 1 reading, 2 absent, 3 present */\n"
        "+\t\tint state = __atomic_load_n(&vmm_hide_state, __ATOMIC_ACQUIRE);\n"
        "+\t\tconst char *active_list = NULL;\n"
        "+\t\tif (state < 2) {\n"
        "+\t\t\tint expected = 0;\n"
        "+\t\t\tif (__atomic_compare_exchange_n(&vmm_hide_state, &expected, 1, false,\n"
        "+\t\t\t    __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {\n"
        "+\t\t\t\tbool has_arg = PE_parse_boot_arg_str(\"vmm-hide\", vmm_hide, sizeof(vmm_hide));\n"
        "+\t\t\t\tvmm_hide[sizeof(vmm_hide) - 1] = '\\0';\n"
        "+\t\t\t\tstate = has_arg ? 3 : 2;\n"
        "+\t\t\t\t__atomic_store_n(&vmm_hide_state, state, __ATOMIC_RELEASE);\n"
        "+\t\t\t} else {\n"
        "+\t\t\t\twhile ((state = __atomic_load_n(&vmm_hide_state, __ATOMIC_ACQUIRE)) < 2) {\n"
        "+\t\t\t\t}\n"
        "+\t\t\t}\n"
        "+\t\t}\n"
    )
    if pfile.is_file():
        ptxt = pfile.read_text(encoding="utf-8")
        if "vmm_hide[1024]" not in ptxt:
            assert old_p_h2 in ptxt and old_p_h3 in ptxt, f"Unexpected format in {pfile}"
            ptxt = ptxt.replace(old_p_h2, new_p_h2, 1).replace(old_p_h3, new_p_h3, 1)
            pfile.write_text(ptxt, encoding="utf-8")
            print(f"Patched {pfile} (vmm_hide[1024] + '+'->' ' matching)")

    out_dir = unixnu / "out"
    if out_dir.is_dir():
        old_c1 = (
            "\t\tif (len == plen && strncmp(item, pname, len) == 0) {\n"
            "\t\t\treturn true;\n"
            "\t\t}"
        )
        new_c1 = (
            "\t\tif (len == plen) {\n"
            "\t\t\tsize_t k = 0;\n"
            "\t\t\twhile (k < len && (item[k] == pname[k] || (item[k] == '+' && pname[k] == ' '))) {\n"
            "\t\t\t\tk++;\n"
            "\t\t\t}\n"
            "\t\t\tif (k == len) {\n"
            "\t\t\t\treturn true;\n"
            "\t\t\t}\n"
            "\t\t}"
        )
        old_c2 = (
            "\t\tstatic char vmm_hide[256];\n"
            "\t\tstatic int vmm_hide_state; /* 0 unread, 1 reading, 2 absent, 3 present */\n"
            "\t\tint state = __atomic_load_n(&vmm_hide_state, __ATOMIC_ACQUIRE);\n"
            "\t\tconst char *active_list = NULL;\n"
            "\t\tchar fallback[256];\n"
            "\t\tif (state < 2) {\n"
            "\t\t\tint expected = 0;\n"
            "\t\t\tif (__atomic_compare_exchange_n(&vmm_hide_state, &expected, 1, false,\n"
            "\t\t\t    __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {\n"
            "\t\t\t\tbool has_arg = PE_parse_boot_arg_str(\"vmm-hide\", vmm_hide, sizeof(vmm_hide));\n"
            "\t\t\t\tvmm_hide[sizeof(vmm_hide) - 1] = '\\0';\n"
            "\t\t\t\tstate = has_arg ? 3 : 2;\n"
            "\t\t\t\t__atomic_store_n(&vmm_hide_state, state, __ATOMIC_RELEASE);\n"
            "\t\t\t} else if (expected < 2) {\n"
            "\t\t\t\tif (PE_parse_boot_arg_str(\"vmm-hide\", fallback, sizeof(fallback))) {\n"
            "\t\t\t\t\tfallback[sizeof(fallback) - 1] = '\\0';\n"
            "\t\t\t\t\tactive_list = fallback;\n"
            "\t\t\t\t}\n"
            "\t\t\t} else {\n"
            "\t\t\t\tstate = expected;\n"
            "\t\t\t}\n"
            "\t\t}"
        )
        new_c2 = (
            "\t\tstatic char vmm_hide[1024];\n"
            "\t\tstatic int vmm_hide_state; /* 0 unread, 1 reading, 2 absent, 3 present */\n"
            "\t\tint state = __atomic_load_n(&vmm_hide_state, __ATOMIC_ACQUIRE);\n"
            "\t\tconst char *active_list = NULL;\n"
            "\t\tif (state < 2) {\n"
            "\t\t\tint expected = 0;\n"
            "\t\t\tif (__atomic_compare_exchange_n(&vmm_hide_state, &expected, 1, false,\n"
            "\t\t\t    __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {\n"
            "\t\t\t\tbool has_arg = PE_parse_boot_arg_str(\"vmm-hide\", vmm_hide, sizeof(vmm_hide));\n"
            "\t\t\t\tvmm_hide[sizeof(vmm_hide) - 1] = '\\0';\n"
            "\t\t\t\tstate = has_arg ? 3 : 2;\n"
            "\t\t\t\t__atomic_store_n(&vmm_hide_state, state, __ATOMIC_RELEASE);\n"
            "\t\t\t} else {\n"
            "\t\t\t\twhile ((state = __atomic_load_n(&vmm_hide_state, __ATOMIC_ACQUIRE)) < 2) {\n"
            "\t\t\t\t}\n"
            "\t\t\t}\n"
            "\t\t}"
        )
        for hvg_c in out_dir.rglob("bsd/kern/hvg_sysctl.c"):
            ctxt = hvg_c.read_text(encoding="utf-8")
            if "vmm_hide[1024]" in ctxt:
                continue
            if old_c1 in ctxt and old_c2 in ctxt:
                hvg_c.write_text(
                    ctxt.replace(old_c1, new_c1, 1).replace(old_c2, new_c2, 1),
                    encoding="utf-8",
                )
                print(f"Patched cached {hvg_c} (vmm_hide[1024] + '+'->' ' matching)")


def patch_ramblock_internal_ufs(unixnu: Path) -> None:
    """Apply GuangYiDing/RamBlock#1: report UFS + Internal in Protocol Characteristics on macOS.

    Without this, macOS Disk Arbitration treats the packed >2 GiB APFS Data disk as an external
    virtual disk image instead of an internal UFS SSD.
    """
    rb_dir = unixnu / "drivers" / "RamBlock"
    rb_cpp = rb_dir / "NativeRamBlock.cpp"
    if not rb_cpp.is_file():
        return
    sp_h = rb_dir / "StorageProtocol.h"
    sp_src = (
        "// SPDX-License-Identifier: BSD-2-Clause-Patent\n"
        "#pragma once\n"
        "#include <IOKit/storage/IOStorageProtocolCharacteristics.h>\n"
        "\n"
        "// APFS probes the seed before attachStore(). Only a large seed requires the UFS store for writes.\n"
        "// Reporting Virtual Interface would classify Data as a disk image.\n"
        "static void ramBlockPublishProtocol(IOService *device, bool isBig) {\n"
        "  if (!isBig) return;\n"
        "  OSDictionary *protocol = OSDictionary::withCapacity(2);\n"
        "  if (!protocol) return;\n"
        "  OSString *type = OSString::withCString(\"UFS\");\n"
        "  OSString *location = OSString::withCString(kIOPropertyInternalKey);\n"
        "  if (type && location && protocol->setObject(kIOPropertyPhysicalInterconnectTypeKey, type) &&\n"
        "      protocol->setObject(kIOPropertyPhysicalInterconnectLocationKey, location)) {\n"
        "    device->setProperty(kIOPropertyProtocolCharacteristicsKey, protocol);\n"
        "  }\n"
        "  OSSafeReleaseNULL(location);\n"
        "  OSSafeReleaseNULL(type);\n"
        "  protocol->release();\n"
        "}\n"
    )
    changed = False
    if not sp_h.is_file() or sp_h.read_text(encoding="utf-8") != sp_src:
        sp_h.write_text(sp_src, encoding="utf-8")
        changed = True
    txt = rb_cpp.read_text(encoding="utf-8")
    if "ramBlockPublishProtocol" not in txt:
        inc_old = '#include <pexpert/pexpert.h>\n#include "SparseDisk.h"'
        inc_new = (
            '#include <pexpert/pexpert.h>\n'
            '#if XNU_TARGET_OS_OSX\n'
            '#include "StorageProtocol.h"\n'
            '#endif\n'
            '#include "SparseDisk.h"'
        )
        call_old = "  OSSafeReleaseNULL(medium);\n  OSSafeReleaseNULL(characteristics);"
        call_new = (
            "  OSSafeReleaseNULL(medium);\n"
            "  OSSafeReleaseNULL(characteristics);\n"
            "#if XNU_TARGET_OS_OSX\n"
            "  ramBlockPublishProtocol(this, isBig);\n"
            "#endif"
        )
        assert inc_old in txt and call_old in txt, f"Unexpected NativeRamBlock.cpp layout in {rb_cpp}"
        rb_cpp.write_text(txt.replace(inc_old, inc_new, 1).replace(call_old, call_new, 1), encoding="utf-8")
        changed = True
    if changed:
        out_dir = unixnu / "out"
        if out_dir.is_dir():
            for arc in out_dir.rglob("libRamBlock.a"):
                shutil.rmtree(arc.parent, ignore_errors=True)
                print(f"Cleared cached RamBlock archive dir {arc.parent}")
        print(f"Patched {rb_dir} (RamBlock UFS + Internal Protocol Characteristics)")


def patch_launchd_removable_view(unixnu: Path) -> None:
    """Idempotently patch cached bsd/vfs/vfs_syscalls.c for incremental builds (UniXNU-sheng#296)."""
    out_dir = unixnu / "out"
    if not out_dir.is_dir():
        return
    old = (
        "open_nocancel(__unused proc_t p, struct open_nocancel_args *uap,\n"
        "    int32_t *retval)\n"
        "{\n"
        "\treturn openat_internal(vfs_context_current(), uap->path, uap->flags,\n"
        "\t           uap->mode, AT_FDCWD, UIO_USERSPACE, retval, NULL, NULL);\n"
        "}"
    )
    new = (
        "open_nocancel(__unused proc_t p, struct open_nocancel_args *uap,\n"
        "    int32_t *retval)\n"
        "{\n"
        "#if XNU_TARGET_OS_OSX\n"
        "\t/* The board's copy of launchd's list of jobs that may be disabled, for pid 1 alone. When it cannot be opened, Apple's is. */\n"
        "\textern const char *sheng_launchd_open_view(user_addr_t) __attribute__((weak_import));\n"
        "\tif (proc_getpid(p) == 1 && (uap->flags & O_ACCMODE) == O_RDONLY && sheng_launchd_open_view) {\n"
        "\t\tconst char *view = sheng_launchd_open_view(uap->path);\n"
        "\t\tif (view && !openat_internal(vfs_context_current(), CAST_USER_ADDR_T(view), uap->flags, 0, AT_FDCWD,\n"
        "\t\t    UIO_SYSSPACE, retval, NULL, NULL)) {\n"
        "\t\t\treturn 0;\n"
        "\t\t}\n"
        "\t}\n"
        "#endif\n"
        "\treturn openat_internal(vfs_context_current(), uap->path, uap->flags,\n"
        "\t           uap->mode, AT_FDCWD, UIO_USERSPACE, retval, NULL, NULL);\n"
        "}"
    )
    for vfs_c in out_dir.rglob("bsd/vfs/vfs_syscalls.c"):
        txt = vfs_c.read_text(encoding="utf-8")
        if "sheng_launchd_open_view" in txt:
            continue
        if old in txt:
            vfs_c.write_text(txt.replace(old, new, 1), encoding="utf-8")
            print(f"Patched cached {vfs_c} (UniXNU-sheng#296 launchd removable view)")


def patch_armdt_platform_nvram_options(unixnu: Path) -> bool:
    """Exclude /options from IODTPlatformExpert generic nub creation so XNU's
    IONVRAMV3Handler publishes /options (MLB/ROM) without collision.

    CRLF-safe, idempotent, fail-closed on upstream drift, and invalidates cached
    libArmDTPlatform.a archives only on an actual state transition.
    """
    src = unixnu / "drivers" / "ArmDTPlatform" / "ArmDTPlatform.cpp"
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

    out_dir = unixnu / "out"
    if out_dir.is_dir():
        for arc in list(out_dir.rglob("libArmDTPlatform.a")):
            shutil.rmtree(arc.parent, ignore_errors=True)
    print(f"Patched {src}: ArmDTPlatform::excludeList() -> \"('options')\"")
    return True


def patch_addon_libexec_bind(unixnu: Path) -> None:
    """Bind /private/var/ngpu/libexec -> /usr/libexec alongside lib/sbin so launchd spawns yudi-biometricd."""
    old_binds = '{"/private/var/ngpu/lib", "/usr/lib"}, {"/private/var/ngpu/sbin", "/usr/sbin"}};'
    new_binds = (
        '{"/private/var/ngpu/lib", "/usr/lib"}, {"/private/var/ngpu/sbin", "/usr/sbin"}, '
        '{"/private/var/ngpu/libexec", "/usr/libexec"}};'
    )
    pfile = (
        unixnu
        / "profiles"
        / "os"
        / "macos-27.3-26C5035r"
        / "patches"
        / "xnu-12377"
        / "macos-addon-sbin.patch"
    )
    if pfile.is_file():
        txt = pfile.read_text(encoding="utf-8")
        if old_binds in txt and "/private/var/ngpu/libexec" not in txt:
            pfile.write_text(txt.replace(old_binds, new_binds, 1), encoding="utf-8")
            print(f"Patched {pfile} (+/private/var/ngpu/libexec -> /usr/libexec)")

    out_dir = unixnu / "out"
    if out_dir.is_dir():
        for kexec in list(out_dir.rglob("bsd/kern/kern_exec.c")):
            if not kexec.is_file():
                continue
            txt = kexec.read_text(encoding="utf-8", errors="replace")
            if old_binds in txt and "/private/var/ngpu/libexec" not in txt:
                kexec.write_text(txt.replace(old_binds, new_binds, 1), encoding="utf-8")
                print(f"Patched cached {kexec} (+/private/var/ngpu/libexec -> /usr/libexec)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--unixnu", type=Path, default=Path.cwd())
    ap.add_argument("--mode", choices=("pre-fetch", "post-fetch", "all"), default="all")
    args = ap.parse_args()
    unixnu = args.unixnu.resolve()

    if args.mode in ("pre-fetch", "all"):
        patch_profile_toml(unixnu)
        patch_outside_window_cache_sync(unixnu)
        patch_apple_keystore_pr10(unixnu)
        patch_ramblock_internal_ufs(unixnu)
        patch_vmm_hide_1024_and_plus_space(unixnu)
        patch_addon_libexec_bind(unixnu)
        patch_armdt_platform_nvram_options(unixnu)
    if args.mode in ("post-fetch", "all"):
        patch_native_ufs_and_smmu(unixnu)
        patch_sheng_ufs_dualboot_root_layout(unixnu)
        patch_adreno_and_gmu(unixnu)
        patch_bootstrap_and_sectalign(unixnu)
        patch_outside_window_cache_sync(unixnu)
        patch_apple_keystore_pr10(unixnu)
        patch_ramblock_internal_ufs(unixnu)
        patch_vmm_hide_1024_and_plus_space(unixnu)
        patch_addon_libexec_bind(unixnu)
        patch_launchd_removable_view(unixnu)
        patch_prepare_xnu_source_mirrors(unixnu)
        patch_armdt_platform_nvram_options(unixnu)
    print(f"SM8475 UniXNU patches ({args.mode}) complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
