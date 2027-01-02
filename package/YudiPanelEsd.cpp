// SPDX-License-Identifier: BSD-2-Clause-Patent
// Xiaomi Pad 6 Max 14 (yudi / m80) Dual-DSI Panel ESD Monitor & Auto-Recovery.
// Monitors TLMM GPIO 20 (mi,esd-err-irq-gpio) and GPIO 116 (mi,esd-err-irq-gpio-second).
// When the CSOT NT36532E dual-cascade video-mode DDIC latches ESD_ERR HIGH, pauses DPU INTF_1/2
// and DSI0/DSI1 video engines, pulses panel reset (GPIO 0), transmits the factory 116-command
// M80 42_02_0a 0x39 init sequence + per-chip 1440x1800 DSC PPS (0x0a) sequentially to DSI0 & DSI1
// (matching stock DisplayDxe.efi 0x1250c..0x12544), resumes video mode, kicks KTZ8866, and reloads touch FW.

#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <kern/clock.h>
#include <kern/sched_prim.h>
#include <kern/thread.h>
#include <mach/mach_time.h>
#include <mach/vm_param.h>
#include <pexpert/pexpert.h>
#include <stdint.h>
#include <string.h>

#include "YudiDsiPacket.h"
#include "YudiMmioGuardProtocol.h"
#include "YudiPanelM80Init.h"
#include "YudiPanelM80Pps.h"
#define YUDI_STANDBY_WITH_BOOTARG 1
#include "YudiStandbyPolicy.h"

extern "C" int yudi_backlight_set(uint32_t level, int kick_en) __attribute__((weak_import));
extern "C" int yudi_backlight_pwm_read(uint32_t *pwm_a, uint32_t *pwm_b, uint32_t *cfg_a, uint32_t *cfg_b) __attribute__((weak_import));
extern "C" int yudi_backlight_is_asleep(void) __attribute__((weak_import));
extern "C" void sheng_backlight_display(bool on) __attribute__((weak_import));
extern "C" void yudi_touch_request_reload(void) __attribute__((weak_import));
extern "C" void yudi_touch_check_alive(void) __attribute__((weak_import));
extern "C" void yudi_dpu_vblank_suspend(bool suspend) __attribute__((weak_import));
extern "C" void sheng_dpu9_kick_deferred_stop(void) __attribute__((weak_import));
extern "C" volatile uint32_t native_legacy_panel_off __attribute__((weak_import));
extern "C" volatile uint32_t native_external_display_active __attribute__((weak_import));
extern "C" bool sheng_dp_dpu_is_active(void) __attribute__((weak_import));
extern "C" bool sheng_dp_is_active(void) __attribute__((weak_import));
extern "C" volatile uint32_t sheng_system_sleeping = 0u;
// [0] state (0=awake,1=sleeping,2=asleep,3=waking,4=faulted), [1] sleeps, [2] wakes, [3] fails,
// [4] mode (0=off,1=1C,2=1D+DISP_CC,3=1E+bias), [5] last_err, [6] clk_gated_now, [7] clk_gate_ops
extern "C" volatile uint32_t yudi_panel_standby_stats[8] = {};
// [0] ulps_active, [1] ulps_entries, [2] ulps_exits, [3] ulps_fails
extern "C" volatile uint32_t yudi_panel_ulps_stats[4] = {};
extern volatile int32_t native_backlight_stats[16] __attribute__((weak_import));

