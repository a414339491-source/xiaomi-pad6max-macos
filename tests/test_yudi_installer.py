#!/usr/bin/env python3
"""Unit tests for the Xiaomi Pad 6 Max 14 (yudi) on-tablet Linux installer."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
INSTALLER = REPO / "installer"
if str(INSTALLER / "kernel") not in sys.path:
    sys.path.insert(0, str(INSTALLER / "kernel"))

import verify_yudi_installer_kernel as kverify


def _parse_workflow_steps(yaml_text: str) -> list[dict[str, str]]:
    """Minimal stdlib parser extracting step names and run: block scalars from a GitHub Actions workflow."""
    steps: list[dict[str, str]] = []
    lines = yaml_text.splitlines()
    i = 0
    current: dict[str, str] | None = None
    while i < len(lines):
        line = lines[i]
        m_step = re.match(r"^(\s*)-\s+name:\s*(.+?)\s*$", line)
        if m_step:
            current = {"name": m_step.group(2).strip().strip("'\""), "run": ""}
            steps.append(current)
            i += 1
            continue
        if current is not None:
            m_run = re.match(r"^(\s*)run:\s*([|>][-+]?)?\s*(.*)$", line)
            if m_run:
                key_indent = len(m_run.group(1))
                indicator = m_run.group(2)
                inline = m_run.group(3)
                if indicator:
                    block_lines: list[str] = []
                    i += 1
                    while i < len(lines):
                        nxt = lines[i]
                        if nxt.strip() == "":
                            block_lines.append("")
                            i += 1
                            continue
                        nxt_indent = len(nxt) - len(nxt.lstrip(" "))
                        if nxt_indent <= key_indent:
                            break
                        block_lines.append(nxt)
                        i += 1
                    current["run"] = "\n".join(block_lines)
                    continue
                else:
                    current["run"] = inline
        i += 1
    return steps


class TestYudiOnTabletInstaller(unittest.TestCase):
    def test_dts_hardware_bindings_match_yudi(self) -> None:
        dts = (INSTALLER / "kernel/sm8475-xiaomi-yudi.dts").read_text(encoding="utf-8")
        for token in (
            'compatible = "xiaomi,yudi", "qcom,sm8475"',
            "qcom,msm-id = <0x213 0x10000>",
            'compatible = "simple-framebuffer"',
            "width = <2880>",
            "height = <1800>",
            "stride = <(2880 * 4)>",
            "wlan-enable-gpios = <&tlmm 80 GPIO_ACTIVE_HIGH>",
            'compatible = "pci17cb,1103"',
            'compatible = "xiaomi,yudi-nt36532"',
            "interrupts = <21 IRQ_TYPE_EDGE_RISING>",
            "&ufs_mem_hc",
            "&usb_1_dwc3",
            "clk_ignore_unused pd_ignore_unused",
        ):
            self.assertIn(token, dts)

    def test_nt36532_driver_and_ui_2880x1800_invariants(self) -> None:
        drv = (INSTALLER / "kernel/yudi_nt36532.c").read_text(encoding="utf-8")
        self.assertIn("xiaomi,yudi-nt36532", drv)
        self.assertIn("novatek_nt36532_m80_fw_csot.bin", drv)
        self.assertIn("#define YUDI_SCREEN_W        2880u", drv)
        self.assertIn("#define YUDI_SCREEN_H        1800u", drv)
        self.assertIn("EVENT_FW_STATUS", drv)

        main_c = (INSTALLER / "ui/main.c").read_text(encoding="utf-8")
        self.assertIn("#define SCREEN_W 2880", main_c)
        self.assertIn("#define SCREEN_H 1800", main_c)
        ui_c = (INSTALLER / "ui/ui.c").read_text(encoding="utf-8")
        self.assertIn("#define PHYS_W 2880", ui_c)
        self.assertIn("#define PHYS_H 1800", ui_c)
        self.assertIn("小米平板 6 Max 14", ui_c)
        self.assertNotIn("erhai / yzddmr6", ui_c)

    def test_mkbootimg_v4_produces_exact_android_v4_header(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            k = p / "kernel"
            r = p / "ramdisk"
            o = p / "boot.img"
            k.write_bytes(b"K" * 5000)
            r.write_bytes(b"R" * 9000)
            subprocess.run(
                [sys.executable, str(INSTALLER / "backend/mkbootimg_v4.py"),
                 "--header_version", "4", "--kernel", str(k), "--ramdisk", str(r), "-o", str(o)],
                check=True,
            )
            raw = o.read_bytes()
            magic, ksz, rsz, osv, hsz = struct.unpack_from("<8s4I", raw, 0)
            hv = struct.unpack_from("<I", raw, 40)[0]
            sig_sz = struct.unpack_from("<I", raw, 1580)[0]
            self.assertEqual(magic, b"ANDROID!")
            self.assertEqual(ksz, 5000)
            self.assertEqual(rsz, 9000)
            self.assertEqual(osv, 0)
            self.assertEqual(hsz, 1584)
            self.assertEqual(hv, 4)
            self.assertEqual(sig_sz, 4096)
            self.assertEqual(raw[4096 : 4096 + 5000], b"K" * 5000)
            self.assertEqual(raw[4096 + 8192 : 4096 + 8192 + 9000], b"R" * 9000)

    def test_workflow_and_backend_syntax(self) -> None:
        wf = (REPO / ".github/workflows/build-yudi-installer.yml").read_text(encoding="utf-8")
        self.assertIn("ubuntu-24.04-arm", wf)
        self.assertIn("sm8475-xiaomi-yudi.dtb", wf)
        self.assertIn("yudi_nt36532", wf)
        self.assertIn("yudi-installer-ui", wf)
        self.assertIn("vroot_fast", wf)
        self.assertIn("UniXNU", wf)
        self.assertIn("qcom,sm8475-tlmm", wf)
        self.assertIn("PONGFAT1", wf)
        kcfg = (INSTALLER / "kernel/yudi_installer.config").read_text(encoding="utf-8")
        for sym in (
            "CONFIG_PINCTRL_SM8475=y",
            "CONFIG_PHY_QCOM_I2C_EUSB2_REPEATER=y",
            "CONFIG_PCI_PWRCTL_PWRSEQ=y",
            "CONFIG_USB_F_ACM=y",
            "CONFIG_FB_EFI=y",
        ):
            self.assertIn(sym, kcfg)
        for py in ("apple_aea.py", "yudi_setup.py", "yudi_assemble.py", "mkbootimg_v4.py", "yudi-net"):
            subprocess.run([sys.executable, "-m", "py_compile", str(INSTALLER / "backend" / py)], check=True)

    def test_vroot_fast_handles_linux_block_device_size(self):
        c_src = (INSTALLER / "vroot" / "vroot_fast_window.c").read_text(encoding="utf-8")
        self.assertIn("S_ISBLK(st.st_mode)", c_src)
        self.assertIn("BLKGETSIZE64", c_src)
        asm = (INSTALLER / "backend" / "yudi_assemble.py").read_text(encoding="utf-8")
        self.assertIn('"sbin/"', asm)

    def test_real_kernel_fragment_and_verifier_syntax(self) -> None:
        verifier = INSTALLER / "kernel/verify_yudi_installer_kernel.py"
        subprocess.run([sys.executable, "-m", "py_compile", str(verifier)], check=True)
        kverify.check_kconfig(INSTALLER / "kernel/yudi_installer.config", is_fragment=True)
        res = subprocess.run(
            [
                sys.executable,
                str(verifier),
                "check-kconfig",
                "--config",
                str(INSTALLER / "kernel/yudi_installer.config"),
                "--fragment",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("Kconfig gate PASS", res.stdout)

    def _build_valid_resolved_config(self) -> dict[str, str]:
        cfg = dict(kverify.REQUIRED_EXACT_KCONFIG)
        for sym, allowed in kverify.RESOLVED_ONLY_KCONFIG.items():
            cfg[sym] = allowed[0]
        for sym in kverify.FRAGMENT_EXPLICIT_UNSET:
            cfg[sym] = "n"
        return cfg

    @staticmethod
    def _render_kconfig(cfg: dict[str, str]) -> str:
        lines = []
        for sym, val in cfg.items():
            if val == "n":
                lines.append(f"# {sym} is not set")
            else:
                lines.append(f"{sym}={val}")
        return "\n".join(lines) + "\n"

    def test_kconfig_verifier_negative_cases(self) -> None:
        verifier = INSTALLER / "kernel/verify_yudi_installer_kernel.py"
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            base = self._build_valid_resolved_config()
            good_path = tdp / "good.config"
            good_path.write_text(self._render_kconfig(base), encoding="utf-8")
            kverify.check_kconfig(good_path, is_fragment=False)

            # 1. Missing required battery / glink / aux bridge symbols -> ValueError & non-zero CLI exit
            for missing_sym in (
                "CONFIG_QCOM_PMIC_GLINK",
                "CONFIG_BATTERY_QCOM_BATTMGR",
                "CONFIG_UCSI_PMIC_GLINK",
                "CONFIG_DRM_AUX_HPD_BRIDGE",
            ):
                bad = dict(base)
                del bad[missing_sym]
                p = tdp / f"missing_{missing_sym}.config"
                p.write_text(self._render_kconfig(bad), encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"Expected failure when {missing_sym} is missing"):
                    kverify.check_kconfig(p, is_fragment=False)
                cli = subprocess.run(
                    [sys.executable, str(verifier), "check-kconfig", "--config", str(p)],
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(cli.returncode, 0, msg=f"CLI must fail when {missing_sym} is missing")

            # 2. Built-in DRM or PMIC_GLINK rejected
            for sym in ("CONFIG_DRM", "CONFIG_QCOM_PMIC_GLINK"):
                bad = dict(base)
                bad[sym] = "y"
                p = tdp / f"builtin_{sym}.config"
                p.write_text(self._render_kconfig(bad), encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"Expected failure for {sym}=y"):
                    kverify.check_kconfig(p, is_fragment=False)

            # 3. /dev/fb0 takeover & missing FB_SIMPLE rejected
            for sym, val in (
                ("CONFIG_DRM_SIMPLEDRM", "y"),
                ("CONFIG_DRM_MSM", "m"),
                ("CONFIG_DRM_FBDEV_EMULATION", "y"),
                ("CONFIG_TYPEC_DP_ALTMODE", "m"),
            ):
                bad = dict(base)
                bad[sym] = val
                p = tdp / f"takeover_{sym}.config"
                p.write_text(self._render_kconfig(bad), encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"Expected failure for {sym}={val}"):
                    kverify.check_kconfig(p, is_fragment=False)

            no_fb = dict(base)
            del no_fb["CONFIG_FB_SIMPLE"]
            p_nofb = tdp / "missing_fb_simple.config"
            p_nofb.write_text(self._render_kconfig(no_fb), encoding="utf-8")
            with self.assertRaises(ValueError):
                kverify.check_kconfig(p_nofb, is_fragment=False)

            # 4. GPU & non-SoC-gated display bloat rejected
            for gpu_sym in (
                "CONFIG_DRM_NOUVEAU",
                "CONFIG_DRM_POWERVR",
                "CONFIG_DRM_PANFROST",
                "CONFIG_DRM_PANTHOR",
                "CONFIG_DRM_LIMA",
                "CONFIG_DRM_ETNAVIV",
                "CONFIG_DRM_HISI_KIRIN",
                "CONFIG_DRM_TIDSS",
            ):
                bad = dict(base)
                bad[gpu_sym] = "m"
                p = tdp / f"gpu_{gpu_sym}.config"
                p.write_text(self._render_kconfig(bad), encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"Expected failure for {gpu_sym}=m"):
                    kverify.check_kconfig(p, is_fragment=False)

            # 5. Promptless DRM_AUX_BRIDGE & DP-altmode mux/bridge symbols rejected
            for val in ("m", "y"):
                bad = dict(base)
                bad["CONFIG_DRM_AUX_BRIDGE"] = val
                p = tdp / f"aux_bridge_{val}.config"
                p.write_text(self._render_kconfig(bad), encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"Expected failure for CONFIG_DRM_AUX_BRIDGE={val}"):
                    kverify.check_kconfig(p, is_fragment=False)

            frag_txt = (INSTALLER / "kernel/yudi_installer.config").read_text(encoding="utf-8")
            for sym in (
                "CONFIG_DRM_DISPLAY_CONNECTOR",
                "CONFIG_PHY_QCOM_QMP_COMBO",
                "CONFIG_TYPEC_MUX_NB7VPQ904M",
                "CONFIG_TYPEC_MUX_PTN36502",
            ):
                for val in ("m", "y"):
                    bad = dict(base)
                    bad[sym] = val
                    p = tdp / f"modpost_{sym}_{val}.config"
                    p.write_text(self._render_kconfig(bad), encoding="utf-8")
                    with self.assertRaises(ValueError, msg=f"Expected failure for {sym}={val}"):
                        kverify.check_kconfig(p, is_fragment=False)
                omitted_frag = tdp / f"omitted_{sym}.config"
                omitted_lines = [ln for ln in frag_txt.splitlines() if sym not in ln]
                omitted_frag.write_text("\n".join(omitted_lines) + "\n", encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"Expected failure when {sym} is omitted from fragment"):
                    kverify.check_kconfig(omitted_frag, is_fragment=True)

            # 6. Duplicate fragment key rejected
            dup_frag = tdp / "dup_fragment.config"
            dup_frag.write_text("# CONFIG_DRM is not set\n" + frag_txt, encoding="utf-8")
            with self.assertRaises(ValueError):
                kverify.check_kconfig(dup_frag, is_fragment=True)

    @staticmethod
    def _write_exec_shim(path: Path, body: str) -> str:
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return str(path)

    def _create_staged_modules(self, root: Path, krel: str = "6.13.0-yudi") -> Path:
        kdir = root / "lib" / "modules" / krel / "kernel" / "drivers"
        kdir.mkdir(parents=True, exist_ok=True)
        for stem in kverify.REQUIRED_MODULE_STEMS:
            # Exercise compressed .ko.zst and hyphenated qrtr-mhi.ko.zst
            if stem == "qrtr_mhi":
                fname = "qrtr-mhi.ko.zst"
            elif stem in ("ath11k_pci", "qcom_battmgr"):
                fname = f"{stem}.ko.zst"
            else:
                fname = f"{stem}.ko"
            (kdir / fname).write_bytes(b"FAKEKO")
        return kdir

    def test_check_modules_positive_and_negative(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            mod_root = tdp / "modroot"
            kdir = self._create_staged_modules(mod_root)

            depmod_shim = self._write_exec_shim(tdp / "depmod", "exit 0\n")
            modprobe_ok = self._write_exec_shim(
                tdp / "modprobe_ok",
                """set -eu
