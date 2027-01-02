# 小米平板 6 Max 14 (`yudi`) — 小白零编译一键安装、升级与恢复指南 (`v1.1.0`)

> [!CAUTION]
> **首次全新安装会清空平板上现有的 Android 数据！** 请务必提前备份照片、聊天记录与重要文件。
> 安装器与刷机向导均内置硬件防变砖门禁：**绝不触碰** `persist` / 基带 / `devinfo` / `vbmeta`，**绝不回锁 Bootloader**，随时可用小米官方线刷包无损刷回澎湃 OS。

---

## 一、刷机前准备（仅需确认 4 点）

| 项目 | 要求 |
| --- | --- |
| **平板型号** | **小米平板 6 Max 14**（代号 `yudi`，仅支持本机型，启动脚本会自动拦截误插的其他机型） |
| **内存版本说明** | **12 GB**：✅ 实机验证通过（动态多内存 UEFI）；**8 GB / 16 GB**：🟡 已切换为单份动态 FDT `/memory` 发现 UEFI（自动映射 8 / 12 / 16 GB），因作者手头仅有 12 GB 实机，建议 8 GB / 16 GB 机主先通过纯内存启动 `yudi-installer.img` 验证界面识别正常后再确认安装 |
| **Bootloader (BL 锁)** | **必须已解锁**（`fastboot getvar unlocked` 为 `yes`） |
| **电脑与网络** | Windows / macOS / Linux 均可；支持数据传输的 USB-C 线直连电脑 USB 口；平板电量 ≥ 40%；**5 GHz Wi-Fi 直连 Apple 官方 CDN（约 14 GB，国内无需代理访问 GitHub）** |

---

## 二、方式 A（推荐）：纯 GitHub 零编译平板端在线安装（对标一加平板 2 Pro）

**全程无需编译、无需安装 Python、无需手动找 Apple 镜像、零命令行！**
电脑只负责用 5 秒钟把纯开源的 `yudi-installer.img` 送到平板内存（不改写任何原厂分区），接下来全部在平板 `2880×1800` 中文触控屏上点选完成：平板自己连 Wi-Fi，从 Apple 官方服务器直拉 `macOS 27.3 (26C5035r)` 并结合本仓库开源预构建件与平板自身原厂分区固件就地组装写入。

### 第 1 步：下载启动包并完整解压
从 GitHub Release [`v1.1.0`](https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/tag/v1.1.0) 下载：
- **`yudi-installer-launcher-v1.1.0.zip`**（仅 ~13 MB，内置官方 Windows/macOS `fastboot`/`adb` 与小白双击启动脚本）
- *可选*：也可以把同页面的 **`yudi-installer.img`**（`104.44 MiB`）一并下载放进解压后的目录；如果不提前下，双击脚本会自动从 GitHub 下载（含镜像兜底）。

将压缩包**完整解压**到硬盘目录（不要在压缩软件窗口里直接双击）。

### 第 2 步：让平板进入 Fastboot 并双击启动
1. 小米平板 6 Max 14 关机 -> 同时按住 **【音量减 + 电源键】** 约 8 秒，屏幕出现橙色 `FASTBOOT` 字样后松手，插上 USB-C 数据线。
2. 在电脑上双击对应系统的启动脚本：
   - **Windows**：双击 **`00-Windows一键启动平板在线安装器(小白双击这个).bat`**
   - **macOS**：双击 **`00-macOS一键启动平板在线安装器(小白双击这个).command`**（首次若提示未验证开发者：按住 `Control` 点击 -> 打开 -> 仍要打开）
   - **Linux**：终端运行 `./launch-linux.sh`
3. 脚本自动校验 `product=yudi` 与 `unlocked=yes`，约 2 秒把 `yudi-installer.img` 送入平板内存。

### 第 3 步：在平板 `2880×1800` 触控屏上点选安装
1. 约 8–15 秒后，平板亮起 **中文触控安装界面**（老用户自动识别现有 `macOS`，支持 **「无损更新（保留数据）」** 与 **「全新安装」**）。
2. 点击 **「开始」** -> 选择你的 Wi-Fi 并输入密码（如需 HTTP 代理可直接填写）。
3. 核对提示并点击确认 -> 平板自动完成下载、校验、内核链接与分区写入，完成后自动重启并免键盘直进 macOS 27.3 桌面（默认账户 `yudi` / 密码 `1234`）！

> **首次进入桌面提示**：全新安装第一次进桌面时，系统会在后台同时执行 TurnipMetal 首次着色器编译与 Spotlight 索引，头 2–3 分钟内界面加载可能偏慢，等待完成或重启一次后即可恢复流畅。

---

## 三、方式 B：离线一键刷机向导（已有本地组装镜像时使用）

如果你已经按照 [REBUILD_AND_RESTORE.md](REBUILD_AND_RESTORE.md) 在本地准备好了 `images/userdata-root.img` 与 `images/boot-yudi-macos.img`，也可使用 Release 中的 `yudi-oneclick-flasher-v1.0.1.zip`：
- 解压后把镜像放进 `images/`，双击 **`00-Windows一键刷机向导(小白双击这个).bat`** 或 **`00-macOS一键刷机向导(小白双击这个).command`**；
- 按菜单数字选择：`5`（只读自检）、`1`（首次全新安装）、`2`（15 秒保留数据无损升级 `boot`）、`3`（内存试玩）。

