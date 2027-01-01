# Xiaomi Pad 6 Max 14 (`yudi`) 无操作一键刷机流程与后期升级维护手册

> 适用项目：`xiaomi-pad6max-macos`（小米平板 6 Max 14 / `yudi` / SM8475 / macOS 27.3 `26C5035r` 16K）
> 打包工具：[build_yudi_oneclick_package.py](../scripts/build_yudi_oneclick_package.py)

---

## 一、底层架构：为什么能做到「一次刷入、后期 15 秒无损升级」？

本工程把整个 macOS 27.3 系统自然拆成了**完全解耦的两层**：

| 分区 | 镜像文件 | 大小 | 里面装了什么 | 刷机/升级时是否改写 |
| :--- | :--- | :---: | :--- | :--- |
| **`userdata`** | `images/userdata-root.img` | **16.39 GiB** | macOS 27.3 只读系统三卷（`OS` / `SystemOS` / `App` + 3 份 `.vroot` 校验表）+ 尾部持久化可写 **APFS Data 卷**（你的所有软件、文档、Wi-Fi、系统设置） | **仅首次全新安装写入一次**；后期升级**绝不触碰**！ |
| **`boot_a` / `boot_b`** | `images/boot-yudi-macos.img` | **184.80 MiB**（严格 ≤ 192 MiB 分区上限） | UniXNU DarwinBoot 16K UEFI + `kernel.macho` 内核 + 所有 SM8475 板级驱动 + ADT + `NativeAdrenoMetal V2` GPU/蓝牙/NPU 插件包（`NGPUADD2`）+ `trustcache` + 启动参数 | 首次安装写入当前槽位；**后期每次更新只刷写这一个文件（约 15 秒）**！ |

> **关键设计**：`yudi` 原厂 `boot_a` / `boot_b` 分区大小严格为 `0xC000000`（`201,326,592` 字节 = **192 MiB**）。一键打包器自动将 FAT32 payload 精控在 **184 MiB**，使最终 `boot-yudi-macos.img` 为 **184.80 MiB**（预留 7.20 MiB 安全余量），因此同一个镜像既支持 **`fastboot flash boot_<slot>` 永久写入**（拔线按电源键直进 macOS），也支持 **`fastboot boot` 临时内存试玩**。

---

## 二、小白端：完整零操作刷机流程

### 刷机前准备（仅需确认 2 点）
1. 平板为 **小米平板 6 Max 14（代号 `yudi`）**，且 **已解除 Bootloader（BL 锁）**。
2. 电脑通过**支持数据传输的 USB-C 数据线直连**（尽量不要经过扩展坞）；**首次全新安装会清空平板内现有安卓数据**，请提前备份。

### 场景 1：首次全新安装（零操作、全自动）
1. **完整解压**「完整版一键刷入包」压缩文件到硬盘（**不要**在压缩软件窗口里直接双击）。
2. **双击对应平台脚本**：
   - **Windows**：双击 `01-Windows一键刷入macOS(全新安装-会清空平板数据).bat`（纯原生批处理 + 内置官方 Platform-Tools 36.0.0，**无需安装 Python 或任何环境**）
   - **macOS**：双击 `01-macOS一键刷入macOS(双击运行-全新安装).command`（内置实测稳定的 Platform-Tools 35.0.2）
   - **Linux**：终端运行 `./flash-linux.sh full`
3. **连接平板**（5 秒倒计时后脚本自动开始等待设备，**无需按任何按键**）：
   - 如果平板开着安卓且开启了 USB 调试：插上线后脚本会**自动把平板重启到 Fastboot**；
   - 否则：平板关机后同时按住 **【音量减 + 电源键】** 直到出现橙色 `FASTBOOT` 字样，插上数据线即可。
4. **脚本自动执行的 4 个阶段（全程防变砖）**：
   1. **本地校验**：自动核对 `boot-yudi-macos.img` 的字节数、≤192 MiB 上限与 **SHA-256**，核对 `userdata-root.img` 的 `SHNGROOT v2` 头部完整性。
   2. **硬件防变砖门禁**：自动查询并校验 `product == yudi`（误插 Pad 6 / 6 Pro 等直接拦截）、`unlocked == yes`（未解 BL 直接拦截）、自动读取当前活动槽位 `current-slot`（`a` 或 `b`）及分区容量；**绝不触碰** `persist` / 基带 / `devinfo` / `vbmeta`，**绝不回锁 BL**。
   3. **全自动写入**：
      - 先写 `userdata`（16.39 GiB，约 **3～8 分钟**，期间切勿拔线、Windows 下切勿用鼠标点击黑框窗口）；
      - 再写 `boot_<slot>`（184.80 MiB，约 **10 秒**）。
   4. **自动重启**：执行 `fastboot reboot` 后自动重启进入 macOS 27.3。首次初始化约需 **40～60 秒**，完成后即可拔线独立使用，以后每次开机直进 macOS。

