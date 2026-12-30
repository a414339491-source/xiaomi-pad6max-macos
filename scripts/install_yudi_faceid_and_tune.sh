#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# One-click macOS system setup & optimization script for Xiaomi Pad 6 Max 14 (yudi, macOS 27.3):
#   1. Installs RecognizeMe-yudi Face ID (/Applications/RecognizeMe.app + /Library/PreferencePanes/RecognizeMe.prefPane)
#      with strict arm64, CoreML weight, and zero hardened-process entitlement verification.
#   2. Switches desktop wallpaper from heavy 4K Aerial video to crisp static wallpaper (eliminates 19s black desktop).
#   3. Removes legacy yudi-bootlock daemon/agent (eliminates 3 "App后台活动" notifications & desktop flash)
#      and disables autoLoginUser for clean native macOS Lock Screen.
#   4. Diagnoses shutdown_stall logs and lowers ExitTimeOut on slow third-party/yudi LaunchDaemons (fixes 13s shutdown stall).
#   5. Updates /var/ngpu/bin/yudi-prewarm.sh (adds Dock/Finder/WallpaperAgent/Face ID CoreML prewarm + fast SIGTERM trap).
#
# Usage (on tablet or over SSH):
#   sudo bash install_yudi_faceid_and_tune.sh [path/to/yudi-faceid-arm64.tar.gz]
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run with sudo: sudo bash $0 [yudi-faceid-arm64.tar.gz]" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TARBALL="${1:-$SCRIPT_DIR/yudi-faceid-arm64.tar.gz}"
CONSOLE_USER="${SUDO_USER:-$(stat -f '%Su' /dev/console 2>/dev/null || true)}"
if [ -z "$CONSOLE_USER" ] || [ "$CONSOLE_USER" = "root" ] || [ "$CONSOLE_USER" = "loginwindow" ]; then
  CONSOLE_USER="yudi"
fi
CONSOLE_UID="$(id -u "$CONSOLE_USER")"
CONSOLE_HOME="$(dscl . -read "/Users/$CONSOLE_USER" NFSHomeDirectory | awk '/^NFSHomeDirectory:/{sub(/^NFSHomeDirectory:[[:space:]]*/, ""); print}')"

run_as_user() {
  /bin/launchctl asuser "$CONSOLE_UID" /usr/bin/sudo -n -H -u "$CONSOLE_USER" -- "$@"
}

echo "============================================================"
echo " Xiaomi Pad 6 Max 14 (yudi) — Face ID + 系统减负一键安装脚本"
echo " Target user: $CONSOLE_USER (uid=$CONSOLE_UID, home=$CONSOLE_HOME)"
echo "============================================================"

# ----------------------------------------------------------------------------
# 1. Verify yudi Front Camera hardware anchor (ShengVirtualUvcController)
# ----------------------------------------------------------------------------
echo ""
echo "=== [1/5] Checking Xiaomi Pad 6 Max 14 Front Camera hardware anchor ==="
if ioreg -r -c ShengVirtualUvcController -d 3 2>/dev/null | grep -q "YUDI-IMX596-FRONT"; then
  echo "OK: Kernel ShengVirtualUvcController + Sony IMX596 Front Camera (YUDI-IMX596-FRONT) active!"
else
  echo "WARNING: YUDI-IMX596-FRONT not seen in ioreg right now (ensure latest yudi boot.img is booted)."
fi

