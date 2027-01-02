// SPDX-License-Identifier: BSD-2-Clause-Patent
// YudiStatsV3 — Xiaomi Pad 6 Max 14 (SM8475 yudi) macOS 27.3 Menubar Telemetry & Control Center.
// Popover layout & visibleFrame clamping adapted from PR #20 (Co-authored-by: 493Arceus).
import SwiftUI
import AppKit
import CoreWLAN
import Darwin
import IOKit
import IOKit.ps

// MARK: - Fixed-Width Stacked Menu Bar Snapshot (zero horizontal jitter)

struct MenuBarSnapshot: Equatable {
    let cpu: Int
    let ram: Int
    let ssd: Int
    let upText: String
    let downText: String
}

enum PopoverLayout {
    static let width: CGFloat = 344

    static func contentHeight(showDetails: Bool, screen: NSScreen? = NSScreen.main) -> CGFloat {
        let visibleHeight = screen?.visibleFrame.height ?? 766
        let maxHeight = max(360, visibleHeight - 48)
        let naturalHeight: CGFloat = showDetails ? 820 : 640
        return min(naturalHeight, maxHeight)
    }
}

struct HiDpiTier: Identifiable, Equatable {
    let width: Int
    let height: Int
    let label: String
    var id: String { "\(width)x\(height)" }
}

// MARK: - Live Telemetry Model (v4.1: PR #20 Layout + ShengBattery/XiaomiChargeStats + Iris2 VPU + 5-Tier HiDPI)

final class SystemStatsModel: ObservableObject {
    var cpuPercent: Double = 0
    var cpuUser: Double = 0
    var cpuSys: Double = 0
    var cpuTempC: Double = 0
    var cpuFreqRangeText: String = "--"
    var cpuClusterText: String = "--"
    var gpuTempC: Double = 0
    var gpuFreqMHz: Int = 0
    var gpuBusyPct: Int = 0
    var socTempC: Double = 0
    var cpuHistory: [Double] = Array(repeating: 0, count: 40)
    var loadAvg: String = "0.00 / 0.00 / 0.00"

    var memPercent: Double = 0
    var memUsedGB: Double = 0
    var memTotalGB: Double = 12.0
    var memAppGB: Double = 0
    var memWiredGB: Double = 0
    var memCompressedGB: Double = 0
    var memSwapGB: Double = 0

    var netDownKB: Double = 0
    var netUpKB: Double = 0
    var netTotalInGB: Double = 0
    var netTotalOutMB: Double = 0
    var netHistory: [Double] = Array(repeating: 0, count: 40)
    var netIP: String = "--"
    var netWifiInfo: String = "en0"
    var netPacketsIn: UInt64 = 0
    var netPacketsOut: UInt64 = 0
    var netErrors: UInt64 = 0

    var battPercent: Int = 100
    var battExternal: Bool = false
    var battCharging: Bool = false
    var battWatts: Double = 0
    var battCellWatts: Double = 0
    var battVolts: Double = 0
    var battAmps: Double = 0
    var battTempC: Double = 0
    var battCycles: Int = 0
    var battHealth: Int = 100
    var adapterVolts: Double = 0
    var adapterAmps: Double = 0
    var adapterMaxWatts: Double = 0
    var adapterLiveWatts: Double = 0
    var chargeFccMa: Int = 0
    var chargeIclMa: Int = 0
    var chargeThermalLevel: Int = -1
    var chargeThermalLevelMax: Int = 0
    var chargePdVerified: Bool = false
    var chargeGaugeVerified: Bool = false
    var chargeAdapterVerified: Bool = false
    var chargeCp1Ok: Bool = false
    var chargeCp2Ok: Bool = false
    var chargeCp1Ma: Int = 0
    var chargeCp2Ma: Int = 0
    var smartChgSupported: Bool = false
    var chargeLimitPct: Int = 100
    var chargeBypass: Bool = false
    var chargeControlAvailable: Bool = false
    var chargeProtocolText: String = ""
    var lowPowerMode: Bool = false
    var heatLimitD1Pm: Int = 1000
    var heatLimitD2Pm: Int = 1000
    var heatLimitGpuPm: Int = 1000
    var heatLimitActive: Bool = false
    var keyboardAttached: Bool = false
    var isCheckingUpdate: Bool = false

    // Iris2 VPU 2.0 video decode counters (kern.yudi_video)
    var videoVpuReady: Bool = false
    var videoH264Ok: Int = 0
    var videoHevcOk: Int = 0
    var videoVp9Ok: Int = 0
    var videoActiveSessions: Int = 0

    // Display brightness & 5-tier 16:10 HiDPI @ 120 Hz state
    var displayBrightness: Double = 0.65
    var displayLogicalWidth: Int = 1440
    var displayLogicalHeight: Int = 900
    var displayPixelWidth: Int = 2880
    var displayPixelHeight: Int = 1800
    var displayIsHiDPI: Bool = true
    var displayVsyncHz: Int = 120
    var dpuUbwcActive: Bool = false
    let hidpiTiers: [HiDpiTier] = [
        HiDpiTier(width: 1024, height: 640, label: "1024"),
        HiDpiTier(width: 1280, height: 800, label: "1280"),
        HiDpiTier(width: 1440, height: 900, label: "1440"),
        HiDpiTier(width: 1680, height: 1050, label: "1680"),
        HiDpiTier(width: 1920, height: 1200, label: "1920"),
    ]

    // System-level OTA & Dual-Boot Startup Disk state
    var showOtaSection: Bool = true
    var otaLocalVersion: String = "1.2.0"
    var otaRemoteVersion: String = ""
    var otaUpdateAvailable: Bool = false
    var otaChangelog: String = ""
    var otaManifestStatus: String = "点击检查在线更新"
    var selectedStartupTarget: String = "macos"

    var diskUsedGB: Double = 0
    var diskTotalGB: Double = 0
    var diskPercent: Int = 0
    var uptimeText: String = "--"
    var kernelRelease: String = "25.5.0"
    var cpuBrand: String = "Snapdragon 8+ Gen 1 · 8 核"
    var gpuModel: String = "Adreno 730 · NativeMetal"
    var displayInfo: String = "1440×900 @2x (2880×1800) · 120 Hz"

    // SLPI physical sensors (ams TCS3701 ALS + BMI3x0 3-axis Accelerometer via ArmDTPlatform IORegistry)
    var slpiStage: Int = 0
    var alsMlux: Int = 0
    var alsSamples: Int = 0
    var accelOrientation: Int = -1
    var accelSamples: Int = 0
    var alsDisplayText: String = "待机"
    var accelDisplayText: String = "待机"

    var autoRotate: Bool = false
    var autoBrightness: Bool = false
    var displayAngle: Int = 0
    var keepAwake: Bool = false
    var naturalScroll: Bool = true
    var showDetails: Bool = true
    var popoverHeight: CGFloat = PopoverLayout.contentHeight(showDetails: true)
    var onPopoverHeightChange: ((CGFloat) -> Void)?

    var isPopoverVisible: Bool = false {
        didSet {
            if isPopoverVisible != oldValue {
                rescheduleTimer()
                if isPopoverVisible {
                    refresh(forceFull: true)
                }
            }
        }
    }

    private var prevUser: UInt64 = 0
    private var prevSys: UInt64 = 0
    private var prevIdle: UInt64 = 0
    private var prevNice: UInt64 = 0
    private var hasPrevCPU = false

    private var prevInBytes: UInt64 = 0
    private var prevOutBytes: UInt64 = 0
    private var prevNetTime: CFAbsoluteTime = 0
    private var hasPrevNet = false
    private var lastDiskTime: CFAbsoluteTime = 0
    private var lastBattTime: CFAbsoluteTime = 0
    private var lastWifiTime: CFAbsoluteTime = 0
    private var lastMenuBarSnapshot: MenuBarSnapshot?

    // Auto-rotation debounce + cooldown + auto-brightness smoothing state
    private var pendingOri: Int = -1
    private var pendingOriTicks: Int = 0
    private var lastRotateTime: CFAbsoluteTime = 0
    private var smoothedBrightness: Double = -1
    private var lastAutoBrightness: Double = -1
    private var lastAutoBrightWriteTime: CFAbsoluteTime = 0
    private var lastBrightReadTime: CFAbsoluteTime = 0
    private var lastSensorLux: Int = -1
    private var autoBrightPauseUntil: CFAbsoluteTime = 0
    private var cachedPlatformSvc: io_service_t = 0
    private var cachedAudioSvc: io_service_t = 0
    private var lastSyncedSpeakerAngle: Int = -1

    private var caffeinateProc: Process?
    private var timer: Timer?
    private var sensorTimer: Timer?
    private var isDisplayAsleep: Bool = false
    private var sleepObservers: [NSObjectProtocol] = []
    var onStatusBarUpdate: ((MenuBarSnapshot) -> Void)?

    private let rotateFlagPath = (NSHomeDirectory() as NSString).appendingPathComponent(".yudi_auto_rotate")
    private let brightFlagPath = (NSHomeDirectory() as NSString).appendingPathComponent(".yudi_auto_brightness")

    init() {
        var uts = utsname()
        if uname(&uts) == 0 {
            let rel = withUnsafePointer(to: &uts.release) {
                $0.withMemoryRebound(to: CChar.self, capacity: Int(_SYS_NAMELEN)) {
                    String(cString: $0)
                }
            }
            self.kernelRelease = rel
        }
        var brandBuf = [CChar](repeating: 0, count: 128)
        var brandSz = brandBuf.count
        if sysctlbyname("machdep.cpu.brand_string", &brandBuf, &brandSz, nil, 0) == 0 {
            let b = String(cString: brandBuf).trimmingCharacters(in: .whitespacesAndNewlines)
            if !b.isEmpty && b != "ARM processor" {
                self.cpuBrand = "\(b) · 8 核"
            }
        }
        self.memTotalGB = Double(ProcessInfo.processInfo.physicalMemory) / 1_073_741_824.0
        self.gpuModel = Self.detectGpuModel()
        self.autoRotate = FileManager.default.fileExists(atPath: rotateFlagPath)
        self.autoBrightness = FileManager.default.fileExists(atPath: brightFlagPath)
        let scrollDef = UserDefaults.standard.persistentDomain(forName: UserDefaults.globalDomain)?["com.apple.swipescrolldirection"] as? Bool ?? true
        self.naturalScroll = scrollDef
        if let relData = try? Data(contentsOf: URL(fileURLWithPath: "/private/var/ngpu/etc/yudi-release.json")),
           let obj = try? JSONSerialization.jsonObject(with: relData) as? [String: Any],
           let v = obj["version"] as? String, !v.isEmpty {
            self.otaLocalVersion = v.hasPrefix("v") ? String(v.dropFirst()) : v
        }

        refresh(forceFull: true)
        rescheduleTimer()
        rescheduleSensorTimer()

        let nc = NSWorkspace.shared.notificationCenter
        sleepObservers.append(nc.addObserver(forName: NSWorkspace.screensDidSleepNotification, object: nil, queue: .main) { [weak self] _ in
            guard let self = self else { return }
            self.isDisplayAsleep = true
            self.timer?.invalidate()
            self.timer = nil
            self.sensorTimer?.invalidate()
            self.sensorTimer = nil
        })
        sleepObservers.append(nc.addObserver(forName: NSWorkspace.screensDidWakeNotification, object: nil, queue: .main) { [weak self] _ in
            guard let self = self else { return }
            self.isDisplayAsleep = false
            self.refresh(forceFull: true)
            self.rescheduleTimer()
            self.rescheduleSensorTimer()
        })
        sleepObservers.append(nc.addObserver(forName: NSWorkspace.willPowerOffNotification, object: nil, queue: .main) { [weak self] _ in
            self?.shutdownCleanly()
        })
    }