### 场景 2：后期无损升级更新（15 秒完成，100% 保留数据）
以后项目发布新版内核/驱动（如修复新 Bug、增强快充/功耗/硬解/触控板），老用户**绝不需要重装**：

- **方式 A（离线升级，推荐）**：
  1. 下载新版 **「轻量升级包」**（仅 **~71 MiB** `.zip`）并解压，或仅下载新版 `boot-yudi-macos.img` 拖进旧刷机包的 `update/` 目录；
  2. 双击 **`02-Windows一键升级更新(保留全部数据).bat`**（macOS 双击 `02-macOS一键升级更新(双击运行-保留数据).command`）；
  3. 平板连线进 Fastboot（**Mac/Linux 用户福利**：如果平板当前正在运行 macOS 且插着 USB-C 线，脚本会通过 USB-CDC 串口**自动发送 `reboot fastboot now`**，连实体键都不用按！）；
  4. 脚本自动备份旧版 `boot` 到 `backup/`，仅刷写 `boot_<slot>` 并重启（全程约 15 秒，**绝不动 `userdata`**，所有应用、文件、Wi-Fi、系统设置完整保留）。

- **方式 B（一键在线检查更新）**：
  - 双击 **`04-Windows检查在线更新(保留全部数据).bat`** 或 **`04-macOS检查在线更新(保留数据).command`**；
  - 自动读取 `manifest.json` 里的更新源地址 -> 比对远端版本与 SHA-256 -> 自动下载新版 `boot-yudi-macos.img` 到 `update/` -> 校验 SHA-256 通过后自动调用 `02` 号脚本完成无损升级。

### 场景 3：不改写原厂系统的临时试玩
- 双击 **`03-仅临时试玩(不改写原厂boot分区)`**，通过 `fastboot boot` 直接从内存启动 macOS，不改写 `boot_a`/`boot_b`，适合先体验或在升级前验证新版内核稳定性。

---

## 三、作者/开发者端：后期版本迭代与维护全流程

当你修改了内核、驱动、ADT 或 `NativeAdrenoMetal` 并产出新的 `stageXXX`（例如 `stage133-xxx`）后，按以下 **3 步**即可完成发布，全流程不到 1 分钟：

### 第 1 步：用原有流水线构建并实机验证新 stage
```bash
python3 /Users/apple/.gemini/antigravity/scratch/yudi-port-lab/scripts/deploy_yudi_kernel.py \
  --stage stage133-xxx \
  --run-id <GITHUB_RUN_ID> \
  --page-size 16384
```
（先在自己的测试机上确认启动、120Hz、Wi-Fi、蓝牙、音视频、充电全部正常。）

### 第 2 步：一行命令自动生成「轻量升级包（~71 MiB ZIP）+ 完整版」
```bash
# 仅生成给老用户发群/发网盘/发 Release 的轻量升级包（自动重打包为 <=184MiB + 过安全审计 + 打 ZIP）
python3 /Users/apple/.gemini/antigravity/scratch/yudi-port-lab/scripts/build_yudi_oneclick_package.py \
  --mode upgrade \
  --version v1.2-stage133 \
  --stage-dir /Users/apple/.gemini/antigravity/scratch/assets/flashable-26C5035r/stage133-xxx \
  --zip-upgrade

# 若需同时更新完整版（APFS clonefile 零额外占用，秒级完成）
python3 /Users/apple/.gemini/antigravity/scratch/yudi-port-lab/scripts/build_yudi_oneclick_package.py \
  --mode both \
  --version v1.2-stage133 \
  --stage-dir /Users/apple/.gemini/antigravity/scratch/assets/flashable-26C5035r/stage133-xxx \
  --zip-upgrade
```

> **自动重打包保护**：哪怕你的 `stage133-xxx` 原先是按 `--size-mib 192`（192.8 MiB）打出来的，`build_yudi_oneclick_package.py` 会**自动检测到超出 192 MiB 限制**，自动调用 `yudi-linux` Lima VM 以 `--size-mib 184` 重新打包为 `<= 184.8 MiB` 的可直刷镜像，并通过全部 Gate 1 安全审计后才写入成品包！

