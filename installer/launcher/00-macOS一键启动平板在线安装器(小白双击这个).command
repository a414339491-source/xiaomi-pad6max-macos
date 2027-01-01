#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
xattr -dr com.apple.quarantine . >/dev/null 2>&1 || true

FB="./bin/macos/fastboot"
[ -x "$FB" ] || FB="$(command -v fastboot || true)"
ADB="./bin/macos/adb"
[ -x "$ADB" ] || ADB="$(command -v adb || true)"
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

pause_exit() {
  if [ -t 0 ] && [ "${YUDI_LAUNCHER_NONINTERACTIVE:-0}" != "1" ]; then
    read -r -p "$1" _
  fi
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

[ -t 1 ] && clear || true
echo "===================================================================="
echo "  Xiaomi Pad 6 Max 14 (yudi) · macOS 双系统与在线 OTA 安装器"
echo "===================================================================="
echo "  * 电脑仅需 5 秒将安装器引导进平板内存，绝不改写原厂底层分区"
echo "  * 支持 5 档/自定义双系统分区（保留澎湃 OS）及后期 macOS 系统内 OTA"
echo "  * 全程平板 2880x1800 触控操作，无需外接键盘或鼠标"
echo "===================================================================="
echo ""

if [ -z "$FB" ]; then
  echo "[错误] 未找到 fastboot！请确保已完整解压，或运行 brew install android-platform-tools"
  show_credits_and_qq
  pause_exit "按回车退出..."
  exit 1
fi

if [ ! -f "$IMG" ]; then
  echo "[下载] 当前目录未发现 yudi-installer.img，正在通过国内加速节点自动下载..."
  DL_OK=0
  for PREFIX in "https://ghfast.top/" "https://gh-proxy.org/" ""; do
    if curl -fSL --connect-timeout 15 --retry 2 -o "$IMG.tmp" "${PREFIX}${IMG_URL}"; then
      DL_OK=1
      break
    fi
    rm -f "$IMG.tmp"
  done
  if [ "$DL_OK" != "1" ]; then
    echo "[错误] 自动下载失败！请手动从 GitHub Release 下载 yudi-installer.img 放到本目录。"
    show_credits_and_qq
    pause_exit "按回车退出..."
    exit 1
  fi
  mv -f "$IMG.tmp" "$IMG"
fi

echo "请连接已解锁 BL 的小米平板 6 Max 14（ADB 调试 / Recovery / FASTBOOT 模式均可）..."
SERIAL=""
FASTBOOTD_TRIES=0
while true; do
  SERIAL="$("$FB" devices | awk '$2=="fastboot"{print $1; exit}')"
  if [ -n "$SERIAL" ]; then
    IS_US="$("$FB" -s "$SERIAL" getvar is-userspace 2>&1 | awk -F': ' '/is-userspace:/{print $2; exit}' | tr -d '\r ' || true)"
    if [ "$IS_US" = "yes" ]; then
      FASTBOOTD_TRIES=$((FASTBOOTD_TRIES + 1))
      if [ "$FASTBOOTD_TRIES" -gt 3 ]; then
        echo "[错误] 平板连续 3 次仍处于用户态 fastbootd，无法执行 fastboot boot！请手动按【音量减+电源键】进入橙色 FASTBOOT。"
        show_credits_and_qq
        pause_exit "按回车退出..."
        exit 1
      fi
      echo "[Fastbootd] 检测到用户态 fastbootd（第 ${FASTBOOTD_TRIES}/3 次），正在切换至底层 Bootloader..."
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
        echo "[ADB] 检测到平板（状态: ${ADB_STATE}），正在自动切换至 Bootloader..."
        [ "$ADB_STATE" = "device" ] && "$ADB" shell dumpsys battery 2>/dev/null | grep -E "level:|powered:" || true
        "$ADB" reboot bootloader >/dev/null 2>&1 || true
        ;;
      unauthorized)
        echo "[ADB] 平板未授权 USB 调试，请在平板屏幕点击「允许 USB 调试」..."
        ;;
      sideload)
        echo "[ADB] 平板当前处于 ADB Sideload 模式，请退出或按【音量减+电源键】进入 FASTBOOT..."
        ;;
    esac
  fi
  sleep "$POLL_SLEEP"
done

echo "[校验] Fastboot 设备: $SERIAL — 正在核验机型、BL、电池与槽位..."
PROD="$("$FB" -s "$SERIAL" getvar product 2>&1 | awk -F': ' '/product:/{print $2; exit}' | tr -d '\r ')"
UNLK="$("$FB" -s "$SERIAL" getvar unlocked 2>&1 | awk -F': ' '/unlocked:/{print $2; exit}' | tr -d '\r ')"
BATT_OK="$("$FB" -s "$SERIAL" getvar battery-soc-ok 2>&1 | awk -F': ' '/battery-soc-ok:/{print $2; exit}' | tr -d '\r ' || true)"
BATT_MV="$("$FB" -s "$SERIAL" getvar battery-voltage 2>&1 | awk -F': ' '/battery-voltage:/{print $2; exit}' | tr -dc '0-9' || true)"
if ! is_yudi_product "$PROD" || [ "$UNLK" != "yes" ]; then
  echo "[安全拦截] product=$PROD unlocked=$UNLK (仅限已解 BL 的小米平板 6 Max 14 yudi)"
  show_credits_and_qq
  pause_exit "按回车退出..."
  exit 1
fi
if [ "$BATT_OK" = "no" ] || { [ -n "$BATT_MV" ] && [ "$BATT_MV" -lt 3550 ] 2>/dev/null; }; then
  echo "[安全拦截] 电池电量/电压过低 (soc-ok=$BATT_OK voltage=${BATT_MV:-?}mV)，请先充电后重试！"
  show_credits_and_qq
  pause_exit "按回车退出..."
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

echo "[引导] 校验通过（${PROD} / BL 已解锁 / ${BATT_MV:-ok} mV / slot_${SLOT}），正在发送 yudi-installer.img..."
"$FB" -s "$SERIAL" boot "$IMG"
echo ""
echo "===================================================================="
echo "  启动成功！请观察平板屏幕（约 8~15 秒进入中文触控安装界面）"
echo "  在平板上连接 5G Wi-Fi -> 选择 5 档/自定义分区 -> 等待安装完成并重启"
echo "===================================================================="
show_credits_and_qq
pause_exit "按回车关闭窗口..."