namespace {

constexpr uint64_t kTlmmPhys     = 0x0f100000ULL;
constexpr size_t   kTlmmSize     = 0x00100000u;
constexpr uint64_t kMdpPhys      = 0x0ae01000ULL;
constexpr size_t   kMdpSize      = 0x100u;
constexpr uint64_t kDsi0Phys     = 0x0ae94000ULL;
constexpr uint64_t kDsi1Phys     = 0x0ae96000ULL;
constexpr size_t   kDsiSize      = 0x400u;
constexpr uint64_t kIntf1Phys    = 0x0ae36000ULL; // MDP (0xae01000) + INTF_1 (0x35000, DSI0)
constexpr uint64_t kIntf2Phys    = 0x0ae37000ULL; // MDP (0xae01000) + INTF_2 (0x36000, DSI1)
constexpr size_t   kIntfSize     = 0x400u;
// SM8475 (qcom,sm8475-dispcc -> disp_cc_sm8450_desc) DISP_CC physical base & CBCR offsets
// verified against mainline Linux drivers/clk/qcom/dispcc-sm8450.c.
constexpr uint64_t kDispCcPhys   = 0x0af00000ULL;
constexpr size_t   kDispCcSize   = 0x10000u;
constexpr uint32_t kDispCcAhbCbcr   = 0x80a4u; // KEEP ON (MMIO access)
constexpr uint32_t kDispCcMdssGdsc  = 0x9000u; // KEEP ON (power domain / register retention)
constexpr uint32_t kCbcrEnable      = 0x00000001u;
constexpr uint32_t kCbcrClkOff      = 0x80000000u;
constexpr unsigned kDispCcGateCount = 12u;
// Gate order: leaf pixel/byte/esc clocks first, MDP core last; ungate runs in exact reverse order.
// SM8450/SM8475 MDP_LUT_CBCR is 0x801c (distinct from SM8550 0x8018).
constexpr uint32_t kDispCcGateRegs[kDispCcGateCount] = {
    0x8004u, // disp_cc_mdss_pclk0_clk
    0x8008u, // disp_cc_mdss_pclk1_clk
    0x802cu, // disp_cc_mdss_byte0_intf_clk
    0x8034u, // disp_cc_mdss_byte1_intf_clk
    0x8028u, // disp_cc_mdss_byte0_clk
    0x8030u, // disp_cc_mdss_byte1_clk
    0x8038u, // disp_cc_mdss_esc0_clk
    0x803cu, // disp_cc_mdss_esc1_clk
    0x8024u, // disp_cc_mdss_vsync_clk
    0x801cu, // disp_cc_mdss_mdp_lut_clk (SM8450/SM8475)
    0x8014u, // disp_cc_mdss_rot_clk
    0x800cu, // disp_cc_mdss_mdp_clk
};

// Last 4 KiB page of the 20 MiB boot splash framebuffer (0xb8000000..0xb93c6000),
// which is 1:1 mapped in the DPU/Display SMMU and unused once dpu-scanout=2 is active.
constexpr uint64_t kCmdDmaPhys   = 0xb93c5000ULL;
constexpr size_t   kCmdDmaSize   = 0x1000u;

constexpr unsigned kPinReset     = 0u;
constexpr unsigned kPinEsd0      = 20u;
constexpr unsigned kPinVsnAvee   = 53u; // yudi-dtbo.dts fragment@97/101: display_panel_vsn (-5.5V AVEE / KTZ8866 ENN)
constexpr unsigned kPinVspAvdd   = 66u; // yudi-dtbo.dts fragment@97/101: display_panel_vsp (+5.5V AVDD / KTZ8866 ENP)
constexpr unsigned kPinEsd1      = 116u;

// SM8475 TLMM per-pin interrupt latch registers (INTR_ENABLE=0 & INTR_TARGET_PROC=7 [NONE],
// so GIC SPI 208 shared with NT36532 touch GPIO 21 is NEVER asserted, while INTR_RAW_STATUS_EN=1
// latches any sub-50ms rising edge on GPIO 20 / GPIO 116 into GPIO_INTR_STATUS[0]!).
constexpr uint32_t kGpioCfgOff              = 0x0000u;
constexpr uint32_t kGpioPullMask            = 0x3u;
constexpr uint32_t kGpioPullDown            = 0x1u; // SM8475 TLMM MSM_PULL_DOWN
constexpr uint32_t kGpioIntrCfgOff          = 0x0008u;
constexpr uint32_t kGpioIntrStatusOff       = 0x000cu;
constexpr uint32_t kIntrCfgClearMask        = (1u << 8) | (7u << 5) | (1u << 4) | (3u << 2) | (1u << 1) | 1u;
constexpr uint32_t kIntrCfgRisingLatchNoIrq = (7u << 5) | (1u << 4) | (1u << 2) | (1u << 1); // 0x00f6u

// Qualcomm DSI 6G v2.x register offsets (SM8475, +4 shift over dsi.xml base)
constexpr uint32_t kDsiCtrl      = 0x0004u;
constexpr uint32_t kDsiStatus    = 0x0008u;
constexpr uint32_t kDsiDmaCtrl   = 0x003cu;
constexpr uint32_t kDsiDmaOffset = 0x0048u;
constexpr uint32_t kDsiDmaLen    = 0x004cu;
constexpr uint32_t kDsiTrigCtrl  = 0x0084u; // dsi.xml 0x080 + 4: bits[3:0] DMA_TRIGGER (4 = SW)
constexpr uint32_t kDsiTrigDma   = 0x0090u; // dsi.xml 0x08c + 4
constexpr uint32_t kDsiIntCtrl   = 0x0110u; // dsi.xml 0x10c + 4
constexpr uint32_t kDsiReset     = 0x0118u; // dsi.xml 0x114 + 4
constexpr uint32_t kDsiClkCtrl   = 0x011cu; // dsi.xml 0x118 + 4
constexpr uint32_t kDsiLaneStatus = 0x00a8u; // SM8475 dsi_ctrl_reg.h DSI_LANE_STATUS
constexpr uint32_t kDsiLaneCtrl  = 0x00acu; // SM8475 dsi_ctrl_reg.h DSI_LANE_CTRL (0x00b0 is LANE_SWAP_CTRL)
constexpr uint32_t kLaneUlpsReqAll   = 0x0000001fu; // DLN0..3 + CLKLN ULPS_REQUEST (bits 0..4)
constexpr uint32_t kLaneUlpsExitAll  = 0x00001f00u; // DLN0..3 + CLKLN ULPS_EXIT (bits 8..12)
constexpr uint32_t kLaneForceStopAll = 0x001f0000u; // Qualcomm HPG ULPS exit force-stop (bits 16..20)
constexpr uint32_t kLaneHsReqSelPhy  = (1u << 24);  // preserved across ULPS exit per dsi_ctrl_hw_cmn.c
constexpr uint32_t kLaneClkHsForce   = (1u << 28);  // CLKLN_HS_FORCE_REQUEST (must clear before ULPS)
constexpr uint32_t kLaneStatusStopAll = 0x0000001fu; // DLN0..3 + CLKLN STOPSTATE (bits 0..4)
constexpr uint32_t kLaneStatusUlpsNot = 0x00001f00u; // DLN0..3 + CLKLN ULPS_ACTIVE_NOT (0=in ULPS, 1=active)
constexpr uint32_t kMdpIntrStat  = 0x0014u; // MDP_INTR_STATUS
constexpr uint32_t kMdpIntrClr   = 0x0018u; // MDP_INTR_CLEAR
constexpr uint32_t kIntfStatus   = 0x026cu; // INTF_STATUS bit 0 = TIMING_ENGINE_ACTIVE
constexpr uint32_t kClkDmaOn     = 0x033fu; // AHBS+AHBM+PCLK+MAIN+BYTE+ESC + FORCE_ON_DYN_AHBM/BYTE

constexpr uint32_t kCtrlEn       = (1u << 0);
constexpr uint32_t kCtrlVidEn    = (1u << 1);
constexpr uint32_t kCtrlCmdEn    = (1u << 2);
constexpr uint32_t kStatusDmaBsy = (1u << 1);
constexpr uint32_t kStatusVidBsy = (1u << 3);
constexpr uint32_t kDmaLowPower  = (1u << 26);
constexpr uint32_t kDmaEmbedded  = (1u << 28);
constexpr uint32_t kDmaBroadcast = (1u << 31);
constexpr uint32_t kIntDmaDone   = (1u << 0);
constexpr uint32_t kIntDmaMask   = (1u << 1);
constexpr uint32_t kIntStatW1c   = (1u << 0) | (1u << 8) | (1u << 10) | (1u << 12) |
                                   (1u << 16) | (1u << 20) | (1u << 24);

struct MmioWin {
    IOMemoryDescriptor *desc = nullptr;
    IOMemoryMap *map = nullptr;
    volatile uint32_t *va = nullptr;
    bool open(uint64_t pa, size_t len, IOOptionBits cache = kIOMapInhibitCache) {
        if (va) return true;
        const uint64_t pageMask = static_cast<uint64_t>(PAGE_SIZE) - 1ull;
        const uint64_t off = pa & pageMask;
        const size_t span = static_cast<size_t>((static_cast<uint64_t>(len) + off + pageMask) & ~pageMask);
        desc = IOMemoryDescriptor::withPhysicalAddress(pa - off, span, kIODirectionInOut);
        if (!desc) return false;
        map = desc->map(cache);
        if (!map) { desc->release(); desc = nullptr; return false; }
        va = reinterpret_cast<volatile uint32_t *>(map->getVirtualAddress() + off);
        return va != nullptr;
    }
};

struct PanelEsdState {
    MmioWin tlmm;
    MmioWin mdp;
    MmioWin dsi0;
    MmioWin dsi1;
    MmioWin intf1;
    MmioWin intf2;
    MmioWin dispCc;
    MmioWin dmaBuf;
    IOLock *dispCcLock = nullptr;
    uint32_t enabled = 0;
    uint32_t started = 0;
    uint32_t recoveries = 0;
    int32_t  lastRc = 0;
    uint32_t bootCtrl[2] = {};
    uint32_t bootClkCtrl[2] = {};
    uint32_t bootDmaCtrl[2] = {};
    uint32_t bootLaneCtrl[2] = {};
    uint32_t bootDmaOff0 = 0;
    uint32_t lastEsdMask = 0;
    uint32_t esdPulses = 0;
    uint32_t edgeLatches = 0;
    uint32_t maxStreak = 0;
    uint32_t recovering = 0;
    uint32_t pwmArmed = 0;
    uint32_t lastPwmA = 0;
    uint32_t lastPwmB = 0;
    uint32_t pwmRecoveries = 0;
} gPanel;

inline uint32_t rd32(volatile uint32_t *b, uint32_t off) { return b[off >> 2]; }
inline void wr32(volatile uint32_t *b, uint32_t off, uint32_t v) {
    b[off >> 2] = v;
    __asm__ volatile("dsb sy" ::: "memory");
}

inline uint32_t gpioIn(unsigned pin) {
    return gPanel.tlmm.va ? (rd32(gPanel.tlmm.va, pin * 0x1000u + 4u) & 1u) : 0u;
}

inline void gpioOut(unsigned pin, bool high) {
    if (!gPanel.tlmm.va) return;
    uint32_t cfg = rd32(gPanel.tlmm.va, pin * 0x1000u);
    cfg = (cfg & ~0x3cu) | (1u << 9); // func=0 (GPIO), OE=1
    wr32(gPanel.tlmm.va, pin * 0x1000u, cfg);
    wr32(gPanel.tlmm.va, pin * 0x1000u + 4u, high ? 2u : 0u);
}

inline bool gpioIsOutputHigh(unsigned pin) {
    if (!gPanel.tlmm.va) return false;
    const uint32_t cfg = rd32(gPanel.tlmm.va, pin * 0x1000u);
    const uint32_t io  = rd32(gPanel.tlmm.va, pin * 0x1000u + 4u);
    return (((cfg >> 2) & 0xfu) == 0u) && ((cfg & (1u << 9)) != 0u) && ((io & 2u) != 0u);
}

inline void clearEsdLatch(unsigned pin) {
    if (!gPanel.tlmm.va) return;
    wr32(gPanel.tlmm.va, pin * 0x1000u + kGpioIntrStatusOff, 0u);
}

inline void armEsdRisingLatch(unsigned pin) {
    if (!gPanel.tlmm.va) return;
    const uint32_t base = pin * 0x1000u;
    uint32_t gcfg = rd32(gPanel.tlmm.va, base + kGpioCfgOff);
    gcfg = (gcfg & ~((1u << 9) | 0x3cu | kGpioPullMask)) | kGpioPullDown; // FUNC_SEL=0 (GPIO), OE=0 (input), MSM_PULL_DOWN
    wr32(gPanel.tlmm.va, base + kGpioCfgOff, gcfg);
    uint32_t icfg = rd32(gPanel.tlmm.va, base + kGpioIntrCfgOff);
    icfg = (icfg & ~kIntrCfgClearMask) | kIntrCfgRisingLatchNoIrq; // 0x00f6: INTR_ENABLE=0!
    wr32(gPanel.tlmm.va, base + kGpioIntrCfgOff, icfg);
    wr32(gPanel.tlmm.va, base + kGpioIntrStatusOff, 0u);
}

inline uint32_t takeEsdEdge(unsigned pin) {
    if (!gPanel.tlmm.va) return 0u;
    const uint32_t off = pin * 0x1000u + kGpioIntrStatusOff;
    if ((rd32(gPanel.tlmm.va, off) & 1u) == 0u) return 0u;
    wr32(gPanel.tlmm.va, off, 0u);
    return 1u;
}

bool waitDsiIdle(volatile uint32_t *dsi, uint32_t mask, unsigned loops) {
    for (unsigned i = 0; i < loops; ++i) {
        if ((rd32(dsi, kDsiStatus) & mask) == 0u) return true;
        IODelay(20);
    }
    return false;
}

bool sendDsiOne(volatile uint32_t *dsi, size_t pktLen) {
    if (!dsi) return false;
    const uint32_t savedClk = rd32(dsi, kDsiClkCtrl);
    wr32(dsi, kDsiClkCtrl, savedClk | kClkDmaOn);
    const uint32_t savedTrig = rd32(dsi, kDsiTrigCtrl);
    wr32(dsi, kDsiTrigCtrl, (savedTrig & ~0xfu) | 0x4u);
    const uint32_t savedDma = rd32(dsi, kDsiDmaCtrl);
    wr32(dsi, kDsiDmaCtrl, (savedDma & ~kDmaBroadcast) | kDmaLowPower | kDmaEmbedded);
    const uint32_t ic = rd32(dsi, kDsiIntCtrl);
    wr32(dsi, kDsiIntCtrl, (ic & ~kIntDmaMask) | kIntDmaDone);
    IODelay(5);

    // Reserved splash FB tail kCmdDmaPhys (0xb93c5000, 1:1 mapped in MDSS SMMU, never allocated by XNU).
    wr32(dsi, kDsiDmaOffset, static_cast<uint32_t>(kCmdDmaPhys));
    wr32(dsi, kDsiDmaLen, static_cast<uint32_t>(pktLen));
    wr32(dsi, kDsiTrigDma, 1u);

    bool done = false;
    for (unsigned poll = 0; poll < 2000u; ++poll) {
        if ((rd32(dsi, kDsiIntCtrl) & kIntDmaDone) != 0u &&
            (rd32(dsi, kDsiStatus) & kStatusDmaBsy) == 0u) {
            wr32(dsi, kDsiIntCtrl, (rd32(dsi, kDsiIntCtrl) & ~kIntDmaMask) | kIntDmaDone);
            done = true;
            break;
        }
        if (poll < 60u) IODelay(20);
        else IOSleep(1);
    }

    wr32(dsi, kDsiDmaCtrl, savedDma);
    wr32(dsi, kDsiTrigCtrl, savedTrig);
    wr32(dsi, kDsiClkCtrl, savedClk);
    return done;
}

bool sendDsiBroadcastCmd(uint8_t dtype, const uint8_t *payload, size_t dlen) {
    // Encode into aligned normal RAM first, then write 32-bit aligned words into Device-nGnRnE
    // kIOMapInhibitCache DMA memory (ARM64 memcpy unaligned STP traps with alignment fault!).
    alignas(16) uint8_t tmp[520];
    const size_t pktLen = yudi_dsi_encode_cmd_dma(tmp, sizeof(tmp), dtype, payload, dlen);
    if (!pktLen || pktLen > kCmdDmaSize || (pktLen & 3u) != 0u) return false;
    volatile uint32_t *dst32 = gPanel.dmaBuf.va;
    const uint32_t *src32 = reinterpret_cast<const uint32_t *>(tmp);
    const size_t nwords = pktLen >> 2;
    for (size_t i = 0; i < nwords; ++i) {
        dst32[i] = src32[i];
    }
    __asm__ volatile("dsb sy" ::: "memory");

    // Sequential DSI0 -> DSI1 LP CMD-DMA commit (matches stock DisplayDxe.efi 0x12880..0x128b0
    // for yudi's dual-cascade independent NT36532E chips and eliminates dual-DMA buffer contention).
    return sendDsiOne(gPanel.dsi0.va, pktLen) && sendDsiOne(gPanel.dsi1.va, pktLen);
}

// Linux drivers/gpu/drm/msm/dsi/dsi_host.c + upstream ShengDisplayStandby.cpp:
// Pause video/cmd, SW reset DSI controller so VIDEO_MODE_ENGINE_BUSY clears,
// then explicitly restore CLK_CTRL, LANE_CTRL, and CMD_DMA_CTRL before LP commands.
void dsiEnterCmdMode(volatile uint32_t *dsi, unsigned idx) {
    const uint32_t baseCtrl = gPanel.bootCtrl[idx] ? gPanel.bootCtrl[idx] : rd32(dsi, kDsiCtrl);
    wr32(dsi, kDsiCtrl, baseCtrl & ~(kCtrlEn | kCtrlVidEn | kCtrlCmdEn));
    const uint32_t baseClk = gPanel.bootClkCtrl[idx] ? gPanel.bootClkCtrl[idx] : rd32(dsi, kDsiClkCtrl);
    wr32(dsi, kDsiClkCtrl, baseClk | kClkDmaOn);
    wr32(dsi, kDsiReset, 1u);
    IOSleep(5);
    wr32(dsi, kDsiReset, 0u);
    wr32(dsi, kDsiClkCtrl, baseClk | kClkDmaOn);
    if (gPanel.bootLaneCtrl[idx]) wr32(dsi, kDsiLaneCtrl, gPanel.bootLaneCtrl[idx]);
    const uint32_t baseDma = gPanel.bootDmaCtrl[idx] ? gPanel.bootDmaCtrl[idx] : rd32(dsi, kDsiDmaCtrl);
    wr32(dsi, kDsiDmaCtrl, (baseDma & ~kDmaBroadcast) | kDmaLowPower | kDmaEmbedded);
    wr32(dsi, kDsiCtrl, (baseCtrl & ~kCtrlVidEn) | kCtrlEn | kCtrlCmdEn);
    (void)waitDsiIdle(dsi, kStatusVidBsy, 500u);
    IODelay(200);
}

void dsiRestoreVideoMode() {
    volatile uint32_t *dsis[2] = {gPanel.dsi0.va, gPanel.dsi1.va};
    for (unsigned i = 0; i < 2; ++i) {
        const uint32_t ctrl = gPanel.bootCtrl[i];
        wr32(dsis[i], kDsiCtrl, ctrl & ~(kCtrlEn | kCtrlVidEn | kCtrlCmdEn));
    }
    IODelay(50);
    // Clear sticky W1C interrupt status bits WITHOUT pulsing DSI_SOFT_RESET after 0x29 DISPLAY_ON
    // (matches ShengDisplayStandby.cpp:520; resetting DSI FSMs after DISPLAY_ON breaks NT36532E DSC video lock).
    for (unsigned i = 0; i < 2; ++i) {
        const uint32_t ic = rd32(dsis[i], kDsiIntCtrl);
        wr32(dsis[i], kDsiIntCtrl, (ic & ~kIntDmaMask) | kIntStatW1c);
    }
    // Restore slave (DSI1) before master (DSI0)
    for (int i = 1; i >= 0; --i) {
        if (gPanel.bootClkCtrl[i]) wr32(dsis[i], kDsiClkCtrl, gPanel.bootClkCtrl[i]);
        if (gPanel.bootLaneCtrl[i]) wr32(dsis[i], kDsiLaneCtrl, gPanel.bootLaneCtrl[i]);
        if (gPanel.bootDmaCtrl[i]) wr32(dsis[i], kDsiDmaCtrl, gPanel.bootDmaCtrl[i]);
        wr32(dsis[i], kDsiCtrl, gPanel.bootCtrl[i]);
    }
}

// Non-destructive live probe (matches ShengDisplayStandby.cpp sendDualDsiPacket inVideoMode=true):
// NEVER disables VID_MODE_EN or pulses DSI_SOFT_RESET while DPU INTF_1/2 are scanning out video.
// Instead, enables CMD_MODE_EN alongside VID_MODE_EN, syncs to VIDEO_DONE (BLLP vertical blanking),
// transmits a 4-byte LP DCS NOP, and restores DMA_CTRL/CTRL cleanly.
int doProbe() {
    if (!gPanel.tlmm.va || !gPanel.dsi0.va || !gPanel.dsi1.va || !gPanel.dmaBuf.va)
        return -1;
    if (__atomic_exchange_n(&gPanel.recovering, 1u, __ATOMIC_ACQ_REL))
        return -2;

    volatile uint32_t *dsis[2] = {gPanel.dsi0.va, gPanel.dsi1.va};
    uint32_t savedCtrl[2] = {}, savedDma[2] = {};
    for (unsigned i = 0; i < 2; ++i) {
        savedCtrl[i] = rd32(dsis[i], kDsiCtrl);
        savedDma[i] = rd32(dsis[i], kDsiDmaCtrl);
        wr32(dsis[i], kDsiCtrl, savedCtrl[i] | kCtrlEn | kCtrlCmdEn);
        const uint32_t ic = rd32(dsis[i], kDsiIntCtrl);
        wr32(dsis[i], kDsiIntCtrl, (ic & ~kIntDmaMask) | kIntDmaDone | (1u << 16));
    }

    // Sync to EOF (VIDEO_DONE bit 16) so the LP NOP launches cleanly inside BLLP.
    if (rd32(dsis[0], kDsiStatus) & kStatusVidBsy) {
        for (unsigned wait = 0; wait < 200u; ++wait) {
            if (rd32(dsis[0], kDsiIntCtrl) & (1u << 16)) break;
            IODelay(100);
        }
    }

    const uint8_t nopCmd[1] = {0x00u}; // MIPI DCS NOP (non-destructive)
    const int rc = sendDsiBroadcastCmd(0x05u, nopCmd, 1u) ? 0 : -4;

    for (unsigned i = 0; i < 2; ++i) {
        wr32(dsis[i], kDsiDmaCtrl, savedDma[i]);
        wr32(dsis[i], kDsiCtrl, savedCtrl[i]);
    }
    gPanel.lastRc = rc;
    __atomic_store_n(&gPanel.recovering, 0u, __ATOMIC_RELEASE);
    return rc;
}

static bool ungateDispCcClocks();
static bool enterDsiUlps();
static void exitDsiUlps();
static volatile uint32_t gRecoverSkipBacklight = 0u;
static YudiMmioGateState gMmioGate = {1u, 0u, 0u, 0u};

int doRecover() {
    if (!gPanel.tlmm.va || !gPanel.dsi0.va || !gPanel.dsi1.va || !gPanel.dmaBuf.va)
        return -1;
    if (__atomic_exchange_n(&gPanel.recovering, 1u, __ATOMIC_ACQ_REL))
        return -2;
    (void)ungateDispCcClocks();
    exitDsiUlps();
    if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(true);

    const uint32_t savedIntf1 = gPanel.intf1.va ? rd32(gPanel.intf1.va, 0u) : 0u;
    const uint32_t savedIntf2 = gPanel.intf2.va ? rd32(gPanel.intf2.va, 0u) : 0u;

    // 0. Pause DPU INTF_1 & INTF_2 timing engines and wait for frame end (INTF_STATUS bit 0 == 0)
    if (gPanel.intf1.va) wr32(gPanel.intf1.va, 0u, 0u);
    if (gPanel.intf2.va) wr32(gPanel.intf2.va, 0u, 0u);
    for (unsigned ms = 0; ms < 35u; ++ms) {
        const uint32_t s1 = gPanel.intf1.va ? rd32(gPanel.intf1.va, kIntfStatus) : 0u;
        const uint32_t s2 = gPanel.intf2.va ? rd32(gPanel.intf2.va, kIntfStatus) : 0u;
        if (((s1 | s2) & 1u) == 0u) break;
        IOSleep(1);
    }

    // 1. Disable video engine + SW reset DSI0/DSI1 + restore LANE/CLK/DMA for LP CMD mode
    dsiEnterCmdMode(gPanel.dsi0.va, 0u);
    dsiEnterCmdMode(gPanel.dsi1.va, 1u);

    // 2. CSOT M80 42_02_0a NT36532E reset pulse sequence on GPIO 0
    //    (matches stock DisplayDxe XML <PanelResetSequence> & yudi-dtbo.dts <1 3>, <0 4>, <1 16>):
    gpioOut(kPinReset, true);  IOSleep(3);
    gpioOut(kPinReset, false); IOSleep(5);
    gpioOut(kPinReset, true);  IOSleep(20);

    // 3a. Transmit exact factory M80 42_02_0a pre-sleep-out <DSIInitSequence> commands using table's 0x39 dtype
    //     (includes 0xd1=0x28 PWM enable and 0xff=0x25/0x0f=0x20; ZERO Tianma 0x90/0x91/0x92/0x9d vendor overrides!).
    size_t off = 0;
    int rc = 0;
    while (off + 7u <= sizeof(kYudiM80OnCmds)) {
        const uint8_t dtype = kYudiM80OnCmds[off];
        const uint8_t waitMs = kYudiM80OnCmds[off + 4u];
        const size_t dlen = (static_cast<size_t>(kYudiM80OnCmds[off + 5u]) << 8) | kYudiM80OnCmds[off + 6u];
        if (off + 7u + dlen > sizeof(kYudiM80OnCmds)) { rc = -3; break; }
        const uint8_t cmd0 = dlen ? kYudiM80OnCmds[off + 7u] : 0u;
        if (dlen == 1u && (cmd0 == 0x11u || cmd0 == 0x29u)) {
            off += 7u + dlen;
            continue;
        }
        if (!sendDsiBroadcastCmd(dtype, &kYudiM80OnCmds[off + 7u], dlen)) {
            rc = -4;
            break;
        }
        if (waitMs) IOSleep(waitMs);
        off += 7u + dlen;
    }

    // Explicitly lock NT36532E page-0x10 CABC off (0x55 = 0x00, matching yudi-dtbo.dts
    // mi,mdss-dsi-cabcoff-command) so internal content-adaptive state machines stay disabled.
    if (rc == 0) {
        const uint8_t page10[2] = {0xffu, 0x10u};
        const uint8_t reloadOff[2] = {0xfbu, 0x01u};
        const uint8_t cabcOff[2] = {0x55u, 0x00u};
        if (!sendDsiBroadcastCmd(0x39u, page10, sizeof(page10)) ||
            !sendDsiBroadcastCmd(0x39u, reloadOff, sizeof(reloadOff)) ||
            !sendDsiBroadcastCmd(0x39u, cabcOff, sizeof(cabcOff))) {
            rc = -4;
        }
    }

    // 3b. Pre-latch 128-byte VESA DSC 1.1 PPS (0x0a, per-cascade-chip pic_width = 1440 = 0x05a0,
    //     first_line_bpg_offset = 13), send 0x39 {0x11} Sleep Out (120ms) -> 0x39 {0x29} Display On (20ms),
    //     and re-latch 0x0a PPS once NT36532E TCON SRAM is awake (exact DisplayDxe.efi 0x12518..0x12544 order!).
    if (rc == 0 && !sendDsiBroadcastCmd(0x0au, kYudiM80DscPps, sizeof(kYudiM80DscPps))) {
        rc = -5;
    }
    if (rc == 0) {
        const uint8_t sleepOut[1] = {0x11u};
        const uint8_t dispOn[1] = {0x29u};
        if (!sendDsiBroadcastCmd(0x39u, sleepOut, 1u)) {
            rc = -6;
        } else {
            IOSleep(120);
            if (!sendDsiBroadcastCmd(0x39u, dispOn, 1u)) {
                rc = -7;
            } else {
                IOSleep(20);
                if (!sendDsiBroadcastCmd(0x0au, kYudiM80DscPps, sizeof(kYudiM80DscPps))) {
                    rc = -5;
                } else {
                    IOSleep(10);
                }
            }
        }
    }

    // 4. Cleanly restore DSI1 (slave) & DSI0 (master) video mode, then re-enable DPU INTF_1 & INTF_2
    dsiRestoreVideoMode();
    if (gPanel.intf1.va) wr32(gPanel.intf1.va, 0u, savedIntf1 ? savedIntf1 : 1u);
    if (gPanel.intf2.va) wr32(gPanel.intf2.va, 0u, savedIntf2 ? savedIntf2 : 1u);
    for (unsigned ms = 0; ms < 40u; ++ms) {
        const uint32_t s1 = gPanel.intf1.va ? rd32(gPanel.intf1.va, kIntfStatus) : 1u;
        const uint32_t s2 = gPanel.intf2.va ? rd32(gPanel.intf2.va, kIntfStatus) : 1u;
        if ((s1 & 1u) && (s2 & 1u)) break;
        IOSleep(1);
    }
    // Wait up to 80ms (~9 frames @ 120Hz) for DSI0 VIDEO_DONE and both NT36532E cascade chips
    // to lock onto HS DSC video and deassert ESD_ERR (GPIO 20 & GPIO 116 -> 0) before returning,
    // preventing post-0x29 pre-video ESD transients from leaking into panelEsdWorker.
    for (unsigned ms = 0; ms < 80u; ++ms) {
        const bool vidDone = (rd32(gPanel.dsi0.va, kDsiIntCtrl) & (1u << 16)) != 0u;
        if (vidDone && gpioIn(kPinEsd0) == 0u && gpioIn(kPinEsd1) == 0u) break;
        IOSleep(1);
    }
    clearEsdLatch(kPinEsd0);
    clearEsdLatch(kPinEsd1);
    // Clear transient MDP underrun sticky bits generated while INTF_1/2 were paused/restarting
    if (gPanel.mdp.va) {
        const uint32_t st = rd32(gPanel.mdp.va, kMdpIntrStat);
        if (st) wr32(gPanel.mdp.va, kMdpIntrClr, st);
    }
    // R3-01: Restore mmioReady=1 AFTER clocks are ungated & INTF_1/2 are active, BEFORE
    // yudi_dpu_vblank_suspend(false) so VblankMmioGuard allows MDP_INTR_EN bit 27 re-arm.
    __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
    if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(false);

    // 5. Kick KTZ8866 backlight at previous brightness (clamped >= 100 so screen is always visible)
    const bool kickBacklight = (__atomic_exchange_n(&gRecoverSkipBacklight, 0u, __ATOMIC_ACQ_REL) == 0u);
    if (kickBacklight && yudi_backlight_set) {
        uint32_t lvl = 1500u;
        if (&native_backlight_stats && native_backlight_stats[2] >= 100 && native_backlight_stats[2] <= 2047)
            lvl = static_cast<uint32_t>(native_backlight_stats[2]);
        (void)yudi_backlight_set(lvl, 1);
    }

    // 6. GPIO 0 hardware reset wipes flashless NT36532 TDDI SRAM — trigger immediate touch FW reload
    if (yudi_touch_request_reload) {
        yudi_touch_request_reload();
    }

    gPanel.recoveries++;
    gPanel.lastRc = rc;
    __atomic_store_n(&gPanel.recovering, 0u, __ATOMIC_RELEASE);
    return rc;
}

enum PanelStandbyState : uint32_t {
    kStandbyAwake = 0u,
    kStandbySleeping = 1u,
    kStandbyAsleep = 2u,
    kStandbyWaking = 3u,
    kStandbyFaulted = 4u,
};

static volatile uint32_t gDisplayStandbyOff = 0u;
static volatile uint32_t gDisplayStandbySleep = 0u;
static volatile uint32_t gStandbyEnabled = 1u;
static volatile uint32_t gUlpsEnabled = 1u;
static volatile uint32_t gStandbyState = kStandbyAwake;
static volatile uint32_t gStandbyWorkEv = 0u;
static volatile uint32_t gStandbyAwakeEv = 0u;
static volatile uint32_t gScreenStateEv = 0u;
static uint32_t gStandbySavedIntf1 = 1u;
static uint32_t gStandbySavedIntf2 = 1u;
static uint32_t gStandbyConsecFail = 0u;
static uint32_t gDispCcSavedMask = 0u;
static bool     gDispCcMaskCaptured = false;
static bool     gDsiInUlps = false;
static bool     gBiasPinsReady = false;
static bool     gBiasCut = false;

static inline uint32_t currentScreenStateBits() {
    const uint32_t dOff = __atomic_load_n(&gDisplayStandbyOff, __ATOMIC_ACQUIRE);
    const uint32_t pOff = (&native_legacy_panel_off)
        ? __atomic_load_n(&native_legacy_panel_off, __ATOMIC_ACQUIRE) : 0u;
    const uint32_t st = __atomic_load_n(&gStandbyState, __ATOMIC_ACQUIRE);
    const uint32_t slp = __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE);
    uint32_t bits = 0u;
    if (dOff || pOff || st == kStandbySleeping || st == kStandbyAsleep) bits |= 1u;
    if (st == kStandbyAsleep) bits |= 2u;
    if (slp) bits |= 4u;
    return bits;
}

