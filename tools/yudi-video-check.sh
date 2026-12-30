#!/bin/sh
# SPDX-License-Identifier: MIT
# Prepare on a Mac with Xcode, then run the copied script on the tablet.
set -eu
src=$(CDPATH= cd "$(dirname "$0")" && pwd -P)

sample_of() {
    case "$1" in
        *" sample="*) value=${1#*" sample="}; value=${value%% *} ;;
        *) return 1 ;;
    esac
    case "$value" in *[!a-f0-9]*) return 1 ;; esac
    [ "${#value}" -eq 16 ] || return 1
    printf '%s\n' "$value"
}

compile() {
    "${CC:-clang}" -arch arm64 -mmacosx-version-min=12.0 -fobjc-arc -O2 \
        -Wall -Wextra -Werror "$1" -framework Foundation -framework AVFoundation \
        -framework CoreMedia -framework CoreVideo -framework VideoToolbox -o "$2"
}

if [ "$#" -eq 2 ] && [ "$1" = --prepare ]; then
    out=$2
    case "$out" in /*) ;; *) out=$PWD/$out ;; esac
    mkdir -m 700 "$out"  # Refuse to mix results with a previous run.
    compile "$src/yudi-vt-decode.m" "$out/decode"
    compile "$src/yudi-vt-fixture.m" "$out/fixture"
    "$out/fixture" "$out/avc.mp4"
    sw=$("$out/decode" --software "$out/avc.mp4") || { printf '%s\n' "$sw" >&2; exit 1; }
    printf '%s\n' "$sw"
    sample_of "$sw" > "$out/reference.txt"
    cp "$src/yudi-video-check.sh" "$out/check.sh"
    printf 'Copy the entire directory to Yudi and run sh check.sh there.\n'
    exit 0
fi
if [ "$#" -ne 0 ] || [ ! -f "$src/reference.txt" ]; then
    printf 'Usage on build Mac: sh %s --prepare NEW_DIRECTORY\nUsage on Yudi: sh check.sh\n' "$0" >&2
    exit 2
fi

cd "$src"
echo "Close other players and browser video tabs. Counters are system-wide."
sysctl kern.yudi_video || { echo 'Missing Yudi video diagnostics. Boot the PR kernel first.' >&2; exit 1; }
IFS= read -r expected < reference.txt
hw=$(./decode avc.mp4) || { printf '%s\n' "$hw" >&2; sysctl kern.yudi_video >&2 || :; exit 1; }
printf '%s\n' "$hw"
sysctl kern.yudi_video
case "$hw" in *"iris_result=OK "*) ;; *) echo "Iris confirmation missing" >&2; exit 1 ;; esac
actual=$(sample_of "$hw")
if [ "$actual" != "$expected" ]; then
    printf 'FAIL: sampled pixels differ (software=%s Yudi=%s)\n' "$expected" "$actual" >&2
    exit 1
fi
echo 'PASS: 1800/1800 H.264 frames, Iris counters and sampled pixels match.'