---

## 四、首次进入桌面后的一键优化 & 面容 ID 配置

纯净版镜像零个人数据。首次开机进入桌面后，建议完成以下 2 步：

1. **设置个人登录密码**：打开 `系统设置 → 用户与群组`。
2. **一键安装面容 ID + 日用省电/流畅优化**（约 10 秒）：
   从 Release 下载 `yudi-faceid-arm64-v1.0.1.tar.gz` 与 `install_yudi_faceid_and_tune.sh` 拷到平板任意目录，在平板终端执行：
   ```bash
   sudo bash install_yudi_faceid_and_tune.sh
   ```
   按屏幕提示在 `系统设置 → 隐私与安全性` 允许相机与「系统与 App 保护覆盖」权限后，在 `系统设置 → 面容 ID` 录入人脸即可刷脸秒解。

---

## 五、常见问题与无损恢复原厂澎湃 OS

| 问题 | 解决方法 |
| --- | --- |
| **Windows 一直停在「等待平板连接」** | 换确认支持数据传输的 USB-C 线直连主机后置口；打开 `Windows 设置 → Windows 更新 → 高级选项 → 可选更新 → 驱动程序更新` 安装 Android Fastboot 驱动（或小米 MiFlash 驱动）。 |
| **平板端 Wi-Fi 下载速度慢或连不上 GitHub** | 在平板 Wi-Fi 界面点开代理输入框，填入局域网电脑的 HTTP 代理（如 `192.168.x.x:7890`）即可加速。 |
| **升级后想回退或仅内存试玩** | `fastboot boot yudi-installer.img` 全程仅在内存运行，点「重启」不改写任何分区，立刻回到原有系统。 |
| **连续重启 7 次后偶发回到 Fastboot** | 若设备刷机前运行过 `fastboot set_active` 导致主/备 GPT 槽位字节不一致，安装器会保守跳过自动标位（不影响系统安装）；连电脑执行 `fastboot set_active a && fastboot reboot` 即可恢复。 |
| **想彻底刷回原厂小米澎湃 OS** | 双系统用户可在平板安装器里直接选 **「恢复纯澎湃 OS (`restore-android`)」** 一键字节级还原原厂 `boot` 与全盘 `userdata`；单系统用户可用小米官方线刷包 + MiFlash 选 **「全部删除」**（**切勿选「全部删除并 Lock」**）完整恢复，绝不变砖。 |

---

## 双系统分区（5 档预设 + 自定义）与系统内在线 OTA

1. **全版本 HyperOS 1–4 / 第三方 ROM / 已有 WOA/Linux 多系统兼容**：支持 raw / gzip / LZ4-legacy / LZ4-frame / XZ / Zstd 全 6 种 Android 内核与 Boot v2/v3/v4，支持动态 `userdata` 锚定 GPT、已有 WOA/Linux 多系统共存 (`android-macos-coexist`) 或回收重分、跨槽位 `boot`/`vendor_boot` 自动救援、`super` 多段 `dm-linear` 固件提取，以及 ADB Recovery / `fastbootd` 自动切换。
2. **5 档快捷分区**：平板端安装器自动根据 `256 GB / 512 GB / 1 TB` 可用空间提供 `极简安卓`（24 GB）、`推荐均衡`（64/128/256 GB）、`双系统对半`、`大安卓轻办公`、`自定义`（滑块 + `±1/8/16 GB` + 数字键盘），强制保证安卓 `>= 24 GiB` 且 macOS `>= 48 GiB`。
2. **系统内 OTA 与一键切系统**：在 macOS 内通过 `YudiStats` → **「软件更新与启动磁盘」** 或 `sudo /private/var/ngpu/sbin/yudi-ota start-ota --yes`（需电量 `>= 30%` 或接通电源）即可重启进入无损 OTA；也可通过 `yudi-ota set-next android --reboot` 一键切回小米澎湃 OS。
3. **一键问题诊断与反馈**：如遇驱动、显示、充电或系统问题，点击菜单栏 `YudiStats` → **「诊断中心 · 导出问题诊断包」**（或右键菜单栏图标选 **「收集问题诊断包…」**），桌面会生成自动脱敏的 `YudiDiag-YYYYMMDD-HHmmss.txt`（不含用户名、序列号、MAC 与路径隐私，绝不自动上传）。本地确认后可上传至 GitHub Issue（Bug Report 模板）或反馈至 **QQ 群：`513350424`**（小米pad6max onMac 交流群，二维码见 `docs/assets/qq_group_513350424_qr.png`）。
4. **开源致谢**：`UniXNU / UniXNU-sheng`、`yzddmr6/onepluspad-2pro-macos`、`fangjiejiee/xiaomi-pad-6pro-2-macos`、`mccding/RecognizeMe-piano`、`zus12873/unixnu-huanmeng`、`Droid-VM/macOS-DroidVM`、`CrossDarwin`、`Project-Silicium / mu_qcom / EDK2`、`sm8450-mainline`、`Mesa Turnip`、`LVGL`、`Apple APSL-2.0`、`a414339491-source`。