CFG=""
ROOT=""
KREL=""
MOD=""
while [ $# -gt 0 ]; do
  case "$1" in
    -C) CFG="$2"; shift 2 ;;
    -d) ROOT="$2"; shift 2 ;;
    -S) KREL="$2"; shift 2 ;;
    --show-depends) shift ;;
    *) MOD="$1"; shift ;;
  esac
done
[ -n "$CFG" ] && [ -d "$CFG" ] && [ -z "$(ls -A "$CFG")" ]
NORM=$(printf '%s' "$MOD" | tr '-' '_')
FOUND=$(find "$ROOT/lib/modules/$KREL" -type f | while read -r f; do
  b=$(basename "$f")
  s=$(printf '%s' "$b" | sed -E 's/\\.ko(\\.(zst|xz|gz))?$//' | tr '-' '_')
  if [ "$s" = "$NORM" ]; then
    printf '%s\\n' "$f"
    break
  fi
done)
if [ -z "$FOUND" ]; then
  exit 1
fi
printf 'insmod %s\\n' "$FOUND"
""",
            )

            # Positive: compressed .ko.zst + hyphenated qrtr-mhi.ko.zst + empty -C dir
            krel = kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_ok)
            self.assertEqual(krel, "6.13.0-yudi")

            # Positive: kmod 3-field insmod line with trailing module options
            modprobe_opts = self._write_exec_shim(
                tdp / "modprobe_opts",
                f"""set -eu