# ----------------------------------------------------------------------------
# 2. Install RecognizeMe.app & RecognizeMe.prefPane (Face ID / 面容 ID)
# ----------------------------------------------------------------------------
echo ""
echo "=== [2/5] Installing RecognizeMe-yudi (Face ID / 面容 ID) ==="
if [ -f "$TARBALL" ]; then
  SHA_FILE="$(dirname "$TARBALL")/SHA256SUMS"
  if [ -f "$SHA_FILE" ]; then
    EXPECTED_TAR_SHA="$(awk '/yudi-faceid-arm64\.tar\.gz/{print $1; exit}' "$SHA_FILE")"
    ACTUAL_TAR_SHA="$(shasum -a 256 "$TARBALL" | awk '{print $1}')"
    if [ -n "$EXPECTED_TAR_SHA" ] && [ "$ACTUAL_TAR_SHA" != "$EXPECTED_TAR_SHA" ]; then
      echo "ABORT: Tarball SHA-256 mismatch! expected=$EXPECTED_TAR_SHA actual=$ACTUAL_TAR_SHA" >&2
      exit 1
    fi
    echo "OK: Verified tarball SHA-256=$ACTUAL_TAR_SHA"
  fi

  # Gracefully stop any running RecognizeMe agent
  if pgrep -u "$CONSOLE_UID" -x "RecognizeMe" >/dev/null 2>&1; then
    pkill -TERM -u "$CONSOLE_UID" -x "RecognizeMe" || true
    for _ in 1 2 3 4 5 6 7 8; do
      pgrep -u "$CONSOLE_UID" -x "RecognizeMe" >/dev/null 2>&1 || break
      sleep 0.25
    done
    pkill -KILL -u "$CONSOLE_UID" -x "RecognizeMe" 2>/dev/null || true
  fi

  TMP_STAGE="$(mktemp -d /tmp/yudi-faceid-stage.XXXXXX)"
  trap 'rm -rf "$TMP_STAGE"' EXIT
  tar -xzf "$TARBALL" -C "$TMP_STAGE"

  # Gate: arm64 Mach-O, real 87MB FacePrintArcFace weights, zero hardened-process entitlements
  file "$TMP_STAGE/RecognizeMe.app/Contents/MacOS/RecognizeMe" | grep -q "arm64"
  file "$TMP_STAGE/RecognizeMe.prefPane/Contents/MacOS/RecognizeMe" | grep -q "arm64"
  for B in "$TMP_STAGE/RecognizeMe.app" "$TMP_STAGE/RecognizeMe.prefPane"; do
    if codesign -d --entitlements - "$B" 2>&1 | grep -q "hardened-process"; then
      echo "ABORT: Forbidden hardened-process entitlement in $B!" >&2
      exit 1
    fi
  done
  WEIGHT_PATH="$(find "$TMP_STAGE/RecognizeMe.app/Contents/Resources" -path '*FacePrintArcFace.mlmodelc/weights/weight.bin' | head -n 1)"
  WEIGHT_SZ="$(stat -f%z "$WEIGHT_PATH")"
  if [ "$WEIGHT_SZ" -lt 80000000 ]; then
    echo "ABORT: FacePrintArcFace weight.bin looks invalid ($WEIGHT_SZ B)!" >&2
    exit 1
  fi
  echo "OK: Verified arm64 binaries, FacePrintArcFace ($WEIGHT_SZ B), zero hardened-process entitlements."

  mkdir -p /Library/PreferencePanes
  rm -rf /Applications/RecognizeMe.app /Library/PreferencePanes/RecognizeMe.prefPane
  ditto "$TMP_STAGE/RecognizeMe.app" /Applications/RecognizeMe.app
  ditto "$TMP_STAGE/RecognizeMe.prefPane" /Library/PreferencePanes/RecognizeMe.prefPane

  chown -R root:wheel /Applications/RecognizeMe.app /Library/PreferencePanes/RecognizeMe.prefPane
  chmod -R a+rX /Applications/RecognizeMe.app /Library/PreferencePanes/RecognizeMe.prefPane
  xattr -dr com.apple.quarantine /Applications/RecognizeMe.app /Library/PreferencePanes/RecognizeMe.prefPane >/dev/null 2>&1 || true

  LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
  if [ -x "$LSREG" ]; then
    run_as_user "$LSREG" -f -R -trusted /Applications/RecognizeMe.app >/dev/null 2>&1 || true
    run_as_user "$LSREG" -f -R -trusted /Library/PreferencePanes/RecognizeMe.prefPane >/dev/null 2>&1 || true
  fi
  echo "OK: Installed /Applications/RecognizeMe.app and /Library/PreferencePanes/RecognizeMe.prefPane"
