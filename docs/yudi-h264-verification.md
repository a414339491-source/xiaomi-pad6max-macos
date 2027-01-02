# 小米平板 6 Max 14 的 Iris2 硬解验收

验证对象是 yudi、SM8475、Iris2（VPU 2.0）上的 H.264、HEVC 8/10-bit 与 VP9 8/10-bit，最高 3840×2160 @ 60 fps。AV1 在该硅片上没有硬件解码器，VideoToolbox 保持不发布 Iris AV1，由系统回落到软件解码。测试通过 VideoToolbox 提交压缩视频，核对 Iris 返回的帧数，再比较软件与硬件解码抽样。测试不写分区，不修改系统设置。

## 1. 在构建机准备

使用本次 PR 的提交构建内核。给现有 16K 系统构建时显式选择与当前系统匹配的页大小。

在带有 clang、macOS SDK 和 ffmpeg（libx264、libx265、libvpx-vp9）的 Apple Silicon Mac 上，从本分支仓库根目录运行：

```sh
sh tools/yudi-video-check.sh --prepare "$HOME/Yudi-Video"
```

脚本生成：

- H.264 1920×1080 30 fps，1800 帧
- HEVC 8-bit / 10-bit 1080p30
- VP9 8-bit / 10-bit 1080p30
- 上述三种编码的 3840×2160 60 fps 短片（含 HEVC Main10 与 VP9 Profile 2）

软件解码建立抽样基准。成功后复制整个 `Yudi-Video` 目录到平板。每次准备都使用同一批文件对照该次生成的 `*.sample`。

## 2. 在平板验收

保留已验证可启动的原内核。退出播放器，关闭带视频的浏览器标签。进入复制的目录运行：

```sh
sh check.sh
```

以脚本最后打印 `PASS` 且退出码为 0 为准。单独的 `vt_result=OK` 或 `iris_result=OK` 都不足以通过整个测试。

| 核对项 | 通过条件 |
|---|---|
| 驱动与会话 | `kern.yudi_video` 可读，前后 `vpu=6 rc=0 vt=2` |
| VideoToolbox | 强制硬件解码，返回 `vt_hw=yes` |
| 输出 | 每个片段的输入、回调和有效图像帧数一致，零丢帧、零错误 |
| Iris | 对应编码的 `*_ok_delta` 等于解码帧数，`*_err_delta=0`，`sessions_delta=1`，`recoveries_delta=0` |
| 内容 | 同一份文件的软件与硬件抽样签名一致 |
| AV1 | `decs` 列表不含 `com.unixnu.videodecoder.iris.av1` |

`fps` 是批量解码速度。4K60 片段低于 60 表示尚未达到实时吞吐量。此项不覆盖播放器显示、音画同步、功耗或随机跳转。

## 3. 排查与回退

- 找不到节点时，先核对启动内核。负的 `vpu` 值标记探测失败阶段。
- `vt` 不等于 2 时检查 VT 服务发布。正常启动参数包含 `sheng-video=1 vt-paravirt=1`。
- 计数是系统范围的，后台视频会干扰结果。
- 可用 `vt-paravirt=0` 关闭 VT 桥，或 `sheng-video=0` 关闭整条视频路径。回退后严格验收应失败。
- IOSurface 映射失败时驱动归还缓冲并向 VideoToolbox 报错，不会把失败帧报成成功。

## 4. 主机回归

```sh
d=$(mktemp -d)
git clone https://github.com/UniXNU/QcomIris.git "$d/iris"
git -C "$d/iris" checkout --detach 3944d59
python3 "$d/iris/tools/fetch-sources.py"
python3 tests/run_yudi_video_host.py "$d/iris"
python3 -m unittest discover -s tests -t .
python3 -m unittest test_memory
```

主机测试在 ASan/UBSan 下覆盖 H.264、HEVC 8/10-bit、VP9 8/10-bit、HFI 包类型、4K 缓冲尺寸、IOSurface 映射失败关闭，以及 AV1 未发布。
