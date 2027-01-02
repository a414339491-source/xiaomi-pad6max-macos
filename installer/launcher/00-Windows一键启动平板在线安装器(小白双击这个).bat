@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion
title 小米平板 6 Max 14 (yudi) — 双系统与 macOS 在线安装器启动工具

set "ROOT=%~dp0"
set "FB=%ROOT%bin\windows\fastboot.exe"
set "ADB=%ROOT%bin\windows\adb.exe"
set "IMG=%ROOT%yudi-installer.img"
set "IMG_URL=https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/latest/download/yudi-installer.img"

cls
echo ====================================================================
echo   Xiaomi Pad 6 Max 14 (yudi) · macOS 双系统与在线 OTA 安装器
echo ====================================================================
echo   * 电脑仅需 5 秒将安装器引导进平板内存，绝不改写原厂底层分区
echo   * 支持 5 档/自定义双系统分区（保留澎湃 OS）及后期 macOS 系统内 OTA
echo   * 全程平板 2880x1800 触控操作，无需外接键盘或鼠标
echo ====================================================================
echo.

if not exist "%FB%" (
    echo [错误] 缺少内置 fastboot 工具: bin\windows\fastboot.exe
    echo 请先【完整解压】压缩包，切勿在压缩软件内直接双击运行！
    call :SHOW_CREDITS_AND_QQ
    pause
    exit /b 1
)

if not exist "%IMG%" (
    echo [下载] 当前目录未找到 yudi-installer.img，正在通过国内加速节点自动下载...
    set "DL_OK=0"
    for %%P in ("https://ghfast.top/" "https://gh-proxy.org/" "") do (
        if "!DL_OK!"=="0" (
            set "PREFIX=%%~P"
            curl.exe -fSL --connect-timeout 15 --retry 2 -o "%IMG%.tmp" "!PREFIX!%IMG_URL%"
            if not errorlevel 1 (
                set "DL_OK=1"
            ) else (
                del /f /q "%IMG%.tmp" 2>nul
            )
        )
    )
    if "!DL_OK!"=="0" (
        echo [错误] 自动下载 yudi-installer.img 失败，请检查网络后手动下载放至本目录。
        call :SHOW_CREDITS_AND_QQ
        pause
        exit /b 1
    )
    move /y "%IMG%.tmp" "%IMG%" >nul
)

echo 请连接已解锁 BL 的小米平板 6 Max 14（ADB 调试 / Recovery / FASTBOOT 模式均可）...
echo 如在关机状态，按住【音量减 + 电源键】约 8 秒进入橙色 FASTBOOT 后插线。
echo.
set "FASTBOOTD_TRIES=0"
:WAIT_DEV
"%FB%" devices 2>nul | findstr /i "fastboot" >nul
if errorlevel 1 (
    if exist "%ADB%" (
        "%ADB%" devices 2>nul | findstr /r /c:"	device$" /c:"	recovery$" >nul
        if not errorlevel 1 (
            echo [ADB] 检测到平板（ADB/Recovery），正在自动切换至 Bootloader...
            "%ADB%" shell dumpsys battery 2>nul | findstr /i "level: powered:"
            "%ADB%" reboot bootloader >nul 2>&1
        ) else (
            "%ADB%" devices 2>nul | findstr /r /c:"	unauthorized$" >nul
            if not errorlevel 1 echo [ADB] 平板未授权 USB 调试，请在平板点击「允许 USB 调试」...
            "%ADB%" devices 2>nul | findstr /r /c:"	sideload$" >nul
            if not errorlevel 1 echo [ADB] 平板处于 ADB Sideload 模式，请按【音量减+电源键】进入 FASTBOOT...
        )
    )
    timeout /t 2 /nobreak >nul
    goto WAIT_DEV
)

set "IS_US="
for /f "tokens=2 delims=: " %%U in ('^""%FB%" getvar is-userspace 2^>^&1 ^| findstr /i "is-userspace:"^"') do set "IS_US=%%U"
if /i "!IS_US!"=="yes" (
    set /a FASTBOOTD_TRIES+=1
    if !FASTBOOTD_TRIES! GTR 3 (
        echo [错误] 平板连续 3 次仍处于用户态 fastbootd，无法执行 fastboot boot！请手动按【音量减+电源键】进入橙色 FASTBOOT。
        call :SHOW_CREDITS_AND_QQ
        pause
        exit /b 1
    )
    echo [Fastbootd] 检测到用户态 fastbootd（第 !FASTBOOTD_TRIES!/3 次），正在切换至底层 Bootloader...
    "%FB%" reboot bootloader >nul 2>&1
    timeout /t 2 /nobreak >nul
    goto WAIT_DEV
)

