"""Run with TURNIPMETAL_DIR pointing at the workflow's pinned TurnipMetal checkout."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import patch_turnipmetal_a730 as patcher


# Load the model's platform definitions first. Only GpuResidency.cpp should see
# the kernel cpuPageUp branch; the rest of the rig still uses GPU_HOST_TEST.
RESIDENCY = r"""
#include "GpuDevice.h"
#include <IOKit/IOLib.h>
#undef GPU_HOST_TEST
#include "GpuResidency.cpp"
"""

CASES = r"""
#include "GpuRig.h"
#include <cstdio>

static void checkSizes(Rig &rig) {
    Client client(rig);
    constexpr uint64_t cpu = TEST_CPU_PAGE;
    constexpr uint64_t gpu = GpuPageSize;
    constexpr uint64_t limit = GpuMemoryMaxBytes / cpu * cpu;
    for (uint64_t n : {uint64_t(1), gpu - 1, gpu, gpu + 1, 2*gpu, 3*gpu, 4*gpu - 1, 4*gpu, 4*gpu + 1}) {
        const auto normal = client.bo(n);
        CHECK(normal.bytes == ((n + cpu - 1) / cpu) * cpu);
        const auto sparse = client.bo(n, GpuBoSparse);
        CHECK(sparse.bytes == ((n + gpu - 1) / gpu) * gpu);
    }
    // Reserve virtual space only. Do not allocate a multi-GiB backing store.
    CHECK(client.bo(limit, GpuBoUnbacked | GpuBoNoCpu).bytes == limit);
    for (uint64_t n : {uint64_t(0), limit + 1, uint64_t(GpuMemoryMaxBytes) + 1, UINT64_MAX}) {
        GpuBoCreated out{};
        CHECK(client.create(&out, {0, n, GpuBoNew, GpuBoUnbacked | GpuBoNoCpu})
              == kIOReturnBadArgument);
        CHECK(!out.handle && !out.bytes && !out.iova && !out.cpu);
    }
}

int main() {
    {
        Rig rig;
        checkSizes(rig);
    }
    // Keep current() valid through Client cleanup and Rig's final call drain.
    // Join the host workers before clearing the rig's non-owning static pointer.
    HostShutdown();
    Rig::current() = nullptr;
    if (failures) return 1;
    std::printf("createBo: CPU page %llu, GPU page %llu OK\n",
                (unsigned long long)TEST_CPU_PAGE, (unsigned long long)GpuPageSize);
    return 0;
}
"""


class YudiBoPages(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("TURNIPMETAL_DIR"), "set TURNIPMETAL_DIR for TurnipMetal")
    def test_create_bo_page_sizes(self):
        ref = Path(os.environ["TURNIPMETAL_DIR"]).resolve()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kernel = root / "kernel"
            shutil.copyfile(ref / "gpu_abi.h", root / "gpu_abi.h")
            shutil.copytree(ref / "kernel", kernel)
            patcher.patch_turnipmetal(root, "kernel")
            host = ref / "tests/kernel"
            for name in ("IOKit/IOTypes.h", "IOKit/IOLib.h", "IOKit/IOBufferMemoryDescriptor.h",
                         "libkern/c++/OSObject.h"):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('#include "GpuHost.h"\n')
            (root / "mach").mkdir()
            (root / "mach/vm_param.h").write_text("#undef PAGE_SIZE\n#define PAGE_SIZE TEST_CPU_PAGE\n")
            (root / "residency.cpp").write_text(RESIDENCY)
            (root / "cases.cpp").write_text(CASES)
            smmu = kernel / "ArmSmmu4K"
            paged = root / "paged.o"
            subprocess.run(["clang", "-std=c11", "-O2", "-I", smmu, "-c",
                            smmu / "ArmSmmu4KPaged.c", "-o", paged], check=True)
            includes = [arg for path in (root, host / "fake", host, kernel, smmu, ref)
                        for arg in ("-I", path)]
            sources = [kernel / f"Gpu{name}.cpp" for name in
                       ("Device", "Memory", "Scheduler", "Space", "SurfaceCache")]
            # The two XNU page sizes accepted by the A730 GpuCpuPagesFit patch.
            for page in (4096, 16384):
                with self.subTest(cpu_page=page):
                    binary = root / f"bo-{page}"
                    subprocess.run([
                        "clang++", "-std=c++20", "-O2", "-DGPU_HOST_TEST=1",
                        f"-DTEST_CPU_PAGE={page}", *includes, *sources, host / "HostSched.cpp",
                        root / "residency.cpp", root / "cases.cpp", paged, "-pthread", "-o", binary,
                    ], check=True)
                    subprocess.run([binary], check=True, timeout=60)
