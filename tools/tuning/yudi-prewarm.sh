#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Boot-time NativeMetal / Turnip shader cache pre-warmer & low-latency network tuner
# for Xiaomi Pad 6 Max 14 (yudi, SM8475 / Adreno 730v3).
set -eu

# 1. Low-latency Wi-Fi / TCP buffer tuning
/usr/sbin/sysctl -w \
  net.inet.tcp.sendspace=524288 \
  net.inet.tcp.recvspace=524288 \
  net.inet.tcp.delayed_ack=0 \
  net.inet.tcp.log.enable=0 >/dev/null 2>&1 || true

# 2. Sequentially warm persistent NativeAdrenoMetalV2 / ir3 shader caches into APFS UBC
#    so first cold app launches after boot hit 100% RAM cache (< 1s open).
warm_dir() {
  dir="$1"
  [ -d "$dir" ] || return 0
  find "$dir" -maxdepth 3 -type f -size -16M -exec cat {} + >/dev/null 2>&1 || true
}

warm_dir /private/var/tmp/NativeAdrenoMetal.cache
warm_dir /Library/GPUBundles/NativeAdrenoMetal.cache
for cdir in /private/var/folders/*/*/C/NativeAdrenoMetalV2-*; do
  warm_dir "$cdir"
done
exit 0
