<p align="center">
  <a href="https://github.com/UniXNU/UniXNU"><img alt="Upstream UniXNU" src="https://img.shields.io/badge/upstream-UniXNU-111111?logo=github&logoColor=white"></a>
  <a href="#支持状态与真实情况"><img alt="Device" src="https://img.shields.io/badge/device-Xiaomi%20Pad%206%20Max%2014%20(yudi)-FF6900"></a>
  <a href="#支持状态与真实情况"><img alt="SoC" src="https://img.shields.io/badge/SoC-Snapdragon%208+%20Gen%201%20(SM8475)-3253DC"></a>
  <a href="#支持状态与真实情况"><img alt="OS" src="https://img.shields.io/badge/OS-macOS%2027.3%2016K%20(26C5035r)-0A84FF"></a>
  <a href="https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/tag/v1.1.0"><img alt="Release" src="https://img.shields.io/badge/release-v1.1.0-238636"></a>
  <a href="#赞赏支持"><img alt="Sponsor" src="https://img.shields.io/badge/sponsor-WeChat-07C160?logo=wechat&logoColor=white"></a>
</p>

# xiaomi-pad6max-macos (`v1.1.0`)

**小米平板 6 Max 14（`yudi` / 骁龙 8+ Gen 1 / SM8475）裸机原生运行 macOS 27.3（`26C5035r`，16 KiB 页，XNU `12377.121.6`）。**

不是虚拟机、不是远程串流：macOS 的 XNU 内核直接驱动平板硬件，支持 14 英寸 2.8K 120 Hz 触控屏、五档 Retina HiDPI、Adreno 730 TurnipMetal GPU、8 扬声器、5 GHz Wi-Fi/蓝牙、原生触控虚拟键盘与磁吸键盘盖。

> **合规与诚实声明：**
> 1. **纯 GitHub 零编译安装、零专有文件、零个人隐私**：本公开仓库与 GitHub Release 仅发布纯开源代码、平板端在线安装器 `yudi-installer.img` 与开源预构建件，**绝不包含** Apple 系统镜像、小米/高通闭源固件或任何个人账号/隐私数据。
> 2. **全部数据来自真机实测**：下方的「支持状态与真实情况」严格区分 **✅ 已跑通**、**🟡 部分可用/有局限**、**❌ 暂不支持**，不回避首次开机着色器编译耗时、待机功耗、快充、多内存 SKU、视频硬解、外接屏等当前真实短板。