static inline void wakeScreenWaiters() {
    thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gScreenStateEv)));
}

// Qualcomm SM8475 HPG DSI PHY ULPS entry (dsi_ctrl_hw_cmn.c:173-198):
// Clear CLKLN_HS_FORCE_REQUEST -> wait LP-11 STOPSTATE -> assert ULPS_REQUEST[4:0] ->
// verify DSI_LANE_STATUS ULPS_ACTIVE_NOT[12:8] == 0. Rolls back cleanly on any timeout.
static bool enterDsiUlps() {
    if (!gUlpsEnabled || gDsiInUlps || !gPanel.dsi0.va || !gPanel.dsi1.va) return gDsiInUlps;
    volatile uint32_t *dsis[2] = {gPanel.dsi0.va, gPanel.dsi1.va};
    for (unsigned i = 0; i < 2; ++i) {
        const uint32_t baseClk = gPanel.bootClkCtrl[i] ? gPanel.bootClkCtrl[i] : rd32(dsis[i], kDsiClkCtrl);
        wr32(dsis[i], kDsiClkCtrl, baseClk | kClkDmaOn);
        uint32_t lc = rd32(dsis[i], kDsiLaneCtrl) & ~(kLaneClkHsForce | kLaneUlpsExitAll | kLaneForceStopAll);
        wr32(dsis[i], kDsiLaneCtrl, lc);
        bool stopped = false;
        for (unsigned poll = 0; poll < 100u; ++poll) {
            if ((rd32(dsis[i], kDsiLaneStatus) & kLaneStatusStopAll) == kLaneStatusStopAll) {
                stopped = true;
                break;
            }
            IODelay(20);
        }
        if (!stopped) {
            yudi_panel_ulps_stats[3] = yudi_panel_ulps_stats[3] + 1u;
            if (i > 0) {
                gDsiInUlps = true;
                exitDsiUlps();
            }
            return false;
        }
        wr32(dsis[i], kDsiLaneCtrl, lc | kLaneUlpsReqAll);
        IODelay(110);
        bool inUlps = false;
        for (unsigned poll = 0; poll < 250u; ++poll) {
            if ((rd32(dsis[i], kDsiLaneStatus) & kLaneStatusUlpsNot) == 0u) {
                inUlps = true;
                break;
            }
            IODelay(20);
        }
        if (!inUlps) {
            yudi_panel_ulps_stats[3] = yudi_panel_ulps_stats[3] + 1u;
            gDsiInUlps = true;
            exitDsiUlps();
            return false;
        }
    }
    gDsiInUlps = true;
    yudi_panel_ulps_stats[0] = 1u;
    yudi_panel_ulps_stats[1] = yudi_panel_ulps_stats[1] + 1u;
    return true;
}

