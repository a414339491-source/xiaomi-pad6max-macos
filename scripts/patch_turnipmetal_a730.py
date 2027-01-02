#!/usr/bin/env python3
"""Patch TurnipMetal (v1.3.0, 0ed185c6) idempotently for Xiaomi Pad 6 Max 14 (yudi, SM8475 / Adreno 730v3, 16 KiB XNU).

Userspace A730 (<A7XX>, chip_id 0x07030002):
  1. shader_abi.h             - chipID=0x07030002 + A7XX PC_CNTL / VPC_PC_CNTL / PC_RESTART_INDEX / SP_SHARED_CONSTANT_GFX
  2. backend/record.cc        - CP_ALWAYS_ON_COUNTER(A7XX) + REG_A7XX_* static_asserts
  3. driver/Capabilities.mm   - productName @"730"
  4. driver/MetalSPI.h        - macOS 27 SDK MTLTensorAuxiliaryPlaneDescriptorMap SPI guard
  5. driver/Texture.mm        - force linear IOSurface scanout (.surfaceBytes = 0) for 8-bit linear DPU81
  6. tools/metal_backend.py   - GENERATION = '<A7XX>'
  7. compiler/machine_code.cpp - pin IR3_SINGLE_OR_DOUBLE -> IR3_SINGLE_ONLY (64-wide waves on A730)

Kernel (16 KiB XNU + dual-backend + gnu++17):
  8. kernel/GpuCache.cpp      - accept 4 KiB and 16 KiB host pages; PAGE_SIZE write-combine stepping
  9. kernel/GpuMemory.cpp     - PAGE_SIZE-rounded allocations in allocate() & alignment in create()
 10. kernel/GpuDevice.h       - 4-slot SurfaceHint cache under lock_ with clearHintsLocked()
 11. kernel/GpuResidency.cpp  - SurfaceHint lookup/invalidation + PAGE_SIZE-rounded GpuBoNew bytes on 16 KiB XNU
 12. kernel/GpuUserClient.cpp - rename AGXDeviceUserClient -> TurnipDeviceUserClient, C++17 lambda, PAGE_SIZE shared page
 13. kernel/GpuSpace.cpp      - tablePublish() dsb ishst + dc cvac fallback when walk coherence is off
"""
from __future__ import annotations

import argparse
from pathlib import Path