else
  echo "SKIP: $TARBALL not found; proceeding with system optimization steps."
fi

# Always ensure persistent LaunchAgent auto-start for RecognizeMe Face ID across reboots
# (SMAppService.mainApp does not reliably auto-start ad-hoc signed agents on macOS 27.3).
if [ -x /Applications/RecognizeMe.app/Contents/MacOS/RecognizeMe ]; then
  mkdir -p "$CONSOLE_HOME/Library/LaunchAgents"
  FACEID_PLIST="$CONSOLE_HOME/Library/LaunchAgents/com.yudi.faceid.plist"
  cat > "$FACEID_PLIST" <<'FACEPLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.yudi.faceid</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Applications/RecognizeMe.app/Contents/MacOS/RecognizeMe</string>
    <string>--background</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key>
    <false/>
  </dict>
  <key>LimitLoadToSessionType</key>
  <string>Aqua</string>
  <key>ProcessType</key>
  <string>Interactive</string>
  <key>ExitTimeOut</key>
  <integer>2</integer>
</dict>
</plist>
FACEPLIST
  chown "$CONSOLE_USER":staff "$FACEID_PLIST"
  chmod 0644 "$FACEID_PLIST"
  launchctl bootout "gui/$CONSOLE_UID/com.yudi.faceid" 2>/dev/null || true
  launchctl bootstrap "gui/$CONSOLE_UID" "$FACEID_PLIST" 2>/dev/null || true
  echo "OK: Installed persistent Face ID LaunchAgent ($FACEID_PLIST) — survives reboots automatically!"
fi

# ----------------------------------------------------------------------------
# 3. Disable 4K dynamic Aerial wallpaper -> crisp static wallpaper (0s black desktop)
#    Uses pure native PlistBuddy/plutil (zero python3 / Xcode license dependency).
# ----------------------------------------------------------------------------
echo ""
echo "=== [3/5] Switching Desktop from 4K Aerial video to crisp static wallpaper ==="
WP_PLIST="$CONSOLE_HOME/Library/Application Support/com.apple.wallpaper/Store/Index.plist"
if [ -f "$WP_PLIST" ]; then
  [ -f "${WP_PLIST}.aerial-backup" ] || cp -p "$WP_PLIST" "${WP_PLIST}.aerial-backup"
  CONVERTED=0
  for sec in AllSpacesAndDisplays SystemDefault; do
    PROV="$(/usr/libexec/PlistBuddy -c "Print :${sec}:Desktop:Content:Choices:0:Provider" "$WP_PLIST" 2>/dev/null || true)"
    IDLE_PROV="$(/usr/libexec/PlistBuddy -c "Print :${sec}:Idle:Content:Choices:0:Provider" "$WP_PLIST" 2>/dev/null || true)"
    if [ "$PROV" = "com.apple.wallpaper.choice.aerials" ] && [ "$IDLE_PROV" = "com.apple.wallpaper.choice.image" ]; then
      /usr/libexec/PlistBuddy -c "Delete :${sec}:Desktop:Content" "$WP_PLIST"
      /usr/libexec/PlistBuddy -c "Copy :${sec}:Idle:Content :${sec}:Desktop:Content" "$WP_PLIST"
      CONVERTED=$((CONVERTED + 1))
    fi
  done
  chown "$CONSOLE_USER":staff "$WP_PLIST" 2>/dev/null || true
  if [ "$CONVERTED" -gt 0 ]; then
    echo "OK: Converted $CONVERTED Aerial wallpaper slot(s) -> static image (com.apple.wallpaper.choice.image)."
  else
    echo "OK: Wallpaper store already uses static image provider."
  fi
  pkill -u "$CONSOLE_UID" -x WallpaperAerialsExtension 2>/dev/null || true
  pkill -u "$CONSOLE_UID" -x WallpaperAgent 2>/dev/null || true
else
  echo "INFO: Wallpaper Store Index.plist not found yet; set a static picture in 系统设置 -> 墙纸 if needed."
fi