// Qualcomm SM8475 HPG DSI PHY ULPS exit (dsi_ctrl_hw_cmn.c:209-246):
// Preserve HS_REQ_SEL_PHY (bit 24), assert ULPS_EXIT[12:8], wait >= 1 ms (T_WAKEUP),
// pulse FORCE_STOP_STATE[20:16], clear back to prev, then verify ULPS_ACTIVE_NOT[12:8] == 0x1f00.
static void exitDsiUlps() {
    if (!gDsiInUlps || !gPanel.dsi0.va || !gPanel.dsi1.va) {
        gDsiInUlps = false;
        yudi_panel_ulps_stats[0] = 0u;
        return;
    }
    volatile uint32_t *dsis[2] = {gPanel.dsi0.va, gPanel.dsi1.va};
    for (unsigned i = 0; i < 2; ++i) {
        const uint32_t baseClk = gPanel.bootClkCtrl[i] ? gPanel.bootClkCtrl[i] : rd32(dsis[i], kDsiClkCtrl);
        wr32(dsis[i], kDsiClkCtrl, baseClk | kClkDmaOn);
        const uint32_t prev = rd32(dsis[i], kDsiLaneCtrl) & kLaneHsReqSelPhy;
        wr32(dsis[i], kDsiLaneCtrl, kLaneUlpsExitAll | prev);
        IOSleep(2); // MIPI D-PHY T_WAKEUP >= 1 ms
        wr32(dsis[i], kDsiLaneCtrl, kLaneForceStopAll | prev);
        wr32(dsis[i], kDsiLaneCtrl, prev);
        for (unsigned poll = 0; poll < 250u; ++poll) {
            if ((rd32(dsis[i], kDsiLaneStatus) & kLaneStatusUlpsNot) == kLaneStatusUlpsNot) break;
            IODelay(20);
        }
        if (gPanel.bootLaneCtrl[i]) wr32(dsis[i], kDsiLaneCtrl, gPanel.bootLaneCtrl[i]);
    }
    gDsiInUlps = false;
    yudi_panel_ulps_stats[0] = 0u;
    yudi_panel_ulps_stats[2] = yudi_panel_ulps_stats[2] + 1u;
}

static bool ungateDispCcClocksLocked() {
    if (!__atomic_load_n(&gMmioGate.clocksGated, __ATOMIC_ACQUIRE) || !gPanel.dispCc.va) {
        yudi_mmio_gate_end_clock_gate(&gMmioGate);
        yudi_panel_standby_stats[6] = 0u;
        return true;
    }
    bool allOk = true;
    for (int idx = (int)kDispCcGateCount - 1; idx >= 0; --idx) {
        if ((gDispCcSavedMask & (1u << (unsigned)idx)) == 0u) continue;
        const uint32_t reg = kDispCcGateRegs[idx];
        wr32(gPanel.dispCc.va, reg, rd32(gPanel.dispCc.va, reg) | kCbcrEnable);
        bool on = false;
        for (unsigned poll = 0; poll < 500u; ++poll) {
            if ((rd32(gPanel.dispCc.va, reg) & kCbcrClkOff) == 0u) { on = true; break; }
            IODelay(20);
        }
        if (!on) allOk = false;
    }
    yudi_mmio_gate_end_clock_gate(&gMmioGate);
    yudi_panel_standby_stats[6] = 0u;
    return allOk;
}