[核心更新 (`v1.1.0`)](#v110-核心更新turnipmetal-a730--零重启循环--免代理一键刷机) · [支持状态与真实情况](#支持状态与真实情况) · [小白一键刷机指南](docs/INSTALL.md) · [完整实机验收清单](docs/yudi-full-acceptance-checklist.md) · [实机截图](#实机截图) · [合规与致谢](#合规与安全声明)

---

## `v1.1.0` 核心更新（TurnipMetal A730 + 零重启循环 + 免代理一键刷机）

- **彻底修复全新安装与热重启无限重启循环（实机全链路验证）**：
  - 修复首次/重置 `Data` 卷下 `aks-keybag=1` 的 8 KiB 内核栈溢出（将 `AppleKeyStoreState` 4 KiB 槽位 I/O 迁至堆分配，`__DATA` 零增量；实测 `/private/var/.unixnu-aks-keybag-v1` 与 `identity-v1` 跨正常重启逐字节持久化）；
  - 修复热重启高 `CNTPCT >= 40s` 下蓝牙探针抢跑与 GCC `0x62010` 无锁并发投票，改为启动锚点单调计时并等待 CDC / Wi-Fi / Audio 就绪；
  - 同步修复满电 USB CDC 误断连、触控 SPI 8 ms 让出、未预链接 `__DATA <= 0x280000` 溢出门禁与 `uefi-watchdog=0`；实机完成 **从零 14 GB 一键全新安装 -> 自动重启免键盘直进桌面 -> 正常二次重启（35s 回桌面）** 全闭环。
- **Adreno 730 `TurnipMetal` 16K GPU 驱动（默认启用，保留 `NativeAdrenoMetal` 后备）**：
  - 移植开源 `TurnipMetal` 至 Adreno 730（`IR3_SINGLE_ONLY` 64 宽波前 + 16K 签名），`WindowServer` 实机加载运行；真机实测 `metal-conformance` **`353/360 = 98.06%`**、`metal-bench` 连续提交中位 **`36.21 us`**（GPU **`2.79 us`**）。
- **无键盘平板友好体验 + 全套 16K 开源用户态**：
  - 全新安装自动跳过首次管理员黑屏授权弹窗（移除 `DisabledTags;SecureToken`），免键盘自动登录直进桌面（默认账户 `yudi` / 密码 `1234`，进桌面后请自行修改密码）；
  - 预装 16K 原生触控虚拟键盘（`unixnu-osk` + `UnixNUTouchKeyboard.app`）、`YudiStats.app`、`ShengAudio.driver`、`yudi-sleepd`、`yudi-powerbtn` 与本机提取 16K Type0 签名 `bluetoothd`。
- **平板端一键在线安装器全面加固（国内免代理直连）**：
  - 电脑下载 [`yudi-installer-launcher-v1.1.0.zip`](https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/tag/v1.1.0) 双击启动 `yudi-installer.img`（`104.44 MiB`，内置全部纯开源预构建件，安装期间**无需访问 GitHub**，仅直连 Apple 官方 CDN）；
  - 安装器支持本机 `bd_m80.elf` + `regulatory.db` **5 GHz Wi-Fi 满格连接**、4 线程 × 8 MiB 并发下载与停滞重连、修复 `vroot_fast` `/dev/loop*` 块设备大小读取（`BLKGETSIZE64`）、128 B `SHNGROOT v2` + 每机独立随机 RSA-3072 `VROOTKEY` + CRC32 `SHNGDATA` 持久化；老用户支持 **保留数据无损更新**。

## `v1.0.2` / `v1.0.1` 历史基线摘要

相比 `v1.0-ultimate-16k`，本版聚焦 **日常可用性、速度与系统减负**：

1. **原生面容 ID 刷脸解锁（`RecognizeMe-yudi`）**：
   - 基于 Sony IMX596 前摄 + ArcFace CoreML，`Attempt-1` 极速唤醒（`warmup=4f/300ms`），通过持久化 `LaunchAgent` 开机自启，重启不丢失面容配置。
2. **Wi-Fi 3.2× 极速扫描 & 小程序加载提速**：
   - 内核打通 `nw_wifi_scan_frequencies` 定向单信道扫描 + 优化 WMI 驻留参数；`system_profiler SPAirPortDataType` 扫描耗时从 **`6.075 s → 1.87 s`**，单信道自动重连 ~`0.1 s`；默认配置 Wi-Fi IPv6 Link-local 消除 105 ms AAAA 等待（保留 AirDrop 链路本地地址）。
3. **纯净无代码引导 + 根治关机卡死 + VFS 缓存翻倍**：
   - 彻底消除开机顶条/代码闪现与桌面先闪后锁屏；`yudi-powerbtn` 在关机 `SIGTERM` 时自动清理死锁的 `duetexpertd`（日常运行不杀、完整保留 Launchpad），实测 **`0` 次 `shutdown_stall`**。
   - `kern.maxvnodes` 翻倍至 **`131,072`**（开机第 2 分钟已活跃 `82,034` 节点），系统设置冷启从 `2753 ms → 2081 ms`（`-672 ms`）。
4. **Adreno 730 马赛克修复 + 五档 2x Retina HiDPI + Display P3 + 动态底频**：
   - 修复 A730 SIMD32/UCHE 渲染马赛克；内置 `1024×640`～`1920×1200` 五档 2x HiDPI @ 120 Hz 与 Display P3 广色域；GPU 活跃底频提升至 `opp=3 (415 MHz)`，空闲自动回落 `opp=1 (220 MHz)`。
5. **Apple TV (9099) & Apple Music 修复 + 霍尔合盖休眠 + 后台极简清理**：
   - 内核永久保留 `AMPLibraryAgent` 并补全 `vmm-hide`，彻底解决重启后 Apple TV 报 `9099` 错误。
   - 磁吸键盘盖霍尔传感器接入 `ButtonProbe` 合盖熄屏/开盖唤醒；电池默认 5 分钟自动熄屏、插电常亮。
   - 合并/剔除 6 个冗余 `sh`/`bash`/`true` 后台登录项（含内核插件包内 3 个废旧 `org.unixnu.*` plist），「登录项 → 允许在后台运行」精简至仅 **`yudi-init` / `yudi-powerbtn` / `YudiStats` / `RecognizeMe`**；`YudiStats` 空载 CPU 降至 `0.1–0.7%`。
6. **小白无脑一键刷机向导（Windows / macOS / Linux）**：
   - 新增总向导脚本 `00-一键刷机向导`（内置官方 `fastboot`/`adb`、只读机型/BL 锁自检、全新安装 / 15 秒保留数据无损升级 / 临时试玩菜单），零命令行上手，详情见 [**安装与一键刷机指南 (`docs/INSTALL.md`)**](docs/INSTALL.md)。

---

## 支持状态与真实情况

> 严格按 2026-12-30 `v1.1.0` (`5d7e4cb`) 真机实测填写：✅ = 日常稳定可用，🟡 = 可用但有客观局限，❌ = 暂不支持。

### 系统、存储与性能

| 状态 | 项目 | 实测情况与客观说明 |
| :---: | --- | --- |
| ✅ | **核心与内存** | 骁龙 8+ Gen 1 8 核全开，16 KiB 页模式；**12 GB 机型**实机满血跑通（动态多内存 UEFI，macOS 可用 `10.13 GB`，`SIP: enabled`）；`kern.maxvnodes = 131,072` |
| 🟡 | **多内存版本适配** | 单份动态 FDT UEFI 固件自动按高通 ABL `/memory` 扩展高内存（`DarwinBoot` 动态高窗最高支持 16 GiB）：**12 GB** ✅ 实机验证通过；**8 GB / 16 GB** 🟡 架构已动态适配（作者仅持 12 GB 真机，暂未手测 8 GB / 16 GB 物理机，欢迎先纯内存启动验证反馈） |
| ✅ | **开关机与持久性** | 免键盘自动登录直进桌面（全新安装首次进桌面头 2–3 分钟内因 TurnipMetal 着色器首次编译与 Spotlight 索引会暂时偏慢，随后恢复流畅；正常二次重启约 35s 回桌面，AKS keybag/identity 跨重启持久化） |
| 🟡 | **前置摄像头 & 面容 ID** | `v1.1.0` 默认启动参数为稳定性关闭 `cdsp=0 cam=0`；手动开启后可通过 `RecognizeMe-yudi` 实现 30 fps 前摄与面容解锁 |
| ✅ | **Apple TV / Music** | 内核持久化 `AMPLibraryAgent` + `vmm-hide`，Apple TV 播放正常（不再报 `9099`） |
| 🟡 | **Apple ID / App Store** | 受苹果服务端 Absinthe / FairPlay 硬件校验策略限制，非 Apple 芯片设备登录部分云服务仍可能受限，属社区共性现象 |
| ❌ | **OTA 更新 / FileVault / x86** | 暂不支持系统在线更新、FileVault 磁盘加密与 Rosetta 2 (x86_64) 应用；仅支持原生 `arm64` 应用 |
| ❌ | **Android 双系统共存** | 暂未实现类似一加平板 2 Pro 的分区表级三系统菜单；首次安装写入 `userdata` 会清空原厂数据，随时可用小米官方线刷包无损刷回澎湃 OS |

### 显示、图形与多媒体

| 状态 | 项目 | 实测情况与客观说明 |
| :---: | --- | --- |
| ✅ | **内置屏幕** | 14 英寸 `2880×1800` **真 120 Hz** 硬件直出（`dpu81 err=0`）、五档 2x Retina HiDPI、Display P3 广色域、零刘海占位 |
| ✅ | **Adreno 730 GPU** | **`TurnipMetal` (16K, `IR3_SINGLE_ONLY`)** 默认启用，`metal-conformance` 实测 **`353/360 = 98.06%`**，`metal-bench` 提交中位 `36.21 us`；保留 `NativeAdrenoMetal` 后备 |
| ✅ | **8 扬声器 + 4 麦克风** | Hexagon ADSP + 8× `CS35L43` SmartPA + 4× DMIC + `ShengAudio.driver` CoreAudio 全双工收放 |
| ✅ | **前置摄像头** | Sony IMX596 10-bit RAW10 -> 3×3 CCM 彩色 ISP -> 虚拟 UVC，Photo Booth / Face ID 实测 **`30 fps`**，与 CDSP NPU 零冲突共存 |
| 🟡 | **视频播放与解码** | 网页与本地视频通过软件 VideoToolbox 在 120 Hz 流畅播放；高通 Venus VPU 2.0 硬件编解码闭环尚未完全打通 |
| ❌ | **USB-C 外接显示器** | DP Alt-Mode 外接视频输出暂未适配 |

### 输入、连接与电源

| 状态 | 项目 | 实测情况与客观说明 |
| :---: | --- | --- |
| ✅ | **Wi-Fi (WCN6855)** | 5 GHz 开机自连（实测信道 149 `-33 dBm` / `866 Mbps` 协商速率），安装器内同步支持 `bd_m80.elf` 满格 5 GHz 扫描直连 |
| ✅ | **蓝牙 (WCN6855)** | 3.2 Mbps HCI，原生识别 `State: On`，支持 A2DP 音频 / HID 键鼠 / GATT |
| ✅ | **触控屏与实体按键** | NT36532 精准触控；音量+/音量-/电源键 PDC v2.7 轮询零冲突，支持电源键短按熄屏/唤醒 |
| ✅ | **传感器与 NPU** | SLPI 光感（自动亮度）+ 重力（自动旋转）；Hexagon v69 CDSP NPU（`FastRPC 2.9–3.7 ms`，1 MiB 零拷贝 SMMU Tensor） |
| 🟡 | **磁吸键盘 & 触控板** | 键盘输入与霍尔合盖休眠/开盖唤醒正常；触控板原生多指手势仍在持续调优；手写笔压感暂未适配 |
| 🟡 | **待机功耗与休眠** | 当前为轻量锁屏息屏待机（电池默认 5 分钟熄屏 + GPU 降频至 220 MHz），尚未实现 SoC 深度断电 S3 休眠，隔夜长待机耗电高于深度睡眠方案，长时间不用建议直接关机 |
| 🟡 | **电池与快充** | PMIC GLINK 实时电量/电压/电流/温度遥测完整；小米私有 67W MiPPS 快充握手尚未完全接管，充电功率受默认 USB PD 协商限制（暂未达稳定 40W） |
| 🟡 | **定位服务 (CoreLocation)** | 非官方设备缺乏 Apple Wi-Fi 定位票据，依赖精确系统定位的第三方应用仍受限 |

---

## 小白零编译一键安装与无损升级

请阅读完整的新手向导：[**安装、一键刷机与恢复指南 (`docs/INSTALL.md`)**](docs/INSTALL.md)

- **公开 GitHub Release [`v1.1.0`](https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/tag/v1.1.0)** 提供：
  - **`yudi-installer-launcher-v1.1.0.zip`**（Windows / macOS / Linux 小白双击启动包，内置官方 `fastboot` 并支持自动拉取 `yudi-installer.img`）
  - **`yudi-installer.img`**（`104.44 MiB`，纯开源平板端 `2880×1800` 中文触控在线安装器：内置全部纯开源 16K 预构建件、支持 5 GHz Wi-Fi 直连 Apple 官方 CDN 下载组装，支持全新安装与保留数据更新）
  - **`yudi-prebuilt-kernel-v1.1.0.tar.zst`** / **`yudi-prebuilt-boot-v1.1.0.tar.gz`**（多内存动态 UEFI + 干净基础 ADT）/ **`yudi-prebuilt-userland-v1.1.0.tar.gz`**（纯开源 16K `TurnipMetal` / 虚拟键盘 / 音频 / 工具预构建件）+ **`PREBUILT-SHA256SUMS`**
  - **`yudi-faceid-arm64-v1.0.1.tar.gz`** + **`install_yudi_faceid_and_tune.sh`**（可选开源 `RecognizeMe-yudi` 面容 ID）
- 仅需解压启动包、平板进 Fastboot、双击 **`00-Windows一键启动平板在线安装器(小白双击这个).bat`** 或 **`00-macOS一键启动平板在线安装器(小白双击这个).command`**，余下全在平板触控屏完成。

---

## 实机截图

| 平板端 2880×1800 在线触控安装器 | 桌面 + 虚拟键盘 + YudiStats |
| :---: | :---: |
| <img src="docs/assets/yudi_06_on_tablet_installer.jpg" alt="On-Tablet 2880x1800 LVGL Installer" width="410"> | <img src="docs/assets/yudi_02_desktop_virtual_kb.jpg" alt="macOS 27.3 Desktop and Virtual Keyboard" width="410"> |
| **2880×1800 五档 Retina HiDPI 设置** | **Adreno 730 NativeMetal + 磁吸键盘** |
| <img src="docs/assets/yudi_03_display_settings.jpg" alt="Display Retina HiDPI Settings" width="410"> | <img src="docs/assets/yudi_04_metal_gpu_testufo.jpg" alt="Adreno 730 NativeMetal Safari TestUFO" width="410"> |

<p align="center">
  <img src="docs/assets/yudi_05_yudistats_telemetry.jpg" alt="YudiStats Live Hardware Telemetry" width="540">
</p>

---

## 快速自检（Python 3.9+，零第三方依赖）

```sh
python3 -m unittest discover -s tests -t . -v
```

---

## 合规与安全声明

- **Pure Source / Zero Proprietary Blobs**：本仓库与公开 Release 严格排除 Apple macOS 系统文件（IPSW / DMG / `.aea` / `userdata-root.img` / 预链接 `kernel.macho` / `trustcache`）、小米/高通/联咏/Nanosic 闭源固件、本机序列号、SSH 私钥与任何个人隐私信息。
- **Bring Your Own Files**：所有构建与打包脚本均要求用户自行提供合法获取的本地系统文件，并仅做完整性校验。
- **Security Intact（安全红线）**：绝不弱化或禁用 Code Signing / AMFI / SIP / APFS Seal（禁止 `cs_enforcement_disable`、`amfi_get_out_of_my_way`、`CONFIG_XNU_NATIVE_AES`）。详见 [NOTICE](NOTICE)。

---

## 致谢

本项目深度受益于以下开源项目与社区探索：

- [UniXNU](https://github.com/UniXNU/UniXNU) 及 [UniXNU-sheng](https://github.com/UniXNU/UniXNU-sheng) 核心团队
- [onepluspad-2pro-macos](https://github.com/yzddmr6/onepluspad-2pro-macos) 在文档透明度、模块化架构与用户引导上的开源范式
- [RecognizeMe-piano](https://github.com/mccding/RecognizeMe-piano) 在非 Apple 芯片 macOS 面容解锁上的开源工作
- [unixnu-huanmeng](https://github.com/zus12873/unixnu-huanmeng)、[macOS-DroidVM](https://github.com/Droid-VM/macOS-DroidVM) 与 [CrossDarwin](https://github.com/CrossDarwin) 社区

---

## 赞赏支持

如果本项目对你的 ARM64 / Qualcomm 移植探索有所帮助，欢迎扫码请我喝杯咖啡。

<p align="left">
  <img src="docs/assets/wechat_sponsor.jpg" alt="微信赞赏码" width="260">
</p>

## 许可证

---

## 双系统共存（macOS + 小米澎湃 OS）与系统级在线 OTA

- **原生 Apple Silicon 风格启动切换器（`YudiStartStage` / `YDSTART1`）**：原生 `2880×1800` 横屏 `120 Hz` 纯黑 `#000000` 界面，居中呈现拉丝铝合金 `macOS` 磁盘、拉丝铝合金 `小米澎湃 OS` 磁盘与银色精密齿轮 `选项`（安装与在线更新），配备白色胶囊 `继续` 按钮、5 秒自动启动白条与防循环重启 `PMK8350 SDAM NextStart` 保护。
- **5 档快捷分区 + 自由自定义**：平板端 LVGL 安装器自动识别 `8 GB / 12 GB / 16 GB` 内存与 `256 GB / 512 GB / 1 TB` 存储，提供 `极简安卓`、`推荐均衡`、`双系统对半`、`大安卓轻办公`、`自定义` 5 档分区方案（安卓 `>= 24 GiB`，macOS `>= 48 GiB`，4 MiB 对齐，备份 GPT 优先原子写入与自动回滚）。
- **系统级无损 OTA 更新**：在 macOS 内打开菜单栏 `YudiStats` → **「软件更新与启动磁盘」** 或终端运行 `sudo /private/var/ngpu/sbin/yudi-ota start-ota --yes`，自动通过国内加速镜像（`ghfast.top` / `gh-proxy.org` / GitHub 直连）检测 `yudi-ota-manifest.json`，在电量 `>= 30%` 或接通电源门禁通过后一键重启进入无损更新，100% 保留 `userdata`（澎湃 OS）、`macos` 数据与原厂引导备份。
- **全程无键盘开箱 & 触控反馈说明**：首次开机自动登录并呼出触控键盘，无需外接键鼠；马达触控反馈（`haptics_pulse`）为可选硬件增强，若当前内核未挂载 `/sys/class/leds/vibrator` 则自动静默降级为无操作。
- **全版本 HyperOS 1–4 / 第三方 Root ROM / 已有双或多系统通用兼容**：
  - 完整支持 raw ARM64、gzip、LZ4-legacy、LZ4-frame（含 64 KiB 关联块）、XZ/LZMA、RFC 8878 Zstandard 全部 6 种 Android 内核压缩格式及 Boot Header v2/v3/v4（含 Magisk/KernelSU/APatch 与 `init_boot` 布局），自动识别并拒绝将第三方 WOA/EDK2 UEFI 误当作 Android 内核；
  - LUN 0 GPT 采用动态 `userdata` 锚定（自动适配 HyperOS 3–4 新增前置分区并强制保护 `persist/super/modemst` 等出厂分区不可改写），支持已有 WOA/Linux 多系统「保留共存 (`android-macos-coexist`)」或「整盘回收重分」；
  - 跨槽位自动救援（`boot_a`/`boot_b`、`vendor_boot_a`/`vendor_boot_b`）与多段 `super` LP (`dm-linear`) 固件提取；电脑端启动器自动处理 ADB `device`/`recovery`（TWRP/OrangeFox）、`fastbootd`（`is-userspace: yes` 自动退回 Bootloader）及 `yudi_*` 区域代号。

### 实机双系统验收清单（Tier 3 Real-Hardware Checklist）
1. `fastboot boot yudi-installer.img` 进入原生 macOS 系统设置侧边栏风格 LVGL 安装界面，核验 RAM (`8/12/16 GB`)、UFS 容量、实时电量与 `5G` Wi-Fi 频段标识。
2. 选择 5 档预设或自定义分区完成双系统安装，重启验证 `YudiStartStage`（2880×1800 纯黑 120Hz）可自由切入 `macOS` 与 `小米澎湃 OS`（KeyMint FBE 解密正常）。
3. 在 macOS 内通过 `YudiStats` / `yudi-ota set-next android --reboot` 验证一键切澎湃 OS、以及 `start-ota --yes` 验证无损 OTA（数据与双系统引导 100% 保留）。
4. 验证 `restore-android` 可字节级还原原厂 `boot_<slot>` 并合并全盘 `userdata` 回到纯澎湃 OS。

### 问题反馈与社区交流

- **QQ 交流反馈群**：**`513350424`**（小米pad6max onMac 交流群）

<p align="left">
  <img src="docs/assets/qq_group_513350424_qr.png" alt="小米pad6max onMac 交流群 513350424" width="220" />
</p>

### 开源致谢（Open-Source Credits）

本项目站在以下优秀开源项目与社区开发者的肩膀上，特此诚挚致谢：
- **UniXNU** (`UniXNU/UniXNU`) & **UniXNU-sheng** (`UniXNU/UniXNU-sheng`)
- **yzddmr6** (`yzddmr6/onepluspad-2pro-macos`)
- **fangjiejiee** (`fangjiejiee/xiaomi-pad-6pro-2-macos`)
- **mccding** (`mccding/RecognizeMe-piano` & `Snapdragon8Elite-Hackintosh`)
- **zus12873** (`zus12873/unixnu-huanmeng`)
- **Droid-VM** (`Droid-VM/macOS-DroidVM`)
- **CrossDarwin** (`CrossDarwin`)
- **Project-Silicium / mu_qcom / TianoCore EDK2**、**sm8450-mainline**、**Mesa 3D / Freedreno Turnip**、**LVGL**、**Apple Open Source (APSL-2.0)**
- 本项目维护者：**a414339491-source** (`a414339491-source/xiaomi-pad6max-macos`)

本仓原创脚本、工具、配置与文档采用 [MIT 许可证](LICENSE)；内核驱动与 UEFI 衍生代码采用 `BSD-2-Clause-Patent`，完整第三方归属见 [NOTICE](NOTICE)。
