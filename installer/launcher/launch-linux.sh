#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

FB="$(command -v fastboot || true)"
ADB="$(command -v adb || true)"
IMG="./yudi-installer.img"
IMG_URL="https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/latest/download/yudi-installer.img"

show_credits_and_qq() {
  echo ""
  echo "--------------------------------------------------------------------"
  echo "  问题反馈 QQ 群：513350424（小米pad6max onMac 交流群）"
  echo "  群二维码图片：  qq_group_513350424_qr.png"
  echo "  开源致谢：UniXNU / UniXNU-sheng · yzddmr6/onepluspad-2pro-macos ·"
  echo "            fangjiejiee/xiaomi-pad-6pro-2-macos · mccding/RecognizeMe-piano ·"
  echo "            zus12873/unixnu-huanmeng · Droid-VM/macOS-DroidVM · CrossDarwin ·"
  echo "            Project-Silicium / mu_qcom / EDK2 · sm8450-mainline · Mesa Turnip ·"
  echo "            LVGL · Apple Open Source (APSL-2.0) · 维护者: a414339491-source"
  echo "--------------------------------------------------------------------"
}

is_yudi_product() {
  local low
  low="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  case "$low" in
    yudi|yudi_*|yudi-*) return 0 ;;
    *) return 1 ;;
  esac
}

POLL_SLEEP="${YUDI_POLL_SLEEP:-2}"

if [ -z "$FB" ]; then
  echo "[ERROR] fastboot not found. Install android-tools-fastboot / android-tools first."
  show_credits_and_qq
  exit 1
fi

if [ ! -f "$IMG" ]; then
  echo "[DOWNLOAD] Fetching yudi-installer.img via CN mirrors..."
  DL_OK=0
  for PREFIX in "https://ghfast.top/" "https://gh-proxy.org/" ""; do
    if curl -fSL --connect-timeout 15 --retry 2 -o "$IMG.tmp" "${PREFIX}${IMG_URL}"; then
      DL_OK=1
      break
    fi
    rm -f "$IMG.tmp"
  done
  if [ "$DL_OK" != "1" ]; then
    echo "[ERROR] Download failed. Please download yudi-installer.img manually."
    show_credits_and_qq
    exit 1
  fi
  mv -f "$IMG.tmp" "$IMG"
fi

echo "Waiting for Xiaomi Pad 6 Max 14 (yudi) via ADB, Recovery, or Fastboot..."
SERIAL=""
FASTBOOTD_TRIES=0
while true; do
  SERIAL="$("$FB" devices | awk '$2=="fastboot"{print $1; exit}')"
  if [ -n "$SERIAL" ]; then
    IS_US="$("$FB" -s "$SERIAL" getvar is-userspace 2>&1 | awk -F': ' '/is-userspace:/{print $2; exit}' | tr -d '\r ' || true)"
    if [ "$IS_US" = "yes" ]; then
      FASTBOOTD_TRIES=$((FASTBOOTD_TRIES + 1))
      if [ "$FASTBOOTD_TRIES" -gt 3 ]; then
        echo "[ABORT] Tablet remained in userspace fastbootd after 3 attempts; reboot to bootloader manually."
        show_credits_and_qq
        exit 1
      fi
      echo "[Fastbootd] Detected userspace fastbootd (attempt ${FASTBOOTD_TRIES}/3); rebooting to bootloader..."
      "$FB" -s "$SERIAL" reboot bootloader >/dev/null 2>&1 || true
      SERIAL=""
      sleep "$POLL_SLEEP"
      continue
    fi
    break
  fi
  if [ -n "$ADB" ]; then
    ADB_STATE="$("$ADB" devices | awk 'NR>1 && NF>=2 {print $2; exit}' || true)"
    case "$ADB_STATE" in
      device|recovery)
        echo "[ADB] Detected tablet (state=$ADB_STATE); rebooting to bootloader..."
        [ "$ADB_STATE" = "device" ] && "$ADB" shell dumpsys battery 2>/dev/null | grep -E "level:|powered:" || true
        "$ADB" reboot bootloader >/dev/null 2>&1 || true
        ;;
      unauthorized)
        echo "[ADB] Unauthorized device — please tap Allow USB Debugging on the tablet."
        ;;
      sideload)
        echo "[ADB] Device is in ADB Sideload mode — hold Vol- + Power to enter Fastboot."
        ;;
    esac
  fi
  sleep "$POLL_SLEEP"
done

PROD="$("$FB" -s "$SERIAL" getvar product 2>&1 | awk -F': ' '/product:/{print $2; exit}' | tr -d '\r ')"
UNLK="$("$FB" -s "$SERIAL" getvar unlocked 2>&1 | awk -F': ' '/unlocked:/{print $2; exit}' | tr -d '\r ')"
BATT_OK="$("$FB" -s "$SERIAL" getvar battery-soc-ok 2>&1 | awk -F': ' '/battery-soc-ok:/{print $2; exit}' | tr -d '\r ' || true)"
BATT_MV="$("$FB" -s "$SERIAL" getvar battery-voltage 2>&1 | awk -F': ' '/battery-voltage:/{print $2; exit}' | tr -dc '0-9' || true)"
if ! is_yudi_product "$PROD" || [ "$UNLK" != "yes" ]; then
  echo "[ABORT] Safety guard rejected device: product=$PROD unlocked=$UNLK"
  show_credits_and_qq
  exit 1
fi
if [ "$BATT_OK" = "no" ] || { [ -n "$BATT_MV" ] && [ "$BATT_MV" -lt 3550 ] 2>/dev/null; }; then
  echo "[ABORT] Battery too low (soc-ok=$BATT_OK voltage=${BATT_MV:-?}mV). Charge tablet first."
  show_credits_and_qq
  exit 1
fi

SLOT="$("$FB" -s "$SERIAL" getvar current-slot 2>&1 | awk -F': ' '/current-slot:/{print $2; exit}' | tr -d '\r ' || true)"
if [ "$SLOT" = "a" ] || [ "$SLOT" = "b" ]; then
  UNBOOTABLE="$("$FB" -s "$SERIAL" getvar "slot-unbootable:$SLOT" 2>&1 | awk -F': ' -v k="slot-unbootable:$SLOT:" 'index($0,k){print $2; exit}' | tr -d '\r ' || true)"
  SUCCESSFUL="$("$FB" -s "$SERIAL" getvar "slot-successful:$SLOT" 2>&1 | awk -F': ' -v k="slot-successful:$SLOT:" 'index($0,k){print $2; exit}' | tr -d '\r ' || true)"
  RETRIES="$("$FB" -s "$SERIAL" getvar "slot-retry-count:$SLOT" 2>&1 | awk -F': ' -v k="slot-retry-count:$SLOT:" 'index($0,k){print $2; exit}' | tr -d '\r ' || true)"
  if [ "$UNBOOTABLE" = "yes" ] || { [ "$SUCCESSFUL" = "no" ] && [ "$RETRIES" = "0" ]; }; then
    "$FB" -s "$SERIAL" set_active "$SLOT" >/dev/null 2>&1 || true
  fi
fi

"$FB" -s "$SERIAL" boot "$IMG"
echo "Booted yudi-installer.img into RAM. Continue on the tablet's 2880x1800 touchscreen!"
show_credits_and_qq