CFG=""
ROOT=""
KREL=""
MOD=""
while [ $# -gt 0 ]; do
  case "$1" in
    -C) CFG="$2"; shift 2 ;;
    -d) ROOT="$2"; shift 2 ;;
    -S) KREL="$2"; shift 2 ;;
    --show-depends) shift ;;
    *) MOD="$1"; shift ;;
  esac
done
OUT=$("{modprobe_ok}" -C "$CFG" -d "$ROOT" -S "$KREL" --show-depends "$MOD")
if [ "$MOD" = "ath11k_pci" ]; then
  printf '%s frame_mode=2 \\n' "$OUT"
else
  printf '%s\\n' "$OUT"
fi
""",
            )
            self.assertEqual(
                kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_opts),
                "6.13.0-yudi",
            )

            # Negative: modprobe emits forbidden 'install' override alongside valid insmod
            modprobe_install_override = self._write_exec_shim(
                tdp / "modprobe_install_override",
                f"""set -eu
CFG=""
ROOT=""
KREL=""
MOD=""
while [ $# -gt 0 ]; do
  case "$1" in
    -C) CFG="$2"; shift 2 ;;
    -d) ROOT="$2"; shift 2 ;;
    -S) KREL="$2"; shift 2 ;;
    --show-depends) shift ;;
    *) MOD="$1"; shift ;;
  esac