echo [校验] 正在核验机型、BL 解锁状态、电池电压与启动槽位...
set "PROD="
for /f "tokens=2 delims=: " %%P in ('^""%FB%" getvar product 2^>^&1 ^| findstr /i "product:"^"') do set "PROD=%%P"
echo !PROD!| findstr /r /i "^yudi$ ^yudi[_-]" >nul
if errorlevel 1 (
    echo [安全拦截] 机型不是小米平板 6 Max 14 (yudi)，当前 product=!PROD!，已中止操作！
    call :SHOW_CREDITS_AND_QQ
    pause
    exit /b 1
)
"%FB%" getvar unlocked 2>&1 | findstr /r /i /c:"unlocked: *yes" >nul
if errorlevel 1 (
    echo [安全拦截] 平板尚未解锁 Bootloader (BL 锁)，请先解锁 BL 后重试！
    call :SHOW_CREDITS_AND_QQ
    pause
    exit /b 1
)
set "BATT_OK="
set "BATT_MV="
for /f "tokens=2 delims=:" %%B in ('^""%FB%" getvar battery-soc-ok 2^>^&1 ^| findstr /i "battery-soc-ok:"^"') do set "BATT_OK=%%B"
for /f "tokens=2 delims=:" %%V in ('^""%FB%" getvar battery-voltage 2^>^&1 ^| findstr /i "battery-voltage:"^"') do set "BATT_MV=%%V"
if defined BATT_OK set "BATT_OK=!BATT_OK: =!"
if defined BATT_MV (
    set "BATT_MV=!BATT_MV: =!"
    set "BATT_MV=!BATT_MV:mV=!"
    set "BATT_MV=!BATT_MV:mv=!"
    set "BATT_MV=!BATT_MV:MV=!"
    set "BATT_MV=!BATT_MV:V=!"
    set "BATT_MV=!BATT_MV:v=!"
)
if /i "!BATT_OK!"=="no" (
    echo [安全拦截] 电池电量过低 (battery-soc-ok=no, !BATT_MV! mV)，请先充电后再继续！
    call :SHOW_CREDITS_AND_QQ
    pause
    exit /b 1
)
if defined BATT_MV (
    echo !BATT_MV!| findstr /r "^[0-9][0-9]*$" >nul
    if not errorlevel 1 (
        if !BATT_MV! LSS 3550 (
            echo [安全拦截] 电池电压过低 (!BATT_MV! mV ^< 3550 mV)，请先充电至 30%% 以上后重试！
            call :SHOW_CREDITS_AND_QQ
            pause
            exit /b 1
        )
    )
)

set "SLOT="
for /f "tokens=2 delims=: " %%S in ('^""%FB%" getvar current-slot 2^>^&1 ^| findstr /i "current-slot:"^"') do set "SLOT=%%S"
if /i "%SLOT%"=="a" set "SLOT=a"
if /i "%SLOT%"=="b" set "SLOT=b"
if "%SLOT%"=="a" goto CHECK_SLOT_HEALTH
if "%SLOT%"=="b" goto CHECK_SLOT_HEALTH
goto SKIP_SET_ACTIVE
:CHECK_SLOT_HEALTH
set "SLOT_UNBOOTABLE="
set "SLOT_SUCCESSFUL="
set "SLOT_RETRIES="
for /f "tokens=3 delims=: " %%V in ('^""%FB%" getvar slot-unbootable:%SLOT% 2^>^&1 ^| findstr /i "slot-unbootable:%SLOT%:"^"') do set "SLOT_UNBOOTABLE=%%V"
for /f "tokens=3 delims=: " %%V in ('^""%FB%" getvar slot-successful:%SLOT% 2^>^&1 ^| findstr /i "slot-successful:%SLOT%:"^"') do set "SLOT_SUCCESSFUL=%%V"
for /f "tokens=3 delims=: " %%V in ('^""%FB%" getvar slot-retry-count:%SLOT% 2^>^&1 ^| findstr /i "slot-retry-count:%SLOT%:"^"') do set "SLOT_RETRIES=%%V"
set "NEED_RECOVERY=0"
if /i "%SLOT_UNBOOTABLE%"=="yes" set "NEED_RECOVERY=1"
if /i "%SLOT_SUCCESSFUL%"=="no" if "%SLOT_RETRIES%"=="0" set "NEED_RECOVERY=1"
if "%NEED_RECOVERY%"=="1" "%FB%" set_active %SLOT% >nul 2>&1
:SKIP_SET_ACTIVE

echo [引导] 校验通过（yudi / BL 已解锁 / 电压 %BATT_MV% mV / slot_%SLOT%），正在引导安装器...
echo.
"%FB%" boot "%IMG%"
if errorlevel 1 (
    echo [失败] fastboot boot 失败，请更换主板后置 USB 口或重新进入 Fastboot 后重试。
    call :SHOW_CREDITS_AND_QQ
    pause
    exit /b 1
)

echo.
echo ====================================================================
echo   启动成功！请观察平板屏幕（约 8~15 秒进入中文触控安装界面）
echo   在平板上连接 5G Wi-Fi -> 选择 5 档/自定义分区 -> 等待安装完成并重启
echo ====================================================================
call :SHOW_CREDITS_AND_QQ
pause
exit /b 0

:SHOW_CREDITS_AND_QQ
echo.
echo --------------------------------------------------------------------
echo   问题反馈 QQ 群：513350424（小米pad6max onMac 交流群）
echo   群二维码图片：  qq_group_513350424_qr.png
echo   开源致谢：UniXNU / UniXNU-sheng · yzddmr6/onepluspad-2pro-macos ·
echo             fangjiejiee/xiaomi-pad-6pro-2-macos · mccding/RecognizeMe-piano ·
echo             zus12873/unixnu-huanmeng · Droid-VM/macOS-DroidVM · CrossDarwin ·
echo             Project-Silicium / mu_qcom / EDK2 · sm8450-mainline · Mesa Turnip ·
echo             LVGL · Apple Open Source (APSL-2.0) · 维护者: a414339491-source
echo --------------------------------------------------------------------
goto :eof
