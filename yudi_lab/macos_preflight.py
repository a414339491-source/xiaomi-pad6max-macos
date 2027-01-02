"""macOS 27.3 (26C5035r) 11-gate preflight, config-merge, and red-line auditor.

Stdlib-only (Python 3.9+, includes a minimal TOML subset parser).
Enforces:
- 4-layer merge semantics (arch -> soc -> os -> device), catching intra-file
  duplicate keys and NATIVE_AES traps.
- All 11 CONFIG_XNU_* hard preflight gates.
- Component closure checks (catching soc include=[] override).
- Zero signature-relaxation / AMFI-bypass flags in kernel_args or defconfig.
"""
from __future__ import annotations

import ast
import re
from typing import Any, Dict, List, Optional, Tuple

HARD_GATES_11 = (
    "CONFIG_XNU_DT_PANIC_REGION",
    "CONFIG_XNU_SOURCE_STORAGE_TABLES",
    "CONFIG_XNU_SOURCE_STORAGE",
    "CONFIG_XNU_OWNER_ROOT_AUDIT",
    "CONFIG_XNU_OWNER_ROOT_TRUST",
    "CONFIG_XNU_NATIVE_RAM_BLOCK",
    "CONFIG_XNU_OWNER_CACHE_MOUNT",
    "CONFIG_XNU_OWNER_CACHE_STARTUP",
    "CONFIG_XNU_OWNER_BOOT_MANIFEST",
    "CONFIG_XNU_OWNER_UNION_SYSTEMOS",
    "CONFIG_XNU_EXTRA_LD_ARCHIVES",
)

FORBIDDEN_SIGNATURE_RELAX_TOKENS = (
    "cs_enforcement_disable",
    "amfi_get_out_of_my_way",
    "cs_library_val_enable=0",
    "allow_unauthenticated_root",
    "pong_allow_unauthenticated_root",
    "amfi_allow_any_signature",
)

ARCH_ARM64E_DEFAULT_CONFIG = {
    "CONFIG_XNU_ARM_DT_PLATFORM": "y",
    "CONFIG_XNU_ARMCPU": "y",
    "CONFIG_XNU_BUILD_ARCHIVES": "y",
    "CONFIG_XNU_NATIVE_ARCH_TIMER": "y",
}


def _strip_toml_comment(line: str) -> str:
    in_quote: Optional[str] = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote == '"':
            escaped = True
            continue
        if ch in ('"', "'"):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        elif ch == "#" and in_quote is None:
            return line[:idx]
    return line


def _parse_toml_value(raw: str) -> Any:
    val = raw.strip()
    if val == "true":
        return True
    if val == "false":
        return False
    if val.startswith('"') or val.startswith("'") or val.startswith("["):
        return ast.literal_eval(val)
    return int(val, 0)


def parse_toml_subset(text: str) -> Dict[str, Any]:
    """Parse a clean subset of TOML (tables, strings, ints, bools, multiline arrays)."""
    root: Dict[str, Any] = {}
    current = root
    lines = text.splitlines()
    idx = 0
    while idx < len(lines):
        cleaned = _strip_toml_comment(lines[idx]).strip()
        idx += 1
        if not cleaned:
            continue
        if cleaned.startswith("[") and cleaned.endswith("]"):
            section_name = cleaned[1:-1].strip()
            target = root
            for part in section_name.split("."):
                part = part.strip().strip('"').strip("'")
                if part not in target or not isinstance(target[part], dict):
                    target[part] = {}
                target = target[part]
            current = target
            continue
        if "=" not in cleaned:
            raise ValueError(f"invalid TOML line: {cleaned!r}")
        key, rhs = cleaned.split("=", 1)
        key = key.strip().strip('"').strip("'")
        rhs_buf = rhs.strip()
        if rhs_buf.startswith("[") and not rhs_buf.endswith("]"):
            while idx < len(lines):
                nxt = _strip_toml_comment(lines[idx]).strip()
                idx += 1
                if nxt:
                    rhs_buf += " " + nxt
                if rhs_buf.rstrip().endswith("]"):
                    break
        current[key] = _parse_toml_value(rhs_buf)
    return root


def parse_defconfig(text: str) -> Tuple[Dict[str, str], List[str]]:
    """Parse KEY=VALUE defconfig lines, reporting any intra-file duplicates."""
    values: Dict[str, str] = {}
    duplicates: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9_]+)\s*=\s*(.+)$", line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip().strip('"').strip("'")
        if key in values:
            duplicates.append(key)
        values[key] = val
    return values, duplicates