    func shutdownCleanly() {
        timer?.invalidate()
        timer = nil
        sensorTimer?.invalidate()
        sensorTimer = nil
        caffeinateProc?.terminate()
        caffeinateProc = nil
    }

    deinit {
        for obs in sleepObservers { NSWorkspace.shared.notificationCenter.removeObserver(obs) }
        shutdownCleanly()
        if cachedPlatformSvc != 0 {
            IOObjectRelease(cachedPlatformSvc)
            cachedPlatformSvc = 0
        }
        if cachedAudioSvc != 0 {
            IOObjectRelease(cachedAudioSvc)
            cachedAudioSvc = 0
        }
    }

    private func rescheduleSensorTimer() {
        sensorTimer?.invalidate()
        sensorTimer = nil
        guard !isDisplayAsleep, autoRotate || autoBrightness else { return }
        let t = Timer(timeInterval: 0.55, repeats: true) { [weak self] _ in
            self?.sensorTick()
        }
        t.tolerance = 0.12
        RunLoop.main.add(t, forMode: .common)
        sensorTimer = t
    }

    private static var dsLoaded = false
    private typealias DSGetBrightnessFn = @convention(c) (UInt32, UnsafeMutablePointer<Float>) -> Int32
    private typealias DSSetBrightnessFn = @convention(c) (UInt32, Float) -> Int32
    private static var dsGetFn: DSGetBrightnessFn?
    private static var dsSetFn: DSSetBrightnessFn?

    private static func loadDisplayServices() {
        guard !dsLoaded else { return }
        dsLoaded = true
        if let h = dlopen("/System/Library/PrivateFrameworks/DisplayServices.framework/DisplayServices", RTLD_LAZY) {
            if let p = dlsym(h, "DisplayServicesGetBrightness") {
                dsGetFn = unsafeBitCast(p, to: DSGetBrightnessFn.self)
            }
            if let p = dlsym(h, "DisplayServicesSetBrightness") {
                dsSetFn = unsafeBitCast(p, to: DSSetBrightnessFn.self)
            }
        }
    }

    private func readDisplayBrightness() -> Double? {
        Self.loadDisplayServices()
        guard let fn = Self.dsGetFn else { return nil }
        var v: Float = 0
        return fn(CGMainDisplayID(), &v) == 0 ? Double(v) : nil
    }

    private func writeDisplayBrightness(_ value: Double, floor: Double = 0.25) {
        Self.loadDisplayServices()
        guard let fn = Self.dsSetFn else { return }
        // ALS floor >= 0.25 (KTZ8866 ~650 DBV); manual slider floor >= 0.15 so screen never goes pitch black
        let clamped = max(floor, min(1.0, value))
        _ = fn(CGMainDisplayID(), Float(clamped))
        displayBrightness = clamped
    }

    func setManualBrightness(_ value: Double) {
        let clamped = max(0.15, min(1.0, value))
        autoBrightPauseUntil = CFAbsoluteTimeGetCurrent() + 180.0
        smoothedBrightness = clamped
        lastAutoBrightness = clamped
        writeDisplayBrightness(clamped, floor: 0.15)
        notifyUI()
    }

    func selectHiDpiTier(_ tier: HiDpiTier) {
        let did = CGMainDisplayID()
        let opts = [kCGDisplayShowDuplicateLowResolutionModes: kCFBooleanTrue] as CFDictionary
        guard let modes = CGDisplayCopyAllDisplayModes(did, opts) as? [CGDisplayMode] else { return }
        // Prefer exact 2x HiDPI match at highest refresh rate (120 Hz)
        let matching = modes.filter { $0.width == tier.width && $0.height == tier.height }
        let chosen = matching.sorted { a, b in
            let aHi = a.pixelWidth >= a.width * 2 ? 1 : 0
            let bHi = b.pixelWidth >= b.width * 2 ? 1 : 0
            if aHi != bHi { return aHi > bHi }
            return a.refreshRate > b.refreshRate
        }.first
        guard let targetMode = chosen else { return }
        if CGDisplaySetDisplayMode(did, targetMode, nil) == .success {
            sampleDisplayInfo()
            notifyUI()
        }
    }

    // Weber-Fechner perceptual curve in log10(lux + 1) space, calibrated to yudi's behind-glass
    // ams TCS3701 readings (1-5 lux dim indoor, 20-80 lux normal indoor, 200+ lux bright window).
    private static func targetBrightness(forLux lux: Double) -> Double {
        let anchors: [(Double, Double)] = [
            (0.0,    0.28),   // pitch dark room / sensor covered (always comfortably readable, never black)
            (2.0,    0.42),   // dim bedroom / low indoor ambient
            (10.0,   0.55),   // normal indoor
            (40.0,   0.68),   // well-lit room
            (150.0,  0.80),   // bright office / desk lamp
            (500.0,  0.90),   // near window
            (2000.0, 1.00)    // bright daylight / outdoor
        ]
        if lux <= anchors[0].0 { return anchors[0].1 }
        let l = log10(lux + 1.0)
        for i in 1..<anchors.count {
            if lux <= anchors[i].0 {
                let x0 = log10(anchors[i - 1].0 + 1.0)
                let x1 = log10(anchors[i].0 + 1.0)
                let t = (l - x0) / max(1e-6, x1 - x0)
                return anchors[i - 1].1 + (anchors[i].1 - anchors[i - 1].1) * t
            }
        }
        return 1.0
    }

    private func sampleSlpiSensors() {
        if cachedPlatformSvc == 0 {
            cachedPlatformSvc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("ArmDTPlatform"))
        }
        let svc = cachedPlatformSvc
        guard svc != 0 else { return }
        func readInt(_ key: String) -> Int? {
            IORegistryEntryCreateCFProperty(svc, key as CFString, kCFAllocatorDefault, 0)?.takeRetainedValue() as? Int
        }
        if let st = readInt("YudiSlpiStage") { slpiStage = st }
        if let mlux = readInt("YudiAlsMlux") { alsMlux = max(0, mlux) }
        if let n = readInt("YudiAlsSamples") { alsSamples = n }
        if let deg = readInt("YudiOrientationDeg") { accelOrientation = deg }
        if let n = readInt("YudiAccelSamples") { accelSamples = n }
        if let kb = readInt("YudiKeyboardAttached") { keyboardAttached = (kb != 0) }