### 第 3 步：配置在线自动更新（让所有已刷机用户双击 04 号脚本自动升级）
如果你希望老用户点一下 **`04-检查在线更新`** 就能全自动拉取更新：
1. 打包时带上远端直链参数（例如你的私有文件服务器 / 对象存储 / Release 地址）：
   ```bash
   python3 scripts/build_yudi_oneclick_package.py \
     --mode upgrade \
     --version v1.2-stage133 \
     --stage-dir /Users/apple/.gemini/antigravity/scratch/assets/flashable-26C5035r/stage133-xxx \
     --manifest-url "https://你的域名或CDN/yudi-oneclick-manifest.json" \
     --boot-download-url "https://你的域名或CDN/boot-yudi-macos-v1.2-stage133.img" \
     --zip-upgrade
   ```
2. 把生成的 `yudi-oneclick-manifest.json` 和 `images/boot-yudi-macos.img`（改名为对应文件名）上传到你的分发地址。
3. **开源仓库合规提醒**：公开 GitHub 仓库（`xiaomi-pad6max-macos`）遵守 Pure Source 红线，**不要**把包含 Apple 系统/预编译内核的 `.img` 直接传到公开 Git 仓库；`userdata-root.img` 与预编译 `boot-yudi-macos.img` 请仅通过个人离线分发或私有存储托管。

---

## 四、常见问题与应急恢复（防翻车指南）

| 问题现象 | 原因 | 解决方法 |
| :--- | :--- | :--- |
| **Windows 一直停在「等待平板连接」** | 缺少 Fastboot USB 驱动或用了仅充电线/扩展坞 | 1. 换支持传数据的 USB-C 线直连主板 USB 口；<br>2. 设备管理器若有带黄色叹号的 `Android` 设备 -> 打开 Windows 更新 -> 可选更新 -> 安装 Android 驱动（或安装小米 MiFlash 驱动）。 |
| **Windows 刷 `userdata` 时画面不动** | 鼠标不小心点进黑框窗口触发了「快速编辑暂停」，或正常写入大文件 | 按一下键盘**回车键**取消暂停；`16.4 GB` 写入本身需要 3～8 分钟，看到 `Sending sparse 'userdata' 1/23...` 属正常进度。 |
| **升级新版后不满意 / 想回退旧版** | 想退回升级前的内核版本 | 把 `backup/` 目录里的旧版 `boot-previous.img` 复制进 `update/`，再双击 `02-一键升级更新(保留全部数据)` 即可 15 秒无损回退。 |
| **想彻底刷回原厂小米澎湃 OS / 安卓** | 不再需要 macOS | 下载小米平板 6 Max 14 官方线刷包，用小米 MiFlash 选「**全部删除**」（**切勿选「全部删除并 Lock」**除非确定要回锁 BL）线刷即可完整恢复，绝不变砖。 |
| **偶发冷启停在引导阶段退回 Fastboot** | 早期多核初始化偶发竞态（见 `BOOT_RELIABILITY_LOG.md`） | 正常重启一次平板即可进入系统；无需重刷任何分区。 |

---

## 双系统防覆盖保护与系统级 OTA 维护

- **双系统防覆盖门禁**：本地一键刷机包的 `02` 升级脚本在写入单系统 `boot-yudi-macos.img` 前会自动检测 `fastboot getvar partition-size:macos`。若平板已安装双系统，脚本会安全拦截并引导你使用 macOS 内 `YudiStats` 在线 OTA 或 `yudi-installer.img` 更新模式，防止误覆写 `YDSTART1` 双系统菜单与原厂澎湃 OS 备份。
- **问题反馈与交流**：QQ 群 **`513350424`**（小米pad6max onMac 交流群，二维码 `docs/assets/qq_group_513350424_qr.png`）。
- **开源致谢**：`UniXNU / UniXNU-sheng`、`yzddmr6/onepluspad-2pro-macos`、`fangjiejiee/xiaomi-pad-6pro-2-macos`、`mccding/RecognizeMe-piano`、`zus12873/unixnu-huanmeng`、`Droid-VM/macOS-DroidVM`、`CrossDarwin`、`Project-Silicium / mu_qcom / EDK2`、`sm8450-mainline`、`Mesa Turnip`、`LVGL`、`Apple APSL-2.0`、`a414339491-source`。