done
OUT=$("{modprobe_ok}" -C "$CFG" -d "$ROOT" -S "$KREL" --show-depends "$MOD")
if [ "$MOD" = "pmic_glink" ]; then
  printf 'install /bin/true\\n'
fi
printf '%s\\n' "$OUT"
""",
            )
            with self.assertRaises(ValueError):
                kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_install_override)

            # Negative: missing required modules
            for missing_file in ("qcom_battmgr.ko.zst", "pmic_glink.ko", "apfs.ko"):
                target = kdir / missing_file
                data = target.read_bytes()
                target.unlink()
                try:
                    with self.assertRaises(ValueError, msg=f"Expected failure when {missing_file} is missing"):
                        kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_ok)
                finally:
                    target.write_bytes(data)

            # Negative: forbidden modules present on disk
            for bad_ko in (
                "msm.ko",
                "simpledrm.ko",
                "nouveau.ko",
                "kirin_drm.ko",
                "tidss.ko",
                "aux-bridge.ko",
                "display-connector.ko",
            ):
                bad_path = kdir / bad_ko
                bad_path.write_bytes(b"BAD")
                try:
                    with self.assertRaises(ValueError, msg=f"Expected failure when {bad_ko} is present") as ctx:
                        kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_ok)
                    self.assertIn("Forbidden kernel modules present", str(ctx.exception))
                finally:
                    bad_path.unlink()

            # Negative: depmod returns non-zero
            depmod_fail = self._write_exec_shim(tdp / "depmod_fail", "exit 1\n")
            with self.assertRaises(subprocess.CalledProcessError):
                kverify.check_modules(mod_root, depmod_bin=depmod_fail, modprobe_bin=modprobe_ok)

            # Negative: forbidden DRM/bridge/altmode module pulled transitively into closure
            for closure_bad in ("drm.ko", "aux-hpd-bridge.ko", "pmic_glink_altmode.ko"):
                closure_ko = kdir / closure_bad
                closure_ko.write_bytes(b"BADCLOSURE")
                modprobe_closure = self._write_exec_shim(
                    tdp / f"modprobe_closure_{closure_bad.replace('.', '_')}",
                    f"""set -eu