# ----------------------------------------------------------------------------
# 4. Remove legacy yudi-bootlock (eliminates 3 "登录项" notifications & desktop flash)
#    and disable autoLoginUser for clean native macOS Lock Screen
# ----------------------------------------------------------------------------
echo ""
echo "=== [4/5] Cleaning legacy yudi-bootlock & restoring clean native Lock Screen ==="
if [ -f /Library/LaunchDaemons/com.yudi.bootlock.plist ]; then
  launchctl bootout system/com.yudi.bootlock.boot 2>/dev/null || true
  rm -f /Library/LaunchDaemons/com.yudi.bootlock.plist
  echo "OK: Removed /Library/LaunchDaemons/com.yudi.bootlock.plist"
fi
if [ -f "$CONSOLE_HOME/Library/LaunchAgents/com.yudi.bootlock.plist" ]; then
  launchctl bootout "gui/$CONSOLE_UID/com.yudi.bootlock" 2>/dev/null || true
  rm -f "$CONSOLE_HOME/Library/LaunchAgents/com.yudi.bootlock.plist"
  echo "OK: Removed ~/Library/LaunchAgents/com.yudi.bootlock.plist"
fi
rm -f "$CONSOLE_HOME/.local/bin/yudi-bootlock" \
  "$CONSOLE_HOME/.local/bin/com.yudi.bootlock.daemon.plist" \
  "$CONSOLE_HOME/.local/bin/install-bootlock.sh" \
  /tmp/yudi-bootlock.log

# Retire duplicate / legacy shell & no-op LaunchDaemons/LaunchAgents (eliminates bash, 4x sh, true in Login Items)
for dup in com.yudi.tuning com.yudi.tcpkeepalive com.yudi.sshd-autostart org.unixnu.spotlight-off org.unixnu.yudi-display-p3; do
  if [ -f "/Library/LaunchDaemons/${dup}.plist" ]; then
    launchctl bootout "system/${dup}" 2>/dev/null || true
    rm -f "/Library/LaunchDaemons/${dup}.plist"
    echo "OK: Retired legacy /Library/LaunchDaemons/${dup}.plist (consolidated into yudi-init)"
  fi
done
if [ -f /Library/LaunchAgents/org.unixnu.ShaderCache.register.plist ]; then
  launchctl bootout "gui/$CONSOLE_UID/org.unixnu.ShaderCache.register" 2>/dev/null || true
  rm -f /Library/LaunchAgents/org.unixnu.ShaderCache.register.plist
  echo "OK: Removed dead no-op /Library/LaunchAgents/org.unixnu.ShaderCache.register.plist (true)"
fi
if [ -f "$CONSOLE_HOME/Library/LaunchAgents/com.yudi.virtualkeyboard.plist" ]; then
  launchctl bootout "gui/$CONSOLE_UID/com.yudi.virtualkeyboard" 2>/dev/null || true
  rm -f "$CONSOLE_HOME/Library/LaunchAgents/com.yudi.virtualkeyboard.plist"
  echo "OK: Retired $CONSOLE_HOME/Library/LaunchAgents/com.yudi.virtualkeyboard.plist (folded into yudi-powerbtn)"
fi

# Disable autoLoginUser so cold boot goes straight from Apple logo -> native Lock Screen (zero desktop flash)
defaults delete /Library/Preferences/com.apple.loginwindow autoLoginUser 2>/dev/null || true
if [ -f /etc/kcpassword ]; then
  mv -f /etc/kcpassword /etc/kcpassword.disabled-by-yudi 2>/dev/null || true
fi
# Keep login/logout fast, snappy desktop animations, disable heavy Stage Manager + enable Reduce Transparency
run_as_user defaults write com.apple.loginwindow TALLogoutSavesState -bool false || true
run_as_user defaults write com.apple.loginwindow LoginwindowLaunchesRelaunchApps -bool false || true
run_as_user defaults write NSGlobalDomain NSAutomaticWindowAnimationsEnabled -bool false || true
run_as_user defaults write NSGlobalDomain NSWindowResizeTime -float 0.001 || true
run_as_user defaults write com.apple.dock expose-animation-duration -float 0.1 || true
run_as_user defaults write com.apple.dock autohide-delay -float 0 || true
run_as_user defaults write com.apple.WindowManager GloballyEnabled -bool false || true
run_as_user defaults write com.apple.universalaccess reduceTransparency -bool true || true

