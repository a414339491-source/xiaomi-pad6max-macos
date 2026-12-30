# 小米平板 6 Max 14 的 H.264 硬解验收

本次验证对象是 yudi、SM8475、Iris2 和 8 位 H.264 视频。测试通过 VideoToolbox 提交压缩视频，核对 Iris 返回的帧数，再比较软件与硬件解码的亮度和色度抽样。测试不写分区，不修改系统设置。

## 1. 在构建机准备

使用本次 PR 的提交构建内核。仓库的 `build-yudi-selfhosted.yml` 会调用 `scripts/stage_yudi_device.py` 生成含诊断节点的内核源文件。给现有 16K 系统构建时显式选择 `page_size=16k`，工作流默认值是 4K。该工作流会上传构建产物到仓库的 CI Release。旧版 `build-yudi-macos-26C5035r.yml` 自带诊断桩，不适用于本测试。

在带有 clang 和 macOS SDK 的 Apple Silicon Mac 上，从本分支仓库根目录运行以下命令。目标目录必须尚不存在。

```sh
sh tools/yudi-video-check.sh --prepare "$HOME/Yudi-H264"
```

脚本生成 60 秒 1920×1080、30 fps 的无声动态色条，关闭帧重排，使用软件解码建立抽样基准。成功后复制整个 `Yudi-H264` 目录到平板。请保留文件执行权限。每次准备都使用同一份 MP4 对照该次生成的 reference.txt。

## 2. 在平板验收

使用已有的测试启动流程进入包含该补丁的系统。先保留已验证可启动的原内核。退出播放器，关闭带视频的浏览器标签，等旧会话释放。进入复制的目录运行以下命令，板端无需 Xcode。

```sh
sh check.sh
```

以脚本最后打印 `PASS` 且退出码为 0 为准。单独的 `vt_result=OK` 或 `iris_result=OK` 都不足以通过整个测试。

| 核对项 | 通过条件 |
|---|---|
| 驱动与会话 | `kern.yudi_video` 可读，前后 `vpu=6 rc=0 vt=2`。起始 `h264_active=0`，期间新开 1 个 H.264 解码会话 |
| VideoToolbox | 强制硬件解码，返回 `vt_hw=yes`，解码、排空和等待都成功 |
| 输出 | 输入、回调和有效 NV12 图像各 1,800 帧，每个预期时间戳恰好一次，零丢帧、零错误 |
| Iris | `h264_ok_delta=1800 h264_err_delta=0 sessions_delta=1 recoveries_delta=0` |
| 内容 | 同一份 MP4 的两路 Y、UV 画面抽样签名一致 |

`fps` 是批量解码速度。低于 30 表示尚未达到实时播放所需吞吐量。此项功能测试不覆盖播放器显示、音画同步、功耗、随机跳转或所有像素。建议再用常用播放器目视检查同一片段。HEVC 和 VP9 在此只做模拟固件回归。

## 3. 排查与回退

- 找不到节点时，先核对启动内核和构建路径。负的 `vpu` 值标记探测失败阶段，`rc` 是探测错误。就绪时固件仍可能尚未加载。
- `vt` 不等于 2 时检查 VT 服务发布和启动参数。正常应为 `sheng-video=1 vt-paravirt=1`。查看 `sysctl kern.yudi_video` 的 `core`、`last_error`、`recoveries` 辅助定位。计数是系统范围的，后台视频会干扰结果。
- 有输出但画面抽样不一致时，先确认 MP4 和 reference.txt 来自同一次准备，再检查 NV12 行距、UV 偏移、颜色范围和缓存同步。保留完整终端输出。单独运行 `./decode --software avc.mp4` 可排查软件路径。`--vt-only`、`--software` 和 `--smoke` 均不能替代正式验收。
- 出现启动异常时按原流程启动上一个可用内核。若测试环境支持覆盖启动参数，可用 `vt-paravirt=0` 关闭 VT 桥，或加 `sheng-video=0` 关闭整条视频路径。回退后严格验收应失败。

## 4. 主机回归和实现依据

准备 QcomIris 的固定版本，使用临时目录进行测试。测试脚本校验其 Linux 依赖，在临时目录应用与内核构建相同的补丁，再用 clang、ASan 和 UBSan 运行模拟固件和 VT 客户端。

```sh
d=$(mktemp -d)
git clone https://github.com/UniXNU/QcomIris.git "$d/iris"
git -C "$d/iris" checkout --detach 3944d59
python3 "$d/iris/tools/fetch-sources.py"
python3 tests/run_yudi_video_host.py "$d/iris"
python3 -m unittest discover -s tests
```

- [QcomIris 3944d59 会话层](https://github.com/UniXNU/QcomIris/blob/3944d59/src/IrisSession.c) 提供原始实现。测试检查真实序列化的 HFI 包，并用 Yudi 的 AV1 未发布断言代替上游 VPU3 的 AV1 会话。
- [小米 SM8450 系列解码驱动](https://github.com/LineageOS/android_kernel_xiaomi_sm8450-modules/blob/693f77559445e116475437689350e4c90669643a/qcom/opensource/video-driver/driver/vidc/src/msm_vdec.c#L850-L876) 和 [SM8475 解码驱动](https://github.com/oppo-source/android_kernel_modules_and_devicetree_oppo_sm8475/blob/80bbee035abbc8380a46681e2cf66429bec03c10/vendor/qcom/opensource/video-driver/driver/vidc/src/msm_vdec.c#L783-L809) 用于核对解码输出配置。保留 COMV 缓冲提交，省去 VPU3 专有计数属性。颜色格式使用 U32，两个平面步长描述合并为 U64，RAW 端通告 64 个主机缓冲上限。
- [SM8475 设置变更订阅](https://github.com/oppo-source/android_kernel_modules_and_devicetree_oppo_sm8475/blob/80bbee035abbc8380a46681e2cf66429bec03c10/vendor/qcom/opensource/video-driver/driver/vidc/src/msm_vdec.c#L28-L57) 区分 AVC 与 HEVC、VP9。硬件计数来自 IrisMedia 的输出回调，排除编码、空缓冲和隐藏参考帧。另测 IOSurface 映射失败时的缓冲归还、错误通知和后续恢复。