static bool ungateDispCcClocks() {
    if (gPanel.dispCcLock) IOLockLock(gPanel.dispCcLock);
    const bool ok = ungateDispCcClocksLocked();
    if (gPanel.dispCcLock) IOLockUnlock(gPanel.dispCcLock);
    return ok;
}

static inline bool externalDpActive() {
    return ((&native_external_display_active != nullptr) &&
            __atomic_load_n(&native_external_display_active, __ATOMIC_ACQUIRE) != 0u) ||
           ((&sheng_dp_dpu_is_active != nullptr) && sheng_dp_dpu_is_active()) ||
           ((&sheng_dp_is_active != nullptr) && sheng_dp_is_active());
}

static bool gateDispCcClocks() {
    if (gPanel.dispCcLock) IOLockLock(gPanel.dispCcLock);
    struct Unlocker { ~Unlocker() { if (gPanel.dispCcLock) IOLockUnlock(gPanel.dispCcLock); } } guard;
    if (externalDpActive()) return false;
    if (!gPanel.dispCc.va || __atomic_load_n(&gMmioGate.clocksGated, __ATOMIC_ACQUIRE) != 0u) {
        return __atomic_load_n(&gMmioGate.clocksGated, __ATOMIC_ACQUIRE) != 0u;
    }
    // Safety precondition: MDSS_GDSC must be powered on (bit 31) and AHB active (CLK_OFF bit 31 == 0).
    const uint32_t gdsc = rd32(gPanel.dispCc.va, kDispCcMdssGdsc);
    const uint32_t ahb  = rd32(gPanel.dispCc.va, kDispCcAhbCbcr);
    if ((gdsc & kCbcrClkOff) == 0u || (ahb & kCbcrClkOff) != 0u) {
        yudi_panel_standby_stats[5] = 0x30u;
        return false;
    }
    if (!gDispCcMaskCaptured) {
        uint32_t mask = 0u;
        for (unsigned idx = 0; idx < kDispCcGateCount; ++idx) {
            const uint32_t v = rd32(gPanel.dispCc.va, kDispCcGateRegs[idx]);
            if ((v & kCbcrEnable) != 0u && (v & kCbcrClkOff) == 0u) mask |= (1u << idx);
        }
        gDispCcSavedMask = mask;
        gDispCcMaskCaptured = true;
    }
    if (!gDispCcSavedMask) return false;
    // Ensure mmioReady is disarmed before draining active DPU MMIO readers.
    if (gStandbyEnabled >= 1u) {
        __atomic_store_n(&gMmioGate.mmioReady, 0u, __ATOMIC_SEQ_CST);
    }
    // Dekker/refcount drain: assert clocksGating=1 (SEQ_CST) and wait up to 50 ms (1000 x 50 us)
    // for all active DPU MMIO readers to exit before clearing any DISP_CC CBCR.
    if (!yudi_mmio_gate_begin_clock_gate(&gMmioGate, 1000u, 50u, [](unsigned us) { IODelay(us); })) {
        yudi_panel_standby_stats[3] = yudi_panel_standby_stats[3] + 1u;
        yudi_panel_standby_stats[5] = 0x31u;
        return false;
    }
    unsigned gated = 0u;
    for (unsigned idx = 0; idx < kDispCcGateCount; ++idx) {
        if ((gDispCcSavedMask & (1u << idx)) == 0u) continue;
        const uint32_t reg = kDispCcGateRegs[idx];
        wr32(gPanel.dispCc.va, reg, rd32(gPanel.dispCc.va, reg) & ~kCbcrEnable);
        bool off = false;
        for (unsigned poll = 0; poll < 500u; ++poll) {
            if ((rd32(gPanel.dispCc.va, reg) & kCbcrClkOff) != 0u) { off = true; break; }
            IODelay(10);
        }
        if (!off) {
            // Roll back already-gated branches immediately in reverse order and stay safely in Stage 1C.
            for (int r = (int)idx; r >= 0; --r) {
                if ((gDispCcSavedMask & (1u << (unsigned)r)) == 0u) continue;
                const uint32_t rreg = kDispCcGateRegs[r];
                wr32(gPanel.dispCc.va, rreg, rd32(gPanel.dispCc.va, rreg) | kCbcrEnable);
                for (unsigned p = 0; p < 500u && (rd32(gPanel.dispCc.va, rreg) & kCbcrClkOff); ++p) IODelay(20);
            }
            __atomic_store_n(&gMmioGate.clocksGating, 0u, __ATOMIC_SEQ_CST);
            yudi_panel_standby_stats[5] = 0x300u + idx;
            return false;
        }
        ++gated;
    }
    __atomic_store_n(&gMmioGate.clocksGated, 1u, __ATOMIC_RELEASE);
    yudi_panel_standby_stats[6] = gated;
    yudi_panel_standby_stats[7] = yudi_panel_standby_stats[7] + 1u;
    return true;
}

static inline void setStandbyState(uint32_t st) {
    __atomic_store_n(&gStandbyState, st, __ATOMIC_RELEASE);
    yudi_panel_standby_stats[0] = st;
    wakeScreenWaiters();
}

static bool sendDsiVideoBllpDcs(uint8_t cmd) {
    if (!gPanel.dsi0.va || !gPanel.dsi1.va || !gPanel.dmaBuf.va) return false;
    volatile uint32_t *dsis[2] = {gPanel.dsi0.va, gPanel.dsi1.va};
    uint32_t savedCtrl[2] = {}, savedDma[2] = {};
    for (unsigned i = 0; i < 2; ++i) {
        savedCtrl[i] = rd32(dsis[i], kDsiCtrl);
        savedDma[i] = rd32(dsis[i], kDsiDmaCtrl);
        wr32(dsis[i], kDsiCtrl, savedCtrl[i] | kCtrlEn | kCtrlCmdEn);
        const uint32_t ic = rd32(dsis[i], kDsiIntCtrl);
        wr32(dsis[i], kDsiIntCtrl, (ic & ~kIntDmaMask) | kIntDmaDone | (1u << 16));
    }
    if (rd32(dsis[0], kDsiStatus) & kStatusVidBsy) {
        for (unsigned wait = 0; wait < 200u; ++wait) {
            if (rd32(dsis[0], kDsiIntCtrl) & (1u << 16)) break;
            IODelay(100);
        }
    }
    const bool ok = sendDsiBroadcastCmd(0x05u, &cmd, 1u);
    for (unsigned i = 0; i < 2; ++i) {
        wr32(dsis[i], kDsiDmaCtrl, savedDma[i]);
        wr32(dsis[i], kDsiCtrl, savedCtrl[i]);
    }
    return ok;
}

static bool enterPanelStandby() {
    if (!gPanel.dsi0.va || !gPanel.dsi1.va || !gPanel.intf1.va || !gPanel.intf2.va || !gPanel.dmaBuf.va) {
        yudi_panel_standby_stats[5] = 1u;
        return false;
    }
    if (__atomic_exchange_n(&gPanel.recovering, 1u, __ATOMIC_ACQ_REL)) return false;
    setStandbyState(kStandbySleeping);

    // 1. Extinguish KTZ8866 backlight (BRT=0 + BL_EN off) before pausing panel timing.
    if (sheng_backlight_display) sheng_backlight_display(false);
    IOSleep(35);
    if (__atomic_load_n(&gDisplayStandbyOff, __ATOMIC_ACQUIRE) == 0u) {
        __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
        setStandbyState(kStandbyAwake);
        __atomic_store_n(&gPanel.recovering, 0u, __ATOMIC_RELEASE);
        thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyAwakeEv)));
        if (&sheng_dpu9_kick_deferred_stop) sheng_dpu9_kick_deferred_stop();
        if (sheng_backlight_display) sheng_backlight_display(true);
        return false;
    }

    if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(true);

    // 2. Dual-DSI LP DCS 0x28 (DISPLAY_OFF) -> 50 ms -> 0x10 (SLEEP_IN) -> 120 ms (never touches GPIO 0 reset or AVDD/AVEE).
    if (!sendDsiVideoBllpDcs(0x28u)) {
        yudi_panel_standby_stats[3] = yudi_panel_standby_stats[3] + 1u;
        yudi_panel_standby_stats[5] = 2u;
        if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(false);
        __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
        setStandbyState(kStandbyAwake);
        __atomic_store_n(&gPanel.recovering, 0u, __ATOMIC_RELEASE);
        thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyAwakeEv)));
        if (&sheng_dpu9_kick_deferred_stop) sheng_dpu9_kick_deferred_stop();
        return false;
    }
    IOSleep(50);

    if (!sendDsiVideoBllpDcs(0x10u)) {
        (void)sendDsiVideoBllpDcs(0x29u);
        yudi_panel_standby_stats[3] = yudi_panel_standby_stats[3] + 1u;
        yudi_panel_standby_stats[5] = 3u;
        if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(false);
        __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
        setStandbyState(kStandbyAwake);
        __atomic_store_n(&gPanel.recovering, 0u, __ATOMIC_RELEASE);
        thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyAwakeEv)));
        if (&sheng_dpu9_kick_deferred_stop) sheng_dpu9_kick_deferred_stop();
        return false;
    }
    IOSleep(120);

    // 3. Disarm DPU MMIO gate (for standby policy >= 1), then stop DPU INTF_1 & INTF_2 timing engines
    //    and wait for frame end (INTF_STATUS bit 0 == 0).
    if (gStandbyEnabled >= 1u) {
        __atomic_store_n(&gMmioGate.mmioReady, 0u, __ATOMIC_SEQ_CST);
    }
    gStandbySavedIntf1 = rd32(gPanel.intf1.va, 0u);
    gStandbySavedIntf2 = rd32(gPanel.intf2.va, 0u);
    wr32(gPanel.intf1.va, 0u, 0u);
    wr32(gPanel.intf2.va, 0u, 0u);
    bool stopped = false;
    for (unsigned ms = 0; ms < 35u; ++ms) {
        const uint32_t s1 = rd32(gPanel.intf1.va, kIntfStatus);
        const uint32_t s2 = rd32(gPanel.intf2.va, kIntfStatus);
        if (((s1 | s2) & 1u) == 0u) { stopped = true; break; }
        IOSleep(1);
    }
    if (!stopped) {
        wr32(gPanel.intf1.va, 0u, gStandbySavedIntf1 ? gStandbySavedIntf1 : 1u);
        wr32(gPanel.intf2.va, 0u, gStandbySavedIntf2 ? gStandbySavedIntf2 : 1u);
        (void)sendDsiVideoBllpDcs(0x11u);
        IOSleep(120);
        (void)sendDsiVideoBllpDcs(0x29u);
        __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
        yudi_panel_standby_stats[3] = yudi_panel_standby_stats[3] + 1u;
        yudi_panel_standby_stats[5] = 4u;
        if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(false);
        setStandbyState(kStandbyAwake);
        __atomic_store_n(&gPanel.recovering, 0u, __ATOMIC_RELEASE);
        thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyAwakeEv)));
        if (&sheng_dpu9_kick_deferred_stop) sheng_dpu9_kick_deferred_stop();
        return false;
    }

    // 4. Pause Dual-DSI video/cmd engines and soft-reset FSMs so CMD engine is ready for LP wake.
    volatile uint32_t *dsis[2] = {gPanel.dsi0.va, gPanel.dsi1.va};
    for (unsigned i = 0; i < 2; ++i) {
        const uint32_t baseCtrl = gPanel.bootCtrl[i] ? gPanel.bootCtrl[i] : rd32(dsis[i], kDsiCtrl);
        wr32(dsis[i], kDsiCtrl, baseCtrl & ~(kCtrlEn | kCtrlVidEn | kCtrlCmdEn));
        const uint32_t baseClk = gPanel.bootClkCtrl[i] ? gPanel.bootClkCtrl[i] : rd32(dsis[i], kDsiClkCtrl);
        wr32(dsis[i], kDsiClkCtrl, baseClk | kClkDmaOn);
        wr32(dsis[i], kDsiReset, 1u);
        IOSleep(5);
        wr32(dsis[i], kDsiReset, 0u);
    }

    // 5. Stage 1D (yudi-panel-standby >= 2): enter Dual-DSI PHY ULPS (HPG) before gating SM8475 DISP_CC branch clocks.
    //    NEVER gate DISP_CC clocks while external DP (CTL_1/INTF_0) is active (clamshell / external monitor).
    bool ulpsOk = false;
    bool gatedOk = false;
    if (gStandbyEnabled >= 2u && !externalDpActive()) {
        ulpsOk = enterDsiUlps();
        gatedOk = gateDispCcClocks();
        if (!gatedOk && ulpsOk) {
            exitDsiUlps();
            ulpsOk = false;
        }
    }

    // 6. Stage 1E (yudi-panel-standby >= 3): cut KTZ8866 +/-5.5V LCD bias (VSN GPIO 53 -> VSP GPIO 66)
    //    after asserting panel reset low (matches yudi-dtbo.dts fragment@96/97 & upstream ShengPanelPower.cpp).
    //    Leaves IOVDD (1.8V), DVDD (1.3V), and KTZ8866 HWEN (GPIO 6) powered.
    bool biasCutOk = false;
    if (gStandbyEnabled >= 3u && gatedOk && gBiasPinsReady) {
        gpioOut(kPinReset, false);
        IOSleep(2);
        gpioOut(kPinVsnAvee, false);
        IOSleep(2);
        gpioOut(kPinVspAvdd, false);
        IOSleep(2);
        gBiasCut = true;
        biasCutOk = true;
    }

    gStandbyConsecFail = 0u;
    yudi_panel_standby_stats[1] = yudi_panel_standby_stats[1] + 1u;
    if (gatedOk || gStandbyEnabled < 2u) yudi_panel_standby_stats[5] = 0u;
    setStandbyState(kStandbyAsleep);
    __atomic_store_n(&gPanel.recovering, 0u, __ATOMIC_RELEASE);
    IOLog("[YUDI-PANEL] Stage %s standby entered (sleeps=%u gated_clks=%u ulps=%u bias_cut=%u)\n",
          biasCutOk ? "1E" : (gatedOk ? "1D" : "1C"),
          yudi_panel_standby_stats[1], yudi_panel_standby_stats[6], ulpsOk ? 1u : 0u, biasCutOk ? 1u : 0u);
    return true;
}

