# Xiaomi Pad 6 Max 14 (`yudi`, SM8475) macOS 27.3 完整实机验收清单

本文档提供 **Wave 1 + Wave 2 统一发布版** 的标准化实机验收步骤与客观通过判据，覆盖 8/12/16 GB 全内存档位、双系统安装/无损 OTA、顶栏状态栏 `YudiStats.app`、120 Hz HiDPI 显示、Touch ID、8 扬声器立体声、Wi-Fi/AirDrop/蓝牙及 Iris2 4K60 硬件解码。

---

## 1. 启动与内存档位（8 GB / 12 GB / 16 GB）

| 序号 | 验收项 | 操作 / 验证命令 | 通过标准 |
| :---: | :--- | :--- | :--- |
| 1.1 | 冷启动进入桌面 | 开机选择 `macOS` 启动项 | 无 Kernel Panic / SError，进入登录界面并顺利到达桌面 |
| 1.2 | 物理内存自动识别 | `sysctl -n hw.memsize` & 顶栏 `YudiStats` 内存卡片 | 与设备实机档位一致（8 / 12 / 16 GB），无截断或硬编码 |
| 1.3 | 16K 页与内核安全底线 | `sysctl -n hw.pagesize` & `sysctl -n kern.bootargs` | `16384`，无 `cs_enforcement_disable` / `amfi_get_out_of_my_way` |

## 2. 顶栏状态栏 `YudiStats.app`（自启 + 充电 + 性能 + 温度 + 显示）

| 序号 | 验收项 | 操作 / 验证命令 | 通过标准 |
| :---: | :--- | :--- | :--- |
| 2.1 | 每次开机自动启动 | 重启进入桌面后不手动打开任何 App；`launchctl list \| grep com.yudi.stats` | 顶栏右侧自动出现固定宽度 `CPU / RAM / SSD / ↑↓` 状态栏图标，弹窗点击正常展开且不超出屏幕下边缘（可滚动） |
| 2.2 | 充电遥测与协议 | 插入普通 USB-C 与小米原装 MiPPS 充电器；对比 `ioreg -r -c ShengBattery -w0` | 正确显示 USB 输入 `V/A/W`、电芯 `V/A/W`、`FCC / ICL / 温控档位`、认证状态及 `MiPPS / USB-PD / USB-PD PPS`；当 `SmartChgSupported=0` 时自动隐藏无效限充/旁路按钮 |
| 2.3 | 性能与 GPU/VPU | 打开 `YudiStats` 弹窗查看 CPU/GPU/视频硬解 | 实时显示 SM8475 3 簇频率（`E / M / X2`）、Adreno 730 频率与占用、`NativeMetal / TurnipMetal` 标识及 `Iris2` 解码计数；低电量切换与 `kern.unixnu_power_mode` 同步 |
| 2.4 | 4 区温度显示 | 高负载（视频/GPU）下观察 `YudiStats` | CPU 卡片顶部温度徽章与「温度与显示」卡片 4 区（`CPU / GPU / SoC / 电池`）数值合理（如室温 25–45 °C，绝无 `-242°C` 异常值） |
| 2.5 | 显示亮度与 5 档 HiDPI | 拖动亮度滑块；依次点击 `1024 / 1280 / 1440 / 1680 / 1920` HiDPI 按钮 | 亮度丝滑变化且最低不黑屏（手动 ≥15%，自动亮度 ≥25%）；5 档 16:10 2x HiDPI 切换流畅且显示真实面板刷新率（如 `120.28 Hz`，不受空闲降频 `vsync_hz=30/60` 干扰） |
| 2.6 | AppleVendor HID 传感器与一键诊断中心 | `sysctl kern.yudi_telemetry \| grep hid_sensors`；在 `YudiStats` 点击「导出问题诊断包」或右键状态栏图标选「收集问题诊断包…」 | `hid_sensors pub=7` 正常发布（4 路 SoC 温度 + 电池温度/电流/电压，供第三方温控工具读取）；桌面生成已脱敏的 `YudiDiag-*.txt`（不含用户名、序列号、UUID、MAC 及 `/Users/`/`/Volumes/` 明文路径）并自动本地打开，绝不自动上传 |

