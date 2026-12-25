<p align="center">
  <a href="https://github.com/UniXNU/UniXNU"><img alt="Upstream UniXNU" src="https://img.shields.io/badge/upstream-UniXNU-111111?logo=github&logoColor=white"></a>
  <a href="#硬件支持进度与真实状态"><img alt="Device" src="https://img.shields.io/badge/device-Xiaomi%20Pad%206%20Max%2014%20(yudi)-FF6900"></a>
  <a href="#硬件支持进度与真实状态"><img alt="SoC" src="https://img.shields.io/badge/SoC-Snapdragon%208+%20Gen%201%20(SM8475)-3253DC"></a>
  <a href="#硬件支持进度与真实状态"><img alt="OS" src="https://img.shields.io/badge/OS-macOS%2027.3%2016K%20(26C5035r)-0A84FF"></a>
  <a href="https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/tag/v1.0-ultimate-16k"><img alt="Release" src="https://img.shields.io/badge/release-v1.0--ultimate--16k-238636"></a>
  <a href="#赞赏支持"><img alt="Sponsor" src="https://img.shields.io/badge/sponsor-WeChat-07C160?logo=wechat&logoColor=white"></a>
</p>

# xiaomi-pad6max-macos (`v1.0-ultimate-16k`)

**Xiaomi Pad 6 Max 14（`yudi` / Qualcomm SM8475 / Snapdragon 8+ Gen 1 / 12 GB LPDDR5）裸机运行 16 KiB 混合架构 macOS 27.3（`26C5035r`，XNU `12377.121.6`）的开源硬件移植工程。**

> **工程与诚实声明：** 本仓库仅托管纯开源板级内核驱动、SM8475 模块化补丁（`scripts/yudi_patches/`）、构建安全门禁、56 项自动化测试与文档，**不含任何 Apple 系统文件或厂商闭源固件**。所有数据均来自 `stage102-16k-ultimate-gold` 实机实测，已跑通项与未解决/硬件受限项均如实公开，绝不虚标。

<p align="center">
  <img src="docs/assets/yudi_06_ultimate_benchmarks.png" alt="Xiaomi Pad 6 Max 14 macOS 27.3 16K Ultimate Gold Real Hardware Benchmarks" width="840">
</p>

> **实机演示视频与高清测试图集：** 请前往 [**`v1.0-ultimate-16k` Release 页面**](https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/tag/v1.0-ultimate-16k) 下载观看剪辑版实机演示视频 `yudi-macos27-ultimate-demo.mp4`（1440×900 H.264，含实拍 120 Hz 触控交互、YudiStats 实时传感器遥测与实测跑分看板）。

---

## `v1.0-ultimate-16k` 终极版核心突破

1. **根治实体音量键卡死退回 Fastboot（SM8475 PDC v2.7 纯轮询架构）**：
   - 定位根因：SM8475 实际为 **PDC v2.7（`0x20700`）** 且 `kCnfg = 0x0c42d000` 在 16 KiB 页下非页对齐；启用电平触发 `SPI 481` 硬中断会导致非 APPS 归属 APID 触发 TZ XPU 异常与不可屏蔽中断风暴。
   - 修复方案：`mapWindow()` 强制 16 KiB 页对齐 + 保持 PDC pin 1 屏蔽 + `20 ms (50 Hz)` 只读 `kRtSts` 轮询观察模式（`buttons st=3 irq=0 pon=407 gpio=434 pdc=0x20700 err=0`），并保留锁屏状态下短按电源键即刻熄屏（`kIOPMSleepNow`）。
2. **前置摄像头 10-bit 彩色 ISP + 批量 UVC + CDSP 零冲突共存**：
   - 新增独立 freestanding C 驱动 `package/YudiCamIsp.c`（`-O2` 编译）：完整 10-bit MIPI RAW10 解包、10-bit 黑电平扣除（`blk=64`）、7/8 时间域 EMA 平滑 AE/AWB、单位行和 **3×3 定点 sRGB 色彩校正矩阵（CCM）** 与 **1024 项 IEC 61966-2-1 Gamma LUT**，外加每 8 帧闭环硬件曝光/模拟增益调节（支持至满帧 `VTS 6260` 行 / `16×` 增益）。
   - `qcom_camera_copy_yuy2` 移出全局锁 + `ShengVirtualUvc` Bulk-IN **8 槽合批完成**，实机 Photo Booth 稳定输出 **`30.0 fps`（`aborts=0`）**。
   - **关键共存修复**：在 `qcom_cam_pipeline_bringup()`（开机 `T+5s`）预先静态绑定 `apps-smmu` Camera IFE SMRs（`bank 22`），先于 CDSP（`T+35s`）就绪，彻底消除 CDSP 运行中打开摄像头触发 SMMU 冲突重启的问题。