        if slpiStage >= 12 && alsSamples > 0 {
            alsDisplayText = String(format: "%.1f lux · TCS3701", Double(alsMlux) / 1000.0)
        } else {
            alsDisplayText = slpiStage > 0 ? "启动中 (\(slpiStage))" : "未启用"
        }
        if slpiStage >= 12 && accelSamples > 0 {
            accelDisplayText = accelOrientation >= 0 ? "\(accelOrientation)° · BMI3x0" : "平放 · BMI3x0"
        } else {
            accelDisplayText = slpiStage > 0 ? "启动中 (\(slpiStage))" : "未启用"
        }
    }

    private func sensorTick() {
        sampleSlpiSensors()
        // 1. Hardware Auto-Rotation (BMI3x0 via SLPI, paused automatically when magnetic keyboard cover is docked)
        if autoRotate && !keyboardAttached && slpiStage >= 12 && accelSamples > 0 {
            let now = CFAbsoluteTimeGetCurrent()
            let deg = accelOrientation
            if deg == 0 || deg == 90 || deg == 180 || deg == 270 {
                if deg == pendingOri {
                    pendingOriTicks += 1
                } else {
                    pendingOri = deg
                    pendingOriTicks = 1
                }
                if pendingOriTicks >= 2 && deg != displayAngle && (now - lastRotateTime) >= 1.5 {
                    lastRotateTime = now
                    applyDisplayAngle(deg)
                }
            }
        }
        // 2. Hardware Auto-Brightness (ams TCS3701 via SLPI, behind-glass log-lux + deadband + safe floor >= 0.25)
        if autoBrightness && slpiStage >= 12 && alsSamples > 0 {
            let now = CFAbsoluteTimeGetCurrent()
            let luxChanged = lastSensorLux < 0 || abs(alsMlux - lastSensorLux) >= max(500, lastSensorLux / 7)
            if luxChanged || (now - lastBrightReadTime) >= 2.0 {
                lastBrightReadTime = now
                lastSensorLux = alsMlux
                if let curB = readDisplayBrightness(), curB > 0.02 {
                    if lastAutoBrightness >= 0 && abs(curB - lastAutoBrightness) > 0.07 {
                        autoBrightPauseUntil = now + 180.0
                        smoothedBrightness = curB
                        lastAutoBrightness = curB
                    } else if now >= autoBrightPauseUntil && (now - lastAutoBrightWriteTime) >= 1.2 {
                        let raw = Self.targetBrightness(forLux: Double(alsMlux) / 1000.0)
                        if smoothedBrightness < 0 {
                            smoothedBrightness = curB
                        }
                        let diff = raw - smoothedBrightness
                        // Asymmetric smoothing + rate cap (<= 0.04 brightening, <= 0.025 dimming) + 0.035 deadband to prevent I2C churn
                        let alpha = diff > 0 ? 0.30 : 0.16
                        let step = max(-0.025, min(0.040, diff * alpha))
                        smoothedBrightness = max(0.25, min(1.0, smoothedBrightness + step))
                        if abs(smoothedBrightness - curB) >= 0.035 {
                            writeDisplayBrightness(smoothedBrightness)
                            lastAutoBrightness = smoothedBrightness
                            lastAutoBrightWriteTime = now
                        }
                    }
                }
            }
        }
    }

    private func rescheduleTimer() {
        timer?.invalidate()
        timer = nil
        guard !isDisplayAsleep else { return }
        // 3.0s low-power polling when popover is closed, 1.5s live refresh when open
        let interval: TimeInterval = isPopoverVisible ? 1.5 : 3.0
        let t = Timer(timeInterval: interval, repeats: true) { [weak self] _ in
            self?.refresh(forceFull: false)
        }
        t.tolerance = isPopoverVisible ? 0.2 : 0.6
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    private static var mpLoaded = false

    private func loadMonitorPanel() {
        if !Self.mpLoaded {
            _ = dlopen("/System/Library/PrivateFrameworks/MonitorPanel.framework/MonitorPanel", RTLD_LAZY)
            Self.mpLoaded = true
        }
    }

    private func readDisplayAngle() -> Int {
        loadMonitorPanel()
        guard let mgrCls = NSClassFromString("MPDisplayMgr") as? NSObject.Type else { return 0 }
        let mgr = mgrCls.init()
        let displaysSel = NSSelectorFromString("displays")
        guard mgr.responds(to: displaysSel),
              let arr = mgr.perform(displaysSel)?.takeUnretainedValue() as? [NSObject] else { return 0 }
        let canSel = NSSelectorFromString("canChangeOrientation")
        let oriSel = NSSelectorFromString("orientation")
        for d in arr {
            if d.responds(to: canSel),
               let can = d.value(forKey: "canChangeOrientation") as? Bool, can,
               d.responds(to: oriSel),
               let ori = d.value(forKey: "orientation") as? Int {
                return ori
            }
        }
        return 0
    }

    private func currentActiveDisplayAngle() -> Int {
        let raw = CGDisplayRotation(CGMainDisplayID())
        if raw.isFinite {
            let norm = ((Int(raw.rounded()) % 360) + 360) % 360
            if norm == 0 || norm == 90 || norm == 180 || norm == 270 {
                return norm
            }
        }
        let fallback = readDisplayAngle()
        let norm = ((fallback % 360) + 360) % 360
        return (norm == 0 || norm == 90 || norm == 180 || norm == 270) ? norm : 0
    }

    private func syncSpeakerRotation(_ angle: Int) {
        guard angle == 0 || angle == 90 || angle == 180 || angle == 270 else { return }
        if cachedAudioSvc == 0 {
            cachedAudioSvc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("ShengAudio"))
        }
        guard cachedAudioSvc != 0 else { return }
        if angle == lastSyncedSpeakerAngle { return }
        let kr = IORegistryEntrySetCFProperty(cachedAudioSvc, "YudiSpeakerRotation" as CFString, NSNumber(value: angle))
        if kr == KERN_SUCCESS {
            lastSyncedSpeakerAngle = angle
        } else {
            IOObjectRelease(cachedAudioSvc)
            cachedAudioSvc = 0
            lastSyncedSpeakerAngle = -1
        }
    }

    private func applyDisplayAngle(_ angle: Int) {
        loadMonitorPanel()
        guard let mgrCls = NSClassFromString("MPDisplayMgr") as? NSObject.Type else { return }
        let mgr = mgrCls.init()
        let displaysSel = NSSelectorFromString("displays")
        guard mgr.responds(to: displaysSel),
              let arr = mgr.perform(displaysSel)?.takeUnretainedValue() as? [NSObject] else { return }
        let setOriSel = NSSelectorFromString("setOrientation:")
        typealias SetOriIMP = @convention(c) (AnyObject, Selector, Int32) -> Void
        for d in arr {
            if let can = d.value(forKey: "canChangeOrientation") as? Bool, can,
               d.responds(to: setOriSel),
               let method = class_getInstanceMethod(type(of: d), setOriSel) {
                let imp = unsafeBitCast(method_getImplementation(method), to: SetOriIMP.self)
                imp(d, setOriSel, Int32(angle))
                self.lastRotateTime = CFAbsoluteTimeGetCurrent()
                self.displayAngle = angle
                syncSpeakerRotation(angle)
                notifyUI()
                break
            }
        }
    }

    func setDisplayAngle(_ angle: Int) {
        // Manual lock from context menu disables automatic sensor rotation
        autoRotate = false
        try? FileManager.default.removeItem(atPath: rotateFlagPath)
        rescheduleSensorTimer()
        applyDisplayAngle(angle)
    }

    func toggleAutoRotate() {
        sampleSlpiSensors()
        if slpiStage >= 12 && accelSamples > 0 {
            autoRotate.toggle()
            if autoRotate {
                FileManager.default.createFile(atPath: rotateFlagPath, contents: Data("auto\n".utf8))
                pendingOri = -1
                pendingOriTicks = 0
                if accelOrientation == 0 || accelOrientation == 90 || accelOrientation == 180 || accelOrientation == 270 {
                    if accelOrientation != displayAngle { applyDisplayAngle(accelOrientation) }
                }
            } else {
                try? FileManager.default.removeItem(atPath: rotateFlagPath)
            }
            rescheduleSensorTimer()
            notifyUI()
        } else {
            let cur = readDisplayAngle()
            let next = (cur == 0 || cur == 180) ? 90 : 0
            applyDisplayAngle(next)
        }
    }

    func toggleAutoBrightness() {
        autoBrightness.toggle()
        if autoBrightness {
            FileManager.default.createFile(atPath: brightFlagPath, contents: Data("1\n".utf8))
            smoothedBrightness = -1
            lastAutoBrightness = -1
            autoBrightPauseUntil = 0
            sensorTick()
        } else {
            try? FileManager.default.removeItem(atPath: brightFlagPath)
        }
        rescheduleSensorTimer()
        notifyUI()
    }

    func toggleKeepAwake() {
        keepAwake.toggle()
        if keepAwake {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/caffeinate")
            p.arguments = ["-d", "-i"]
            try? p.run()
            caffeinateProc = p
        } else {
            caffeinateProc?.terminate()
            caffeinateProc = nil
        }
        notifyUI()
    }

    func toggleNaturalScroll() {
        naturalScroll.toggle()
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/defaults")
        p.arguments = ["write", "-g", "com.apple.swipescrolldirection", "-bool", naturalScroll ? "true" : "false"]
        try? p.run()
        notifyUI()
    }

    func toggleDetails() {
        showDetails.toggle()
        popoverHeight = PopoverLayout.contentHeight(showDetails: showDetails)
        notifyUI()
        onPopoverHeightChange?(popoverHeight)
    }

    private func runPrivilegedShell(_ command: String) {
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
            let escaped = command.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"")
            p.arguments = ["-e", "do shell script \"\(escaped)\" with administrator privileges"]
            try? p.run()
            p.waitUntilExit()
            DispatchQueue.main.async {
                self?.refresh(forceFull: true)
            }
        }
    }

    func setChargeLimit(_ pct: Int) {
        let clamped = (pct <= 0 || pct >= 100) ? 100 : max(60, min(95, pct))
        var val = Int32(clamped)
        var bp = Int32(0)
        if sysctlbyname("kern.yudi_charge_bypass", nil, nil, &bp, MemoryLayout<Int32>.size) == 0 &&
           sysctlbyname("kern.yudi_charge_limit_pct", nil, nil, &val, MemoryLayout<Int32>.size) == 0 {
            chargeBypass = false
            chargeLimitPct = clamped
            notifyUI()
            return
        }
        runPrivilegedShell("/usr/sbin/sysctl -w kern.yudi_charge_bypass=0 kern.yudi_charge_limit_pct=\(clamped)")
    }

    func toggleChargeBypass() {
        let next = !chargeBypass
        var bp = Int32(next ? 1 : 0)
        if sysctlbyname("kern.yudi_charge_bypass", nil, nil, &bp, MemoryLayout<Int32>.size) == 0 {
            chargeBypass = next
            notifyUI()
            return
        }
        runPrivilegedShell("/usr/sbin/sysctl -w kern.yudi_charge_bypass=\(next ? 1 : 0)")
    }

    func toggleLowPowerMode() {
        let next = !lowPowerMode
        let modeVal = next ? 1 : 0
        runPrivilegedShell("/usr/bin/pmset -a lowpowermode \(modeVal); /usr/sbin/sysctl -w kern.unixnu_power_mode=\(modeVal) >/dev/null 2>&1 || true")
    }

    func checkOtaManifest() {
        guard !isCheckingUpdate else { return }
        isCheckingUpdate = true
        otaManifestStatus = "正在通过国内加速镜像检查更新…"
        notifyUI()
        let baseUrl = "https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/latest/download/yudi-ota-manifest.json"
        let mirrors = ["https://ghfast.top/", "https://gh-proxy.org/", ""]
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self = self else { return }
            var foundVersion: String?
            var foundLog: String = ""
            for prefix in mirrors {
                guard let url = URL(string: prefix + baseUrl) else { continue }
                var req = URLRequest(url: url)
                req.timeoutInterval = 8
                req.setValue("YudiStats/3.0", forHTTPHeaderField: "User-Agent")
                let sem = DispatchSemaphore(value: 0)
                var gotData: Data?
                URLSession.shared.dataTask(with: req) { data, resp, _ in
                    if let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode) {
                        gotData = data
                    }
                    sem.signal()
                }.resume()
                sem.wait()
                if let data = gotData,
                   let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                   let schema = obj["schema"] as? String, schema == "yudi-ota-manifest/1",
                   let ver = obj["version"] as? String {
                    foundVersion = ver
                    foundLog = (obj["changelog"] as? String) ?? ""
                    break
                }
            }
            DispatchQueue.main.async {
                self.isCheckingUpdate = false
                if let ver = foundVersion {
                    self.otaRemoteVersion = ver
                    self.otaChangelog = foundLog
                    let newer = ver.compare(self.otaLocalVersion, options: .numeric) == .orderedDescending
                    self.otaUpdateAvailable = newer
                    self.otaManifestStatus = newer ? "发现新版本 \(ver)（当前 \(self.otaLocalVersion)）" : "已是最新版本（\(self.otaLocalVersion)）"
                } else {
                    self.otaUpdateAvailable = false
                    self.otaManifestStatus = "检查失败，请检查网络连接或代理"
                }
                self.notifyUI()
            }
        }
    }

    func startSystemOta() {
        if battPercent < 30 && !battCharging && !battExternal {
            otaManifestStatus = "电量低于 30% 且未接电源，请接通充电器后再更新"
            notifyUI()
            return
        }
        otaManifestStatus = "正在准备无损 OTA 更新并重启…"
        notifyUI()
        runPrivilegedShell("/usr/bin/python3 /private/var/ngpu/sbin/yudi-ota start-ota --yes")
    }

    func selectStartupTarget(_ target: String) {
        selectedStartupTarget = target
        notifyUI()
    }

    func rebootToTarget(_ target: String) {
        let allowed = ["macos", "android", "setup", "menu", "fastboot"]
        guard allowed.contains(target) else { return }
        runPrivilegedShell("/usr/bin/python3 /private/var/ngpu/sbin/yudi-ota set-next \(target) --reboot")
    }

    private func notifyUI() {
        if isPopoverVisible {
            objectWillChange.send()
        }
    }

    func refresh(forceFull: Bool = false) {
        if !forceFull && (isDisplayAsleep || CGDisplayIsAsleep(CGMainDisplayID()) != 0) {
            return
        }
        let now = CFAbsoluteTimeGetCurrent()
        sampleCPU(recordHistory: isPopoverVisible || forceFull)
        sampleMemory()
        sampleNetwork(now: now, recordHistory: isPopoverVisible || forceFull)

        if forceFull || (now - lastDiskTime) >= 30.0 {
            sampleDisk()
            lastDiskTime = now
        }
        if isPopoverVisible || forceFull {
            sampleUptime()
            sampleHardwareTelemetry()
            sampleVideoTelemetry()
            if forceFull || (now - lastWifiTime) >= 6.0 {
                sampleWifiInfo()
                lastWifiTime = now
            }
            sampleDisplayInfo()
            sampleSlpiSensors()
            if forceFull || (now - lastBattTime) >= 3.0 {
                sampleBattery()
                lastBattTime = now
            }
        }
        if (now - lastRotateTime) >= 0.8 {
            displayAngle = currentActiveDisplayAngle()
        }
        syncSpeakerRotation(displayAngle)

        let fmtSpeed: (Double) -> String = { kb in
            if kb < 0.5 { return "0 K" }
            if kb >= 1024.0 * 100.0 { return String(format: "%.0f M", kb / 1024.0) }
            if kb >= 1024.0 { return String(format: "%.1f M", kb / 1024.0) }
            if kb >= 100.0 { return String(format: "%.0f K", kb) }
            return String(format: "%.1f K", kb)
        }
        let snap = MenuBarSnapshot(
            cpu: Int(cpuPercent.rounded()),
            ram: Int(memPercent.rounded()),
            ssd: diskPercent,
            upText: fmtSpeed(netUpKB),
            downText: fmtSpeed(netDownKB)
        )
        if snap != lastMenuBarSnapshot {
            lastMenuBarSnapshot = snap
            onStatusBarUpdate?(snap)
        }

        // Single batched SwiftUI update ONLY when the popover is actually visible!
        if isPopoverVisible {
            objectWillChange.send()
        }
    }

    private func sampleCPU(recordHistory: Bool) {
        var count = mach_msg_type_number_t(MemoryLayout<host_cpu_load_info_data_t>.size / MemoryLayout<integer_t>.size)
        var info = host_cpu_load_info()
        let kr = withUnsafeMutablePointer(to: &info) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                host_statistics(mach_host_self(), HOST_CPU_LOAD_INFO, $0, &count)
            }
        }
        if kr == KERN_SUCCESS {
            let u = UInt64(info.cpu_ticks.0)
            let s = UInt64(info.cpu_ticks.1)
            let i = UInt64(info.cpu_ticks.2)
            let n = UInt64(info.cpu_ticks.3)
            if hasPrevCPU {
                let du = u &- prevUser
                let ds = s &- prevSys
                let di = i &- prevIdle
                let dn = n &- prevNice
                let tot = du + ds + di + dn
                if tot > 0 {
                    cpuUser = Double(du + dn) * 100.0 / Double(tot)
                    cpuSys = Double(ds) * 100.0 / Double(tot)
                    cpuPercent = min(100.0, cpuUser + cpuSys)
                    if recordHistory {
                        cpuHistory.removeFirst()
                        cpuHistory.append(cpuPercent)
                    }
                }
            }
            prevUser = u; prevSys = s; prevIdle = i; prevNice = n
            hasPrevCPU = true
        }
        if recordHistory {
            var loads = [Double](repeating: 0, count: 3)
            if getloadavg(&loads, 3) == 3 {
                loadAvg = String(format: "%.2f / %.2f / %.2f", loads[0], loads[1], loads[2])
            }
        }
    }

    private func sampleMemory() {
        var stats = vm_statistics64()
        // XNU 12377 HOST_VM_INFO64_COUNT is 62 integer_t's (Xcode 27 SDK struct grew to 104).
        var count = mach_msg_type_number_t(min(62, MemoryLayout<vm_statistics64_data_t>.size / MemoryLayout<integer_t>.size))
        let kr = withUnsafeMutablePointer(to: &stats) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                host_statistics64(mach_host_self(), HOST_VM_INFO64, $0, &count)
            }
        }
        if kr == KERN_SUCCESS {
            let pageSize = Double(vm_kernel_page_size)
            let active = Double(stats.active_count) * pageSize
            let wired = Double(stats.wire_count) * pageSize
            let comp = Double(stats.compressor_page_count) * pageSize
            let internalPages = Double(stats.internal_page_count) * pageSize
            let purgeable = Double(stats.purgeable_count) * pageSize
            let app = max(0, internalPages - purgeable)
            let used = active + wired + comp
            memAppGB = app / 1_073_741_824.0
            memWiredGB = wired / 1_073_741_824.0
            memCompressedGB = comp / 1_073_741_824.0
            memUsedGB = used / 1_073_741_824.0
            memPercent = min(100.0, (memUsedGB / max(1.0, memTotalGB)) * 100.0)
        }
        if isPopoverVisible {
            var swap = xsw_usage()
            var sz = MemoryLayout<xsw_usage>.size
            if sysctlbyname("vm.swapusage", &swap, &sz, nil, 0) == 0 {
                memSwapGB = Double(swap.xsu_used) / 1_073_741_824.0
            }
        }
    }

    private func sampleNetwork(now: CFAbsoluteTime, recordHistory: Bool) {
        var ifaddr: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifaddr) == 0, let first = ifaddr else { return }
        defer { freeifaddrs(ifaddr) }

        var inB: UInt64 = 0, outB: UInt64 = 0
        var inP: UInt64 = 0, outP: UInt64 = 0, errs: UInt64 = 0
        var ipStr = "--"

        var ptr: UnsafeMutablePointer<ifaddrs>? = first
        while let cur = ptr {
            if let namePtr = cur.pointee.ifa_name, strcmp(namePtr, "en0") == 0, let addr = cur.pointee.ifa_addr {
                let fam = addr.pointee.sa_family
                if fam == UInt8(AF_LINK), let data = cur.pointee.ifa_data {
                    let ifd = data.assumingMemoryBound(to: if_data.self).pointee
                    inB = UInt64(ifd.ifi_ibytes)
                    outB = UInt64(ifd.ifi_obytes)
                    inP = UInt64(ifd.ifi_ipackets)
                    outP = UInt64(ifd.ifi_opackets)
                    errs = UInt64(ifd.ifi_ierrors) + UInt64(ifd.ifi_oerrors)
                } else if recordHistory && fam == UInt8(AF_INET) {
                    var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                    if getnameinfo(addr, socklen_t(addr.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 {
                        ipStr = String(cString: host)
                    }
                }
            }
            ptr = cur.pointee.ifa_next
        }

        if recordHistory {
            netIP = ipStr
            netTotalInGB = Double(inB) / 1_073_741_824.0
            netTotalOutMB = Double(outB) / 1_048_576.0
            netPacketsIn = inP
            netPacketsOut = outP
            netErrors = errs
        }

        if hasPrevNet {
            let dt = max(0.5, now - prevNetTime)
            let din = inB >= prevInBytes ? Double(inB - prevInBytes) : 0
            let dout = outB >= prevOutBytes ? Double(outB - prevOutBytes) : 0
            netDownKB = din / dt / 1024.0
            netUpKB = dout / dt / 1024.0
            if recordHistory {
                netHistory.removeFirst()
                netHistory.append(netDownKB + netUpKB)
            }
        }
        prevInBytes = inB
        prevOutBytes = outB
        prevNetTime = now
        hasPrevNet = true
    }

    private func sampleDisk() {
        var st = statfs()
        if statfs("/", &st) == 0 {
            let total = Double(st.f_blocks) * Double(st.f_bsize)
            let free = Double(st.f_bavail) * Double(st.f_bsize)
            let used = max(0, total - free)
            diskTotalGB = total / 1_000_000_000.0
            diskUsedGB = used / 1_000_000_000.0
            diskPercent = total > 0 ? Int((used * 100.0 / total).rounded()) : 0
        }
    }

    private func sampleHardwareTelemetry() {
        var sz: Int = 0
        guard sysctlbyname("kern.yudi_telemetry", nil, &sz, nil, 0) == 0, sz > 1, sz <= 4096 else {
            return
        }
        var buf = [CChar](repeating: 0, count: sz + 1)
        guard sysctlbyname("kern.yudi_telemetry", &buf, &sz, nil, 0) == 0 else {
            return
        }
        let text = String(cString: buf)
        var d0Khz = 0, d1Khz = 0, d2Khz = 0
        for rawLine in text.split(separator: "\n") {
            let line = String(rawLine)
            func intField(_ prefix: String) -> Int? {
                guard let r = line.range(of: prefix) else { return nil }
                let tail = line[r.upperBound...]
                let token = tail.prefix { $0 == "-" || ($0 >= "0" && $0 <= "9") }
                return Int(token)
            }
            if line.hasPrefix("thermal ") {
                let t0 = intField("d0=") ?? 0
                let t1 = intField("d1=") ?? 0
                let t2 = intField("d2=") ?? 0
                let tc = intField("cpuss=") ?? 0
                let tg = intField("gpu=") ?? 0
                let to = intField("other=") ?? 0
                let peakCpuMc = max(t0, max(t1, max(t2, tc)))
                if peakCpuMc > 1000 && peakCpuMc < 130000 {
                    cpuTempC = Double(peakCpuMc) / 1000.0
                }
                if tg > 1000 && tg < 130000 {
                    gpuTempC = Double(tg) / 1000.0
                }
                if to > 1000 && to < 130000 {
                    socTempC = Double(to) / 1000.0
                }
            } else if line.hasPrefix("gpu ") {
                if let m = intField("mhz="), m >= 0 { gpuFreqMHz = m }
                if let b = intField("busy="), b >= 0 { gpuBusyPct = min(100, b) }
                if let tp = intField("turnip=") {
                    let base = gpuModel.components(separatedBy: " · ").first ?? "Adreno 730"
                    gpuModel = "\(base) · \(tp != 0 ? "TurnipMetal" : "NativeMetal")"
                }
            } else if line.hasPrefix("pm ") || line.hasPrefix("display ") {
                if let hz = intField("vsync_hz=") ?? intField("vsync="), hz >= 30 && hz <= 240 {
                    displayVsyncHz = hz
                }
            } else if line.hasPrefix("dpu81 ") {
                dpuUbwcActive = ((intField("ubwc_rdy=") ?? 0) != 0 && (intField("mode=") ?? 0) > 0)
            } else if line.hasPrefix("heat_limit ") {
                let d1 = intField("d1=") ?? 1000
                let d2 = intField("d2=") ?? 1000
                let gp = intField("gpu=") ?? 1000
                let lpm = intField("lpm=") ?? 0
                heatLimitD1Pm = d1
                heatLimitD2Pm = d2
                heatLimitGpuPm = gp
                heatLimitActive = (d1 < 1000 || d2 < 1000 || gp < 1000)
                if lpm != 0 { lowPowerMode = true }
            } else if line.hasPrefix("d0 ") {
                d0Khz = intField("state_khz=") ?? intField("vote_khz=") ?? 0
            } else if line.hasPrefix("d1 ") {
                d1Khz = intField("state_khz=") ?? intField("vote_khz=") ?? 0
            } else if line.hasPrefix("d2 ") {
                d2Khz = intField("state_khz=") ?? intField("vote_khz=") ?? 0
            }
        }
        let freqs = [d0Khz, d1Khz, d2Khz].filter { $0 > 0 }
        if let lo = freqs.min(), let hi = freqs.max() {
            cpuFreqRangeText = String(format: "%.2f – %.2f GHz", Double(lo) / 1_000_000.0, Double(hi) / 1_000_000.0)
        }
        if d0Khz > 0 && d1Khz > 0 && d2Khz > 0 {
            cpuClusterText = String(format: "E %.2f · M %.2f · X2 %.2f G", Double(d0Khz) / 1e6, Double(d1Khz) / 1e6, Double(d2Khz) / 1e6)
        }
    }

    private func sampleVideoTelemetry() {
        var sz: Int = 0
        guard sysctlbyname("kern.yudi_video", nil, &sz, nil, 0) == 0, sz > 1, sz <= 1024 else {
            return
        }
        var buf = [CChar](repeating: 0, count: sz + 1)
        guard sysctlbyname("kern.yudi_video", &buf, &sz, nil, 0) == 0 else {
            return
        }
        let text = String(cString: buf)
        func intField(_ prefix: String) -> Int? {
            guard let r = text.range(of: prefix) else { return nil }
            let tail = text[r.upperBound...]
            let token = tail.prefix { $0 == "-" || ($0 >= "0" && $0 <= "9") }
            return Int(token)
        }
        let vpu = intField("vpu=") ?? 0
        let vt = intField("vt=") ?? 0
        videoVpuReady = (vpu == 6 && vt == 2)
        videoH264Ok = max(0, intField("h264_ok=") ?? 0)
        videoHevcOk = max(0, intField("hevc_ok=") ?? 0)
        videoVp9Ok = max(0, intField("vp9_ok=") ?? 0)
        videoActiveSessions = max(0, (intField("h264_active=") ?? 0) + (intField("hevc_active=") ?? 0) + (intField("vp9_active=") ?? 0))
    }

    private func sampleUptime() {
        var bt = timeval()
        var sz = MemoryLayout<timeval>.size
        if sysctlbyname("kern.boottime", &bt, &sz, nil, 0) == 0 {
            let secs = max(0, Int(Date().timeIntervalSince1970) - bt.tv_sec)
            let h = secs / 3600
            let m = (secs % 3600) / 60
            uptimeText = h > 0 ? "\(h) 小时 \(m) 分钟" : "\(m) 分钟"
        }
    }

    private func sampleBattery() {
        var pmMode: Int32 = 0
        var pmSz = MemoryLayout<Int32>.size
        if sysctlbyname("kern.unixnu_power_mode", &pmMode, &pmSz, nil, 0) == 0 {
            lowPowerMode = (pmMode != 0) || ProcessInfo.processInfo.isLowPowerModeEnabled
        } else {
            lowPowerMode = ProcessInfo.processInfo.isLowPowerModeEnabled
        }
        var lim: Int32 = 0
        var limSz = MemoryLayout<Int32>.size
        if sysctlbyname("kern.yudi_charge_limit_pct", &lim, &limSz, nil, 0) == 0 {
            chargeControlAvailable = true
            chargeLimitPct = (lim >= 60 && lim <= 95) ? Int(lim) : 100
        }
        var bp: Int32 = 0
        var bpSz = MemoryLayout<Int32>.size
        if sysctlbyname("kern.yudi_charge_bypass", &bp, &bpSz, nil, 0) == 0 {
            chargeControlAvailable = true
            chargeBypass = (bp != 0)
        }
        if let snap = IOPSCopyPowerSourcesInfo()?.takeRetainedValue(),
           let list = IOPSCopyPowerSourcesList(snap)?.takeRetainedValue() as? [CFTypeRef],
           let first = list.first,
           let desc = IOPSGetPowerSourceDescription(snap, first)?.takeUnretainedValue() as? [String: Any] {
            battPercent = desc[kIOPSCurrentCapacityKey as String] as? Int ?? battPercent
            let state = desc[kIOPSPowerSourceStateKey as String] as? String ?? ""
            battExternal = (state == kIOPSACPowerValue as String)
            battCharging = desc[kIOPSIsChargingKey as String] as? Bool ?? false
        }

        // Match ShengBattery -> YudiBattery -> AppleSmartBattery -> IOPMPowerSource
        var service: io_service_t = 0
        for clsName in ["ShengBattery", "YudiBattery", "AppleSmartBattery", "IOPMPowerSource"] {
            let s = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching(clsName))
            if s != 0 {
                service = s
                break
            }
        }
        if service != 0 {
            defer { IOObjectRelease(service) }
            func readSigned64(_ key: String) -> Int64? {
                guard let raw = IORegistryEntryCreateCFProperty(service, key as CFString, kCFAllocatorDefault, 0)?.takeRetainedValue(),
                      let num = raw as? NSNumber else { return nil }
                return Int64(bitPattern: num.uint64Value)
            }
            if let v = readSigned64("Voltage"), v > 0 {
                battVolts = Double(v) / 1000.0
            }
            if let a = readSigned64("InstantAmperage") ?? readSigned64("Amperage") {
                battAmps = Double(a) / 1000.0
            }
            if let t = readSigned64("Temperature"), (t >= -4000 && t <= 9000) || (t > 20000 && t < 38000) {
                // Safe conversion: centi-Kelvin (>20000) fallback else signed 0.01 C (supports sub-zero C)
                battTempC = t > 20000 ? (Double(t) - 27315.0) / 100.0 : Double(t) / 100.0
            }
            if let c = readSigned64("CycleCount"), c >= 0 {
                battCycles = Int(c)
            }
            let nomCap = readSigned64("NominalChargeCapacity") ?? readSigned64("AppleRawMaxCapacity") ?? 0
            let designCap = readSigned64("DesignCapacity") ?? 0
            if nomCap > 0 && designCap > 0 {
                battHealth = min(100, max(1, Int((Double(nomCap) * 100.0 / Double(designCap)).rounded())))
            } else if let maxPct = readSigned64("MaximumCapacityPercent"), maxPct > 0 && maxPct <= 100 {
                battHealth = Int(maxPct)
            }
            battCellWatts = battVolts * battAmps

            adapterVolts = 0
            adapterAmps = 0
            adapterMaxWatts = 0
            adapterLiveWatts = 0
            if let ad = IORegistryEntryCreateCFProperty(service, "AdapterDetails" as CFString, kCFAllocatorDefault, 0)?.takeRetainedValue() as? [String: Any] {
                if let mv = (ad["AdapterVoltage"] as? NSNumber)?.int64Value, mv > 0 {
                    adapterVolts = Double(mv) / 1000.0
                }
                if let ma = ((ad["Amperage"] ?? ad["Current"]) as? NSNumber)?.int64Value, ma > 0 {
                    adapterAmps = Double(ma) / 1000.0
                }
                if let w = (ad["Watts"] as? NSNumber)?.int64Value, w > 0 {
                    adapterMaxWatts = w > 250 ? (Double(w) / 1000.0) : Double(w)
                }
                adapterLiveWatts = adapterVolts * adapterAmps
            }
            if let xc = IORegistryEntryCreateCFProperty(service, "XiaomiChargeStats" as CFString, kCFAllocatorDefault, 0)?.takeRetainedValue() as? [String: Any] {
                func xcInt(_ k: String) -> Int? { (xc[k] as? NSNumber)?.intValue }
                if let mv = xcInt("UsbMv"), mv > 0, adapterVolts < 0.1 {
                    adapterVolts = Double(mv) / 1000.0
                }
                if let ma = xcInt("UsbMa"), ma > 0, adapterAmps < 0.05 {
                    adapterAmps = Double(ma) / 1000.0
                }
                if adapterLiveWatts < 0.1 && adapterVolts > 0.1 && adapterAmps > 0.05 {
                    adapterLiveWatts = adapterVolts * adapterAmps
                }
                if let aw = xcInt("AdapterWatts"), aw > 0 {
                    adapterMaxWatts = max(adapterMaxWatts, Double(aw))
                }
                if let pmw = xcInt("PowerMaxW"), pmw > 0 {
                    adapterMaxWatts = max(adapterMaxWatts, Double(pmw))
                }
                if let bpw = xcInt("BatteryPowerMw"), abs(bpw) > 0 {
                    battCellWatts = Double(bpw) / 1000.0
                }
                chargeFccMa = max(0, xcInt("FccMa") ?? 0)
                chargeIclMa = max(0, xcInt("InputLimitMa") ?? 0)
                chargeThermalLevel = xcInt("ThermalLevel") ?? -1
                chargeThermalLevelMax = max(0, xcInt("ThermalLevelMax") ?? 0)
                chargePdVerified = (xcInt("PdVerified") ?? 0) > 0
                chargeGaugeVerified = (xcInt("GaugeVerified") ?? 0) > 0
                chargeAdapterVerified = (xcInt("AdapterVerified") ?? 0) > 0
                chargeCp1Ok = (xcInt("Cp1Ok") ?? 0) > 0
                chargeCp2Ok = (xcInt("Cp2Ok") ?? 0) > 0
                chargeCp1Ma = max(0, xcInt("Cp1Ma") ?? 0)
                chargeCp2Ma = max(0, xcInt("Cp2Ma") ?? 0)
                smartChgSupported = (xcInt("SmartChgSupported") ?? 0) != 0
                if let proto = xc["Protocol"] as? String, !proto.isEmpty {
                    chargeProtocolText = proto
                }
                if let limVal = xcInt("ChargeLimitPct"), limVal >= 60 && limVal <= 100 {
                    chargeLimitPct = limVal
                }
                if let bpVal = xcInt("ChargeBypass") {
                    chargeBypass = (bpVal != 0)
                }
            } else {
                smartChgSupported = false
            }
            if battExternal {
                battWatts = adapterLiveWatts > 0.1 ? adapterLiveWatts : (adapterMaxWatts > 0.1 ? adapterMaxWatts : abs(battCellWatts))
            } else {
                battWatts = abs(battCellWatts)
            }
        }
    }

    private static func detectGpuModel() -> String {
        var bootArgs = ""
        var bsz: Int = 0
        if sysctlbyname("kern.bootargs", nil, &bsz, nil, 0) == 0, bsz > 1, bsz <= 4096 {
            var bbuf = [CChar](repeating: 0, count: bsz + 1)
            if sysctlbyname("kern.bootargs", &bbuf, &bsz, nil, 0) == 0 {
                bootArgs = String(cString: bbuf)
            }
        }
        let backend = (bootArgs.contains("gpu-turnip=1") || bootArgs.contains("turnip=1")) ? "TurnipMetal" : "NativeMetal"
        let matching = IOServiceMatching("IOAccelerator")
        var iter: io_iterator_t = 0
        guard IOServiceGetMatchingServices(kIOMainPortDefault, matching, &iter) == KERN_SUCCESS else {
            return "Adreno 730 · \(backend)"
        }
        defer { IOObjectRelease(iter) }
        var svc = IOIteratorNext(iter)
        while svc != 0 {
            defer { IOObjectRelease(svc); svc = IOIteratorNext(iter) }
            if let prop = IORegistryEntryCreateCFProperty(svc, "model" as CFString, kCFAllocatorDefault, 0)?.takeRetainedValue() {
                if let s = prop as? String, !s.isEmpty {
                    return "\(s) · \(backend)"
                } else if let d = prop as? Data, let s = String(data: d, encoding: .utf8)?.trimmingCharacters(in: CharacterSet(charactersIn: "\0 \n")), !s.isEmpty {
                    return "\(s) · \(backend)"
                }
            }
        }
        return "Adreno 730 · \(backend)"
    }

    private func sampleWifiInfo() {
        guard let iface = CWWiFiClient.shared().interface() else {
            netWifiInfo = "en0 · \(netIP)"
            return
        }
        let rssi = iface.rssiValue()
        let ch = iface.wlanChannel()
        var parts: [String] = []
        if let c = ch {
            let band = c.channelBand == .band5GHz ? "5GHz" : (c.channelBand == .band2GHz ? "2.4GHz" : "6GHz")
            parts.append("\(band) Ch\(c.channelNumber)")
        }
        if rssi != 0 {
            parts.append("\(rssi) dBm")
        }
        netWifiInfo = parts.isEmpty ? "en0 · \(netIP)" : parts.joined(separator: " · ")
    }

    private func sampleDisplayInfo() {
        let did = CGMainDisplayID()
        if let mode = CGDisplayCopyDisplayMode(did) {
            displayLogicalWidth = mode.width
            displayLogicalHeight = mode.height
            displayPixelWidth = mode.pixelWidth
            displayPixelHeight = mode.pixelHeight
            displayIsHiDPI = (mode.pixelWidth >= mode.width * 2)
            let modeHz = mode.refreshRate > 1 ? Int(mode.refreshRate.rounded()) : displayVsyncHz
            let hz = displayVsyncHz >= 30 ? displayVsyncHz : modeHz
            if displayIsHiDPI {
                displayInfo = "\(mode.width)×\(mode.height) @2x (\(mode.pixelWidth)×\(mode.pixelHeight)) · \(hz) Hz"
            } else {
                displayInfo = "\(mode.pixelWidth)×\(mode.pixelHeight) · \(hz) Hz"
            }
        }
        if let b = readDisplayBrightness(), b >= 0.05 {
            displayBrightness = max(0.15, min(1.0, b))
        }
    }
}

