#!/bin/sh
# SPDX-License-Identifier: MIT
# Prepare on a Mac with Xcode and ffmpeg, then run the copied script on the tablet.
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

need_ffmpeg() {
    command -v ffmpeg >/dev/null 2>&1 || {
        echo "ffmpeg is required on the build Mac to generate HEVC/VP9/4K fixtures." >&2
        exit 1
    }
}

make_clip() {
    # $1 output, $2 encoder args..., after -- the lavfi size/rate/frames
    out=$1
    shift
    ffmpeg -hide_banner -loglevel error -y "$@" -an "$out"
}

prepare_one() {
    file=$1
    frames=$2
    fps=$3
    width=$4
    height=$5
    tenbit=
    case "$file" in *10-*) tenbit=--tenbit ;; esac
    sw=$("$out/decode" --software --frames "$frames" --fps "$fps" --width "$width" --height "$height" $tenbit "$out/$file") || {
        printf '%s\n' "$sw" >&2
        exit 1
    }
    printf '%s\n' "$sw"
    sample_of "$sw" > "$out/${file}.sample"
}

if [ "$#" -eq 2 ] && [ "$1" = --prepare ]; then
    out=$2
    case "$out" in /*) ;; *) out=$PWD/$out ;; esac
    mkdir -m 700 "$out"
    need_ffmpeg
    compile "$src/yudi-vt-decode.m" "$out/decode"
    if [ -f "$src/yudi-vt-encode.m" ]; then
        compile "$src/yudi-vt-encode.m" "$out/encode"
    fi

    make_clip "$out/avc-1080p30.mp4" -f lavfi -i "testsrc=size=1920x1080:rate=30" -frames:v 1800 \
        -c:v libx264 -pix_fmt yuv420p -bf 0 -g 30
    make_clip "$out/hevc-1080p30.mp4" -f lavfi -i "testsrc=size=1920x1080:rate=30" -frames:v 180 \
        -c:v libx265 -pix_fmt yuv420p -x265-params bframes=0:keyint=30
    make_clip "$out/hevc10-1080p30.mp4" -f lavfi -i "testsrc=size=1920x1080:rate=30" -frames:v 180 \
        -c:v libx265 -pix_fmt yuv420p10le -x265-params bframes=0:keyint=30:profile=main10
    make_clip "$out/vp9-1080p30.mp4" -f lavfi -i "testsrc=size=1920x1080:rate=30" -frames:v 180 \
        -c:v libvpx-vp9 -pix_fmt yuv420p -b:v 2M
    make_clip "$out/vp9-10-1080p30.mp4" -f lavfi -i "testsrc=size=1920x1080:rate=30" -frames:v 90 \
        -c:v libvpx-vp9 -pix_fmt yuv420p10le -b:v 2M
    make_clip "$out/avc-4k60.mp4" -f lavfi -i "testsrc=size=3840x2160:rate=60" -frames:v 120 \
        -c:v libx264 -pix_fmt yuv420p -bf 0 -g 60
    make_clip "$out/hevc-4k60.mp4" -f lavfi -i "testsrc=size=3840x2160:rate=60" -frames:v 120 \
        -c:v libx265 -pix_fmt yuv420p -x265-params bframes=0:keyint=60
    make_clip "$out/hevc10-4k60.mp4" -f lavfi -i "testsrc=size=3840x2160:rate=60" -frames:v 60 \
        -c:v libx265 -pix_fmt yuv420p10le -x265-params bframes=0:keyint=60:profile=main10
    make_clip "$out/vp9-4k60.mp4" -f lavfi -i "testsrc=size=3840x2160:rate=60" -frames:v 60 \
        -c:v libvpx-vp9 -pix_fmt yuv420p -b:v 8M
    make_clip "$out/vp9-10-4k60.mp4" -f lavfi -i "testsrc=size=3840x2160:rate=60" -frames:v 30 \
        -c:v libvpx-vp9 -pix_fmt yuv420p10le -b:v 8M

    prepare_one avc-1080p30.mp4 1800 30 1920 1080
    prepare_one hevc-1080p30.mp4 180 30 1920 1080
    prepare_one hevc10-1080p30.mp4 180 30 1920 1080
    prepare_one vp9-1080p30.mp4 180 30 1920 1080
    prepare_one vp9-10-1080p30.mp4 90 30 1920 1080
    prepare_one avc-4k60.mp4 120 60 3840 2160
    prepare_one hevc-4k60.mp4 120 60 3840 2160
    prepare_one hevc10-4k60.mp4 60 60 3840 2160
    prepare_one vp9-4k60.mp4 60 60 3840 2160
    prepare_one vp9-10-4k60.mp4 30 60 3840 2160

    cat > "$out/manifest.txt" << 'EOF'
avc-1080p30.mp4 1800 30 1920 1080
hevc-1080p30.mp4 180 30 1920 1080
hevc10-1080p30.mp4 180 30 1920 1080
vp9-1080p30.mp4 180 30 1920 1080
vp9-10-1080p30.mp4 90 30 1920 1080
avc-4k60.mp4 120 60 3840 2160
hevc-4k60.mp4 120 60 3840 2160
hevc10-4k60.mp4 60 60 3840 2160
vp9-4k60.mp4 60 60 3840 2160
vp9-10-4k60.mp4 30 60 3840 2160
EOF
    cp "$src/yudi-video-check.sh" "$out/check.sh"
    printf 'Copy the entire directory to Yudi and run sh check.sh there.\n'
    exit 0
fi
if [ "$#" -ne 0 ] || [ ! -f "$src/manifest.txt" ]; then
    printf 'Usage on build Mac: sh %s --prepare NEW_DIRECTORY\nUsage on Yudi: sh check.sh\n' "$0" >&2
    exit 2
fi

cd "$src"
echo "Close other players and browser video tabs. Counters are system-wide."
sysctl kern.yudi_video || { echo 'Missing Yudi video diagnostics. Boot the PR kernel first.' >&2; exit 1; }

fail=0
while read -r file frames fps width height; do
    [ -n "$file" ] || continue
    echo "=== $file ==="
    IFS= read -r expected < "${file}.sample"
    tenbit=
    case "$file" in *10-*) tenbit=--tenbit ;; esac
    hw=$(./decode --frames "$frames" --fps "$fps" --width "$width" --height "$height" $tenbit "$file") || {
        printf '%s\n' "$hw" >&2
        sysctl kern.yudi_video >&2 || :
        fail=1
        continue
    }
    printf '%s\n' "$hw"
    case "$hw" in *"iris_result=OK "*) ;; *) echo "Iris confirmation missing for $file" >&2; fail=1 ;; esac
    actual=$(sample_of "$hw")
    if [ "$actual" != "$expected" ]; then
        printf 'FAIL: sampled pixels differ for %s (software=%s Yudi=%s)\n' "$file" "$expected" "$actual" >&2
        fail=1
    fi
done < manifest.txt

if [ -x ./encode ]; then
    for enc_codec in h264 hevc; do
        echo "=== encode-$enc_codec-720p60 ==="
        enc_out=$(./encode --codec "$enc_codec" --width 1280 --height 720 --fps 60 --frames 60) || {
            printf '%s\n' "$enc_out" >&2
            sysctl kern.yudi_video >&2 || :
            fail=1
            continue
        }
        printf '%s\n' "$enc_out"
        case "$enc_out" in *"iris_result=OK"*) ;; *) echo "Iris encode confirmation missing for $enc_codec" >&2; fail=1 ;; esac
    done
fi

sysctl kern.yudi_video
if [ "$fail" -ne 0 ]; then
    echo 'FAIL: one or more H.264/HEVC/VP9 hardware checks failed.' >&2
    exit 1
fi
echo 'PASS: H.264, HEVC 8/10-bit and VP9 8/10-bit hardware decode, including 4K60, matched Iris counters and sampled pixels.'