3. **Hexagon v69 CDSP NPU 开机自启 + 连续 FastRPC + 零拷贝 SMMU Tensor**：
   - 修复 `YudiCdsp.h` 用户态 RPC 线程 `tid = 101 + (seq & 7)`（与后台 listener `tid=100` 彻底解耦），开机 `35 s` 后静默拉起 **`cdsp st=9`（`64 ms` 就绪、`cb=(22/22)`）**。
   - 实机与 Photo Booth 并发运行 3 次 `/var/ngpu/bin/yudi-npu-cli bench` 全部 `rc=0`，延迟 **`2.92 ms / 3.71 ms / 3.64 ms`**，零拷贝 Stage-1 SMMU Tensor **`1024 KiB @ iova=0x2fa000000`** 稳定通过。
4. **极速冷启、着色器预热、GPU 拖拽加速与 `< 1s` 应用启动**：
   - 开机至桌面 + SSH 缩短至 **`33 s` 内核运行时间（Fastboot 起 `41 s`）**；关闭 TAL 崩溃自动重开大量后台 App，精简 40+ 项无用系统遥测/Siri 后台守护进程（完整保留 Launchpad、虚拟键盘、小组件、Wi-Fi/蓝牙与苹果基础服务）。
   - 新增 `com.yudi.prewarm` 后台守护进程（`tools/tuning/yudi-prewarm.sh`）开机顺序预热 `NativeAdrenoMetalV2` 着色器缓存进 APFS 页缓存；开启 `gpu-dcvs-display-top=1` + `gpu-dcvs-active-min=7` + `2000 ms` 升频窗口提升窗口拖拽跟手度。
   - 实机应用冷/预热启动耗时：**计算器 `0.190 s`**、**备忘录 `0.257 s`**、**文本编辑 `0.419 s`**、**Safari `0.798 s`**、系统设置 `1.334 s`。
5. **5 轮全仓代码精修与 56 项自动化测试**：
   - 全仓 40 个 Python 文件编译零错误、所有 freestanding C 驱动 `-Wall -Wextra -Werror` 零警告通过、0 处 16K 非对齐 MMIO 映射、0 处低 4 GiB 物理掩码违规、**56/56 单元测试与 C 集成测试全绿**。

---

## 实机测试图集

| UniXNU 16K UEFI 引导 | 桌面 + 灵动岛 + 虚拟键盘 + YudiStats |
| :---: | :---: |
| <img src="docs/assets/yudi_01_unixnu_boot.jpg" alt="UniXNU 16K Boot" width="410"> | <img src="docs/assets/yudi_02_desktop_virtual_kb.jpg" alt="macOS 27.3 Desktop and Virtual Keyboard" width="410"> |
| **2880×1800 Retina HiDPI 显示器设置** | **Adreno 730 NativeMetal V2 + 磁吸键盘** |
| <img src="docs/assets/yudi_03_display_settings.jpg" alt="Display Retina HiDPI Settings" width="410"> | <img src="docs/assets/yudi_04_metal_gpu_testufo.jpg" alt="Adreno 730 NativeMetal Safari TestUFO" width="410"> |

<p align="center">
  <img src="docs/assets/yudi_05_yudistats_telemetry.jpg" alt="YudiStats Live Hardware Telemetry" width="540">
</p>

---

## 硬件支持进度与真实状态

已上机实测通过的功能与硬件受限/待攻关项严格分开标注：