def merge_configs(layers: List[Tuple[str, Dict[str, str]]]) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
    """Merge ordered config layers (last-writer-wins), tracking sources and overrides."""
    merged: Dict[str, str] = {}
    sources: Dict[str, str] = {}
    overrides: List[Dict[str, Any]] = []
    for layer_name, kv in layers:
        for key, val in kv.items():
            if key in merged:
                overrides.append({
                    "key": key,
                    "from_layer": sources[key],
                    "from_value": merged[key],
                    "to_layer": layer_name,
                    "to_value": val,
                })
            merged[key] = val
            sources[key] = layer_name
    return merged, sources, overrides


def scan_signature_red_lines(text: str) -> List[str]:
    """Return any forbidden signature/AMFI-relaxation tokens found in non-comment lines."""
    hits: List[str] = []
    for raw_line in text.splitlines():
        stripped = _strip_toml_comment(raw_line).strip()
        if not stripped or stripped.startswith("#"):
            continue
        lower = stripped.lower()
        for token in FORBIDDEN_SIGNATURE_RELAX_TOKENS:
            if token in lower:
                hits.append(f"{token} in {stripped!r}")
    return hits


def audit_macos_board(
    board_toml_text: str,
    defconfig_text: str,
    extra_layers: Optional[List[Tuple[str, Dict[str, str]]]] = None,
) -> Dict[str, Any]:
    """Audit yudi macOS 27.3 (26C5035r) board TOML + defconfig against 11 gates & red lines."""
    board = parse_toml_subset(board_toml_text)
    device_cfg, intra_dups = parse_defconfig(defconfig_text)

    layers = list(extra_layers) if extra_layers is not None else [
        ("arch:arm64e", ARCH_ARM64E_DEFAULT_CONFIG),
        ("soc:sm8475", {"CONFIG_XNU_ARM_DT_PLATFORM": "y", "CONFIG_XNU_ARMCPU": "y", "CONFIG_XNU_NATIVE_ARCH_TIMER": "y"}),
        ("os:macos", {"CONFIG_XNU_CRYPTO_BOOTSTRAP": "prelinked", "CONFIG_XNU_KERNEL_CHAINED_FIXUPS": "y"}),
    ]
    layers.append(("device:defconfig", device_cfg))
    merged, sources, overrides = merge_configs(layers)

    red_line_hits = scan_signature_red_lines(board_toml_text) + scan_signature_red_lines(defconfig_text)

    gate_results: List[Dict[str, Any]] = []
    passed_gates = 0
    for gate in HARD_GATES_11:
        val = merged.get(gate)
        ok = val is not None and val not in ("", "n", "0")
        if ok:
            passed_gates += 1
        gate_results.append({
            "gate": gate,
            "status": "PASS" if ok else "FAIL/MISSING",
            "value": val if ok else "missing",
            "source": sources.get(gate, "none"),
        })

    errors: List[str] = []
    if red_line_hits:
        errors.extend([f"RED_LINE signature relaxation detected: {h}" for h in red_line_hits])
    if intra_dups:
        errors.append(f"intra-file duplicate defconfig keys: {intra_dups}")
    if merged.get("CONFIG_XNU_NATIVE_AES") in ("y", "1", "true"):
        errors.append("CONFIG_XNU_NATIVE_AES must NOT be enabled on arm64e macOS target")

    components = board.get("components", {}).get("include", [])
    if not components:
        errors.append("components.include is empty [] (soc override leaves empty closure)")

    dt_src = board.get("device_tree", {}).get("source", "")
    if not dt_src or "PENDING" in str(dt_src):
        errors.append(f"device_tree.source unresolved: {dt_src!r}")

    policy_mode = board.get("policy", {}).get("root_verification_mode")
    if policy_mode != "owner-signed-root-policies":
        errors.append(f"unexpected policy.root_verification_mode: {policy_mode!r}")

    no_eff = board.get("adt", {}).get("defaults", {}).get("u32", {}).get("no-effaceable-storage")
    if no_eff != 1:
        errors.append(f"adt.defaults.u32.no-effaceable-storage must be 1 (got {no_eff!r})")

    if passed_gates != len(HARD_GATES_11):
        first_fail = next(g["gate"] for g in gate_results if g["status"] != "PASS")
        errors.append(f"11-gate preflight {passed_gates}/{len(HARD_GATES_11)} (first failure: {first_fail})")

    return {
        "schema": "yudi-macos-preflight/1",
        "status": "PASS" if not errors else "FAIL",
        "os_profile": board.get("board", {}).get("os_profile", "missing"),
        "policy_mode": policy_mode or "missing",
        "red_line_clean": not red_line_hits,
        "red_line_hits": red_line_hits,
        "native_aes_safe": merged.get("CONFIG_XNU_NATIVE_AES") not in ("y", "1", "true"),
        "components_include": components,
        "gates_passed": passed_gates,
        "gates_total": len(HARD_GATES_11),
        "gates": gate_results,
        "effective_config_keys": len(merged),
        "cross_layer_overrides": overrides,
        "errors": errors,
    }