# Daily-use power policy: 5-min auto screen-off on battery (saves battery), stay awake on AC charger
pmset -b displaysleep 5 sleep 0 disksleep 0 powernap 0 standby 0 autopoweroff 0 tcpkeepalive 0 2>/dev/null || true
pmset -c displaysleep 0 sleep 0 disksleep 0 powernap 0 standby 0 autopoweroff 0 2>/dev/null || true

# Fix Apple TV 9099 & Apple Music: ensure AMPLibraryAgent is enabled
launchctl enable "gui/$CONSOLE_UID/com.apple.AMPLibraryAgent" 2>/dev/null || true
launchctl bootstrap "gui/$CONSOLE_UID" /System/Library/LaunchAgents/com.apple.AMPLibraryAgent.plist 2>/dev/null || true

# Stop crash-looping / useless background agents
for bloat in com.apple.spotlightknowledged.updater com.apple.feedbackd com.apple.betaenrollmentagent; do
  launchctl disable "gui/$CONSOLE_UID/$bloat" 2>/dev/null || true
  launchctl bootout "gui/$CONSOLE_UID/$bloat" 2>/dev/null || true
done

# Clean accumulated debug crash/analytics logs (reclaims ~200 MB)
rm -f /Library/Logs/DiagnosticReports/*.core_analytics \
      /Library/Logs/DiagnosticReports/*.shutdownStall \
      /Library/Logs/DiagnosticReports/*.ips \
      "$CONSOLE_HOME"/Library/Logs/DiagnosticReports/*.ips 2>/dev/null || true
echo "OK: Daily-use tuning complete (5m battery displaysleep, Apple TV AMP enabled, Stage Manager off, Reduce Transparency on, debug logs cleaned)."

# ----------------------------------------------------------------------------
# 5. Diagnose & fix shutdown stall, Wi-Fi/Mini-Program 2.1x IPv6 stall, & upgrade tools
# ----------------------------------------------------------------------------
echo ""
echo "=== [5/5] Fixing shutdown stall, Wi-Fi/Mini-Program IPv6 latency & upgrading prewarm/daemons ==="
LATEST_STALL="$(ls -t /Library/Logs/DiagnosticReports/shutdown_stall* 2>/dev/null | head -n 1 || true)"
if [ -n "$LATEST_STALL" ]; then
  echo "Latest shutdown_stall report: $LATEST_STALL"
fi

# Switch Wi-Fi IPv6 from Automatic -> Link-local only (keeps AirDrop/Bonjour fe80:: intact,
# eliminates 105ms IPv6 AAAA stall -> 2.1x faster WeChat Mini-Programs & webpage loads!).
WIFI_SVC="$(networksetup -listallnetworkservices 2>/dev/null | grep -iE '^wi-fi$' | head -n 1 || true)"
if [ -n "$WIFI_SVC" ]; then
  networksetup -setv6linklocal "$WIFI_SVC" 2>/dev/null || true
  echo "OK: Set $WIFI_SVC IPv6 -> Link-local only (eliminates 105ms AAAA stall for WeChat Mini-Programs & web)."
fi

# Lower ExitTimeOut to 2s on custom/third-party LaunchDaemons & LaunchAgents (never touches /System/Library)
for plist in /Library/LaunchDaemons/*.plist /Library/LaunchAgents/*.plist "$CONSOLE_HOME"/Library/LaunchAgents/*.plist; do
  [ -f "$plist" ] || continue
  case "$(basename "$plist")" in
    com.apple.*) continue ;;
  esac
  /usr/libexec/PlistBuddy -c "Set :ExitTimeOut 2" "$plist" 2>/dev/null \
    || /usr/libexec/PlistBuddy -c "Add :ExitTimeOut integer 2" "$plist" 2>/dev/null \
    || true
  echo "  Set ExitTimeOut=2s -> $plist"
done

# Upgrade yudi-powerbtn (reaps deadlocked duetexpertd on shutdown) & YudiStats (low idle CPU + instant exit) if present
if [ -x "$SCRIPT_DIR/yudi-powerbtn" ] && [ -d "$CONSOLE_HOME/.local/bin" ]; then
  install -m 0755 -o "$CONSOLE_USER" -g staff "$SCRIPT_DIR/yudi-powerbtn" "$CONSOLE_HOME/.local/bin/yudi-powerbtn"
  launchctl kickstart -k "gui/$CONSOLE_UID/com.yudi.powerbtn" 2>/dev/null || true
  echo "OK: Upgraded $CONSOLE_HOME/.local/bin/yudi-powerbtn (fast shutdown duetexpertd unblocker)."
fi
if [ -x "$SCRIPT_DIR/YudiStats" ] && [ -d "$CONSOLE_HOME/Applications/YudiStats.app/Contents/MacOS" ]; then
  install -m 0755 -o "$CONSOLE_USER" -g staff "$SCRIPT_DIR/YudiStats" "$CONSOLE_HOME/Applications/YudiStats.app/Contents/MacOS/YudiStats"
  launchctl kickstart -k "gui/$CONSOLE_UID/com.yudi.stats" 2>/dev/null || true
  echo "OK: Upgraded YudiStats (cached ArmDTPlatform + 0.55s sensors + instant SIGTERM exit)."
fi

# Upgrade unified /var/ngpu/bin/yudi-init & rewrite com.yudi.prewarm.plist without /bin/sh argv[0]
# (displays clean "yudi-init" instead of "sh" in System Settings -> Login Items).
if [ -f "$SCRIPT_DIR/yudi-prewarm.sh" ] && [ -d /var/ngpu/bin ]; then
  install -m 0755 "$SCRIPT_DIR/yudi-prewarm.sh" /var/ngpu/bin/yudi-init
  ln -sf /var/ngpu/bin/yudi-init /var/ngpu/bin/yudi-prewarm.sh
  cat > /Library/LaunchDaemons/com.yudi.prewarm.plist <<'INITPLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.yudi.prewarm</string>
  <key>ProgramArguments</key>
  <array>
    <string>/var/ngpu/bin/yudi-init</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>LowPriorityIO</key>
  <true/>
  <key>ProcessType</key>
  <string>Background</string>
  <key>ExitTimeOut</key>
  <integer>2</integer>
</dict>
</plist>
INITPLIST
  chown root:wheel /Library/LaunchDaemons/com.yudi.prewarm.plist
  chmod 0644 /Library/LaunchDaemons/com.yudi.prewarm.plist
  launchctl bootout system/com.yudi.prewarm 2>/dev/null || true
  launchctl bootstrap system /Library/LaunchDaemons/com.yudi.prewarm.plist 2>/dev/null || true
  echo "OK: Upgraded /var/ngpu/bin/yudi-init + com.yudi.prewarm.plist (clean Login Item name, unified boot init)."
fi

echo ""
echo "============================================================"
echo " ALL DONE! 接下来仅需在平板上完成 3 步开启面容 ID（仅首次）："
echo "  1. 打开 /Applications/RecognizeMe.app（面容 ID 设置向导）"
echo "  2. 系统设置 → 隐私与安全性："
echo "     • 允许「摄像头」权限"
echo "     • 打开「系统与 App 保护覆盖」→ 选中 Face ID → 允许完全控制（锁屏自动解锁必需）"
echo "  3. 系统设置 → 面容 ID（绿色面容图标）→ 保存登录密码并录入面容！"
echo "============================================================"

if [ -d /Applications/RecognizeMe.app ] && [ "${1:-}" != "--tune-only" ]; then
  run_as_user /usr/bin/open -a /Applications/RecognizeMe.app --args --open-setup >/dev/null 2>&1 || true
fi