| 子系统 | 状态 | 实测数据与客观说明 |
| --- | :---: | --- |
| **启动与内存（12 GB 物理 SKU）** | 实机验证（含物理上限说明） | **33 s** 内核进桌面 + SSH（41 s wall-clock）；本机实测为 **12 GB LPDDR5** 硬件版本，受高通 XBL/TZ/PIL 低 2 GiB + 256 MiB HYP + 顶部保留区限制，OS 物理可用上限 **`hw.memsize = 9.125 GiB`（`9,797,894,144 B`）**（12 GB 物理内存下无法达成 ≥11 GiB 空闲）；精简后台后空闲+可回收达 **`4.21 GiB`**（`Swapouts = 0`） |
| **显示管线（DPU 8.0.5 + 双 DSI DSC 1.1）** | 实机验证 | `2880×1800` **真 120 Hz**（`dpu st=3 fr=120/1000550us per=8280us`）100% 零拷贝硬件直出、`panel esd=(0,0) rec=0` 零闪黑、已移除原生屏幕刘海占位（Clean Dynamic Island） |
| **GPU（Adreno 730v3 + NativeMetal V2）** | 实机验证 | `WorkingSet 2048 MB`、`ir3-debug=noaliastex`、`gpu-dcvs-active-min=7` + `gpu-dcvs-display-top=1`；开机自动预热着色器，应用启动 `< 1 s`、窗口拖拽跟手 |
| **Hexagon v69 CDSP NPU** | 实机验证 | 开机 `T+35s` 自动拉起（`cdsp st=9 rdy=64ms cb=(22/22)`），与摄像头并发运行 3× FastRPC Ping 均 **`2.92–3.71 ms (rc=0)`**，支持 **`1024 KiB` 零拷贝 Stage-1 SMMU Tensor** |
| **前置摄像头（Sony IMX596 + 虚拟 UVC）** | 实机验证 | `2592×1472 RAW10` 硬件采集 -> 10-bit 3×3 CCM 彩色 ISP + 闭环 AE/AWB -> 8 槽合批虚拟 UVC，Photo Booth 实测 **`30.0 fps`（`aborts=0`）**，与 CDSP NPU 零冲突共存；后置 S5KJN1 / 景深 SC202CS 已探测在线 |
| **实体按键（音量+/音量-/电源键）** | 实机验证 | SM8475 PDC v2.7 16K 页对齐 + 纯轮询模式（`buttons st=3 irq=0 pdc=0x20700 err=0`），彻底根治按音量键卡死退回 Fastboot；锁屏短按电源键即刻熄屏唤醒正常 |
| **8 扬声器 + 4 麦克风（ADSP + CS35L43）** | 实机验证 | Hexagon ADSP `143 ms` 就绪，8× `CS35L43` SmartPA + 4× DMIC + `ShengAudio.driver` CoreAudio 原生输出 |
| **Wi-Fi（QCA6490 / WCN6855）** | 实机验证 | 5 GHz 开机自连 + 64-MPDU `ADDBA` + 256 槽 DMA 池，实测 HTTP RX **`127.8 Mbps`** / SSH TX **`104.0 Mbps`**，`dma-alloc failed 0` |
| **蓝牙（WCN6855）** | 实机验证 | `hsuart0@0x894000` + 3.2 Mbps HCI，`system_profiler` 原生识别 `State: On`，支持 A2DP / HID / GATT |
| **SLPI 传感器（光感 ALS + 重力）** | 实机验证 | `slpi st=12 err=0`（`134 ms` 就绪），持续输出 `ams TCS3701` 环境光与 `Bosch BMI3x0` 加速度计，联动 `YudiStats` 自动亮度/旋转 |
| **触摸屏（Novatek NT36532）** | 实机验证 | QUP0 SE4 SPI4 `28800×18000` 精准映射，支持面板恢复自动重载固件 |
| **电池与充电（PMIC GLINK）** | 实机验证 | 实时上报电量、电压、电流、温度与充电状态（外接输入功率受固件默认协商限制，待后续快充协议扩展） |
| **磁吸键盘 & 触控板（Nanosic 803）** | 部分可用 | 键盘输入与合盖休眠正常；Apple 原生 `Magic Trackpad 2` 多指手势协议仍在持续调优中 |
| **视频硬解（Qualcomm Venus / Iris）** | 软解可用 / 硬解待完善 | 网页与本地视频通过软件 VideoToolbox 在 120 Hz 流畅播放；高通 Venus/Iris 硬件 H.264/HEVC 解码管线尚未接入完整 VideoToolbox 闭环 |
| **Apple ID / Mac App Store** | 受苹果服务端校验限制 | 即使已配置 `vmm-hide` / `AKS` 持久化，非 Apple 芯片设备仍可能被苹果服务端 Absinthe / FairPlay 硬件校验拦截提示“无法联系服务器”，属社区共性限制 |
| **锁屏 Liquid Glass 时钟渲染** | 已知轻微视觉瑕疵 | macOS 27 锁屏大号 Liquid Glass 时钟在 Adreno 730 Turnip 下存在轻微字形重叠渲染瑕疵，不影响解锁与电源键熄屏/亮屏功能 |

---

## 仓库结构

