# 小米平板 6 Max 14（yudi）内置指纹 / Touch ID 说明

本文只记录仓库内可核对的硬件与软件边界。未在真机跑通的匹配、录入、锁屏解锁一律视为未完成。

## 硬件结论

- 传感器：Goodix，`compatible = "goodix,fingerprint"`（stock runtime DTB `yudi.dts`，固件 `V816.0.8.0.UMHCNXM`）。
- 供电：`l9c_vdd-supply = <&L9C>`，RPMh 资源名 `ldoc9`，3.3 V。
- IRQ / RESET：TLMM GPIO 40 / 41。
- SPI：候选引擎为 QUP SE8 `@0xa80000`（GPIO 28–31）与 SE10 `@0xa88000`（GPIO 36–39）。stock DTB 中二者 `status = "disabled"`；本仓库 installer DTS 将这两组 GPIO 标为 TrustZone 保留。
- 因此 EL1 XNU **不能**直接做 Goodix SPI 采图或模板匹配。采图与匹配属于 QSEE TA。本仓库不分发该 TA。

Pad 6S Pro（sheng）走的是 **FPC1020 + `fpcsheng.mbn`**，与 yudi 不是同一套传感器/TA，禁止把 sheng 的 FPC 协议套到 yudi。

## 已内置、可编译的层

1. 内核 `YudiFingerprintProbe`：`fingerprint=1` 时上电、复位、观察 IRQ，发布 `/arm-io/mesa`，注册特权控制 `org.unixnu.fingerprint`。
2. 用户态 `yudi-biometricd`：沿用 UniXNU/NativeTouchID 的 `BiometricKitXPCServer`，用于对接系统原生 Touch ID 动画与交互（录入环、锁屏/授权页、失败回退密码）。
3. Goodix 桥接失败关闭：TA 未验证前，录入/识别/ACM/BIO unlock 全部失败，**不会**把 IRQ 边沿当成匹配成功。

默认启动参数不打开 `fingerprint=1`。

## 明确未完成

- 未在 Pad 6 Max 真机验证 GPIO/IRQ/LDO。
- 未逆向或加载 yudi Goodix QSEE TA，因此不能宣称指纹解锁可用。
- 未替换设备上的 Apple `biometrickitd`（构建脚本只编译，不部署）。
- 无 Apple SEP；不能走 Apple 原厂 Mesa/SEP 路径。