// MARK: - Sparkline View

struct SparklineView: View {
    let values: [Double]
    let maxVal: Double
    let color: Color

    var body: some View {
        GeometryReader { geo in
            let w = geo.size.width
            let h = geo.size.height
            let cap = max(maxVal, values.max() ?? 1, 1)
            Path { path in
                for (i, v) in values.enumerated() {
                    let x = w * CGFloat(i) / CGFloat(max(1, values.count - 1))
                    let y = h - (h * CGFloat(min(v, cap) / cap))
                    if i == 0 { path.move(to: CGPoint(x: x, y: y)) }
                    else { path.addLine(to: CGPoint(x: x, y: y)) }
                }
            }
            .stroke(color, style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
        }
    }
}

// MARK: - Dashboard Popover UI

struct DashboardView: View {
    @ObservedObject var model: SystemStatsModel

    var body: some View {
        VStack(spacing: 10) {
            // Header
            HStack(spacing: 10) {
                ZStack {
                    RoundedRectangle(cornerRadius: 8)
                        .fill(Color.blue.opacity(0.18))
                        .frame(width: 30, height: 30)
                    Image(systemName: "ipad.landscape")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundColor(.blue)
                }
                VStack(alignment: .leading, spacing: 1) {
                    HStack(spacing: 6) {
                        Text("Xiaomi Pad 6 Max 14")
                            .font(.system(size: 13, weight: .semibold))
                        Text("v\(model.otaLocalVersion)")
                            .font(.system(size: 10, weight: .medium, design: .monospaced))
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(Color.primary.opacity(0.08))
                            .cornerRadius(4)
                    }
                    Text("macOS 27.3 · SM8475 yudi")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                }
                Spacer()
                Button(action: { model.checkOtaManifest() }) {
                    Image(systemName: model.isCheckingUpdate ? "hourglass" : "arrow.triangle.2.circlepath")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundColor(.secondary)
                        .frame(width: 24, height: 24)
                        .background(Color.primary.opacity(0.06))
                        .clipShape(Circle())
                }
                .buttonStyle(.plain)
                .help("检查系统 OTA 更新")
                Button(action: { NSApp.terminate(nil) }) {
                    Image(systemName: "power")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundColor(.secondary)
                        .frame(width: 24, height: 24)
                        .background(Color.primary.opacity(0.06))
                        .clipShape(Circle())
                }
                .buttonStyle(.plain)
                .help("退出 YudiStats")
            }
            .padding(.horizontal, 4)

            ScrollView(.vertical, showsIndicators: true) {
              VStack(spacing: 10) {
            // Row 1: CPU + RAM
            HStack(spacing: 8) {
                // CPU Card
                VStack(alignment: .leading, spacing: 5) {
                    HStack {
                        Label("处理器", systemImage: "cpu")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundColor(.secondary)
                        Spacer()
                        if model.cpuTempC > 1.0 {
                            Text(String(format: "%.1f°C", model.cpuTempC))
                                .font(.system(size: 10.5, weight: .semibold, design: .rounded))
                                .foregroundColor(model.cpuTempC >= 75 ? .red : (model.cpuTempC >= 58 ? .orange : .green))
                                .padding(.horizontal, 5).padding(.vertical, 1)
                                .background((model.cpuTempC >= 75 ? Color.red : (model.cpuTempC >= 58 ? Color.orange : Color.green)).opacity(0.14))
                                .cornerRadius(4)
                        }
                        Text("\(Int(model.cpuPercent.rounded()))%")
                            .font(.system(size: 15, weight: .bold, design: .rounded))
                    }
                    SparklineView(values: model.cpuHistory, maxVal: 100, color: .blue)
                        .frame(height: 22)
                    if model.cpuFreqRangeText != "--" || model.cpuTempC > 1.0 {
                        Text(model.cpuTempC > 1.0 ? "\(model.cpuFreqRangeText) · \(String(format: "%.1f°C", model.cpuTempC))" : model.cpuFreqRangeText)
                            .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                            .foregroundColor(.secondary)
                            .lineLimit(1)
                    }
                    Divider().opacity(0.4)
                    statRow("负载", model.loadAvg)
                    statRow("占比", String(format: "用户 %.0f%% · 系统 %.0f%%", model.cpuUser, model.cpuSys))
                    if model.cpuClusterText != "--" {
                        statRow("核心", model.cpuClusterText)
                    } else {
                        statRow("芯片", model.cpuBrand)
                    }
                }
                .padding(10)
                .background(Color.primary.opacity(0.045))
                .cornerRadius(12)

                // RAM Card
                VStack(alignment: .leading, spacing: 5) {
                    HStack {
                        Label("内存", systemImage: "memorychip")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundColor(.secondary)
                        Spacer()
                        Text("\(Int(model.memPercent.rounded()))%")
                            .font(.system(size: 15, weight: .bold, design: .rounded))
                    }
                    ProgressView(value: model.memPercent, total: 100)
                        .tint(model.memPercent > 85 ? .orange : .green)
                    HStack {
                        Text(String(format: "%.1f / %.1f GB", model.memUsedGB, model.memTotalGB))
                            .font(.system(size: 10))
                            .foregroundColor(.secondary)
                        Spacer()
                        Text(model.memPercent > 85 ? "● 偏高" : "● 正常")
                            .font(.system(size: 10, weight: .medium))
                            .foregroundColor(model.memPercent > 85 ? .orange : .green)
                    }
                    Divider().opacity(0.4)
                    statRow("应用内存", String(format: "%.1f GB", model.memAppGB))
                    statRow("联动内存", String(format: "%.1f GB", model.memWiredGB))
                    statRow("压缩 / 交换", String(format: "%.1fG / %.1fG", model.memCompressedGB, model.memSwapGB))
                }
                .padding(10)
                .background(Color.primary.opacity(0.045))
                .cornerRadius(12)
            }

            // Row 2: Wi-Fi Card
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Label("Wi-Fi", systemImage: "wifi")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundColor(.blue)
                    Spacer()
                    Text(String(format: "累计 ↓ %.2f GB · ↑ %.0f MB", model.netTotalInGB, model.netTotalOutMB))
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                }
                HStack(alignment: .center) {
                    Text(String(format: "↓ %.0f KB/s", model.netDownKB))
                        .font(.system(size: 13, weight: .bold, design: .rounded))
                    Text(String(format: "↑ %.0f KB/s", model.netUpKB))
                        .font(.system(size: 13, weight: .bold, design: .rounded))
                        .padding(.leading, 8)
                    Spacer()
                    SparklineView(values: model.netHistory, maxVal: 500, color: .cyan)
                        .frame(width: 90, height: 18)
                }
                Divider().opacity(0.4)
                statRow("无线", model.netWifiInfo)
                statRow("接口", "en0 · \(model.netIP)")
                statRow("报文", "收 \(model.netPacketsIn) · 发 \(model.netPacketsOut) · 错 \(model.netErrors)")
            }
            .padding(10)
            .background(Color.primary.opacity(0.045))
            .cornerRadius(12)

            // Row 3: Battery / Power Card
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Label(model.battExternal ? "外部供电 · \(model.battPercent)%" : "电池供电 · \(model.battPercent)%",
                          systemImage: model.battExternal ? "bolt.fill" : "battery.75")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundColor(.green)
                    Spacer()
                    if model.battTempC > 1.0 {
                        Text(String(format: "🌡 %.1f°C", model.battTempC))
                            .font(.system(size: 10.5, weight: .semibold, design: .rounded))
                            .foregroundColor(model.battTempC >= 42 ? .red : (model.battTempC >= 36 ? .orange : .blue))
                            .padding(.horizontal, 6).padding(.vertical, 2)
                            .background((model.battTempC >= 42 ? Color.red : (model.battTempC >= 36 ? Color.orange : Color.blue)).opacity(0.14))
                            .cornerRadius(6)
                    }
                    Text(model.battExternal ? String(format: "⚡ 供电 %.1f W", model.battWatts) : String(format: "⚡ %.1f W", model.battWatts))
                        .font(.system(size: 10.5, weight: .semibold, design: .rounded))
                        .padding(.horizontal, 7).padding(.vertical, 2)
                        .background(Color.green.opacity(0.16))
                        .cornerRadius(6)
                }
                ProgressView(value: Double(model.battPercent), total: 100)
                    .tint(.green)
                Divider().opacity(0.4)
                if model.battExternal && model.adapterVolts > 0.1 {
                    statRow("USB 输入", String(format: "%.2f V · %.2f A (上限 %.1fW)", model.adapterVolts, model.adapterAmps, max(model.adapterMaxWatts, model.adapterLiveWatts)))
                }
                statRow("电芯电压 / 电流", String(format: "%.2f V · %+.2f A (%+.1fW)", model.battVolts, model.battAmps, model.battCellWatts))
                if model.battExternal && (model.chargeFccMa > 0 || model.chargeIclMa > 0 || model.chargeThermalLevel >= 0) {
                    let fccStr = model.chargeFccMa > 0 ? "\(model.chargeFccMa)mA" : "--"
                    let iclStr = model.chargeIclMa > 0 ? "\(model.chargeIclMa)mA" : "--"
                    let thStr = model.chargeThermalLevel >= 0 ? "L\(model.chargeThermalLevel)/\(max(model.chargeThermalLevelMax, 15))" : "--"
                    statRow("FCC / ICL / 温控", "\(fccStr) · \(iclStr) · \(thStr)")
                }
                if model.battExternal && (model.chargePdVerified || model.chargeGaugeVerified || model.chargeAdapterVerified || model.chargeCp1Ok || model.chargeCp2Ok) {
                    let authText = "PD:\(model.chargePdVerified ? "✓" : "-") 电芯:\(model.chargeGaugeVerified ? "✓" : "-") 适配器:\(model.chargeAdapterVerified ? "✓" : "-")"
                    statRow("快充认证", authText)
                }
                statRow("电池健康", String(format: "健康 %d%% · 循环 %d 次", model.battHealth, model.battCycles))
                if !model.chargeProtocolText.isEmpty {
                    statRow("快充协议", model.chargeProtocolText)
                }
                if model.smartChgSupported && model.chargeControlAvailable {
                    HStack(spacing: 5) {
                        Text("充电保护")
                            .font(.system(size: 10))
                            .foregroundColor(.secondary)
                        Spacer()
                        chargePill("100%", active: !model.chargeBypass && model.chargeLimitPct >= 100) { model.setChargeLimit(100) }
                        chargePill("85%", active: !model.chargeBypass && model.chargeLimitPct == 85) { model.setChargeLimit(85) }
                        chargePill("80%", active: !model.chargeBypass && model.chargeLimitPct == 80) { model.setChargeLimit(80) }
                        chargePill("旁路", active: model.chargeBypass) { model.toggleChargeBypass() }
                    }
                    .padding(.top, 2)
                }
            }
            .padding(10)
            .background(Color.primary.opacity(0.045))
            .cornerRadius(12)

