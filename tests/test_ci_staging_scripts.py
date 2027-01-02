"""Unit tests for shared CI staging & SM8475 patching scripts (DRY single source of truth)."""
from __future__ import annotations

import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


STAGE = _load("stage_yudi_device", ROOT / "scripts" / "stage_yudi_device.py")
PATCH = _load("patch_unixnu_sm8475", ROOT / "scripts" / "patch_unixnu_sm8475.py")


class TestPatchUnixnuSm8475(unittest.TestCase):
    def test_profile_toml_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            u = Path(td) / "UniXNU"
            prof = u / "profiles/os/macos-27.3-26C5035r/profile.toml"
            prof.parent.mkdir(parents=True)
            prof.write_text(
                'roots = ["com.apple.driver.AppleUSBDeviceMux", "com.apple.filesystems.lifs", "com.apple.driver.FairPlayIOKit"]\n',
                encoding="utf-8",
            )
            self.assertTrue(PATCH.patch_profile_toml(u))
            txt = prof.read_text(encoding="utf-8")
            self.assertIn("com.apple.driver.AppleUSBDeviceNCM", txt)
            self.assertIn("com.apple.filesystems.smbfs", txt)
            self.assertIn("com.apple.kec.Compression", txt)
            self.assertIn("com.apple.kext.triggers", txt)
            # Second run must be a strict no-op (idempotent)
            self.assertFalse(PATCH.patch_profile_toml(u))

    def test_post_fetch_patches_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            u = Path(td) / "UniXNU"
            (u / "drivers/ShengUfs").mkdir(parents=True)
            (u / "drivers/ShengUfs/NativeUfs.cpp").write_text(
                "smmuBypassStream (0x60, 0);\n"
                "(((smr ^ 0x60U) & 0x7fff) == 0);\n"
                "const unsigned groups = (idr0 & 255) > 128 ? 128 : (idr0 & 255);\n"
                "((smr ^ (0x1c00U + 2 * k)) & 0x7fff & ~mask);\n"
                "static uintptr_t gDpuLiveCb;\n"
                "  // Normal non-cacheable (attribute 0 = 0x44), not shareable, access flag, readable and writable at both privilege levels.\n"
                "  const uint64_t attrs = (1ULL << 10) | (1ULL << 6);\n"
                "  write32 (cb, 0x38, 0x44);                           // MAIR attribute 0: normal non-cacheable\n"
                "  const uint64_t attrs = (1ULL << 10) | (1ULL << 6);\n"
                "  for (unsigned i = 0; i < count; ++i) {}\n",
                encoding="utf-8",
            )
            (u / "drivers/ShengUfs/SmmuTakeover.h").write_text(
                "if (count > 128) count = 128;\np.bank = banks - 1 - bankFromTop;\n",
                encoding="utf-8",
            )
            (u / "drivers/Adreno740").mkdir(parents=True)
            (u / "drivers/Adreno740/NativeAdrenoA740HwInit.h").write_text(
                "{0x000b4,0x22022222}, {0x000c8,0x22222222}, {0x00260,0x00000222},\n",
                encoding="utf-8",
            )
            (u / "drivers/Adreno740/ShengGmu.c").write_text(
                '#include "ShengGmuSource.h"\n'
                "if(now-start>=10000)return ShengGmuTimeout;\n"
                "    r->phase=1;uint32_t value;\n"
                "    for(unsigned i=0;i<SHENG_GMU_RSC_SETUP_COUNT;++i) {\n"
                "    if(core_write(d,REG_GPU_GMU_CX_GMU_CX_FALNEXT_INTF,1,r) ||\n"
                "    r->phase=3;\n"
                "    r->phase=4;\n"
                "    for(unsigned i=0;i<4;++i)if(write32(d,ShengGmuGpu,(REG_GBIF_QSB_SIDE0+i)*4,0x71620,r)) {status=ShengGmuIoError;goto failed;}\n"
                "    if(core_write(d,REG_GMU_CM3_SYSRESET,0,r) || d->io.barrier(d->io.cookie)) {status=ShengGmuIoError;goto failed;}\n"
                "    r->firmware_ready_observed=1;\n"
                "    r->hfi_ready_observed=1;r->phase=7;return ShengGmuSuccess;\n",
                encoding="utf-8",
            )
            (u / "drivers/Adreno740/NativeAdrenoGmuContext.cpp").write_text(
                "        const ArmSmmu4KStream route{slot,sid};\n        status=smmu_.attach(&route,1);\n",
                encoding="utf-8",
            )
            (u / "drivers/Adreno740/NativeAdrenoGpuContext.cpp").write_text(
                "        const ArmSmmu4KStream routes[2]={{slots[0],sids[0]},{slots[1],sids[1]}};\n        status=smmu_.attach(routes,2);\n",
                encoding="utf-8",
            )
            (u / "patches/xnu-12377").mkdir(parents=True)
            (u / "patches/xnu-12377/native-4k-bootstrap-capacity.patch").write_text(
                "+#define BOOTSTRAP_TABLE_SIZE (ARM_PGBYTES * 16)\n", encoding="utf-8"
            )
            (u / "scripts").mkdir(parents=True)
            (u / "scripts/build-xnu-4k-baseline.sh").write_text(
                '  EXTRA_MAKE_ARGS+=("LD_KERNEL_ARCHIVES=$KERNEL_EXTRA_ARCHIVES")\n', encoding="utf-8"
            )

            PATCH.patch_native_ufs_and_smmu(u)
            PATCH.patch_adreno_and_gmu(u)
            PATCH.patch_bootstrap_and_sectalign(u)

            # Verify patched values
            self.assertIn("0xe0", (u / "drivers/ShengUfs/NativeUfs.cpp").read_text())
            self.assertIn("0x2800U", (u / "drivers/ShengUfs/NativeUfs.cpp").read_text())
            self.assertIn("count > 120", (u / "drivers/ShengUfs/SmmuTakeover.h").read_text())
            self.assertIn("0x02022222", (u / "drivers/Adreno740/NativeAdrenoA740HwInit.h").read_text())
            self.assertIn("[YUDI-GMU]", (u / "drivers/Adreno740/ShengGmu.c").read_text())
            self.assertIn("sid|0x400u", (u / "drivers/Adreno740/NativeAdrenoGmuContext.cpp").read_text())
            self.assertIn("ARM_PGBYTES * 32", (u / "patches/xnu-12377/native-4k-bootstrap-capacity.patch").read_text())
            self.assertIn("__copyio_vectors,0x8", (u / "scripts/build-xnu-4k-baseline.sh").read_text())

            # Double-apply must succeed cleanly (idempotent)
            PATCH.patch_native_ufs_and_smmu(u)
            PATCH.patch_adreno_and_gmu(u)
            PATCH.patch_bootstrap_and_sectalign(u)

    def test_stage_gpu_replacements_match_pinned_sheng_if_present(self) -> None:
        sheng = Path("/Users/apple/.gemini/antigravity/scratch/upstream/UniXNU-sheng")
        if not (sheng / ".git").exists():
            self.skipTest("local upstream/UniXNU-sheng checkout not present")
        import subprocess
        pin = "632d260efe314b07a481d260367b4d4984a2c4b2"
        gpb_src = subprocess.check_output(["git", "-C", str(sheng), "show", f"{pin}:package/GpuPowerBoard.h"], text=True)
        gpp_src = subprocess.check_output(["git", "-C", str(sheng), "show", f"{pin}:package/GpuPowerProbe.cpp"], text=True)
        with tempfile.TemporaryDirectory() as td:
            dev = Path(td) / "yudi-device"
            (dev / "package").mkdir(parents=True)
            (dev / "package/GpuPowerBoard.h").write_text(gpb_src, encoding="utf-8")
            (dev / "package/GpuPowerProbe.cpp").write_text(gpp_src, encoding="utf-8")
            STAGE.patch_gpu_sources(dev)
            gpp = (dev / "package/GpuPowerProbe.cpp").read_text(encoding="utf-8")
            self.assertIn('accelerator->setProperty("model", "Adreno 730")', gpp)
            self.assertIn('gpuNode->setName("sgx")', gpp)
            self.assertIn("0x07030002u", gpp)
            # Idempotent second pass
            STAGE.patch_gpu_sources(dev)

    def test_aks_two_stage_patch_idempotency_and_partial_tree_upgrade(self) -> None:
        import subprocess
        self.assertFalse((ROOT / "patches/applekeystore/01-pr10-macos27-keybag-passcode-classes.patch").exists())
        for name in (
            "02-keybag-offstack-slot-io.patch",
            "03-biometric-acm-match.patch",
            "04-bio-unlock-keybag.patch",
            "05-software-securetoken.patch",
        ):
            p = ROOT / "patches/applekeystore" / name
            self.assertTrue(p.is_file(), f"missing {p}")
            st = subprocess.run(["git", "apply", "--stat", str(p)], check=True, capture_output=True, text=True)
            self.assertTrue(st.stdout.strip(), f"empty diff stat for {name}")

        # Verify components.toml pinning + build-arm-driver.py -Wframe-larger-than=1024 guard + cache invalidation
        with tempfile.TemporaryDirectory() as td:
            u = Path(td) / "UniXNU"
            (u / "scripts").mkdir(parents=True)
            (u / "components.toml").write_text(
                '[[component]]\nid = "AppleKeyStoreState"\nrevision = "f08daaacce161c5eb462c5fc29fc3aded248e1a9"\n',
                encoding="utf-8",
            )
            (u / "scripts" / "build-arm-driver.py").write_text(
                "if component=='NativeOfflineGPU':\n    pass\n",
                encoding="utf-8",
            )
            aks = u / "drivers/AppleKeyStoreState"
            aks.mkdir(parents=True)
            (aks / "NativeKeyStoreKeybag.h").write_text(
                "class ScopedSlotImage {}; !isAllZero(bioMasterKey_, kKeyBytes)\n", encoding="utf-8"
            )
            (aks / "NativeKeyStoreKeybagFile.h").write_text(
                "IOMallocData(unixnu::aks_keybag::kSlotSize)\n", encoding="utf-8"
            )
            (aks / "NativeKeyStoreEvents.cpp").write_text(
                "kRefKeyWorkScratchBytes yudi_fp_consume_acm_match verifyPasswordCall native_aks_sync_passcode_from_securetoken\n",
                encoding="utf-8",
            )
            (aks / "NativeKeyStoreSecureToken.h").write_text("// ok\n", encoding="utf-8")

            arc_dir = u / "out/yudi/applekeystore"
            arc_dir.mkdir(parents=True)
            (arc_dir / "libAppleKeyStoreState.a").write_bytes(b"archive")
            probe_obj = u / "out/yudi/pkg/KeyStoreProbe.o"
            probe_obj.parent.mkdir(parents=True)
            probe_obj.write_bytes(b"obj")
            ev_obj = u / "out/yudi/pkg/NativeKeyStoreEvents.o"
            ev_obj.write_bytes(b"obj")
            tree_aks = u / "out/yudi/tree/drivers/AppleKeyStoreState"
            tree_aks.mkdir(parents=True)
            (tree_aks / "stale.cpp").write_text("old", encoding="utf-8")

            PATCH.patch_apple_keystore_pr10(u)
            self.assertIn(PATCH.AKS_PINNED_SHA, (u / "components.toml").read_text(encoding="utf-8"))
            self.assertIn("-Wframe-larger-than=1024", (u / "scripts" / "build-arm-driver.py").read_text(encoding="utf-8"))
            self.assertFalse(arc_dir.exists())
            self.assertFalse(probe_obj.exists())
            self.assertFalse(ev_obj.exists())
            self.assertFalse(tree_aks.exists())

            # Idempotent 2nd call: must NOT re-apply or delete freshly rebuilt objects
            probe_obj.write_bytes(b"fresh")
            PATCH.patch_apple_keystore_pr10(u)
            self.assertTrue(probe_obj.exists())


if __name__ == "__main__":
    unittest.main()
