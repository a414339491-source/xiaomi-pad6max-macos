#!/usr/bin/env python3
"""Unit tests for the Xiaomi Pad 6 Max 14 (yudi) on-tablet Linux installer."""
from __future__ import annotations

import ast
import builtins
import hashlib
import os
import plistlib
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_yudi_setup_sysfs_eagain_fifo_end_to_end(self) -> None:
        setup_src = (INSTALLER / "backend/yudi_setup.py").read_text(encoding="utf-8")
        self.assertNotIn(".read_text(", setup_src)

        if str(INSTALLER / "backend") not in sys.path:
            sys.path.insert(0, str(INSTALLER / "backend"))
        import yudi_setup  # noqa: E402

        open_fds: list[int] = []
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            ps_dir = tdp / "power_supply"
            bat_dir = ps_dir / "qcom-battmgr-bat"
            usb_dir = ps_dir / "qcom-battmgr-usb"
            udc_dir = tdp / "udc"
            udc_dev = udc_dir / "a600000.usb"
            part_dir = tdp / "by-partlabel"
            for d in (bat_dir, usb_dir, udc_dev, part_dir):
                d.mkdir(parents=True)

            (bat_dir / "type").write_text("Battery\n", encoding="utf-8")
            (usb_dir / "type").write_text("USB\n", encoding="utf-8")

            fifo_paths = [
                bat_dir / "capacity",
                bat_dir / "status",
                usb_dir / "online",
                udc_dev / "state",
                tdp / "meminfo",
                tdp / "cmdline",
                tdp / "sda_size",
            ]
            try:
                for fp in fifo_paths:
                    os.mkfifo(fp)
                    open_fds.append(os.open(os.fspath(fp), os.O_RDWR | os.O_NONBLOCK))

                with mock.patch.object(
                    Path,
                    "read_text",
                    side_effect=AssertionError("Path.read_text must not be called in yudi_setup"),
                ):
                    batt = yudi_setup.read_battery_status(ps_dir=ps_dir, udc_dir=udc_dir)
                    self.assertEqual(batt, {"battery": None, "charging": False})

                    info = yudi_setup.read_device_info(
                        meminfo_path=tdp / "meminfo",
                        ps_dir=ps_dir,
                        part_dir=part_dir,
                        disk_path=tdp / "nonexistent_sda",
                        udc_dir=udc_dir,
                        cmdline_path=tdp / "cmdline",
                        sda_size_path=tdp / "sda_size",
                    )
                    self.assertIsNone(info["battery"])
                    self.assertFalse(info["charging"])

                    sent: list[dict] = []
                    with mock.patch.object(
                        yudi_setup,
                        "read_battery_status",
                        side_effect=lambda: yudi_setup._read_sysfs_text(bat_dir / "capacity")
                        and {"battery": 50, "charging": False}
                        or {"battery": None, "charging": False},
                    ):
                        app = yudi_setup.InstallerApp(info=info, spawn_ui=False, send_cb=sent.append)
                        app.start_initial_screen(async_scan=False)
                    self.assertEqual(len(sent), 1)
                    self.assertEqual(sent[0]["screen"], "welcome")
                    self.assertIsNone(sent[0]["device"]["battery"])

                    self.assertEqual(
                        yudi_setup.check_battery_gate({"battery": None, "charging": False}),
                        (True, ""),
                    )

                    # Multi-KiB /proc/cmdline (> 2 KiB) must not be truncated
                    long_cmdline = tdp / "long_cmdline"
                    long_cmdline.write_text(("pad_arg=12345678 " * 200) + "yudi.wish=update\n", encoding="utf-8")
                    self.assertGreater(long_cmdline.stat().st_size, 2048)
                    with mock.patch.dict(os.environ, {"INSTALLER_WISH": ""}):
                        self.assertEqual(yudi_setup.detect_installer_wish(long_cmdline), "update")
            finally:
                for fd in open_fds:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    def test_late_battery_refresh_race_free(self) -> None:
        if str(INSTALLER / "backend") not in sys.path:
            sys.path.insert(0, str(INSTALLER / "backend"))
        import yudi_setup  # noqa: E402

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            ps_dir = tdp / "power_supply"
            bat_dir = ps_dir / "qcom-battmgr-bat"
            udc_dir = tdp / "udc"
            bat_dir.mkdir(parents=True)
            udc_dir.mkdir(parents=True)
            (bat_dir / "type").write_text("Battery\n", encoding="utf-8")
            (bat_dir / "capacity").write_text("78\n", encoding="utf-8")
            (bat_dir / "status").write_text("Charging\n", encoding="utf-8")

            base_info = {
                "model": "Xiaomi Pad 6 Max 14 (yudi / SM8475)",
                "ram_gb": 12,
                "disk_gb": 256,
                "usable_gib": 220,
                "slot": "a",
                "layout": "android",
                "battery": None,
                "charging": False,
                "systems": ["android"],
                "installed": None,
                "boot_kind": "android",
                "default_system": "macos",
                "presets": [
                    {"id": "android", "android_gib": 140, "macos_gib": 80},
                    {"id": "balanced", "android_gib": 96, "macos_gib": 124},
                ],
                "wish": None,
                "foreign_parts": [],
                "coexist_plan": {"possible": False},
                "android_boot_source": "active_slot",
                "cross_slot_warning": None,
            }

            sent: list[dict] = []
            app = yudi_setup.InstallerApp(info=dict(base_info), spawn_ui=False, send_cb=sent.append)
            app.cur_screen = "welcome"
            ok = app._poll_late_battery(attempts=2, interval_s=0.0, ps_dir=ps_dir, udc_dir=udc_dir)
            self.assertTrue(ok)
            self.assertEqual(app.info["battery"], 78)
            self.assertTrue(app.info["charging"])
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["screen"], "welcome")
            self.assertEqual(sent[0]["device"]["battery"], 78)

            # User already navigated to layouts -> must NOT emit welcome or clobber cur_screen
            sent.clear()
            app.cur_screen = "layouts"
            ok_nav = app._poll_late_battery(attempts=2, interval_s=0.0, ps_dir=ps_dir, udc_dir=udc_dir)
            self.assertFalse(ok_nav)
            self.assertEqual(sent, [])
            self.assertEqual(app.cur_screen, "layouts")

            # Active transaction -> must NOT emit welcome
            sent.clear()
            app.cur_screen = "welcome"
            app._tx_active = True
            ok_tx = app._poll_late_battery(attempts=2, interval_s=0.0, ps_dir=ps_dir, udc_dir=udc_dir)
            self.assertFalse(ok_tx)
            self.assertEqual(sent, [])

    def test_handle_message_dispatch_intact_when_battery_none(self) -> None:
        if str(INSTALLER / "backend") not in sys.path:
            sys.path.insert(0, str(INSTALLER / "backend"))
        import yudi_setup  # noqa: E402

        base_info = {
            "model": "Xiaomi Pad 6 Max 14 (yudi / SM8475)",
            "ram_gb": 12,
            "disk_gb": 256,
            "usable_gib": 220,
            "slot": "a",
            "layout": "android",
            "battery": None,
            "charging": False,
            "systems": ["android"],
            "installed": None,
            "boot_kind": "android",
            "default_system": "macos",
            "presets": [
                {"id": "android", "android_gib": 140, "macos_gib": 80},
                {"id": "balanced", "android_gib": 96, "macos_gib": 124},
            ],
            "wish": None,
            "foreign_parts": [],
            "coexist_plan": {"possible": False},
            "android_boot_source": "active_slot",
            "cross_slot_warning": None,
        }

        sent: list[dict] = []
        spawned: list[str] = []

        class _FakeThread:
            def __init__(self, target=None, args=(), daemon=None, **kwargs):
                self._target = target
                self._args = args

            def start(self) -> None:
                name = getattr(self._target, "__name__", repr(self._target))
                spawned.append(name)

        app = yudi_setup.InstallerApp(info=dict(base_info), spawn_ui=False, send_cb=sent.append)
        with mock.patch.object(yudi_setup.threading, "Thread", _FakeThread), \
             mock.patch.object(yudi_setup, "read_battery_status", return_value={"battery": None, "charging": False}), \
             mock.patch.object(yudi_setup, "haptics_pulse", return_value=False):
            # 1. wifi_connect dispatches to run_connect_bg
            app.handle_message({"action": "wifi_connect", "ssid": "TestNet", "psk": "12345678"}, async_scan=True)
            self.assertEqual(spawned[-1], "run_connect_bg")

            # 2. confirm sets _tx_active and dispatches to run_transaction_bg
            app.handle_message({"action": "confirm"}, async_scan=True)
            self.assertTrue(app._tx_active)
            self.assertEqual(spawned[-1], "run_transaction_bg")

            # 3. change_network during check phase cancels tx and requests wifi
            app.handle_message({"action": "change_network"}, async_scan=True)
            self.assertTrue(app._want_wifi_after_cancel)
            self.assertTrue(app.cancel_evt.is_set())

            # 4. change_network when idle navigates to wifi
            app._tx_active = False
            sent.clear()
            app.handle_message({"action": "change_network"}, async_scan=True)
            self.assertEqual(sent[-1]["screen"], "wifi")

            # 5. back from confirm -> wifi -> layouts -> welcome
            app.cur_screen = "confirm"
            app.handle_message({"action": "back"}, async_scan=True)
            self.assertEqual(sent[-1]["screen"], "wifi")
            app.mode = "install"
            app.handle_message({"action": "back"}, async_scan=True)
            self.assertEqual(sent[-1]["screen"], "layouts")
            app.handle_message({"action": "back"}, async_scan=True)
            self.assertEqual(sent[-1]["screen"], "welcome")

            # 6. retry navigates to welcome
            sent.clear()
            app.cur_screen = "error"
            app.handle_message({"action": "retry"}, async_scan=True)
            self.assertEqual(sent[-1]["screen"], "welcome")

        self.assertNotIn("_late_batt", spawned)

    @staticmethod
    def _make_synthetic_macho(page_shift: int = 14) -> bytes:
        """Build a minimal valid 64-bit arm64 Mach-O with LC_CODE_SIGNATURE + CodeDirectory."""
        cd = bytearray(48)
        struct.pack_into(">II", cd, 0, 0xFADE0C02, len(cd))  # CSMAGIC_CODEDIRECTORY
        cd[37] = 2  # CS_HASHTYPE_SHA256
        cd[39] = page_shift  # 14 -> 16384, 12 -> 4096
        sb_len = 12 + 8 + len(cd)
        sb = bytearray(sb_len)
        struct.pack_into(">III", sb, 0, 0xFADE0CC0, sb_len, 1)  # CSMAGIC_EMBEDDED_SIGNATURE
        struct.pack_into(">II", sb, 12, 0, 20)  # CSSLOT_CODEDIRECTORY at offset 20
        sb[20:] = cd
        hdr = bytearray(64)
        hdr[:4] = b"\xcf\xfa\xed\xfe"  # MH_MAGIC_64
        struct.pack_into("<I", hdr, 16, 1)  # ncmds = 1
        struct.pack_into("<IIII", hdr, 32, 0x1D, 16, 64, len(sb))  # LC_CODE_SIGNATURE
        return bytes(hdr) + bytes(sb)

    def test_collect_userland_addon_entries_yudistats_launchagent(self) -> None:
        if str(INSTALLER / "backend") not in sys.path:
            sys.path.insert(0, str(INSTALLER / "backend"))
        import yudi_assemble  # noqa: E402

        macho_16k = self._make_synthetic_macho(page_shift=14)
        macho_4k = self._make_synthetic_macho(page_shift=12)
        expected_cdh = yudi_assemble.extract_macho_cdhash(macho_16k)
        self.assertIsNotNone(expected_cdh)
        self.assertEqual(len(expected_cdh), 20)

        # 1. Auto-generated LaunchAgent when YudiStats.app is staged without explicit plist
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            u_dir = tdp / "userland"
            app_bin = u_dir / "YudiStats.app/Contents/MacOS/YudiStats"
            app_plist = u_dir / "YudiStats.app/Contents/Info.plist"
            app_bin.parent.mkdir(parents=True)
            app_bin.write_bytes(macho_16k)
            app_bin.chmod(0o755)
            app_plist.write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.yudi.stats"}))

            entries, cdhashes = yudi_assemble.collect_userland_addon_entries(
                u_dir,
                include_modem_bt=False,
                release_version="v1.2.0",
                fw_dir=tdp / "empty_fw",
            )
            paths = [p for p, _, _ in entries]
            self.assertEqual(len(paths), len(set(paths)), msg=f"Duplicate paths in addon_entries: {paths}")
            by_path = {p: (mode, data) for p, mode, data in entries}
            self.assertIn("Applications/YudiStats.app/Contents/MacOS/YudiStats", by_path)
            self.assertIn("Applications/YudiStats.app/Contents/Info.plist", by_path)
            self.assertIn(expected_cdh, cdhashes)

            self.assertIn("Library/LaunchAgents/com.yudi.stats.plist", by_path)
            la_mode, la_bytes = by_path["Library/LaunchAgents/com.yudi.stats.plist"]
            self.assertEqual(la_mode, 0o644)
            la_obj = plistlib.loads(la_bytes)
            self.assertEqual(la_obj["Label"], "com.yudi.stats")
            self.assertEqual(
                la_obj["ProgramArguments"],
                ["/Applications/YudiStats.app/Contents/MacOS/YudiStats"],
            )
            self.assertIs(la_obj["RunAtLoad"], True)
            self.assertEqual(la_obj["LimitLoadToSessionType"], "Aqua")

            # 2. Explicit plist in u_dir is preserved without duplication
            explicit_plist = plistlib.dumps({"Label": "com.yudi.stats", "Custom": True})
            explicit_path = u_dir / "Library/LaunchAgents/com.yudi.stats.plist"
            explicit_path.parent.mkdir(parents=True)
            explicit_path.write_bytes(explicit_plist)
            entries2, _ = yudi_assemble.collect_userland_addon_entries(
                u_dir,
                include_modem_bt=False,
                release_version="v1.2.0",
                fw_dir=tdp / "empty_fw",
            )
            paths2 = [p for p, _, _ in entries2]
            self.assertEqual(paths2.count("Library/LaunchAgents/com.yudi.stats.plist"), 1)
            by_path2 = {p: data for p, _, data in entries2}
            self.assertEqual(by_path2["Library/LaunchAgents/com.yudi.stats.plist"], explicit_plist)

            # 3. 4K-signed YudiStats binary is rejected
            app_bin.write_bytes(macho_4k)
            with self.assertRaises(RuntimeError):
                yudi_assemble.collect_userland_addon_entries(
                    u_dir,
                    include_modem_bt=False,
                    release_version="v1.2.0",
                    fw_dir=tdp / "empty_fw",
                )

    @staticmethod
    def _find_undefined_names(source: str, filename: str = "<mem>") -> list[tuple[int, str]]:
        """Lexical AST scope analyzer detecting undefined names across module/function/class/comp scopes."""
        tree = ast.parse(source, filename=filename)
        future_annotations = any(
            isinstance(stmt, ast.ImportFrom)
            and stmt.module == "__future__"
            and any(alias.name == "annotations" for alias in stmt.names)
            for stmt in tree.body
        )

        def collect_target(node: ast.AST, out: set[str]) -> None:
            if isinstance(node, ast.Name):
                out.add(node.id)
            elif isinstance(node, (ast.Tuple, ast.List)):
                for elt in node.elts:
                    collect_target(elt, out)
            elif isinstance(node, ast.Starred):
                collect_target(node.value, out)

        def collect_walrus_in_expr(expr: ast.AST, out: set[str]) -> None:
            if isinstance(expr, (ast.Lambda,)):
                return
            if isinstance(expr, ast.NamedExpr) and isinstance(expr.target, ast.Name):
                out.add(expr.target.id)
            for child in ast.iter_child_nodes(expr):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    continue
                collect_walrus_in_expr(child, out)

        def collect_scope_bindings(stmts: list[ast.stmt]) -> set[str]:
            bound: set[str] = set()
            globals_or_nonlocals: set[str] = set()

            def walk_stmt(s: ast.stmt) -> None:
                if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    bound.add(s.name)
                    return
                if isinstance(s, ast.Import):
                    for alias in s.names:
                        bound.add(alias.asname or alias.name.split(".")[0])
                    return
                if isinstance(s, ast.ImportFrom):
                    for alias in s.names:
                        if alias.name != "*":
                            bound.add(alias.asname or alias.name)
                    return
                if isinstance(s, (ast.Global, ast.Nonlocal)):
                    globals_or_nonlocals.update(s.names)
                    return
                if isinstance(s, ast.Assign):
                    for tgt in s.targets:
                        collect_target(tgt, bound)
                    collect_walrus_in_expr(s.value, bound)
                    return
                if isinstance(s, ast.AnnAssign):
                    if isinstance(s.target, ast.Name) and (s.value is not None or s.simple):
                        bound.add(s.target.id)
                    if s.value is not None:
                        collect_walrus_in_expr(s.value, bound)
                    return
                if isinstance(s, ast.AugAssign):
                    collect_target(s.target, bound)
                    collect_walrus_in_expr(s.value, bound)
                    return
                if isinstance(s, (ast.For, ast.AsyncFor)):
                    collect_target(s.target, bound)
                    collect_walrus_in_expr(s.iter, bound)
                    for sub in (*s.body, *s.orelse):
                        walk_stmt(sub)
                    return
                if isinstance(s, (ast.With, ast.AsyncWith)):
                    for item in s.items:
                        collect_walrus_in_expr(item.context_expr, bound)
                        if item.optional_vars is not None:
                            collect_target(item.optional_vars, bound)
                    for sub in s.body:
                        walk_stmt(sub)
                    return
                if isinstance(s, ast.Try):
                    for sub in (*s.body, *s.orelse, *s.finalbody):
                        walk_stmt(sub)
                    for handler in s.handlers:
                        if handler.name:
                            bound.add(handler.name)
                        for sub in handler.body:
                            walk_stmt(sub)
                    return
                if isinstance(s, (ast.If, ast.While)):
                    collect_walrus_in_expr(s.test, bound)
                    for sub in (*s.body, *s.orelse):
                        walk_stmt(sub)
                    return
                if isinstance(s, ast.Delete):
                    for tgt in s.targets:
                        collect_target(tgt, bound)
                    return
                for child in ast.iter_child_nodes(s):
                    if isinstance(child, ast.expr):
                        collect_walrus_in_expr(child, bound)

            for stmt in stmts:
                walk_stmt(stmt)
            return bound - globals_or_nonlocals

        def arg_names(args: ast.arguments) -> set[str]:
            names: set[str] = set()
            for a in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                names.add(a.arg)
            if args.vararg is not None:
                names.add(args.vararg.arg)
            if args.kwarg is not None:
                names.add(args.kwarg.arg)
            return names

        builtin_names = set(dir(builtins)) | {
            "__file__",
            "__name__",
            "__doc__",
            "__package__",
            "__spec__",
            "__builtins__",
            "__annotations__",
        }
        env_stack: list[tuple[str, set[str]]] = [
            ("module", builtin_names | collect_scope_bindings(tree.body))
        ]
        undefined: list[tuple[int, str]] = []

        def is_defined(name: str) -> bool:
            # Innermost scope always visible (including class body to itself)
            if name in env_stack[-1][1]:
                return True
            # Outer scopes: skip class scopes (Python lexical scoping rule)
            for kind, names in reversed(env_stack[:-1]):
                if kind == "class":
                    continue
                if name in names:
                    return True
            return False

        def visit_args_outer(args: ast.arguments) -> None:
            for d in args.defaults:
                visit(d)
            for d in args.kw_defaults:
                if d is not None:
                    visit(d)
            if not future_annotations:
                for a in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                    if a.annotation is not None:
                        visit(a.annotation)
                if args.vararg is not None and args.vararg.annotation is not None:
                    visit(args.vararg.annotation)
                if args.kwarg is not None and args.kwarg.annotation is not None:
                    visit(args.kwarg.annotation)

        def visit_comp(node: ast.AST, generators: list[ast.comprehension], body_exprs: list[ast.expr]) -> None:
            visit(generators[0].iter)
            comp_locals: set[str] = set()
            env_stack.append(("comp", comp_locals))
            try:
                for idx, gen in enumerate(generators):
                    if idx > 0:
                        visit(gen.iter)
                    collect_target(gen.target, comp_locals)
                    for cond in gen.ifs:
                        visit(cond)
                for expr in body_exprs:
                    visit(expr)
            finally:
                env_stack.pop()

        def visit(node: ast.AST) -> None:
            if isinstance(node, ast.Name):
                if isinstance(node.ctx, ast.Load) and not is_defined(node.id):
                    undefined.append((node.lineno, node.id))
                return
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    visit(dec)
                visit_args_outer(node.args)
                if not future_annotations and node.returns is not None:
                    visit(node.returns)
                fn_locals = arg_names(node.args) | collect_scope_bindings(node.body)
                env_stack.append(("function", fn_locals))
                try:
                    for stmt in node.body:
                        visit(stmt)
                finally:
                    env_stack.pop()
                return
            if isinstance(node, ast.Lambda):
                visit_args_outer(node.args)
                env_stack.append(("function", arg_names(node.args)))
                try:
                    visit(node.body)
                finally:
                    env_stack.pop()
                return
            if isinstance(node, ast.ClassDef):
                for dec in node.decorator_list:
                    visit(dec)
                for base in node.bases:
                    visit(base)
                for kw in node.keywords:
                    visit(kw.value)
                env_stack.append(("class", collect_scope_bindings(node.body)))
                try:
                    for stmt in node.body:
                        visit(stmt)
                finally:
                    env_stack.pop()
                return
            if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
                visit_comp(node, node.generators, [node.elt])
                return
            if isinstance(node, ast.DictComp):
                visit_comp(node, node.generators, [node.key, node.value])
                return
            if isinstance(node, ast.AnnAssign):
                if not future_annotations and node.annotation is not None:
                    visit(node.annotation)
                if node.value is not None:
                    visit(node.value)
                if not isinstance(node.target, ast.Name):
                    visit(node.target)
                return
            if isinstance(node, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal)):
                return
            for child in ast.iter_child_nodes(node):
                visit(child)

        for stmt in tree.body:
            visit(stmt)
        return undefined

    def test_all_staged_installer_python_files_have_zero_undefined_names(self) -> None:
        # 1. Self-test the lexical AST scope analyzer on all 4 negative cases first
        undef1 = self._find_undefined_names("def f():\n    return plistlib.dumps({})\n")
        self.assertIn("plistlib", {n for _, n in undef1})

        undef2 = self._find_undefined_names(
            "def a():\n    import foo\n    return foo\ndef b():\n    return foo.bar()\n"
        )
        self.assertIn("foo", {n for _, n in undef2})

        undef3 = self._find_undefined_names("class C:\n    x = 1\n    def m(self):\n        return x\n")
        self.assertIn("x", {n for _, n in undef3})

        asm_src = (INSTALLER / "backend/yudi_assemble.py").read_text(encoding="utf-8")
        self.assertIn("import plistlib\n", asm_src)
        undef4 = self._find_undefined_names(asm_src.replace("import plistlib\n", "", 1), "yudi_assemble.py")
        self.assertIn("plistlib", {n for _, n in undef4})

        # 2. Scan ALL staged installer Python files
        staged_files: list[Path] = sorted((INSTALLER / "backend").glob("*.py"))
        staged_files.append(INSTALLER / "backend/yudi-net")
        staged_files.extend(sorted((INSTALLER / "backend/qca_bt_tools").glob("*.py")))
        staged_files.append(REPO / "tools/yudi-ota.py")
        for script_name in (
            "build_yudi_boot_image.py",
            "build_yudi_v15_addon.py",
            "yudi_hidpi.py",
            "patch_yudi_adt.py",
            "yudi_identity.py",
            "merge_addon_trustcache.py",
            "local_prelink_yudi.py",
            "pure_zstd.py",
            "yudi_start_image.py",
        ):
            staged_files.append(REPO / "scripts" / script_name)

        failures: list[str] = []
        for py_path in staged_files:
            self.assertTrue(py_path.is_file(), msg=f"Missing staged Python file: {py_path}")
            undef = self._find_undefined_names(py_path.read_text(encoding="utf-8"), str(py_path))
            if undef:
                rel = py_path.relative_to(REPO)
                failures.append(f"{rel}: {undef}")
        self.assertEqual(failures, [], msg="Undefined names found in staged installer Python files:\n" + "\n".join(failures))

    def test_init_adsp_split_mdt_and_workflow_pd_mapper_closure(self) -> None:
        init_path = INSTALLER / "backend/init"
        subprocess.run(["sh", "-n", str(init_path)], check=True)
        init_text = init_path.read_text(encoding="utf-8")

        idx_symlink = init_text.index('ln -sf adsp.mdt "$YUDI_FW_DST/adsp.mbn"')
        idx_qrtr_smd = init_text.index("modprobe qrtr-smd")
        idx_pd_mapper = init_text.index("modprobe qcom_pd_mapper")
        idx_q6v5_pas = init_text.index("modprobe qcom_q6v5_pas")
        self.assertLess(idx_symlink, idx_q6v5_pas)
        self.assertLess(idx_qrtr_smd, idx_q6v5_pas)
        self.assertLess(idx_pd_mapper, idx_q6v5_pas)

        # Execute ADSP symlink + offline remoteproc recovery logic under /bin/sh -eu
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            snippet = """set -eu
if [ ! -f "$YUDI_FW_DST/adsp.mbn" ] && [ -f "$YUDI_FW_DST/adsp.mdt" ]; then
    ln -sf adsp.mdt "$YUDI_FW_DST/adsp.mbn"
fi
for _rp in "$RP_ROOT"/remoteproc*; do
    [ -d "$_rp" ] || continue
    if [ "$(cat "$_rp/name" 2>/dev/null)" = "adsp" ] && [ "$(cat "$_rp/state" 2>/dev/null)" = "offline" ]; then
        if [ -f "$YUDI_FW_DST/adsp.mdt" ]; then
            echo "qcom/sm8475/Xiaomi/yudi/adsp.mdt" >"$_rp/firmware" 2>/dev/null || true
        fi
        echo start >"$_rp/state" 2>/dev/null || true
    fi
done
"""
            # (a) Split adsp.mdt without adsp.mbn + offline adsp remoteproc0
            fw_a = tdp / "fw_a"
            rp_a = tdp / "rp_a"
            (fw_a).mkdir()
            (rp_a / "remoteproc0").mkdir(parents=True)
            (fw_a / "adsp.mdt").write_bytes(b"ELF_MDT")
            (rp_a / "remoteproc0/name").write_text("adsp\n", encoding="utf-8")
            (rp_a / "remoteproc0/state").write_text("offline\n", encoding="utf-8")
            (rp_a / "remoteproc0/firmware").write_text("qcom/sm8475/Xiaomi/yudi/adsp.mbn\n", encoding="utf-8")
            subprocess.run(
                ["/bin/sh", "-eu", "-c", snippet],
                env={**os.environ, "YUDI_FW_DST": str(fw_a), "RP_ROOT": str(rp_a)},
                check=True,
            )
            self.assertTrue((fw_a / "adsp.mbn").is_symlink())
            self.assertEqual(os.readlink(fw_a / "adsp.mbn"), "adsp.mdt")
            self.assertEqual(
                (rp_a / "remoteproc0/firmware").read_text(encoding="utf-8").strip(),
                "qcom/sm8475/Xiaomi/yudi/adsp.mdt",
            )
            self.assertEqual((rp_a / "remoteproc0/state").read_text(encoding="utf-8").strip(), "start")

            # (b) Real adsp.mbn + already-running adsp remoteproc0 + offline non-adsp remoteproc1 -> untouched
            fw_b = tdp / "fw_b"
            rp_b = tdp / "rp_b"
            fw_b.mkdir()
            (rp_b / "remoteproc0").mkdir(parents=True)
            (rp_b / "remoteproc1").mkdir(parents=True)
            (fw_b / "adsp.mbn").write_bytes(b"REAL_MBN")
            (fw_b / "adsp.mdt").write_bytes(b"ELF_MDT")
            (rp_b / "remoteproc0/name").write_text("adsp\n", encoding="utf-8")
            (rp_b / "remoteproc0/state").write_text("running\n", encoding="utf-8")
            (rp_b / "remoteproc0/firmware").write_text("orig.mbn\n", encoding="utf-8")
            (rp_b / "remoteproc1/name").write_text("cdsp\n", encoding="utf-8")
            (rp_b / "remoteproc1/state").write_text("offline\n", encoding="utf-8")
            (rp_b / "remoteproc1/firmware").write_text("cdsp.mbn\n", encoding="utf-8")
            subprocess.run(
                ["/bin/sh", "-eu", "-c", snippet],
                env={**os.environ, "YUDI_FW_DST": str(fw_b), "RP_ROOT": str(rp_b)},
                check=True,
            )
            self.assertFalse((fw_b / "adsp.mbn").is_symlink())
            self.assertEqual((fw_b / "adsp.mbn").read_bytes(), b"REAL_MBN")
            self.assertEqual((rp_b / "remoteproc0/state").read_text(encoding="utf-8").strip(), "running")
            self.assertEqual((rp_b / "remoteproc0/firmware").read_text(encoding="utf-8").strip(), "orig.mbn")
            self.assertEqual((rp_b / "remoteproc1/state").read_text(encoding="utf-8").strip(), "offline")
            self.assertEqual((rp_b / "remoteproc1/firmware").read_text(encoding="utf-8").strip(), "cdsp.mbn")

        # Workflow closure & staging checks for qrtr-smd + qcom_pd_mapper
        wf_text = (REPO / ".github/workflows/build-yudi-installer.yml").read_text(encoding="utf-8")
        by_name = {s["name"]: s["run"] for s in _parse_workflow_steps(wf_text)}
        stage_run = by_name["Stage kernel outputs from build or cache"]
        self.assertIn("qcom_pd_mapper.ko*", stage_run)
        self.assertIn("qrtr-smd.ko*", stage_run)

        initramfs_run = by_name["Assemble ARM64 initramfs & pack Android boot v2 yudi-installer.img"]
        self.assertIn('"qrtr-smd"', initramfs_run)
        self.assertIn('"qcom_pd_mapper"', initramfs_run)
        self.assertIn('modprobe -C /tmp/empty-modprobe.d -d "$ROOT" -S "$KREL" --show-depends qrtr-smd', initramfs_run)
        self.assertIn('modprobe -C /tmp/empty-modprobe.d -d "$ROOT" -S "$KREL" --show-depends qcom_pd_mapper', initramfs_run)


if __name__ == "__main__":
    unittest.main()