            // Row 3.5: 4-Zone Thermal & Display Control (Brightness + 5-Tier 16:10 HiDPI @ 120 Hz)
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Label("温度与显示", systemImage: "thermometer.medium")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundColor(.orange)
                    Spacer()
                    if model.heatLimitActive || model.chargeThermalLevel > 0 {
                        Text(model.heatLimitActive ? "温控限频中" : "快充温控 L\(model.chargeThermalLevel)")
                            .font(.system(size: 9.5, weight: .semibold))
                            .foregroundColor(.orange)
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(Color.orange.opacity(0.14))
                            .cornerRadius(4)
                    }
                }
                HStack(spacing: 6) {
                    thermalBadge("CPU", model.cpuTempC, warn: 60, hot: 78)
                    thermalBadge("GPU", model.gpuTempC, warn: 60, hot: 78)
                    thermalBadge("SoC", model.socTempC, warn: 50, hot: 65)
                    thermalBadge("电池", model.battTempC, warn: 38, hot: 43)
                }
                Divider().opacity(0.4)
                statRow("屏幕", "\(model.displayInfo) · \(model.dpuUbwcActive ? "DPU 8.1 UBWC" : "DPU 8.1")")
                HStack(spacing: 6) {
                    Image(systemName: "sun.min")
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                    Slider(
                        value: Binding(
                            get: { model.displayBrightness },
                            set: { model.setManualBrightness($0) }
                        ),
                        in: 0.15...1.0
                    )
                    .controlSize(.mini)
                    Text("\(Int((model.displayBrightness * 100.0).rounded()))%")
                        .font(.system(size: 10, weight: .medium, design: .monospaced))
                        .frame(width: 32, alignment: .trailing)
                }
                HStack(spacing: 4) {
                    Text("HiDPI")
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                    Spacer()
                    ForEach(model.hidpiTiers) { tier in
                        let active = (model.displayLogicalWidth == tier.width && model.displayLogicalHeight == tier.height)
                        Button(action: { model.selectHiDpiTier(tier) }) {
                            Text(tier.label)
                                .font(.system(size: 9.5, weight: active ? .semibold : .medium, design: .monospaced))
                                .foregroundColor(active ? .white : .primary)
                                .padding(.horizontal, 5).padding(.vertical, 2)
                                .background(active ? Color.blue : Color.primary.opacity(0.08))
                                .cornerRadius(5)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .padding(10)
            .background(Color.primary.opacity(0.045))
            .cornerRadius(12)

            // Row 4: Hardware & System (collapsible)
            if model.showDetails {
                VStack(alignment: .leading, spacing: 5) {
                    Label("硬件与系统", systemImage: "desktopcomputer")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundColor(.blue)
                    statRow("处理器", model.cpuTempC > 1.0 ? String(format: "%@ · %.1f°C", model.cpuBrand, model.cpuTempC) : model.cpuBrand)
                    statRow("GPU", model.gpuTempC > 1.0
                            ? (model.gpuFreqMHz > 0
                               ? String(format: "%@ · %d MHz · %.1f°C (%d%%)", model.gpuModel, model.gpuFreqMHz, model.gpuTempC, model.gpuBusyPct)
                               : String(format: "%@ · %.1f°C", model.gpuModel, model.gpuTempC))
                            : model.gpuModel)
                    statRow("视频硬解", model.videoVpuReady
                            ? "Iris2 · H264:\(model.videoH264Ok) HEVC:\(model.videoHevcOk) VP9:\(model.videoVp9Ok)"
                            : "Iris2 VPU 2.0 待机")
                    statRow("方向", "\(model.displayAngle)°")
                    if model.slpiStage >= 12 {
                        statRow("环境光", model.alsDisplayText)
                        statRow("重力", model.accelDisplayText)
                    }
                    statRow("存储", String(format: "%.1f / %.0f GB (%d%%)", model.diskUsedGB, model.diskTotalGB, model.diskPercent))
                    statRow("运行", model.uptimeText)
                    Group {
                        if model.heatLimitActive || model.lowPowerMode {
                            statRow("功耗温控", String(format: "%@ · M%d%% X2 %d%% GPU%d%%",
                                    model.lowPowerMode ? "低电量" : "85°C限频",
                                    model.heatLimitD1Pm / 10, model.heatLimitD2Pm / 10, model.heatLimitGpuPm / 10))
                        }
                        if model.keyboardAttached {
                            statRow("磁吸键盘", "已连接（自动旋转暂停）")
                        }
                        statRow("系统", "XNU \(model.kernelRelease) · 26C5035r")
                    }
                }
                .padding(10)
                .background(Color.primary.opacity(0.045))
                .cornerRadius(12)
            }

            // Row 6: Native macOS System Settings — 软件更新与启动磁盘 (inside ScrollView so never clipped)
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Image(systemName: "arrow.triangle.2.circlepath.circle.fill")
                        .font(.system(size: 13))
                        .foregroundColor(Color(red: 0.04, green: 0.52, blue: 1.0))
                    Text("软件更新与启动磁盘")
                        .font(.system(size: 11.5, weight: .semibold))
                    Spacer()
                    Text("v\(model.otaLocalVersion)")
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundColor(.secondary)
                }

                // Software Update grouped box
                VStack(alignment: .leading, spacing: 6) {
                    Text(model.otaManifestStatus)
                        .font(.system(size: 10.5))
                        .foregroundColor(model.otaUpdateAvailable ? .primary : .secondary)
                        .lineLimit(2)
                    if !model.otaChangelog.isEmpty {
                        Text(model.otaChangelog)
                            .font(.system(size: 9.5))
                            .foregroundColor(.secondary)
                            .lineLimit(2)
                    }
                    HStack(spacing: 6) {
                        Button(action: { model.checkOtaManifest() }) {
                            Text(model.isCheckingUpdate ? "检查中…" : "检查更新")
                                .font(.system(size: 10.5, weight: .medium))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 5)
                                .background(Color.primary.opacity(0.08))
                                .cornerRadius(7)
                        }
                        .buttonStyle(.plain)
                        .disabled(model.isCheckingUpdate)

                        Button(action: { model.startSystemOta() }) {
                            Text("立即更新")
                                .font(.system(size: 10.5, weight: .semibold))
                                .foregroundColor(.white)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 5)
                                .background(Color(red: 0.04, green: 0.52, blue: 1.0))
                                .cornerRadius(7)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(8)
                .background(Color.primary.opacity(0.05))
                .cornerRadius(9)

                // Startup Disk horizontal selector
                VStack(alignment: .leading, spacing: 6) {
                    Text("启动磁盘")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundColor(.secondary)
                    HStack(spacing: 5) {
                        startupDiskCell(id: "macos", title: "macOS", icon: "internaldrive.fill")
                        startupDiskCell(id: "android", title: "澎湃 OS", icon: "externaldrive.fill")
                        startupDiskCell(id: "setup", title: "选项", icon: "gearshape.fill")
                        startupDiskCell(id: "fastboot", title: "Fastboot", icon: "bolt.horizontal.fill")
                    }
                    HStack(spacing: 6) {
                        Button(action: { model.rebootToTarget("menu") }) {
                            Text("重启至启动菜单")
                                .font(.system(size: 10, weight: .medium))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 5)
                                .background(Color.primary.opacity(0.08))
                                .cornerRadius(7)
                        }
                        .buttonStyle(.plain)

                        Button(action: { model.rebootToTarget(model.selectedStartupTarget) }) {
                            Text("重新启动…")
                                .font(.system(size: 10, weight: .semibold))
                                .foregroundColor(.white)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 5)
                                .background(Color(red: 0.04, green: 0.52, blue: 1.0))
                                .cornerRadius(7)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(8)
                .background(Color.primary.opacity(0.05))
                .cornerRadius(9)

                Text("QQ 群：513350424 · 致谢 UniXNU / yzddmr6 / fangjiejiee / mccding / zus12873 / Droid-VM / CrossDarwin / a414339491-source / 493Arceus")
                    .font(.system(size: 8.5))
                    .foregroundColor(.secondary)
                    .lineLimit(2)
            }
            .padding(10)
            .background(Color.primary.opacity(0.04))
            .cornerRadius(12)
              }
            }
            .frame(maxHeight: .infinity)

            Button(action: { model.toggleDetails() }) {
                HStack(spacing: 4) {
                    Image(systemName: model.showDetails ? "chevron.up" : "chevron.down")
                    Text(model.showDetails ? "收起详细参数" : "展开详细参数")
                }
                .font(.system(size: 10.5, weight: .medium))
                .foregroundColor(.secondary)
            }
            .buttonStyle(.plain)

            // Row 5: Control Center style circular toggles (always reachable below ScrollView)
            HStack(spacing: 8) {
                quickToggle(icon: "rectangle.portrait.rotate",
                            title: model.autoRotate ? "自动旋转" : (model.displayAngle == 0 ? "自动旋转" : "锁定 \(model.displayAngle)°"),
                            active: model.autoRotate,
                            action: model.toggleAutoRotate)
                    .contextMenu {
                        Button(model.autoRotate ? "关闭自动旋转" : "开启自动旋转") { model.toggleAutoRotate() }
                        Divider()
                        Button("锁定横屏 0°") { model.setDisplayAngle(0) }
                        Button("锁定竖屏 90°") { model.setDisplayAngle(90) }
                        Button("锁定倒置 180°") { model.setDisplayAngle(180) }
                        Button("锁定竖屏 270°") { model.setDisplayAngle(270) }
                    }
                quickToggle(icon: "sun.max.fill", title: "自动亮度", active: model.autoBrightness, action: model.toggleAutoBrightness)
                quickToggle(icon: "leaf.fill", title: "低电量", active: model.lowPowerMode, action: model.toggleLowPowerMode)
                quickToggle(icon: "cup.and.saucer.fill", title: "保持唤醒", active: model.keepAwake, action: model.toggleKeepAwake)
                quickToggle(icon: "computermouse", title: "自然滚动", active: model.naturalScroll, action: model.toggleNaturalScroll)
            }
            .padding(.vertical, 4)
        }
        .padding(12)
        .frame(width: PopoverLayout.width, height: model.popoverHeight)
    }

    private func thermalBadge(_ label: String, _ temp: Double, warn: Double, hot: Double) -> some View {
        let color: Color = temp <= 1.0 ? .secondary : (temp >= hot ? .red : (temp >= warn ? .orange : .green))
        let valText = temp > 1.0 ? String(format: "%.1f°", temp) : "--"
        return VStack(spacing: 2) {
            Text(label)
                .font(.system(size: 9, weight: .medium))
                .foregroundColor(.secondary)
            Text(valText)
                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                .foregroundColor(color)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 4)
        .background(color.opacity(0.10))
        .cornerRadius(6)
    }

    private func startupDiskCell(id: String, title: String, icon: String) -> some View {
        let active = model.selectedStartupTarget == id
        return Button(action: {
            model.selectStartupTarget(id)
        }) {
            VStack(spacing: 3) {
                Image(systemName: icon)
                    .font(.system(size: 13))
                    .foregroundColor(active ? .white : .primary)
                Text(title)
                    .font(.system(size: 9, weight: active ? .semibold : .regular))
                    .foregroundColor(active ? .white : .secondary)
                    .lineLimit(1)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 6)
            .background(active ? Color(red: 0.04, green: 0.52, blue: 1.0) : Color.primary.opacity(0.07))
            .cornerRadius(7)
        }
        .buttonStyle(.plain)
    }

    private func chargePill(_ label: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(label)
                .font(.system(size: 9.5, weight: active ? .semibold : .medium))
                .foregroundColor(active ? .white : .primary)
                .padding(.horizontal, 6).padding(.vertical, 2)
                .background(active ? Color.green : Color.primary.opacity(0.08))
                .cornerRadius(5)
        }
        .buttonStyle(.plain)
    }

    private func statRow(_ k: String, _ v: String) -> some View {
        HStack {
            Text(k).font(.system(size: 10.5)).foregroundColor(.secondary)
            Spacer()
            Text(v).font(.system(size: 10.5, weight: .medium, design: .monospaced))
                .lineLimit(1)
        }
    }

    private func quickToggle(icon: String, title: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(spacing: 5) {
                ZStack {
                    Circle()
                        .fill(active ? Color.blue : Color.primary.opacity(0.08))
                        .frame(width: 38, height: 38)
                    Image(systemName: icon)
                        .font(.system(size: 15, weight: .medium))
                        .foregroundColor(active ? .white : .primary)
                }
                Text(title)
                    .font(.system(size: 10))
                    .foregroundColor(.secondary)
            }
            .frame(maxWidth: .infinity)
        }
        .buttonStyle(.plain)
    }
}

