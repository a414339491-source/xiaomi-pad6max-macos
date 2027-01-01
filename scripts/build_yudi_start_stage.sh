#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Builds freestanding ARM64 YudiStartStage (firmware/StartStage/prebuilt/start.bin).
# Uses local Zig 0.13.0 freestanding aarch64 toolchain when available, falling back to
# clang + ld.lld + llvm-objcopy on Linux ARM64 CI runners.
set -eu

repo_root=$(cd "$(dirname "$0")/.." && pwd)
here="$repo_root/firmware/StartStage"
out="${1:-$here/prebuilt/start.bin}"
if [ "$#" -gt 0 ]; then
  shift
fi

mkdir -p "$(dirname "$out")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

ZIG_DEFAULT="/Users/apple/.gemini/antigravity/scratch/tools/zig-macos-x86_64-0.13.0/zig"
ZIG_BIN="${ZIG:-}"
if [ -z "$ZIG_BIN" ]; then
  if [ -x "$ZIG_DEFAULT" ]; then
    ZIG_BIN="$ZIG_DEFAULT"
  elif command -v zig >/dev/null 2>&1; then
    ZIG_BIN=$(command -v zig)
  fi
fi

common_flags="-Os -ffreestanding -fPIE -fvisibility=hidden -fno-stack-protector -fno-asynchronous-unwind-tables -mgeneral-regs-only -mstrict-align -mbranch-protection=none -Wall -Wextra -Werror"

if [ -n "$ZIG_BIN" ]; then
  "$ZIG_BIN" cc -target aarch64-freestanding-none $common_flags -c "$here/head.S" -o "$work/head.o"
  "$ZIG_BIN" cc -target aarch64-freestanding-none $common_flags -std=gnu11 -I "$here/freestanding" "$@" -c "$here/start.c" -o "$work/start.o"
  "$ZIG_BIN" ld.lld -pie --no-dynamic-linker -z notext -z norelro -T "$here/stage.ld" "$work/head.o" "$work/start.o" -o "$work/stage.elf"
  "$ZIG_BIN" objcopy -O binary "$work/stage.elf" "$out"
else
  "${CLANG:-clang}" --target=aarch64-none-elf $common_flags -c "$here/head.S" -o "$work/head.o"
  "${CLANG:-clang}" --target=aarch64-none-elf $common_flags -std=gnu11 -I "$here/freestanding" "$@" -c "$here/start.c" -o "$work/start.o"
  "${LLD:-ld.lld}" -pie --no-dynamic-linker -z notext -z norelro -T "$here/stage.ld" "$work/head.o" "$work/start.o" -o "$work/stage.elf"
  "${OBJCOPY:-llvm-objcopy}" -O binary "$work/stage.elf" "$out"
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