static void exitPanelStandby() {
    if (__atomic_exchange_n(&gPanel.recovering, 1u, __ATOMIC_ACQ_REL)) return;
    setStandbyState(kStandbyWaking);

    if (gBiasCut) {
        // Stage 1E cold wake: restore VSP (+5.5V AVDD) -> 3 ms -> VSN (-5.5V AVEE) -> 3 ms,
        // then run proven M80 factory 116-cmd + DSC PPS cold init via doRecover() + touch FW reload.
        gpioOut(kPinVspAvdd, true);
        IOSleep(3);
        gpioOut(kPinVsnAvee, true);
        IOSleep(3);
        gBiasCut = false;
        __atomic_store_n(&gPanel.recovering, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&gRecoverSkipBacklight, 1u, __ATOMIC_RELEASE);
        const int rc = doRecover();
        __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
        if (rc == 0) {
            gStandbyConsecFail = 0u;
            yudi_panel_standby_stats[2] = yudi_panel_standby_stats[2] + 1u;
            yudi_panel_standby_stats[5] = 0u;
            setStandbyState(kStandbyAwake);
        } else {
            yudi_panel_standby_stats[3] = yudi_panel_standby_stats[3] + 1u;
            yudi_panel_standby_stats[5] = 6u;
            if (++gStandbyConsecFail >= 3u) setStandbyState(kStandbyFaulted);
            else setStandbyState(kStandbyAwake);
            IOLog("[YUDI-PANEL] Stage 1E cold wake failed rc=%d (consec=%u)\n", rc, gStandbyConsecFail);
        }
        thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyAwakeEv)));
        if (&sheng_dpu9_kick_deferred_stop) sheng_dpu9_kick_deferred_stop();
        if (sheng_backlight_display) sheng_backlight_display(true);
        return;
    }

    // 1. Stage 1D wake: ungate DISP_CC branch clocks in reverse order BEFORE exiting DSI ULPS / touching MMIO.
    const bool clksOk = ungateDispCcClocks();
    exitDsiUlps();

    dsiEnterCmdMode(gPanel.dsi0.va, 0u);
    dsiEnterCmdMode(gPanel.dsi1.va, 1u);

    const uint8_t sleepOut[1] = {0x11u};
    const uint8_t dispOn[1] = {0x29u};
    bool ok = clksOk && sendDsiBroadcastCmd(0x39u, sleepOut, 1u);
    if (ok) {
        IOSleep(120);
        ok = sendDsiBroadcastCmd(0x39u, dispOn, 1u);
    }
    if (ok) {
        IOSleep(20);
        ok = sendDsiBroadcastCmd(0x0au, kYudiM80DscPps, sizeof(kYudiM80DscPps));
        if (ok) IOSleep(10);
    }

    if (ok) {
        dsiRestoreVideoMode();
        wr32(gPanel.intf1.va, 0u, gStandbySavedIntf1 ? gStandbySavedIntf1 : 1u);
        wr32(gPanel.intf2.va, 0u, gStandbySavedIntf2 ? gStandbySavedIntf2 : 1u);
        bool active = false;
        for (unsigned ms = 0; ms < 40u; ++ms) {
            const uint32_t s1 = rd32(gPanel.intf1.va, kIntfStatus);
            const uint32_t s2 = rd32(gPanel.intf2.va, kIntfStatus);
            if ((s1 & 1u) && (s2 & 1u)) { active = true; break; }
            IOSleep(1);
        }
        if (!active) ok = false;
        for (unsigned ms = 0; ok && ms < 60u; ++ms) {
            if ((rd32(gPanel.dsi0.va, kDsiIntCtrl) & (1u << 16)) != 0u &&
                gpioIn(kPinEsd0) == 0u && gpioIn(kPinEsd1) == 0u) {
                break;
            }
            IOSleep(1);
        }
        clearEsdLatch(kPinEsd0);
        clearEsdLatch(kPinEsd1);
        if (gPanel.mdp.va) {
            const uint32_t st = rd32(gPanel.mdp.va, kMdpIntrStat);
            if (st) wr32(gPanel.mdp.va, kMdpIntrClr, st);
        }
        // R3-01: Restore mmioReady=1 BEFORE yudi_dpu_vblank_suspend(false) so VblankMmioGuard succeeds.
        __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
        if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(false);
    }

    __atomic_store_n(&gPanel.recovering, 0u, __ATOMIC_RELEASE);

    if (!ok) {
        yudi_panel_standby_stats[3] = yudi_panel_standby_stats[3] + 1u;
        yudi_panel_standby_stats[5] = 5u;
        ++gStandbyConsecFail;
        IOLog("[YUDI-PANEL] Stage 1C wake failed -> fallback cold doRecover() (consec=%u)\n", gStandbyConsecFail);
        (void)doRecover();
        __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
        if (gStandbyConsecFail >= 3u) {
            setStandbyState(kStandbyFaulted);
        } else {
            setStandbyState(kStandbyAwake);
        }
    } else {
        gStandbyConsecFail = 0u;
        yudi_panel_standby_stats[2] = yudi_panel_standby_stats[2] + 1u;
        yudi_panel_standby_stats[5] = 0u;
        __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
        setStandbyState(kStandbyAwake);
    }
    thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyAwakeEv)));
    if (&sheng_dpu9_kick_deferred_stop) sheng_dpu9_kick_deferred_stop();
    if (sheng_backlight_display) sheng_backlight_display(true);
    if (yudi_touch_check_alive) yudi_touch_check_alive();
}

