#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Boot-time NativeMetal / Turnip shader cache, Desktop UI & Face ID CoreML pre-warmer
# + low-latency network tuner for Xiaomi Pad 6 Max 14 (yudi, SM8475 / Adreno 730v3).
set -eu

# Exit instantaneously on shutdown/reboot so launchd never waits on prewarm.
trap 'exit 0' TERM INT HUP

# 1. Consolidated boot one-shots + low-latency Wi-Fi / TCP tuning
#    Replaces legacy com.yudi.tuning, com.yudi.tcpkeepalive, com.yudi.sshd-autostart ("bash"),
#    and org.unixnu.yudi-display-p3 ("sh") daemons with a single clean yudi-init entry.
/bin/launchctl enable system/com.openssh.sshd >/dev/null 2>&1 || true

# One-time Display P3 color profile upgrade for fresh installs (preserves user overrides)
P3="/System/Library/ColorSync/Profiles/Display P3.icc"
if [ -f "$P3" ]; then
  for icc in /Library/ColorSync/Profiles/Displays/*.icc; do
    [ -f "$icc" ] || continue
    if [ ! -f "${icc}.srgb.bak" ]; then
      /bin/cp -n "$icc" "${icc}.srgb.bak" 2>/dev/null || true
      /bin/cp -f "$P3" "$icc" 2>/dev/null || true
      /bin/chmod 0644 "$icc" 2>/dev/null || true
    fi
  done
fi

# Clean stale non-a00e DisplayProductID-* siblings and sync canonical 5-tier HiDPI override
HIDPI_DIR="/Library/Displays/Contents/Resources/Overrides/DisplayVendorID-610"
HIDPI_SRC="/private/var/ngpu/Library/Displays/Contents/Resources/Overrides/DisplayVendorID-610/DisplayProductID-a00e"
HIDPI_DST="${HIDPI_DIR}/DisplayProductID-a00e"
if [ -d "$HIDPI_DIR" ]; then
  for f in "${HIDPI_DIR}"/DisplayProductID-*; do
    [ -e "$f" ] || [ -L "$f" ] || continue
    [ "${f##*/}" = "DisplayProductID-a00e" ] && continue
    /bin/rm -f "$f" 2>/dev/null || true
  done
fi
if [ -f "$HIDPI_SRC" ]; then
  /bin/mkdir -p "$HIDPI_DIR" 2>/dev/null || true
  if [ ! -f "$HIDPI_DST" ] || ! /usr/bin/cmp -s "$HIDPI_SRC" "$HIDPI_DST"; then
    /bin/cp -f "$HIDPI_SRC" "$HIDPI_DST" 2>/dev/null || true
    /bin/chmod 0644 "$HIDPI_DST" 2>/dev/null || true
  fi
fi

# Seed SLPI /Users/yudi/.yudi-sensors/ registry configs from addon firmware if missing
SENSORS_SRC="/private/var/ngpu/firmware/sensors"
SENSORS_DST="/Users/yudi/.yudi-sensors"
if [ -f "${SENSORS_SRC}/sns_reg_config" ] && [ ! -f "${SENSORS_DST}/sns_reg_config" ]; then
  /bin/mkdir -p "$SENSORS_DST" 2>/dev/null || true
  /bin/cp -R "${SENSORS_SRC}/." "${SENSORS_DST}/" 2>/dev/null || true
  /usr/sbin/chown -R 501:20 "$SENSORS_DST" 2>/dev/null || true
fi

/usr/sbin/sysctl -w \
  net.inet.tcp.sendspace=2097152 \
  net.inet.tcp.recvspace=524288 \
  net.inet.tcp.delayed_ack=0 \
  net.inet.tcp.log.enable=0 \
  net.inet.tcp.always_keepalive=1 \
  net.inet.tcp.keepidle=30000 \
  net.inet.tcp.keepintvl=10000 \
  net.inet.tcp.keepcnt=3 >/dev/null 2>&1 || true

# 2. Warm persistent NativeAdrenoMetalV2 / ir3 shader caches into APFS UBC
#    so first cold app launches after boot hit 100% RAM cache (< 1s open).
warm_dir() {
  dir="$1"
  [ -d "$dir" ] || return 0
  find "$dir" -maxdepth 3 -type f -size -16M -exec cat {} + >/dev/null 2>&1 || true
}

warm_file() {
  [ -f "$1" ] || return 0
  cat "$1" >/dev/null 2>&1 || true
}

(
  warm_dir /private/var/tmp/NativeAdrenoMetal.cache
  warm_dir /Library/GPUBundles/NativeAdrenoMetal.cache
  for cdir in /private/var/folders/*/*/C/NativeAdrenoMetalV2-*; do
    warm_dir "$cdir"
  done
) &

# 3. Pre-warm Dock, Finder, ControlCenter, NotificationCenter, SystemUIServer & WallpaperAgent
#    binaries in parallel into APFS UBC (992 MB/s UFS) during lock screen for instant desktop reveal.
(
  warm_file /System/Library/CoreServices/Dock.app/Contents/MacOS/Dock
  warm_file /System/Library/CoreServices/Finder.app/Contents/MacOS/Finder
  warm_file /System/Library/CoreServices/ControlCenter.app/Contents/MacOS/ControlCenter
  warm_file /System/Library/CoreServices/NotificationCenter.app/Contents/MacOS/NotificationCenter
  warm_file /System/Library/CoreServices/SystemUIServer.app/Contents/MacOS/SystemUIServer
  warm_file /System/Library/CoreServices/WallpaperAgent.app/Contents/MacOS/WallpaperAgent
) &

# 4. Pre-warm RecognizeMe Face ID binary & CoreML model weights + WeChat Mini-Program runtime if installed
(
  if [ -d /Applications/RecognizeMe.app ]; then
    warm_file /Applications/RecognizeMe.app/Contents/MacOS/RecognizeMe
    find /Applications/RecognizeMe.app/Contents/Resources -name "*.bin" -type f -exec cat {} + >/dev/null 2>&1 || true
  fi
  if [ -d "/Applications/WeChat.app/Contents/MacOS/WeChatAppEx.app" ]; then
    warm_file "/Applications/WeChat.app/Contents/MacOS/WeChat"
    warm_file "/Applications/WeChat.app/Contents/MacOS/WeChatAppEx.app/Contents/MacOS/WeChatAppEx"
    warm_file "/Applications/WeChat.app/Contents/MacOS/WeChatAppEx.app/Contents/Frameworks/WeChatAppEx Framework.framework/WeChatAppEx Framework"
  fi
) &

wait
exit 0