CFG=""
ROOT=""
KREL=""
MOD=""
while [ $# -gt 0 ]; do
  case "$1" in
    -C) CFG="$2"; shift 2 ;;
    -d) ROOT="$2"; shift 2 ;;
    -S) KREL="$2"; shift 2 ;;
    --show-depends) shift ;;
    *) MOD="$1"; shift ;;
  esac
done
if [ "$MOD" = "pmic_glink" ]; then
  printf 'insmod %s\\n' "{closure_ko}"
  printf 'insmod %s\\n' "{kdir / 'pmic_glink.ko'}"
  exit 0
fi
exec "{modprobe_ok}" -C "$CFG" -d "$ROOT" -S "$KREL" --show-depends "$MOD"
""",
                )
                try:
                    with self.assertRaises(
                        ValueError,
                        msg=f"Expected failure when pmic_glink closure pulls {closure_bad}",
                    ) as ctx:
                        kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_closure)
                    self.assertIn("pulled forbidden module", str(ctx.exception))
                finally:
                    closure_ko.unlink()

            # Negative: multi-krel directory
            extra_krel = mod_root / "lib" / "modules" / "6.13.1-other"
            extra_krel.mkdir()
            try:
                with self.assertRaises(ValueError):
                    kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_ok)
            finally:
                extra_krel.rmdir()

            # Negative: modprobe returns rc=1
            modprobe_fail = self._write_exec_shim(tdp / "modprobe_fail", "exit 1\n")
            with self.assertRaises(subprocess.CalledProcessError):
                kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_fail)

            # Negative: modprobe empty output
            modprobe_empty = self._write_exec_shim(tdp / "modprobe_empty", "exit 0\n")
            with self.assertRaises(ValueError):
                kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_empty)

            # Negative: modprobe builtin-only output
            modprobe_builtin = self._write_exec_shim(tdp / "modprobe_builtin", "echo 'builtin qcom_battmgr'\n")
            with self.assertRaises(ValueError):
                kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_builtin)

            # Negative: modprobe out-of-root insmod path
            outside_ko = tdp / "outside.ko"
            outside_ko.write_bytes(b"OUTSIDE")
            modprobe_outside = self._write_exec_shim(
                tdp / "modprobe_outside",
                f"echo 'insmod {outside_ko}'\n",
            )
            with self.assertRaises(ValueError):
                kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_outside)

            # Negative: symlink inside mod_root escaping outside mod_root
            escape_link = kdir / "escape.ko"
            escape_link.symlink_to(outside_ko)
            modprobe_symlink = self._write_exec_shim(
                tdp / "modprobe_symlink",
                f"echo 'insmod {escape_link}'\n",
            )
            try:
                with self.assertRaises(ValueError):
                    kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_symlink)
            finally:
                escape_link.unlink()

            # Negative: sibling path-prefix collision (modroot2/evil.ko vs modroot)
            sibling_dir = tdp / "modroot2"
            sibling_dir.mkdir()
            sibling_ko = sibling_dir / "evil.ko"
            sibling_ko.write_bytes(b"EVIL")
            modprobe_sibling = self._write_exec_shim(
                tdp / "modprobe_sibling",
                f"echo 'insmod {sibling_ko}'\n",
            )
            with self.assertRaises(ValueError):
                kverify.check_modules(mod_root, depmod_bin=depmod_shim, modprobe_bin=modprobe_sibling)

    def test_workflow_yaml_security_and_gate_ordering(self) -> None:
        wf_text = (REPO / ".github/workflows/build-yudi-installer.yml").read_text(encoding="utf-8")
        steps = _parse_workflow_steps(wf_text)
        self.assertGreaterEqual(len(steps), 8)

        # Invariant: ZERO ${{ expressions inside ANY step run: block
        for step in steps:
            self.assertNotIn(
                "${{",
                step["run"],
                msg=f"Forbidden GitHub expression '${{{{' found inside run: of step {step['name']!r}",
            )

        by_name = {s["name"]: s["run"] for s in steps}

        tools_run = by_name["Install native ARM64 kernel, UI, and initramfs build tools"]
        apt_lines = tools_run.splitlines()
        apt_start = next(
            idx for idx, ln in enumerate(apt_lines) if "apt-get install" in ln
        )
        apt_cmd_parts: list[str] = []
        for ln in apt_lines[apt_start:]:
            self.assertIsNone(
                re.search(r"\\\s+$", ln),
                msg=f"Trailing whitespace after backslash continuation: {ln!r}",
            )
            continued = ln.endswith("\\")
            apt_cmd_parts.append(ln[:-1] if continued else ln)
            if not continued:
                break
        apt_tokens = " ".join(apt_cmd_parts).split()
        install_idx = apt_tokens.index("install")
        apt_packages = {tok for tok in apt_tokens[install_idx + 1 :] if not tok.startswith("-")}
        required_apt = {
            "clang",
            "lld",
            "llvm",
            "cpio",
            "kmod",
            "zstd",
            "mtools",
            "device-tree-compiler",
            "ninja-build",
        }
        self.assertTrue(
            required_apt.issubset(apt_packages),
            msg=f"Missing required apt packages: {sorted(required_apt - apt_packages)}",
        )
        self.assertIn('command -v "$tool"', tools_run)
        tool_loop_match = re.search(r"for\s+tool\s+in\s+([^;]+);", tools_run)
        self.assertIsNotNone(tool_loop_match, msg="Missing tool presence check loop in Step 2")
        checked_tools = set(tool_loop_match.group(1).split())
        self.assertTrue(
            {"clang", "ld.lld", "llvm-objcopy"}.issubset(checked_tools),
            msg=f"Tool check loop missing required LLVM tools: {checked_tools}",
        )

        compile_run = by_name["Compile ARM64 Linux kernel, sm8475-xiaomi-yudi.dtb, ath11k_pci & yudi_nt36532 modules"]
        idx_olddef = compile_run.index("make ARCH=arm64 olddefconfig")
        idx_kcfg = compile_run.index("check-kconfig --config /tmp/linux/.config")
        idx_image = compile_run.index('make ARCH=arm64 -j"$(nproc)" Image')
        self.assertLess(idx_olddef, idx_kcfg)
        self.assertLess(idx_kcfg, idx_image)

        self.assertIn("INSTALL_MOD_PATH=/tmp/kernel-cache-stage/modules", compile_run)
        self.assertNotIn("INSTALL_MOD_PATH=/tmp/out/kernel-cache/modules", compile_run)
        idx_modcheck = compile_run.index("check-modules --mod-root /tmp/kernel-cache-stage/modules")
        idx_promote = compile_run.index("mv /tmp/kernel-cache-stage /tmp/out/kernel-cache")
        self.assertLess(idx_modcheck, idx_promote)

        stage_run = by_name["Stage kernel outputs from build or cache"]
        self.assertIn("check-modules --mod-root /tmp/out/modules", stage_run)

        initramfs_run = by_name["Assemble ARM64 initramfs & pack Android boot v2 yudi-installer.img"]
        self.assertIn("rm -rf /tmp/empty-modprobe.d && mkdir -p /tmp/empty-modprobe.d", initramfs_run)
        self.assertIn('["modprobe", "-C", "/tmp/empty-modprobe.d", "-d", str(root), "-S", krel, "--show-depends", mod]', initramfs_run)
        self.assertIn('["modprobe", "-C", "/tmp/empty-modprobe.d", "-d", str(root), "-S", krel, "--show-depends", mname]', initramfs_run)
        self.assertIn('modprobe -C /tmp/empty-modprobe.d -d "$ROOT" -S "$KREL" --show-depends pmic_glink', initramfs_run)
        self.assertNotIn('! find "$ROOT/lib/modules/$KREL"', initramfs_run)
        self.assertIn(
            'if find "$ROOT/lib/modules/$KREL" \\( -name "drm.ko*" -o -name "simpledrm.ko*" -o -name "ofdrm.ko*" -o -name "efidrm.ko*" -o -name "msm.ko*" \\) | grep -q .; then',
            initramfs_run,
        )
        self.assertIn("exit 1", initramfs_run)

    def test_start_stage_linux_ci_clang_lld_objcopy_fallback_path(self) -> None:
        clang_bin = shutil.which("clang")
        if not clang_bin:
            self.skipTest("host clang not available")
        probe = subprocess.run(
            [clang_bin, "--target=aarch64-none-elf", "-x", "c", "-c", "-", "-o", os.devnull],
            input="void _yudi_probe(void) {}\n",
            capture_output=True,
            text=True,
        )
        if probe.returncode != 0:
            self.skipTest(f"host clang lacks aarch64-none-elf target: {probe.stderr.strip()}")

        script = REPO / "scripts/build_yudi_start_stage.sh"
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            shim_bin = tdp / "bin"
            shim_bin.mkdir()

            lld_shim = shim_bin / "ld.lld"
            lld_shim.write_text(
                f"""#!{sys.executable} -B