- `package/`：板级内核驱动源码
  - `YudiCamIsp.c` / `YudiCameraProbe.cpp` / `ShengVirtualUvc.cpp`：SM8475 Titan 680 10-bit 彩色 ISP、IMX596/S5KJN1 探测与 8 槽合批虚拟 UVC 1.1 驱动
  - `YudiCdsp.h` / `YudiCdspService.cpp` / `YudiCdspAbi.h`：Hexagon v69 CDSP NPU、FastRPC 与零拷贝 Stage-1 SMMU Tensor 服务
  - `YudiSlpi.h` / `YudiSlpiFastrpc.h`：Hexagon SLPI 传感器协处理器与 `apps_std` FastRPC
  - `YudiTouchProbe.cpp` / `YudiTrackpadMT.h`：Novatek NT36532 触控与 Nanosic 803 多点触控板协议
  - `YudiPanelEsd.cpp` / `YudiDsiPacket.h` / `YudiPanelM80Init.h` / `YudiPanelM80Pps.h`：双 DSI 120 Hz 面板 ESD 与硬件校准 DSC 1.1 PPS
  - `YudiAudioProbe.cpp` / `YudiAudioReach.c` / `YudiCs35l43.c` / `YudiBattery.cpp` / `YudiBattmgr.c`：Hexagon ADSP 8 扬声器音频与 PMIC GLINK 电池驱动
  - `YudiUsbCdc.cpp` / `BootWatchdogPolicy.c`：USB-CDC 双口控制台/调试桥与启动策略/后台精简表
- `scripts/`：SM8475 模块化补丁（`scripts/yudi_patches/`）、本地 Prelink、安全门禁与自动回滚部署脚本（`deploy_yudi_kernel.py`、`verify_and_boot_yudi.sh`、`build_yudi_boot_image.py`）
- `tools/`：宿主机工具、`YudiStats` 状态栏监控、`yudi-npu-cli`、开机着色器预热守护（`tools/tuning/yudi-prewarm.sh`、`com.yudi.prewarm.plist`）
- `tests/`：56 项自动化单元测试与 C 驱动集成校验套件
- `docs/`：[原生体验路线图](docs/NATIVE_EXPERIENCE_GAP_AND_ROADMAP.md)、[重建与恢复手册](docs/REBUILD_AND_RESTORE.md)、[启动可靠性记录](docs/BOOT_RELIABILITY_LOG.md)、[系统架构说明](docs/ARCHITECTURE.md)

---

## 快速自检（Python 3.9+，零第三方依赖）

```sh
python3 -m unittest discover -s tests -t . -v
python3 yudi_cli.py preflight configs/board-macos-26C5035r.toml configs/yudi_macos_26C5035r_defconfig
python3 yudi_cli.py audit
```

---

## 合规与安全声明

- **Pure Source / Zero Proprietary Blobs**：本仓库与 Release 严格排除 Apple macOS 系统文件（IPSW / DMG / `.aea` / trustcache / kernelcache）、小米/高通/联咏/Nanosic 闭源固件、编译生成的启动镜像（`*.img`）、本机根卷策略、`unique_chip_id`、SSH 私钥与任何个人隐私信息。
- **Bring Your Own Files**：所有构建脚本均要求用户自行提供合法获取的本地文件，并仅做 SHA-256 校验。
- **Security Intact（安全红线）**：绝不弱化或禁用 Code Signing / AMFI / SIP / APFS Seal（禁止 `cs_enforcement_disable`、`amfi_get_out_of_my_way`、`CONFIG_XNU_NATIVE_AES`）。详见 [NOTICE](NOTICE)。

---

## 致谢

本项目深度受益于以下开源项目与社区探索：

- [UniXNU](https://github.com/UniXNU/UniXNU) 及 [UniXNU-sheng](https://github.com/UniXNU/UniXNU-sheng) 核心团队
- [unixnu-huanmeng](https://github.com/zus12873/unixnu-huanmeng) 在 macOS 27.3 工程化、显示/触控与多子系统上的持续推进
- [onepluspad-2pro-macos](https://github.com/yzddmr6/onepluspad-2pro-macos) 在模块化架构与原生多点触控板上的开源实践
- [macOS-DroidVM](https://github.com/Droid-VM/macOS-DroidVM) 与 [CrossDarwin](https://github.com/CrossDarwin) 社区

---

## 赞赏支持

如果本项目对你的 ARM64 / Qualcomm 移植探索有所帮助，欢迎扫码请我喝杯咖啡。

<p align="left">
  <img src="docs/assets/wechat_sponsor.jpg" alt="微信赞赏码" width="260">
</p>

## 许可证

本仓原创脚本、工具、配置与文档采用 [MIT 许可证](LICENSE)；内核驱动与 UEFI 衍生代码采用 `BSD-2-Clause-Patent`，完整第三方归属见 [NOTICE](NOTICE)。
