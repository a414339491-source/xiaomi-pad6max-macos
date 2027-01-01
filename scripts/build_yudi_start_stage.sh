#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Builds freestanding ARM64 YudiStartStage (firmware/StartStage/prebuilt/start.bin).
# Uses local Zig 0.13.0 freestanding aarch64 toolchain when available, falling back to
# clang + ld.lld + llvm-objcopy on Linux ARM64 CI runners.
set -eu

repo_root=$(cd "$(dirname "$0")/.." && pwd)
scratch_root=$(dirname "$repo_root")
here="$repo_root/firmware/StartStage"
out="${1:-$here/prebuilt/start.bin}"
if [ "$#" -gt 0 ]; then
  shift
fi

resolve_bin() {
  for cand in "$@"; do
    if [ -z "$cand" ]; then
      continue
    fi
    case "$cand" in
      */*)
        if [ -x "$cand" ]; then
          printf '%s\n' "$cand"
          return 0
        fi
        ;;
      *)
        found=$(command -v "$cand" 2>/dev/null || true)
        if [ -n "$found" ] && [ -x "$found" ]; then
          printf '%s\n' "$found"
          return 0
        fi
        ;;
    esac
  done
  return 1
}

ZIG_BIN=""
if [ -n "${ZIG+x}" ]; then
  ZIG_BIN=$(resolve_bin "$ZIG" || true)
else
  ZIG_BIN=$(resolve_bin \
    "$scratch_root/tools/zig-macos-aarch64-0.13.0/zig" \
    "$scratch_root/tools/zig-macos-x86_64-0.13.0/zig" \
    zig || true)
fi

CLANG_BIN=""
LLD_BIN=""
OBJCOPY_BIN=""
if [ -z "$ZIG_BIN" ]; then
  if [ -n "${CLANG+x}" ]; then
    CLANG_BIN=$(resolve_bin "$CLANG" || true)
  else
    CLANG_BIN=$(resolve_bin \
      /opt/homebrew/opt/llvm/bin/clang \
      /usr/local/opt/llvm/bin/clang \
      clang || true)
  fi
  if [ -n "${LLD+x}" ]; then
    LLD_BIN=$(resolve_bin "$LLD" || true)
  else
    LLD_BIN=$(resolve_bin \
      ld.lld \
      /opt/homebrew/opt/lld/bin/ld.lld \
      /opt/homebrew/opt/llvm/bin/ld.lld \
      /usr/local/opt/lld/bin/ld.lld \
      /usr/local/opt/llvm/bin/ld.lld || true)
  fi
  if [ -n "${OBJCOPY+x}" ]; then
    OBJCOPY_BIN=$(resolve_bin "$OBJCOPY" || true)
  else
    OBJCOPY_BIN=$(resolve_bin \
      llvm-objcopy \
      /opt/homebrew/opt/llvm/bin/llvm-objcopy \
      /usr/local/opt/llvm/bin/llvm-objcopy || true)
  fi
  if [ -z "$CLANG_BIN" ] || [ -z "$LLD_BIN" ] || [ -z "$OBJCOPY_BIN" ]; then
    echo "ERROR: no freestanding aarch64 ELF toolchain found (need zig, or clang + ld.lld + llvm-objcopy)" >&2
    exit 127
  fi
fi

mkdir -p "$(dirname "$out")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

common_flags="-Os -ffreestanding -fPIE -fvisibility=hidden -fno-stack-protector -fno-asynchronous-unwind-tables -mgeneral-regs-only -mstrict-align -mbranch-protection=none -Wall -Wextra -Werror"

if [ -n "$ZIG_BIN" ]; then
  "$ZIG_BIN" cc -target aarch64-freestanding-none $common_flags -c "$here/head.S" -o "$work/head.o"
  "$ZIG_BIN" cc -target aarch64-freestanding-none $common_flags -std=gnu11 -I "$here/freestanding" "$@" -c "$here/start.c" -o "$work/start.o"
  "$ZIG_BIN" ld.lld -pie --no-dynamic-linker -z notext -z norelro -T "$here/stage.ld" "$work/head.o" "$work/start.o" -o "$work/stage.elf"
  "$ZIG_BIN" objcopy -O binary "$work/stage.elf" "$out"
else
  "$CLANG_BIN" --target=aarch64-none-elf $common_flags -c "$here/head.S" -o "$work/head.o"
  "$CLANG_BIN" --target=aarch64-none-elf $common_flags -std=gnu11 -I "$here/freestanding" "$@" -c "$here/start.c" -o "$work/start.o"
  "$LLD_BIN" -pie --no-dynamic-linker -z notext -z norelro -T "$here/stage.ld" "$work/head.o" "$work/start.o" -o "$work/stage.elf"
  "$OBJCOPY_BIN" -O binary "$work/stage.elf" "$out"
fi

# Verify ARM\x64 Image magic at +56 and 4 KiB page alignment
python3 - "$out" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
b = p.read_bytes()
if len(b) < 4096 or (len(b) % 4096) != 0:
    raise SystemExit(f"ERROR: {p} size {len(b)} is not a 4 KiB multiple")
if b[56:60] != b"ARM\x64":
    raise SystemExit(f"ERROR: {p} missing ARM\\x64 magic at +56 (got {b[56:60]!r})")
print(f"Built {p}: {len(b)} bytes (ARM\\x64 magic verified)")
PY