import struct, sys
from pathlib import Path

args = sys.argv[1:]
out = None
objs = []
i = 0
while i < len(args):
    if args[i] == "-o" and i + 1 < len(args):
        out = Path(args[i + 1])
        i += 2
        continue
    if args[i].endswith(".o"):
        objs.append(Path(args[i]))
    i += 1

names = {{p.name for p in objs}}
if not {{"head.o", "start.o"}}.issubset(names):
    raise SystemExit(f"ld.lld shim missing expected objects: {{sorted(names)}}")
for obj in objs:
    data = obj.read_bytes()
    if len(data) < 64 or data[:4] != b"\\x7fELF":
        raise SystemExit(f"ld.lld shim expected ELF object: {{obj}}")
    e_machine = struct.unpack_from("<H", data, 18)[0]
    if e_machine != 183:
        raise SystemExit(f"ld.lld shim expected EM_AARCH64 (183), got {{e_machine}} for {{obj}}")
if out is None:
    raise SystemExit("ld.lld shim missing -o")
out.write_bytes(b"\\x7fELF" + b"\\x00" * 60)
""",
                encoding="utf-8",
            )
            lld_shim.chmod(lld_shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

            objcopy_shim = shim_bin / "llvm-objcopy"
            objcopy_shim.write_text(
                f"""#!{sys.executable} -B