USERSPACE_REPLS: dict[str, list[tuple[str, str]]] = {
    "shader_abi.h": [
        (
            "constexpr uint32_t chipID = 0x44050001;                // SM8750's Adreno 830",
            "constexpr uint32_t chipID = 0x07030002;                // SM8475's Adreno 730v3 (yudi)",
        ),
        (
            "constexpr uint32_t PC_CNTL = 0x9b01, VPC_PC_CNTL = 0x930f, PC_RESTART_INDEX = 0x9b15, VFD_INDEX_OFFSET = 0xa00e, VFD_VERTEX_BUFFER = 0xa010,\n"
            "                   SP_CS_CNTL_1 = 0xa9b1, SP_CS_NDRANGE = 0xa9d4, SP_CS_NDRANGE_7 = 0xa9df, SP_SHARED_CONSTANT_GFX = 0xab30;",
            "constexpr uint32_t PC_CNTL = 0x9b00, VPC_PC_CNTL = 0x9109, PC_RESTART_INDEX = 0x9803, VFD_INDEX_OFFSET = 0xa00e, VFD_VERTEX_BUFFER = 0xa010,\n"
            "                   SP_CS_CNTL_1 = 0xa9b1, SP_CS_NDRANGE = 0xa9d4, SP_CS_NDRANGE_7 = 0xa9df, SP_SHARED_CONSTANT_GFX = 0xab40;",
        ),
    ],
    "backend/record.cc": [
        (
            "    if (afterWork) {\n"
            "        tu_cs_emit_wfi(cs);\n"
            "        tu_cs_emit_pkt7(cs, CP_BARRIER, 1);\n"
            "        tu_cs_emit(cs, 1);\n"
            "    }\n"
            "    cs->reg_to_mem(to, CP_ALWAYS_ON_COUNTER(A8XX));",
            "    if (afterWork) {\n"
            "        tu_cs_emit_wfi(cs);\n"
            "    }\n"
            "    cs->reg_to_mem(to, CP_ALWAYS_ON_COUNTER(A7XX));",
        ),
        (
            "static_assert(shader::PC_CNTL == REG_A8XX_PC_CNTL && shader::VPC_PC_CNTL == REG_A8XX_VPC_PC_CNTL && shader::PC_RESTART_INDEX == REG_A8XX_PC_RESTART_INDEX);",
            "static_assert(shader::PC_CNTL == REG_A6XX_PC_CNTL && shader::VPC_PC_CNTL == REG_A7XX_VPC_PC_CNTL && shader::PC_RESTART_INDEX == REG_A6XX_PC_RESTART_INDEX);\n"
            "static_assert(shader::SP_CS_CNTL_1 == REG_A6XX_SP_CS_CNTL_1 && shader::SP_CS_NDRANGE == REG_A7XX_SP_CS_NDRANGE_0 && shader::SP_CS_NDRANGE_7 == REG_A7XX_SP_CS_NDRANGE_7);",
        ),
        (
            "static_assert(shader::SP_SHARED_CONSTANT_GFX == REG_A8XX_SP_SHARED_CONSTANT_GFX(0));",
            "static_assert(shader::SP_SHARED_CONSTANT_GFX == REG_A7XX_SP_SHARED_CONSTANT_GFX(0));",
        ),
    ],
    "driver/Capabilities.mm": [
        (
            '- (NSString *)productName { return @"830"; }',
            '- (NSString *)productName { return @"730"; }',
        ),
    ],
    "driver/MetalSPI.h": [
        (
            "@interface MTLTensorAuxiliaryPlaneDescriptorMap : NSObject\n"
            "@property (nonatomic, readonly) BOOL isEmpty;\n"
            "@end\n"
            "@interface MTLTensorDescriptor (SPI)\n"
            "@property (nonatomic, readonly, nullable) MTLTensorAuxiliaryPlaneDescriptorMap *auxiliaryPlanes;",
            "#if !defined(__MAC_OS_X_VERSION_MAX_ALLOWED) || __MAC_OS_X_VERSION_MAX_ALLOWED < 270000\n"
            "@interface MTLTensorAuxiliaryPlaneDescriptorMap : NSObject\n"
            "#else\n"
            "@interface MTLTensorAuxiliaryPlaneDescriptorMap (SPI)\n"
            "#endif\n"
            "@property (nonatomic, readonly) BOOL isEmpty;\n"
            "@end\n"
            "@interface MTLTensorDescriptor (SPI)\n"
            "#if !defined(__MAC_OS_X_VERSION_MAX_ALLOWED) || __MAC_OS_X_VERSION_MAX_ALLOWED < 270000\n"
            "@property (nonatomic, readonly, nullable) MTLTensorAuxiliaryPlaneDescriptorMap *auxiliaryPlanes;\n"
            "#endif",
        ),
    ],
    "driver/Texture.mm": [
        (
            "        .surfaceBytes = IOSurfaceGetAllocSize(surface),",
            "        .surfaceBytes = 0, // yudi NativeLegacyDisplay/Dpu81 scans out IOSurface (&BGA/BGRA) as 8-bit linear rows",
        ),
    ],
    "tools/metal_backend.py": [
        (
            "GENERATION = '<A8XX>'",
            "GENERATION = '<A7XX>'",
        ),
    ],
    "compiler/machine_code.cpp": [
        (
            "        tu_shader_key_subgroup_size(&k, false, false, nullptr, &compiler);\n"
            "        const unsigned width = state->info.threadsize_base * (k.real_wavesize == IR3_DOUBLE_ONLY ? 2 : 1);",
            "        tu_shader_key_subgroup_size(&k, false, false, nullptr, &compiler);\n"
            "        /* A730 (a7xx_gen1) exposes double_threadsize (128) and returns IR3_SINGLE_OR_DOUBLE here;\n"
            "         * pin to IR3_SINGLE_ONLY (64) so ir3's compiled wave width matches splitWaves(s, 64, 32). */\n"
            "        if (k.real_wavesize == IR3_SINGLE_OR_DOUBLE) {\n"
            "            k.api_wavesize = IR3_SINGLE_ONLY;\n"
            "            k.real_wavesize = IR3_SINGLE_ONLY;\n"
            "        }\n"
            "        const unsigned width = state->info.threadsize_base * (k.real_wavesize == IR3_DOUBLE_ONLY ? 2 : 1);",
        ),
    ],
}