void panelEsdWorker(void *, wait_result_t) {
    thread_set_thread_name(current_thread(), "yudi-panel-esd");
    unsigned highStreak = 0;
    uint32_t pulseMask = 0u;
    unsigned pwmPollDiv = 0;
    unsigned pwmZeroStreak = 0;
    unsigned pwmRetryCount = 0;
    int32_t prevBl = -1;
    unsigned offQuietMs = 0u;
    for (;;) {
        const uint32_t stNow = __atomic_load_n(&gStandbyState, __ATOMIC_ACQUIRE);
        const bool wantOff = (__atomic_load_n(&gDisplayStandbyOff, __ATOMIC_ACQUIRE) != 0u) ||
                             (__atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE) != 0u);
        if (stNow == kStandbyAsleep) {
            if (!wantOff) {
                offQuietMs = 0u;
                exitPanelStandby();
                highStreak = 0;
                pulseMask = 0u;
                continue;
            }
            // Asleep: wait up to 250/500 ms or wake immediately on sheng_display_standby_notify(false) / wait_awake().
            uint64_t dl = 0;
            clock_interval_to_deadline(yudi_standby_pick_u32(yudi_standby_optimized(),
                YUDI_SB_LEGACY_ESD_ASLEEP_MS, YUDI_SB_OPT_ESD_ASLEEP_MS), NSEC_PER_MSEC, &dl);
            assert_wait_deadline(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyWorkEv)), THREAD_UNINT, dl);
            if (__atomic_load_n(&gDisplayStandbyOff, __ATOMIC_ACQUIRE) == 0u &&
                __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE) == 0u) {
                clear_wait(current_thread(), THREAD_AWAKENED);
            } else {
                thread_block(THREAD_CONTINUE_NULL);
            }
            continue;
        }
        if (wantOff && gStandbyEnabled && stNow == kStandbyAwake) {
            const bool panelOffFlag = !&native_legacy_panel_off ||
                __atomic_load_n(&native_legacy_panel_off, __ATOMIC_ACQUIRE) != 0u;
            if (panelOffFlag) {
                offQuietMs += 25u;
                if (offQuietMs >= 400u) {
                    offQuietMs = 0u;
                    if (!enterPanelStandby()) {
                        if (++gStandbyConsecFail >= 3u) setStandbyState(kStandbyFaulted);
                    }
                    continue;
                }
            }
        } else {
            offQuietMs = 0u;
        }
        IOSleep(wantOff ? 50u : 25u);
        if (__atomic_load_n(&gPanel.recovering, __ATOMIC_ACQUIRE) != 0u) {
            highStreak = 0;
            pulseMask = 0u;
            pwmZeroStreak = 0;
            continue;
        }
        const int32_t curBl = (&native_backlight_stats) ? native_backlight_stats[2] : -1;
        const bool sysSleep = (__atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE) != 0u);
        // macOS awake brightness levels are kMinLevel..kMaxLevel (100..2047); curBl==24 is display-sleep floor.
        // Suppress ESD recovery while the display is asleep (curBl < 100) so lock-screen sleep never triggers resets.
        const bool asleep = sysSleep || (curBl == 0) || (curBl > 0 && curBl < 100) ||
                            (yudi_backlight_is_asleep && yudi_backlight_is_asleep() != 0);
        // Detect display wake (backlight 0 -> >0) and verify NT36532 touch firmware survived sleep
        if (prevBl == 0 && curBl > 0) {
            clearEsdLatch(kPinEsd0);
            clearEsdLatch(kPinEsd1);
            highStreak = 0;
            pulseMask = 0u;
            if (yudi_touch_check_alive) yudi_touch_check_alive();
            pwmRetryCount = 0;
            pwmZeroStreak = 0;
            pwmPollDiv = 39u; // Check PWM_OUT on the next 25ms tick after wake
        }
        prevBl = curBl;
        if (!gPanel.enabled) continue;
        // Never trigger panel reset while the display is intentionally asleep or dimmed below active floor
        if (asleep) {
            clearEsdLatch(kPinEsd0);
            clearEsdLatch(kPinEsd1);
            highStreak = 0;
            pulseMask = 0u;
            pwmZeroStreak = 0;
            continue;
        }
        const uint32_t lv0 = gpioIn(kPinEsd0);
        const uint32_t lv1 = gpioIn(kPinEsd1);
        const uint32_t ed0 = takeEsdEdge(kPinEsd0);
        const uint32_t ed1 = takeEsdEdge(kPinEsd1);
        const uint32_t liveMask = (lv1 << 1) | lv0;
        const uint32_t edgeMask = (ed1 << 1) | ed0;
        if (edgeMask) gPanel.edgeLatches++;
        if (liveMask) {
            if (highStreak == 0u && pulseMask == 0u) gPanel.esdPulses++;
            pulseMask |= (liveMask | edgeMask);
            gPanel.lastEsdMask = pulseMask;
            ++highStreak;
            if (highStreak > gPanel.maxStreak) gPanel.maxStreak = highStreak;
            // Require >= 200 ms (8 x 25 ms) of continuously stuck-HIGH dual-chip live ESD_ERR (or
            // >= 3.0 s single-chip live HIGH) before pulsing GPIO 0 hardware reset. Transient edge=3
            // glitches with liveMask == 0 (esd=(0,0)) are NEVER allowed to reset a healthy screen,
            // while genuine dual-chip ESD lockups recover quickly (~0.45 s instead of 3.2 s).
            const bool dualChipFault = (liveMask == 3u && highStreak >= 8u);
            const bool singleChipSustained = (liveMask != 0u && highStreak >= 120u);
            if (dualChipFault || singleChipSustained) {
                const uint32_t preLv0 = lv0;
                const uint32_t preLv1 = lv1;
                const uint32_t preD0s = gPanel.dsi0.va ? rd32(gPanel.dsi0.va, kDsiStatus) : 0u;
                const uint32_t preD1s = gPanel.dsi1.va ? rd32(gPanel.dsi1.va, kDsiStatus) : 0u;
                const uint32_t preMdp = gPanel.mdp.va ? rd32(gPanel.mdp.va, kMdpIntrStat) : 0u;
                const int rc = doRecover();
                clearEsdLatch(kPinEsd0);
                clearEsdLatch(kPinEsd1);
                IOLog("YudiPanelEsd: recover #%u rc=%d esd=(%u,%u) edge=%u mask=%u pulses=%u pre=(%u,%u) dsi=(%x,%x) mdp_st=%x\n",
                      gPanel.recoveries, rc, gpioIn(kPinEsd0), gpioIn(kPinEsd1),
                      edgeMask, gPanel.lastEsdMask, gPanel.esdPulses,
                      preLv0, preLv1, preD0s, preD1s, preMdp);
                IOSleep(800);
                clearEsdLatch(kPinEsd0);
                clearEsdLatch(kPinEsd1);
                highStreak = 0;
                pulseMask = 0u;
                pwmZeroStreak = 0;
            }
            continue;
        }
        if (edgeMask) {
            gPanel.esdPulses++;
            gPanel.lastEsdMask = edgeMask;
        }
        highStreak = 0;
        pulseMask = 0u;

        // Secondary silent-blackout detector: strictly gated behind panel-esd=2 so under default
        // panel-esd=1, ZERO periodic polledXfer/restoreEngine I2C traffic touches KTZ8866 buses
        // (KTZ8866 BL_CFG1 bit 0 PWM_ENABLE is cleared at boot so CABC PWM_OUT cannot black out LEDs).
        if (gPanel.enabled >= 2u && yudi_backlight_pwm_read && (++pwmPollDiv >= 40u)) {
            pwmPollDiv = 0;
            uint32_t pa = 0, pb = 0, ca = 0, cb = 0;
            if (yudi_backlight_pwm_read(&pa, &pb, &ca, &cb) == 0) {
                gPanel.lastPwmA = pa;
                gPanel.lastPwmB = pb;
                const bool pwmEn = ((ca & 1u) != 0u) && ((cb & 1u) != 0u);
                if (pwmEn && pa >= 16u && pb >= 16u) {
                    gPanel.pwmArmed = 1u;
                    pwmZeroStreak = 0;
                    pwmRetryCount = 0;
                } else if (gPanel.enabled >= 2u && gPanel.pwmArmed && pwmEn && pa == 0u && pb == 0u) {
                    if (++pwmZeroStreak >= 3u && pwmRetryCount < 2u) {
                        const int rc = doRecover();
                        gPanel.pwmRecoveries++;
                        pwmRetryCount++;
                        IOLog("YudiPanelEsd: silent PWM_OUT=0 recover #%u rc=%d bl=%d pwm=(%u,%u)\n",
                              gPanel.pwmRecoveries, rc, curBl, pa, pb);
                        IOSleep(5000);
                        pwmZeroStreak = 0;
                        highStreak = 0;
                    }
                } else {
                    pwmZeroStreak = 0;
                }
            }
        }
    }
}

} // namespace

extern "C" bool yudi_panel_ensure_mdss_clocks(void) {
    if (gPanel.dispCcLock) IOLockLock(gPanel.dispCcLock);
    const bool wasGated = __atomic_load_n(&gMmioGate.clocksGated, __ATOMIC_ACQUIRE) != 0u;
    const bool ok = wasGated ? ungateDispCcClocksLocked() : true;
    if (gPanel.dispCcLock) IOLockUnlock(gPanel.dispCcLock);
    if (wasGated && ok) {
        IOLog("[YUDI-PANEL] ungated DISP_CC clocks for external DP hotplug\n");
    }
    return ok;
}

extern "C" void yudi_panel_esd_start(void) {
    if (__atomic_exchange_n(&gPanel.started, 1u, __ATOMIC_ACQ_REL) != 0u) return;
    if (!gPanel.dispCcLock) gPanel.dispCcLock = IOLockAlloc();
    unsigned en = 0; // Read-only ESD monitor by default; panel-esd=1 enables GPIO ESD recovery, panel-esd=2 adds PWM_OUT=0 recovery
    (void)PE_parse_boot_argn("panel-esd", &en, sizeof(en));
    gPanel.enabled = en;
    unsigned standbyEn = 3u; // 0=off, 1=Stage 1C soft standby, 2=Stage 1D DISP_CC gating, 3=Stage 1E + KTZ8866 VSP/VSN bias cut
    (void)PE_parse_boot_argn("yudi-panel-standby", &standbyEn, sizeof(standbyEn));
    gStandbyEnabled = standbyEn > 3u ? 3u : standbyEn;
    yudi_panel_standby_stats[4] = gStandbyEnabled;
    unsigned ulpsEn = 1u; // Dual-DSI PHY ULPS lane entry before DISP_CC gating (yudi-dsi-ulps=0 disables)
    (void)PE_parse_boot_argn("yudi-dsi-ulps", &ulpsEn, sizeof(ulpsEn));
    gUlpsEnabled = ulpsEn ? 1u : 0u;
    if (!gPanel.tlmm.open(kTlmmPhys, kTlmmSize) ||
        !gPanel.dsi0.open(kDsi0Phys, kDsiSize) ||
        !gPanel.dsi1.open(kDsi1Phys, kDsiSize)) {
        gPanel.lastRc = -10;
        return;
    }
    gBiasPinsReady = gpioIsOutputHigh(kPinVspAvdd) && gpioIsOutputHigh(kPinVsnAvee);
    if (gStandbyEnabled >= 3u && !gBiasPinsReady) {
        IOLog("[YUDI-PANEL] VSP(66)/VSN(53) not boot GPIO outputs -> staying in Stage 1D\n");
    }
    (void)gPanel.mdp.open(kMdpPhys, kMdpSize);
    (void)gPanel.intf1.open(kIntf1Phys, kIntfSize);
    (void)gPanel.intf2.open(kIntf2Phys, kIntfSize);
    (void)gPanel.dispCc.open(kDispCcPhys, kDispCcSize);
    volatile uint32_t *dsis[2] = {gPanel.dsi0.va, gPanel.dsi1.va};
    for (unsigned i = 0; i < 2; ++i) {
        gPanel.bootCtrl[i] = rd32(dsis[i], kDsiCtrl);
        gPanel.bootClkCtrl[i] = rd32(dsis[i], kDsiClkCtrl);
        gPanel.bootDmaCtrl[i] = rd32(dsis[i], kDsiDmaCtrl);
        gPanel.bootLaneCtrl[i] = rd32(dsis[i], kDsiLaneCtrl);
    }
    gPanel.bootDmaOff0 = rd32(gPanel.dsi0.va, kDsiDmaOffset);
    // Always map reserved splash FB tail kCmdDmaPhys (0xb93c5000) uncached; never touch freed UEFI DXE RAM.
    if (!gPanel.dmaBuf.open(kCmdDmaPhys, kCmdDmaSize, kIOMapInhibitCache)) {
        gPanel.lastRc = -11;
        return;
    }
    armEsdRisingLatch(kPinEsd0);
    armEsdRisingLatch(kPinEsd1);
    thread_t th = nullptr;
    if (kernel_thread_start(panelEsdWorker, nullptr, &th) == KERN_SUCCESS && th)
        thread_deallocate(th);
}