// MARK: - App Delegate (Fixed-Width Stacked Menu Bar + Stable NSPopover)

final class AppDelegate: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    private static let kItemWidth: CGFloat = 178
    private static let kImageSize = NSSize(width: 174, height: 22)

    private var statusItem: NSStatusItem!
    private var popover: NSPopover!
    private let model = SystemStatsModel()
    private var termSignalSource: DispatchSourceSignal?

    private static let labelAttrs: [NSAttributedString.Key: Any] = [
        .font: NSFont.systemFont(ofSize: 7.0, weight: .semibold),
        .foregroundColor: NSColor.black.withAlphaComponent(0.68)
    ]
    private static let valueAttrs: [NSAttributedString.Key: Any] = [
        .font: NSFont.monospacedDigitSystemFont(ofSize: 10.0, weight: .semibold),
        .foregroundColor: NSColor.black
    ]
    private static let netAttrs: [NSAttributedString.Key: Any] = [
        .font: NSFont.monospacedDigitSystemFont(ofSize: 8.5, weight: .medium),
        .foregroundColor: NSColor.black
    ]

    private static func renderMenuBarImage(_ s: MenuBarSnapshot) -> NSImage {
        let size = kImageSize
        let img = NSImage(size: size, flipped: false) { _ in
            let drawCol: (CGFloat, CGFloat, String, String) -> Void = { x, w, lbl, val in
                let lSz = (lbl as NSString).size(withAttributes: labelAttrs)
                let vSz = (val as NSString).size(withAttributes: valueAttrs)
                (lbl as NSString).draw(at: NSPoint(x: x + floor((w - lSz.width) * 0.5), y: 12.0), withAttributes: labelAttrs)
                (val as NSString).draw(at: NSPoint(x: x + floor((w - vSz.width) * 0.5), y: 0.5), withAttributes: valueAttrs)
            }
            let drawSep: (CGFloat) -> Void = { x in
                NSColor.black.withAlphaComponent(0.28).setFill()
                NSRect(x: x, y: 3.5, width: 0.75, height: 15.0).fill()
            }

            drawCol(1, 34, "CPU", "\(s.cpu)%")
            drawSep(36.5)
            drawCol(39, 34, "RAM", "\(s.ram)%")
            drawSep(74.5)
            drawCol(77, 34, "SSD", "\(s.ssd)%")
            drawSep(112.5)

            // Fixed-width right-aligned 2-line stacked network speed (↑ / ↓)
            let netRight: CGFloat = 172.0
            let upStr = "↑ \(s.upText)" as NSString
            let dnStr = "↓ \(s.downText)" as NSString
            let upSz = upStr.size(withAttributes: netAttrs)
            let dnSz = dnStr.size(withAttributes: netAttrs)
            upStr.draw(at: NSPoint(x: netRight - upSz.width, y: 11.0), withAttributes: netAttrs)
            dnStr.draw(at: NSPoint(x: netRight - dnSz.width, y: 1.0), withAttributes: netAttrs)
            return true
        }
        img.isTemplate = true
        return img
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        // Strict fixed width: numeric updates never resize the status item or shift the popover!
        statusItem = NSStatusBar.system.statusItem(withLength: Self.kItemWidth)
        if let btn = statusItem.button {
            btn.title = ""
            btn.imagePosition = .imageOnly
            btn.imageScaling = .scaleNone
            btn.image = Self.renderMenuBarImage(MenuBarSnapshot(cpu: 0, ram: 0, ssd: 0, upText: "0.0 K", downText: "0.0 K"))
            btn.action = #selector(togglePopover(_:))
            btn.target = self
        }

        popover = NSPopover()
        popover.behavior = .transient
        popover.animates = false
        popover.delegate = self
        popover.contentSize = NSSize(width: PopoverLayout.width, height: model.popoverHeight)
        popover.contentViewController = NSHostingController(rootView: DashboardView(model: model))

        model.onPopoverHeightChange = { [weak self] height in
            DispatchQueue.main.async {
                self?.updatePopoverHeight(height)
            }
        }
        model.onStatusBarUpdate = { [weak self] snap in
            DispatchQueue.main.async {
                self?.statusItem.button?.image = Self.renderMenuBarImage(snap)
            }
        }
        model.refresh(forceFull: true)

        signal(SIGTERM, SIG_IGN)
        let sig = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        sig.setEventHandler { [weak self] in
            self?.model.shutdownCleanly()
            _exit(0)
        }
        sig.resume()
        termSignalSource = sig
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        model.shutdownCleanly()
        return .terminateNow
    }

    func popoverWillShow(_ notification: Notification) {
        model.isPopoverVisible = true
    }

    func popoverDidClose(_ notification: Notification) {
        model.isPopoverVisible = false
    }

    private func positionPopoverWindow() {
        guard popover.isShown,
              let win = popover.contentViewController?.view.window,
              let btn = statusItem.button,
              let btnWindow = btn.window else { return }
        let screen = btnWindow.screen ?? NSScreen.main
        guard let screen = screen else { return }
        let visible = screen.visibleFrame
        let btnRect = btnWindow.convertToScreen(btn.convert(btn.bounds, to: nil))
        win.layoutIfNeeded()
        let outer = win.frame.size
        let x = min(max(btnRect.midX - outer.width * 0.5, visible.minX + 8), visible.maxX - outer.width - 8)
        let topY = min(btnRect.minY, visible.maxY + 4)
        let y = max(visible.minY + 8, topY - outer.height)
        win.setFrame(NSRect(x: x, y: y, width: outer.width, height: outer.height), display: true)
    }

    private func updatePopoverHeight(_ height: CGFloat) {
        popover.contentSize = NSSize(width: PopoverLayout.width, height: height)
        if popover.isShown {
            positionPopoverWindow()
            DispatchQueue.main.async { [weak self] in
                self?.positionPopoverWindow()
            }
        }
    }

    @objc private func togglePopover(_ sender: Any?) {
        guard let btn = statusItem.button else { return }
        if popover.isShown {
            popover.performClose(sender)
        } else {
            model.popoverHeight = PopoverLayout.contentHeight(showDetails: model.showDetails)
            popover.contentSize = NSSize(width: PopoverLayout.width, height: model.popoverHeight)
            popover.show(relativeTo: btn.bounds, of: btn, preferredEdge: .minY)
            positionPopoverWindow()
            DispatchQueue.main.async { [weak self] in
                self?.positionPopoverWindow()
            }
            popover.contentViewController?.view.window?.makeKey()
        }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