KERNEL_REPLS: dict[str, list[tuple[str, str]]] = {
    "kernel/GpuCache.cpp": [
        (
            "    const uintptr_t end=uintptr_t(mapping)+bytes;\n"
            "    if(!mapping || !bytes || (uintptr_t(mapping)|bytes)%GpuPageSize)return kIOReturnBadArgument;",
            "    const uintptr_t end=uintptr_t(mapping)+bytes;\n"
            "    if(!mapping || !bytes || end<uintptr_t(mapping) || (uintptr_t(mapping)|bytes)%GpuPageSize)return kIOReturnBadArgument;",
        ),
        (
            "    /* TG0 and TG1: 4 KiB. */\n"
            "    return PAGE_SIZE==GpuPageSize && vm_map_page_size(kernel_map)==int(GpuPageSize) && ((tcr>>14)&3)==0 && ((tcr>>30)&3)==2;",
            "    /* Accept both 4 KiB (TG0=0, TG1=2) and 16 KiB (TG0=2, TG1=1) hybrid XNU kernels. */\n"
            "    const unsigned tg0=unsigned((tcr>>14)&3u),tg1=unsigned((tcr>>30)&3u);\n"
            "    const bool is4k=PAGE_SIZE==4096 && tg0==0u && tg1==2u;\n"
            "    const bool is16k=PAGE_SIZE==16384 && tg0==2u && tg1==1u;\n"
            "    return (is4k || is16k) && vm_map_page_size(kernel_map)==int(PAGE_SIZE);",
        ),
        (
            "    /* All of them first: a physically contiguous run can cross a hole in DRAM. */\n"
            "    for(size_t i=0;i<count;++i)\n"
            "        for(uint64_t at=0;at<spans[i].bytes;at+=GpuPageSize)if(!pmap_valid_address(spans[i].physical+at))return kIOReturnBadArgument;\n"
            "    for(size_t i=0;i<count;++i)\n"
            "        for(uint64_t at=0;at<spans[i].bytes;at+=GpuPageSize)\n"
            "            pmap_set_cache_attributes(ppnum_t((spans[i].physical+at)/GpuPageSize),write_combined?VM_WIMG_WCOMB:VM_WIMG_USE_DEFAULT);",
            "    /* All of them first: a physically contiguous run can cross a hole in DRAM.\n"
            "     * Require full PAGE_SIZE alignment on both base and span length so 16 KiB XNU never\n"
            "     * widens write-combine attributes onto unrelated adjacent 4 KiB sub-pages. */\n"
            "    for(size_t i=0;i<count;++i) {\n"
            "        if((spans[i].physical%PAGE_SIZE) || (spans[i].bytes%PAGE_SIZE))return kIOReturnBadArgument;\n"
            "        for(uint64_t at=0;at<spans[i].bytes;at+=PAGE_SIZE)if(!pmap_valid_address(spans[i].physical+at))return kIOReturnBadArgument;\n"
            "    }\n"
            "    for(size_t i=0;i<count;++i)\n"
            "        for(uint64_t at=0;at<spans[i].bytes;at+=PAGE_SIZE)\n"
            "            pmap_set_cache_attributes(ppnum_t((spans[i].physical+at)/PAGE_SIZE),write_combined?VM_WIMG_WCOMB:VM_WIMG_USE_DEFAULT);",
        ),
    ],
    "kernel/GpuMemory.cpp": [
        (
            "#ifndef GPU_HOST_TEST\n"
            "#define NEW_SPANS(count) IONewDataShareable(GpuSpan,count)",
            "#ifndef GPU_HOST_TEST\n"
            "#include <mach/vm_param.h>\n"
            "#define GPU_CPU_PAGE_SIZE size_t(PAGE_SIZE)\n"
            "#define NEW_SPANS(count) IONewDataShareable(GpuSpan,count)",
        ),
        (
            "#else\n"
            "#define NEW_SPANS(count) IONewData(GpuSpan,count)",
            "#else\n"
            "#define GPU_CPU_PAGE_SIZE size_t(GpuPageSize)\n"
            "#define NEW_SPANS(count) IONewData(GpuSpan,count)",
        ),
        (
            "    buffer_=IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task,options,bytes,((UINT64_C(1)<<bits)-1)&~uint64_t(GpuPageSize-1));\n"
            "    if(!buffer_)return kIOReturnNoMemory;\n"
            "    bytes_=bytes;bits_=bits;\n"
            "    IOReturn status=buffer_->prepare();\n"
            "    if(status) {release();return status;}\n"
            "    wired_=true;\n"
            "    mapping_=buffer_->getBytesNoCopy();\n"
            "    if(!mapping_ || uintptr_t(mapping_)%GpuPageSize) {release();return kIOReturnUnsupported;}\n"
            "    status=lookUp(buffer_,contiguous);\n"
            "    if(!status) {\n"
            "        memset(mapping_,0,bytes);\n"
            "        status=GpuCacheMaintain(mapping_,bytes,GpuCacheClean);\n"
            "    }",
            "    const size_t allocBytes=(bytes+GPU_CPU_PAGE_SIZE-1)&~size_t(GPU_CPU_PAGE_SIZE-1);\n"
            "    buffer_=IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task,options,allocBytes,((UINT64_C(1)<<bits)-1)&~uint64_t(GPU_CPU_PAGE_SIZE-1));\n"
            "    if(!buffer_)return kIOReturnNoMemory;\n"
            "    bytes_=bytes;bits_=bits;\n"
            "    IOReturn status=buffer_->prepare();\n"
            "    if(status) {release();return status;}\n"
            "    wired_=true;\n"
            "    mapping_=buffer_->getBytesNoCopy();\n"
            "    if(!mapping_ || uintptr_t(mapping_)%GPU_CPU_PAGE_SIZE) {release();return kIOReturnUnsupported;}\n"
            "    status=lookUp(buffer_,contiguous);\n"
            "    if(!status) {\n"
            "        memset(mapping_,0,allocBytes);\n"
            "        status=GpuCacheMaintain(mapping_,allocBytes,GpuCacheClean);\n"
            "    }",
        ),
        (
            "    shared_=IOBufferMemoryDescriptor::inTaskWithOptions(nullptr,options,bytes,GpuPageSize);",
            "    shared_=IOBufferMemoryDescriptor::inTaskWithOptions(nullptr,options,bytes,GPU_CPU_PAGE_SIZE);",
        ),
        (
            "    if(!task || !address || address%GpuPageSize || !sizeFits(bytes,bits) || address>UINT64_MAX-bytes)return kIOReturnBadArgument;",
            "    if(!task || !address || (address%GPU_CPU_PAGE_SIZE) || (bytes%GPU_CPU_PAGE_SIZE) || !sizeFits(bytes,bits) || address>UINT64_MAX-bytes)return kIOReturnBadArgument;",
        ),
    ],
    "kernel/GpuDevice.h": [
        (
            "    GpuSurface *surfaces_=nullptr;",
            "    GpuSurface *surfaces_=nullptr;\n"
            "    // Under lock_, cache only the first matching node, never its mutable writer.\n"
            "    struct SurfaceHint {const void *key;const GpuSurface *node;};\n"
            "    SurfaceHint hints_[4]{};\n"
            "    unsigned nextHint_=0;\n"
            "    void clearHintsLocked() {for(auto &hint:hints_)hint={};}",
        ),
    ],
    "kernel/GpuResidency.cpp": [
        (
            "s->next=surfaces_;surfaces_=s;",
            "s->next=surfaces_;surfaces_=s;clearHintsLocked();",
        ),
        (
            "            gone=s;*at=s->next;\n"
            "            useLocked(s);\n"
            "            break;",
            "            gone=s;*at=s->next;\n"
            "            clearHintsLocked();\n"
            "            useLocked(s);\n"
            "            break;",
        ),
        (
            "        const GpuSurface *s=surfaceLocked(surface);",
            "        const GpuSurface *s=nullptr;\n"
            "        if(!deadline && surface)for(const auto &hint:hints_)\n"
            "            if(hint.key==surface) {s=hint.node;break;}\n"
            "        if(!s) {\n"
            "            s=surfaceLocked(surface);\n"
            "            if(!deadline && surface && s) {\n"
            "                hints_[nextHint_]={surface,s};\n"
            "                nextHint_=(nextHint_+1)%(sizeof(hints_)/sizeof(hints_[0]));\n"
            "            }\n"
            "        }",
        ),
        (
            "#include \"GpuDevice.h\"\n#include <IOKit/IOLib.h>",
            "#include \"GpuDevice.h\"\n#include <IOKit/IOLib.h>\n#ifndef GPU_HOST_TEST\n#include <mach/vm_param.h>\n#endif",
        ),
        (
            "constexpr uint64_t pageUp(uint64_t bytes) {return (bytes+GpuPageSize-1)&~uint64_t(GpuPageSize-1);}",
            "constexpr uint64_t pageUp(uint64_t bytes) {return (bytes+GpuPageSize-1)&~uint64_t(GpuPageSize-1);}\n"
            "#ifndef GPU_HOST_TEST\n"
            "static inline uint64_t cpuPageUp(uint64_t bytes) {return (bytes+uint64_t(PAGE_SIZE)-1)&~uint64_t(PAGE_SIZE-1);}\n"
            "#else\n"
            "static inline uint64_t cpuPageUp(uint64_t bytes) {return pageUp(bytes);}\n"
            "#endif",
        ),
        (
            "    const uint64_t bytes=pageUp(request.bytes);",
            "    const uint64_t bytes=(made && !sparse)?cpuPageUp(request.bytes):pageUp(request.bytes);\n"
            "    if(bytes>GpuMemoryMaxBytes)return kIOReturnBadArgument;",
        ),
    ],
    "kernel/GpuUserClient.cpp": [
        (
            "#include <sys/kernel_types.h>",
            "#include <sys/kernel_types.h>\n#include <mach/vm_param.h>",
        ),
        (
            "class AGXDeviceUserClient final : public IOUserClient {\n"
            "    OSDeclareFinalStructors(AGXDeviceUserClient)",
            "class TurnipDeviceUserClient final : public IOUserClient {\n"
            "    OSDeclareFinalStructors(TurnipDeviceUserClient)",
        ),
        (
            "OSDefineMetaClassAndFinalStructors(AGXDeviceUserClient,IOUserClient)",
            "OSDefineMetaClassAndFinalStructors(TurnipDeviceUserClient,IOUserClient)",
        ),
        (
            "IOReturn AGXDeviceUserClient::mount(task_t task)\n"
            "{\n"
            "    task_=task;\n"
            "    if(gDevice->lost())return kIOReturnNotResponding;\n"
            "    auto *page=IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,kIODirectionInOut,GpuPageBytes,GpuPageSize);",
            "IOReturn TurnipDeviceUserClient::mount(task_t task)\n"
            "{\n"
            "    task_=task;\n"
            "    if(gDevice->lost())return kIOReturnNotResponding;\n"
            "    auto *page=IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,kIODirectionInOut,GpuPageBytes,PAGE_SIZE);",
        ),
        ("void AGXDeviceUserClient::close()", "void TurnipDeviceUserClient::close()"),
        ("IOReturn AGXDeviceUserClient::clientClose()", "IOReturn TurnipDeviceUserClient::clientClose()"),
        ("void AGXDeviceUserClient::free()", "void TurnipDeviceUserClient::free()"),
        ("IOReturn AGXDeviceUserClient::externalMethod(", "IOReturn TurnipDeviceUserClient::externalMethod("),
        ("IOReturn AGXDeviceUserClient::call(", "IOReturn TurnipDeviceUserClient::call("),
        (
            "    const auto request=[in]<class T>(T *v) {memcpy(v,in,sizeof *v);};",
            "    const auto request=[in](auto *v) {memcpy(v,in,sizeof *v);};",
        ),
        (
            "    auto *client=new AGXDeviceUserClient;",
            "    auto *client=new TurnipDeviceUserClient;",
        ),
    ],
    "kernel/GpuSpace.cpp": [
        (
            "/* The walker snoops the CPU's caches (the SMMU is dma-coherent; the bring-up's V4 checks it): order is all a table write needs. */\n"
            "int GpuSpace::tablePublish(void *,volatile uint64_t *,size_t)\n"
            "{\n"
            "#ifdef __aarch64__\n"
            "    __asm__ volatile(\"dsb ishst\" ::: \"memory\");\n"
            "#else\n"
            "    __atomic_thread_fence(__ATOMIC_RELEASE);\n"
            "#endif\n"
            "    return 0;\n"
            "}",
            "#ifndef GPU_HOST_TEST\n"
            "extern \"C\" volatile uint32_t native_adreno_walk_coherent[3] __attribute__((weak_import));\n"
            "#endif\n"
            "/* Order table writes with dsb ishst; also clean to PoC when walk coherence is disabled or unproven. */\n"
            "int GpuSpace::tablePublish(void *,volatile uint64_t *cpu,size_t bytes)\n"
            "{\n"
            "#ifdef __aarch64__\n"
            "    __asm__ volatile(\"dsb ishst\" ::: \"memory\");\n"
            "#ifndef GPU_HOST_TEST\n"
            "    if(cpu && bytes && (!&native_adreno_walk_coherent || !__atomic_load_n(&native_adreno_walk_coherent[0],__ATOMIC_ACQUIRE))) {\n"
            "        uint64_t ctr=0;\n"
            "        __asm__ volatile(\"mrs %0, ctr_el0\" : \"=r\"(ctr));\n"
            "        const size_t line=size_t(4)<<((ctr>>16)&15);\n"
            "        const uintptr_t start=uintptr_t(cpu)&~(line-1);\n"
            "        const uintptr_t end=uintptr_t(cpu)+bytes;\n"
            "        for(uintptr_t at=start;at<end;at+=line)__asm__ volatile(\"dc cvac, %0\" :: \"r\"(at) : \"memory\");\n"
            "        __asm__ volatile(\"dsb sy\" ::: \"memory\");\n"
            "    }\n"
            "#else\n"
            "    (void)cpu; (void)bytes;\n"
            "#endif\n"
            "#else\n"
            "    (void)cpu; (void)bytes;\n"
            "    __atomic_thread_fence(__ATOMIC_RELEASE);\n"
            "#endif\n"
            "    return 0;\n"
            "}",
        ),
    ],
}