extern "C" int yudi_panel_esd_probe(void) {
    if (!gPanel.started) yudi_panel_esd_start();
    return doProbe();
}

extern "C" int yudi_panel_esd_recover(void) {
    if (!gPanel.started) yudi_panel_esd_start();
    return doRecover();
}

extern "C" size_t yudi_panel_esd_info(char *buf, size_t cap) {
    if (!buf || !cap) return 0;
    uint32_t d0c = 0u, d1c = 0u, d0s = 0u, d1s = 0u, dm0 = 0u, ic0 = 0u, mdpSt = 0u;
    const bool mmioOk = yudi_mmio_gate_enter(&gMmioGate);
    if (mmioOk) {
        d0c = gPanel.dsi0.va ? rd32(gPanel.dsi0.va, kDsiCtrl) : 0u;
        d1c = gPanel.dsi1.va ? rd32(gPanel.dsi1.va, kDsiCtrl) : 0u;
        d0s = gPanel.dsi0.va ? rd32(gPanel.dsi0.va, kDsiStatus) : 0u;
        d1s = gPanel.dsi1.va ? rd32(gPanel.dsi1.va, kDsiStatus) : 0u;
        dm0 = gPanel.dsi0.va ? rd32(gPanel.dsi0.va, kDsiDmaCtrl) : 0u;
        ic0 = gPanel.dsi0.va ? rd32(gPanel.dsi0.va, kDsiIntCtrl) : 0u;
        mdpSt = gPanel.mdp.va ? rd32(gPanel.mdp.va, kMdpIntrStat) : 0u;
        yudi_mmio_gate_exit(&gMmioGate);
    }
    int n = snprintf(buf, cap,
        "panel st=%u en=%u esd=(%u,%u) mask=%u pulses=%u edges=%u max_s=%u rec=%u rc=%d pwm=(%u,%u) arm=%u prec=%u ulps=(%u,%u,%u,%u) dsi0=(%x,%x) dsi1=(%x,%x) dma=%x ic=%x clk=%x lane=%x mdp_st=%x dma_pa=%x\r\n",
        gPanel.started, gPanel.enabled, gpioIn(kPinEsd0), gpioIn(kPinEsd1), gPanel.lastEsdMask,
        gPanel.esdPulses, gPanel.edgeLatches, gPanel.maxStreak,
        gPanel.recoveries, gPanel.lastRc, gPanel.lastPwmA, gPanel.lastPwmB, gPanel.pwmArmed, gPanel.pwmRecoveries,
        yudi_panel_ulps_stats[0], yudi_panel_ulps_stats[1], yudi_panel_ulps_stats[2], yudi_panel_ulps_stats[3],
        d0c, d0s, d1c, d1s, dm0, ic0,
        gPanel.bootClkCtrl[0], gPanel.bootLaneCtrl[0], mdpSt, static_cast<uint32_t>(kCmdDmaPhys));
    return n > 0 ? static_cast<size_t>(n) : 0u;
}

// O-09 / Stage 138 Display Standby (NT36532E Dual-DSI Stage 1C + KTZ8866 BL_EN gate):
// Turns backlight off instantaneously on blank/sleep, enters DCS 0x28/0x10 + INTF/DSI pause after
// 400 ms quiet debounce, and synchronously wakes DSI/INTF before NativeLegacyDisplay's first wake flip.
extern "C" void sheng_display_standby_notify(bool off) {
    __atomic_store_n(&gDisplayStandbyOff, off ? 1u : 0u, __ATOMIC_RELEASE);
    wakeScreenWaiters();
    if (off) {
        if (sheng_backlight_display) sheng_backlight_display(false);
    } else {
        thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyWorkEv)));
        const uint32_t st = __atomic_load_n(&gStandbyState, __ATOMIC_ACQUIRE);
        if ((st == kStandbyAwake || st == kStandbyFaulted) && !yudi_mmio_gate_clocks_gated(&gMmioGate)) {
            __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
            if (&sheng_dpu9_kick_deferred_stop) sheng_dpu9_kick_deferred_stop();
            if (sheng_backlight_display) sheng_backlight_display(true);
        }
    }
}

extern "C" bool sheng_display_standby_mmio_enter(void) {
    return yudi_mmio_gate_enter(&gMmioGate);
}

extern "C" bool sheng_display_standby_clocks_enter(void) {
    return yudi_mmio_gate_enter_clocks_only(&gMmioGate);
}

extern "C" void sheng_display_standby_mmio_exit(void) {
    yudi_mmio_gate_exit(&gMmioGate);
}

extern "C" bool sheng_display_standby_clocks_gated(void) {
    return yudi_mmio_gate_clocks_gated(&gMmioGate);
}

extern "C" bool sheng_display_standby_mmio_ready(void) {
    return yudi_mmio_gate_ready(&gMmioGate);
}

extern "C" bool sheng_display_standby_wait_awake(void) {
    const uint32_t st0 = __atomic_load_n(&gStandbyState, __ATOMIC_ACQUIRE);
    if (st0 == kStandbyAwake || st0 == kStandbyFaulted) return true;
    if (__atomic_load_n(&gDisplayStandbySleep, __ATOMIC_ACQUIRE) != 0u ||
        __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE) != 0u) {
        return false;
    }
    __atomic_store_n(&gDisplayStandbyOff, 0u, __ATOMIC_RELEASE);
    thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyWorkEv)));
    uint64_t endDl = 0;
    clock_interval_to_deadline(2000u, NSEC_PER_MSEC, &endDl);
    for (;;) {
        const uint32_t st = __atomic_load_n(&gStandbyState, __ATOMIC_ACQUIRE);
        if (st == kStandbyAwake || st == kStandbyFaulted) return true;
        const uint64_t now = mach_absolute_time();
        if (now >= endDl) break;
        uint64_t stepDl = 0;
        clock_interval_to_deadline(50u, NSEC_PER_MSEC, &stepDl);
        if (stepDl > endDl) stepDl = endDl;
        assert_wait_deadline(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyAwakeEv)), THREAD_UNINT, stepDl);
        const uint32_t st2 = __atomic_load_n(&gStandbyState, __ATOMIC_ACQUIRE);
        if (st2 == kStandbyAwake || st2 == kStandbyFaulted) {
            clear_wait(current_thread(), THREAD_AWAKENED);
            return true;
        }
        thread_block(THREAD_CONTINUE_NULL);
    }
    const uint32_t stFinal = __atomic_load_n(&gStandbyState, __ATOMIC_ACQUIRE);
    return stFinal == kStandbyAwake || stFinal == kStandbyFaulted;
}

extern "C" void sheng_display_standby_sleep_quiesce(void) {
    // Do NOT clear gMmioGate.mmioReady here: DISP_CC clocks and INTF_1/2 remain live until
    // enterPanelStandby() step 3, so PR #33 displayHardwareReady() must stay true to retire
    // final pre-sleep swaps without a 5 s SwapWait stall.
    __atomic_store_n(&gDisplayStandbySleep, 1u, __ATOMIC_RELEASE);
    __atomic_store_n(&sheng_system_sleeping, 1u, __ATOMIC_RELEASE);
    __atomic_store_n(&gDisplayStandbyOff, 1u, __ATOMIC_RELEASE);
    wakeScreenWaiters();
    if (sheng_backlight_display) sheng_backlight_display(false);
    if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(true);
}

extern "C" void sheng_display_standby_wake_async(void) {
    __atomic_store_n(&gDisplayStandbySleep, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&sheng_system_sleeping, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gDisplayStandbyOff, 0u, __ATOMIC_RELEASE);
    wakeScreenWaiters();
    thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gStandbyWorkEv)));
    const uint32_t st = __atomic_load_n(&gStandbyState, __ATOMIC_ACQUIRE);
    if (st == kStandbyAwake || st == kStandbyFaulted) {
        __atomic_store_n(&gMmioGate.mmioReady, 1u, __ATOMIC_SEQ_CST);
        if (&sheng_dpu9_kick_deferred_stop) sheng_dpu9_kick_deferred_stop();
        if (&yudi_dpu_vblank_suspend) yudi_dpu_vblank_suspend(false);
        if (sheng_backlight_display) sheng_backlight_display(true);
        if (yudi_touch_check_alive) yudi_touch_check_alive();
    }
}

// Zero-polling screen-state transition waiter for yudi-sleepd (kern.yudi.screen_wait):
// Blocks interruptibly until screen state bitmask differs from `seen` or `timeout_ms` elapses
// (timeout_ms == 0 waits indefinitely until a transition or signal EINTR).
extern "C" int yudi_screen_wait(uint32_t seen, uint32_t timeout_ms, uint32_t *out_state) {
    if (!out_state) return 22; // EINVAL
    uint32_t cur = currentScreenStateBits();
    if (cur != seen) {
        *out_state = cur;
        return 0;
    }
    uint64_t endDl = 0;
    if (timeout_ms > 0u) {
        const uint32_t clamped = timeout_ms > 3600000u ? 3600000u : timeout_ms;
        clock_interval_to_deadline(clamped, NSEC_PER_MSEC, &endDl);
    }
    for (;;) {
        cur = currentScreenStateBits();
        if (cur != seen) {
            *out_state = cur;
            return 0;
        }
        wait_result_t wr;
        if (endDl) {
            if (mach_absolute_time() >= endDl) {
                *out_state = cur;
                return 0;
            }
            assert_wait_deadline(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gScreenStateEv)),
                                 THREAD_ABORTSAFE, endDl);
        } else {
            assert_wait(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gScreenStateEv)),
                        THREAD_ABORTSAFE);
        }
        cur = currentScreenStateBits();
        if (cur != seen) {
            clear_wait(current_thread(), THREAD_AWAKENED);
            *out_state = cur;
            return 0;
        }
        wr = thread_block(THREAD_CONTINUE_NULL);
        if (wr == THREAD_INTERRUPTED) {
            *out_state = currentScreenStateBits();
            return 4; // EINTR
        }
        if (wr == THREAD_TIMED_OUT) {
            *out_state = currentScreenStateBits();
            return 0;
        }
    }
}
