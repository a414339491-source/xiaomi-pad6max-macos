#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Kconfig and staged kernel module verifier for Xiaomi Pad 6 Max 14 (yudi) installer."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

_RE_UNSET = re.compile(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$")
_RE_ASSIGN = re.compile(r"^(CONFIG_[A-Za-z0-9_]+)=(.+)$")
_RE_INSMOD = re.compile(r"^insmod\s+(.+?\.ko(?:\.(?:zst|xz|gz))?)(?:\s+.*)?$")
_KO_SUFFIXES = (".ko", ".ko.zst", ".ko.xz", ".ko.gz")

REQUIRED_EXACT_KCONFIG: dict[str, str] = {
    "CONFIG_DRM": "m",
    "CONFIG_QCOM_PMIC_GLINK": "m",
    "CONFIG_BATTERY_QCOM_BATTMGR": "m",
    "CONFIG_TYPEC": "y",
    "CONFIG_TYPEC_UCSI": "m",
    "CONFIG_UCSI_PMIC_GLINK": "m",
    "CONFIG_QCOM_Q6V5_PAS": "m",
    "CONFIG_QCOM_SYSMON": "m",
    "CONFIG_RPMSG_QCOM_GLINK_SMEM": "y",
    "CONFIG_ATH11K_PCI": "m",
    "CONFIG_QRTR_MHI": "m",
    "CONFIG_MHI_BUS_PCI_GENERIC": "m",
    "CONFIG_TOUCHSCREEN_YUDI_NT36532": "m",
    "CONFIG_FB": "y",
    "CONFIG_FB_SIMPLE": "y",
    "CONFIG_FB_EFI": "y",
    "CONFIG_FRAMEBUFFER_CONSOLE": "y",
}

RESOLVED_ONLY_KCONFIG: dict[str, tuple[str, ...]] = {
    "CONFIG_DRM_AUX_HPD_BRIDGE": ("m",),
    "CONFIG_AUXILIARY_BUS": ("y",),
    "CONFIG_QCOM_PDR_HELPERS": ("y", "m"),
    "CONFIG_PCI_PWRCTL_PWRSEQ": ("y", "m"),
}

FRAGMENT_EXPLICIT_UNSET: tuple[str, ...] = (
    # Display / fbdev takeover & DP-altmode
    "CONFIG_DRM_SIMPLEDRM",
    "CONFIG_DRM_OFDRM",
    "CONFIG_DRM_EFIDRM",
    "CONFIG_DRM_MSM",
    "CONFIG_DRM_FBDEV_EMULATION",
    "CONFIG_DRM_CLIENT_LOG",
    "CONFIG_TYPEC_DP_ALTMODE",
    # Non-SoC-gated arm64 defconfig GPU & display drivers
    "CONFIG_DRM_NOUVEAU",
    "CONFIG_DRM_ETNAVIV",
    "CONFIG_DRM_LIMA",
    "CONFIG_DRM_PANFROST",
    "CONFIG_DRM_PANTHOR",
    "CONFIG_DRM_POWERVR",
    "CONFIG_DRM_V3D",
    "CONFIG_DRM_HDLCD",
    "CONFIG_DRM_MALI_DISPLAY",
    "CONFIG_DRM_KOMEDA",
    "CONFIG_DRM_PL111",
    "CONFIG_DRM_HISI_HIBMC",
    "CONFIG_DRM_HISI_KIRIN",
    "CONFIG_DRM_MXSFB",
    "CONFIG_DRM_IMX_LCDIF",
    "CONFIG_DRM_TIDSS",
    # Non-SoC-gated arm64 defconfig I2C, panel, and bridge drivers
    "CONFIG_DRM_I2C_NXP_TDA998X",
    "CONFIG_DRM_PANEL_BOE_TV101WUM_NL6",
    "CONFIG_DRM_PANEL_LVDS",
    "CONFIG_DRM_PANEL_SIMPLE",
    "CONFIG_DRM_PANEL_EDP",
    "CONFIG_DRM_PANEL_ILITEK_ILI9882T",
    "CONFIG_DRM_PANEL_KHADAS_TS050",
    "CONFIG_DRM_PANEL_MANTIX_MLAF057WE51",
    "CONFIG_DRM_PANEL_NOVATEK_NT36672E",
    "CONFIG_DRM_PANEL_RAYDIUM_RM67191",
    "CONFIG_DRM_PANEL_SAMSUNG_ATNA33XC20",
    "CONFIG_DRM_PANEL_SITRONIX_ST7703",
    "CONFIG_DRM_PANEL_TRULY_NT35597_WQXGA",
    "CONFIG_DRM_PANEL_VISIONOX_VTDR6130",
    "CONFIG_DRM_ITE_IT6263",
    "CONFIG_DRM_LONTIUM_LT8912B",
    "CONFIG_DRM_LONTIUM_LT9611",
    "CONFIG_DRM_LONTIUM_LT9611UXC",
    "CONFIG_DRM_ITE_IT66121",
    "CONFIG_DRM_NWL_MIPI_DSI",
    "CONFIG_DRM_PARADE_PS8640",
    "CONFIG_DRM_SAMSUNG_DSIM",
    "CONFIG_DRM_SII902X",
    "CONFIG_DRM_SIMPLE_BRIDGE",
    "CONFIG_DRM_THINE_THC63LVD1024",
    "CONFIG_DRM_TOSHIBA_TC358767",
    "CONFIG_DRM_TOSHIBA_TC358768",
    "CONFIG_DRM_TI_TFP410",
    "CONFIG_DRM_TI_SN65DSI83",
    "CONFIG_DRM_TI_SN65DSI86",
    "CONFIG_DRM_ANALOGIX_ANX7625",
    "CONFIG_DRM_I2C_ADV7511",
    "CONFIG_DRM_CDNS_MHDP8546",
    "CONFIG_DRM_DW_HDMI_AHB_AUDIO",
    "CONFIG_DRM_DW_HDMI_CEC",
    "CONFIG_DRM_DISPLAY_CONNECTOR",
    # Type-C DP-altmode mux / combo PHY drivers that select promptless DRM_AUX_BRIDGE
    "CONFIG_PHY_QCOM_QMP_COMBO",
    "CONFIG_TYPEC_MUX_NB7VPQ904M",
    "CONFIG_TYPEC_MUX_PTN36502",
)

EXTRA_FORBIDDEN_ACTIVE: tuple[str, ...] = (
    "CONFIG_DRM_AMDGPU",
    "CONFIG_DRM_RADEON",
    "CONFIG_DRM_AUX_BRIDGE",
)

REQUIRED_MODULE_STEMS: tuple[str, ...] = (
    "ath11k_pci",
    "yudi_nt36532",
    "mhi_pci_generic",
    "qrtr_mhi",
    "apfs",
    "qcom_q6v5_pas",
    "qcom_sysmon",
    "pmic_glink",
    "pdr_interface",
    "qmi_helpers",
    "qcom_pdr_msg",
    "qcom_battmgr",
    "typec_ucsi",
    "ucsi_glink",
)

FORBIDDEN_MODULE_STEMS: tuple[str, ...] = (
    "simpledrm",
    "ofdrm",
    "efidrm",
    "msm",
    "nouveau",
    "panfrost",
    "panthor",
    "lima",
    "powervr",
    "etnaviv",
    "kirin_drm",
    "tidss",
    "aux_bridge",
    "display_connector",
)

FORBIDDEN_CLOSURE_STEMS: frozenset[str] = frozenset(FORBIDDEN_MODULE_STEMS) | {
    "drm",
    "pmic_glink_altmode",
    "aux_hpd_bridge",
    "drm_aux_hpd_bridge",
}

MODPROBE_CHECK_MODULES: tuple[str, ...] = (
    "ath11k_pci",
    "yudi_nt36532",
    "mhi_pci_generic",
    "qrtr-mhi",
    "apfs",
    "qcom_q6v5_pas",
    "qcom_sysmon",
    "pmic_glink",
    "qcom_battmgr",
    "ucsi_glink",
)


def parse_kconfig(text: str, *, reject_duplicates: bool = False) -> dict[str, str]:
    """Parse Kconfig text into {CONFIG_SYM: value} where 'is not set' maps to 'n'."""
    parsed: dict[str, str] = {}
    duplicates: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_unset = _RE_UNSET.match(line)
        if m_unset:
            sym, val = m_unset.group(1), "n"
        else:
            m_assign = _RE_ASSIGN.match(line)
            if not m_assign:
                continue
            sym, val = m_assign.group(1), m_assign.group(2).strip()
        if sym in parsed:
            duplicates.append(sym)
        parsed[sym] = val
    if reject_duplicates and duplicates:
        uniq = sorted(set(duplicates))
        raise ValueError(f"Duplicate Kconfig entries detected: {', '.join(uniq)}")
    return parsed


def check_kconfig(config_path: Path, *, is_fragment: bool = False) -> None:
    """Validate a yudi installer Kconfig fragment or resolved .config."""
    path = Path(config_path)
    cfg = parse_kconfig(path.read_text(encoding="utf-8"), reject_duplicates=is_fragment)
    errors: list[str] = []

    for sym, expected in REQUIRED_EXACT_KCONFIG.items():
        actual = cfg.get(sym)
        if actual != expected:
            errors.append(f"{sym}: expected {expected!r}, got {actual!r}")

    if not is_fragment:
        for sym, allowed in RESOLVED_ONLY_KCONFIG.items():
            actual = cfg.get(sym)
            if actual not in allowed:
                errors.append(f"{sym}: expected one of {allowed!r}, got {actual!r}")

    if is_fragment:
        for sym in FRAGMENT_EXPLICIT_UNSET:
            actual = cfg.get(sym)
            if actual != "n":
                errors.append(f"{sym}: fragment must explicitly unset ('n'), got {actual!r}")
        for sym in EXTRA_FORBIDDEN_ACTIVE:
            actual = cfg.get(sym)
            if actual is not None and actual != "n":
                errors.append(f"{sym}: forbidden active value {actual!r}")
    else:
        for sym in (*FRAGMENT_EXPLICIT_UNSET, *EXTRA_FORBIDDEN_ACTIVE):
            actual = cfg.get(sym)
            if actual is not None and actual != "n":
                errors.append(f"{sym}: forbidden active value {actual!r}")

    if errors:
        mode = "fragment" if is_fragment else "resolved .config"
        raise ValueError(f"Kconfig verification failed ({mode}: {path}):\n  - " + "\n  - ".join(errors))


def _module_stem(filename: str) -> str | None:
    for suffix in _KO_SUFFIXES:
        if filename.endswith(suffix):
            return filename[: -len(suffix)].replace("-", "_")
    return None


def check_modules(mod_root: Path, *, depmod_bin: str = "depmod", modprobe_bin: str = "modprobe") -> str:
    """Validate staged kernel modules and their depmod/modprobe dependency closure."""
    root = Path(mod_root)
    resolved_root = root.resolve()
    modules_parent = root / "lib" / "modules"
    if not modules_parent.is_dir():
        raise ValueError(f"Missing modules directory: {modules_parent}")

    krel_dirs = sorted(p for p in modules_parent.iterdir() if p.is_dir())
    if len(krel_dirs) != 1:
        names = [p.name for p in krel_dirs]
        raise ValueError(f"Expected exactly 1 kernel release directory under {modules_parent}, found {len(krel_dirs)}: {names}")
    krel = krel_dirs[0].name
    krel_dir = krel_dirs[0]

    present_stems: set[str] = set()
    for path in krel_dir.rglob("*"):
        if not path.is_file():
            continue
        stem = _module_stem(path.name)
        if stem is not None:
            present_stems.add(stem)

    missing = [stem for stem in REQUIRED_MODULE_STEMS if stem not in present_stems]
    if missing:
        raise ValueError(f"Missing required kernel modules under {krel_dir}: {', '.join(missing)}")

    forbidden = [stem for stem in FORBIDDEN_MODULE_STEMS if stem in present_stems]
    if forbidden:
        raise ValueError(f"Forbidden kernel modules present under {krel_dir}: {', '.join(forbidden)}")

    subprocess.run([depmod_bin, "-b", str(root), krel], check=True)

    with tempfile.TemporaryDirectory(prefix="yudi-empty-modprobe-") as empty_cfg_dir:
        for mod in MODPROBE_CHECK_MODULES:
            res = subprocess.run(
                [modprobe_bin, "-C", empty_cfg_dir, "-d", str(root), "-S", krel, "--show-depends", mod],
                check=True,
                capture_output=True,
                text=True,
            )
            insmod_paths: list[Path] = []
            for raw_line in res.stdout.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("install ") or line == "install":
                    raise ValueError(
                        f"modprobe --show-depends {mod!r} emitted forbidden 'install' override: {line!r}"
                    )
                if line.startswith("insmod "):
                    m_insmod = _RE_INSMOD.match(line)
                    if m_insmod:
                        insmod_paths.append(Path(m_insmod.group(1)))
                    else:
                        parts = line.split()
                        if len(parts) >= 2:
                            insmod_paths.append(Path(parts[1]))
            if not insmod_paths:
                raise ValueError(
                    f"modprobe --show-depends {mod!r} returned no 'insmod' entries (empty or builtin-only): {res.stdout!r}"
                )
            for mod_path in insmod_paths:
                resolved = mod_path.resolve()
                if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
                    raise ValueError(
                        f"modprobe --show-depends {mod!r} resolved module outside mod_root ({resolved_root}): {mod_path}"
                    )
                if not resolved.is_file():
                    raise ValueError(
                        f"modprobe --show-depends {mod!r} referenced non-existent file: {mod_path}"
                    )
                dep_stem = _module_stem(resolved.name)
                if dep_stem in FORBIDDEN_CLOSURE_STEMS:
                    raise ValueError(
                        f"modprobe --show-depends {mod!r} pulled forbidden module {dep_stem!r} into closure: {mod_path}"
                    )

    return krel


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Xiaomi Pad 6 Max 14 (yudi) installer kernel config and modules.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_kcfg = sub.add_parser("check-kconfig", help="Validate Kconfig fragment or resolved .config")
    p_kcfg.add_argument("--config", required=True, type=Path, help="Path to Kconfig file")
    p_kcfg.add_argument("--fragment", action="store_true", help="Treat input as a Kconfig fragment")

    p_mods = sub.add_parser("check-modules", help="Validate staged kernel modules and dependency closure")
    p_mods.add_argument("--mod-root", required=True, type=Path, help="Staging root containing lib/modules/<krel>")

    args = parser.parse_args(argv)
    try:
        if args.command == "check-kconfig":
            check_kconfig(args.config, is_fragment=args.fragment)
            mode = "fragment" if args.fragment else "resolved .config"
            print(f"Kconfig gate PASS ({mode}): {args.config}")
        elif args.command == "check-modules":
            krel = check_modules(args.mod_root)
            print(f"Modules gate PASS (krel={krel}, {len(MODPROBE_CHECK_MODULES)} closures verified): {args.mod_root}")
    except (ValueError, FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