def apply_table(root: Path, table: dict[str, list[tuple[str, str]]]) -> int:
    modified = 0
    for rel, repls in table.items():
        path = root / rel
        if not path.is_file():
            raise FileNotFoundError(f"Missing expected TurnipMetal file: {path}")
        txt = path.read_text(encoding="utf-8")
        changed = False
        for old, new in repls:
            if new in txt:
                continue
            if old not in txt:
                raise AssertionError(f"{rel} missing patch anchor: {old[:120]!r}")
            txt = txt.replace(old, new, 1)
            changed = True
        if changed:
            path.write_text(txt, encoding="utf-8")
            modified += 1
            print(f"Patched {rel}")
    return modified


def patch_turnipmetal(root: Path, mode: str = "all") -> int:
    changed = 0
    if mode in ("all", "userspace"):
        changed += apply_table(root, USERSPACE_REPLS)
    if mode in ("all", "kernel"):
        changed += apply_table(root, KERNEL_REPLS)
    return changed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", type=Path, required=True, help="TurnipMetal checkout root")
    ap.add_argument("--mode", choices=("all", "userspace", "kernel"), default="all")
    args = ap.parse_args()
    n = patch_turnipmetal(args.dir.resolve(), args.mode)
    print(f"TurnipMetal A730/16K patch ({args.mode}) complete: {n} file(s) updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