## 3. 显示、自动亮度与自动旋转

| 序号 | 验收项 | 操作 / 验证命令 | 通过标准 |
| :---: | :--- | :--- | :--- |
| 3.1 | 120 Hz `DisplayProductID-a00e` | 系统设置 → 显示器；`ls /Library/Displays/Contents/Resources/Overrides/DisplayVendorID-610/` | 仅存在 `DisplayProductID-a00e`（旧 `756e6b6e` 已清理），显示 5 档 16:10 缩放且刷新率为 120 Hz |
| 3.2 | 旋转与磁吸键盘联动 | 开启自动旋转并旋转平板；接上官方磁吸键盘 | 横竖屏 0°/90°/180°/270° 自动切换；接入磁吸键盘后自动暂停旋转 |

## 4. Goodix Touch ID（一键安装 / OTA 已默认启用 `fingerprint=1`）

| 序号 | 验收项 | 操作 / 验证命令 | 通过标准 |
| :---: | :--- | :--- | :--- |
| 4.1 | 26 步录入 + 边缘微调 | 系统设置 → 触控 ID 与密码 → 添加指纹 | 完整走完 26 步进度与边缘捕获；过快/重复区域提示友好、进度不归零 |
| 4.2 | 录入/解锁中删除指纹不卡死 | 在验证或录入弹窗期间删除已有指纹 | 立即响应删除，无 `cmdQ` 死锁或超时 |
| 4.3 | 锁屏与密码弹窗解锁 | 首次密码解锁后锁屏，再按电源键用指纹解锁；测试系统设置授权弹窗 | 锁屏指纹稳定解锁（ACM + AKS `BioUnlocked` 生效），未出现首次冷启动绕过密码 |
| 4.4 | 连续识别与 1064 自动恢复 | 连续 10 次轻触/偏心按压后再正常按压 | 不卡死在 `MODE_IMAGE`，抬手后 2.5 s 内或下一次按压稳定恢复识别 |

## 5. 8 扬声器立体声 / 环绕音频

| 序号 | 验收项 | 操作 / 验证命令 | 通过标准 |
| :---: | :--- | :--- | :--- |
| 5.1 | 8 声道左右声场 | 播放左右声道测试音频与音乐 | 全部 8 颗 CS35L43 功放出声平衡，无爆音、单边无声或底噪 |

## 6. Wi-Fi、AirDrop 与 WCN6855 蓝牙

| 序号 | 验收项 | 操作 / 验证命令 | 通过标准 |
| :---: | :--- | :--- | :--- |
| 6.1 | Wi-Fi 与 AirDrop | 连接 5 GHz Wi-Fi，与另一台 Apple 设备互传图片/文件 | 速率稳定，`awdl0` 正常拉起，AirDrop 收发成功（无最后一包截断） |
| 6.2 | 蓝牙开关、配对与休眠唤醒 | 开启蓝牙连接耳机/键鼠；熄屏休眠 30 s 后唤醒 | 无 `SError` 崩溃，唤醒后蓝牙保持可用 |

## 7. Iris2 VPU 2.0 硬件视频解码（4K60 H.264 / HEVC / VP9）

| 序号 | 验收项 | 操作 / 验证命令 | 通过标准 |
| :---: | :--- | :--- | :--- |
| 7.1 | `vpu20_4v.mbn` 就绪与 3 编码器 | `sysctl kern.yudi_video` & 运行 `tools/yudi-video-check.sh` | `vpu>0`，播放 4K60 H.264 / HEVC 10-bit / VP9 时对应 `*_ok` 计数递增且 CPU 占用低 |

## 8. 双系统安装器与无损 OTA 更新

| 序号 | 验收项 | 操作 / 验证命令 | 通过标准 |
| :---: | :--- | :--- | :--- |
| 8.1 | 启动磁盘切换 | 在 `YudiStats`「启动磁盘」选择 `澎湃 OS` / `macOS` 重启 | 准确切换双系统且双方用户数据零损坏 |
| 8.2 | 在线 OTA 检查与升级 | 点击 `YudiStats`「检查更新」/ 运行 `yudi-ota check` | 正常解析 `yudi-ota-manifest.json` 并展示当前版本 `v1.2.0` 与远端版本对比 |