import sys
from pathlib import Path

args = sys.argv[1:]
if "-O" not in args or args[args.index("-O") + 1] != "binary":
    raise SystemExit(f"llvm-objcopy shim expected '-O binary', got {{args}}")
out = Path(args[-1])
buf = bytearray(4096)
buf[56:60] = b"ARM\\x64"
out.write_bytes(bytes(buf))
""",
                encoding="utf-8",
            )
            objcopy_shim.chmod(objcopy_shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

            base_env = dict(os.environ)
            base_env["ZIG"] = "/nonexistent"
            base_env["CLANG"] = clang_bin
            base_env.pop("LLD", None)
            base_env.pop("OBJCOPY", None)
            base_env["PATH"] = f"{shim_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}"

            # 1. Positive: ZIG absent -> clang + ld.lld + llvm-objcopy fallback succeeds
            out_ok = tdp / "out_ok" / "start.bin"
            res_ok = subprocess.run(
                ["sh", str(script), str(out_ok)],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_ok.returncode, 0, msg=f"stderr={res_ok.stderr}\nstdout={res_ok.stdout}")
            self.assertIn(r"ARM\x64 magic verified", res_ok.stdout)
            self.assertTrue(out_ok.is_file())

            # 2. Negative (Run 53273935482 regression): llvm-objcopy absent -> exit 127 & no output
            objcopy_shim.unlink()
            neg_env = dict(base_env)
            neg_env["PATH"] = f"{shim_bin}:/usr/bin:/bin"
            if shutil.which("llvm-objcopy", path="/usr/bin:/bin"):
                neg_env["OBJCOPY"] = "/nonexistent"
            elif any(
                Path(p).is_file()
                for p in ("/opt/homebrew/opt/llvm/bin/llvm-objcopy", "/usr/local/opt/llvm/bin/llvm-objcopy")
            ):
                neg_env["OBJCOPY"] = "llvm-objcopy"
            out_neg = tdp / "out_neg" / "start.bin"
            res_neg = subprocess.run(
                ["sh", str(script), str(out_neg)],
                env=neg_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_neg.returncode, 127, msg=f"stderr={res_neg.stderr}\nstdout={res_neg.stdout}")
            self.assertIn("clang + ld.lld + llvm-objcopy", res_neg.stderr)
            self.assertFalse(out_neg.exists())


if __name__ == "__main__":
    unittest.main()
