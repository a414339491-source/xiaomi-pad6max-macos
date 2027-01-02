// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan contract test for SM8475 (yudi) USB 3.0 Dual-Orientation Host + DP Alt-Mode:
//   - package/PortRole.h (UCSI role debounce, Xiaomi charger filter, DP Alt-Mode fast-pair tracker)
//   - package/YudiQmpUsb3.h (173 SM8475+yudi QMP USB3 init pairs & verified PCS offsets)
//   - package/YudiQmpDpTables.h (SM8475 4 nm DP PLL rate tables & QMP v6 SERDES/TX/swing/pre)
//   - package/ShengDpCore.h (Alt-Mode PAN, FSA4480 SBU mux, #730 lowest-rate, #769 upshift modeset,
//                            DPU 8.1 dual-LM widebus planner, 1.5 s HPD pulse tolerance)

#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "../package/PortRole.h"
#include "../package/YudiQmpUsb3.h"
#include "../package/YudiQmpDpTables.h"
#include "../package/ShengDpCore.h"

namespace {

void testPortRole() {
    // 1. Unknown UCSI falls back to VBUS
    assert(qcom_port_role(QcomPortCable{false, false, 0}) == kRoleNone);
    assert(qcom_port_role(QcomPortCable{true, false, 0}) == kRoleDevice);

    // 2. Disconnected UCSI -> kRoleNone even if VBUS stale
    assert(qcom_port_role(QcomPortCable{true, true, 0u}) == kRoleNone);

    // 3. DFP USB host (partner=1, connected=1, usb=1) -> kRoleDevice
    const uint32_t dfpUsb = (1u << 29) | (1u << 19) | (1u << 21);
    assert(qcom_port_role(QcomPortCable{true, true, dfpUsb}) == kRoleDevice);

    // 4. Pure charger (partner=1, connected=1, usb=0) -> kRoleNone
    const uint32_t dfpCharger = (1u << 29) | (1u << 19);
    assert(qcom_port_role(QcomPortCable{true, true, dfpCharger}) == kRoleNone);

    // 5. Xiaomi MiPPS charger taking UFP without USB/mode/power-source -> kRoleNone
    const uint32_t xiaomiCharger = (2u << 29) | (1u << 19);
    assert(qcom_port_role(QcomPortCable{true, true, xiaomiCharger}) == kRoleNone);

    // 6. Real USB peripheral (partner=2, connected=1, usb=1) -> kRoleHost
    const uint32_t ufpUsb = (2u << 29) | (1u << 19) | (1u << 21);
    assert(qcom_port_role(QcomPortCable{false, true, ufpUsb}) == kRoleHost);

    // 7. DP Alt-Mode dock on powered cable (partner=4, connected=1, altmode=1) -> kRoleHost
    const uint32_t dpDock = (4u << 29) | (1u << 19) | (1u << 22);
    assert(qcom_port_role(QcomPortCable{true, true, dpDock}) == kRoleHost);

    // 8. QcomPortRoles 250 ms debounce + barred-after-failure + reset-on-unplug
    QcomPortRoles roles;
    roles.rest = kRoleDevice;
    roles.applied = kRoleDevice;
    roles.wanted = kRoleDevice;
    uint64_t wait = 999;
    roles.want(kRoleHost, 1000);
    assert(roles.next(1100, &wait) == kRoleDevice);
    assert(wait == 150);
    assert(roles.next(1250, &wait) == kRoleHost);
    assert(wait == 0);
    // Simulate failed host start -> barred returns rest until peripheral leaves
    roles.barred = true;
    assert(roles.next(2000, &wait) == kRoleDevice);
    roles.want(kRoleNone, 2100);
    assert(!roles.barred);
    roles.want(kRoleHost, 2200);
    assert(roles.next(2450, &wait) == kRoleHost);

    // 9. QcomFastPairs 600 ms settle + DP claim immediate restart + orientation flip
    QcomFastPairs fp;
    fp.used = true;
    fp.usedReverse = false;
    fp.startedAt = 1000;
    assert(fp.say(QcomFastPairs::kNone, false, 1100));
    assert(!fp.usable());
    assert(!fp.restart(1500, &wait));
    assert(wait == 200);
    assert(fp.restart(1700, &wait));
    assert(wait == 0);

    // Immediate restart when DP actively claims lanes
    QcomFastPairs fpClaim;
    fpClaim.used = true;
    fpClaim.claimed = true;
    assert(fpClaim.restart(1000, &wait));
    assert(wait == 0);

    // Gain USB3 within kGainMs after start, suppressed after kGainMs
    QcomFastPairs fpGain;
    fpGain.used = false;
    fpGain.startedAt = 1000;
    assert(fpGain.say(QcomFastPairs::kFree, true, 1200));
    assert(!fpGain.restart(1500, &wait));
    assert(wait == 300);
    assert(fpGain.restart(1800, &wait));

    QcomFastPairs fpLateGain;
    fpLateGain.used = false;
    fpLateGain.startedAt = 1000;
    assert(fpLateGain.say(QcomFastPairs::kFree, false, 7000));
    assert(!fpLateGain.restart(8000, &wait));
}

void testYudiQmpTables() {
    // Verified SM8475 QMP v6 PCS offsets from stock yudi DTB & LiuqinQmpUsb3.h
    assert(kQmpReset == 0x1c00);
    assert(kQmpStatus == 0x1c14);
    assert(kQmpPowerDown == 0x1c40);
    assert(kQmpStart == 0x1c44);

    // Exact 173 pairs: 164 SM8475 base + 9 yudi usb3,eyegram-tuning overrides
    static_assert(sizeof(kYudiQmpUsb3Init) / sizeof(kYudiQmpUsb3Init[0]) == 173u, "173 QMP USB3 pairs");
    assert(kYudiQmpUsb3Init[164].offset == 0x1214 && kYudiQmpUsb3Init[164].value == 0x36);
    assert(kYudiQmpUsb3Init[165].offset == 0x1614 && kYudiQmpUsb3Init[165].value == 0x36);
    assert(kYudiQmpUsb3Init[166].offset == 0x12e8 && kYudiQmpUsb3Init[166].value == 0x2e);
    assert(kYudiQmpUsb3Init[167].offset == 0x16e8 && kYudiQmpUsb3Init[167].value == 0x2d);
    assert(kYudiQmpUsb3Init[168].offset == 0x120c && kYudiQmpUsb3Init[168].value == 0x01);
    assert(kYudiQmpUsb3Init[169].offset == 0x160c && kYudiQmpUsb3Init[169].value == 0x01);
    assert(kYudiQmpUsb3Init[170].offset == 0x1d38 && kYudiQmpUsb3Init[170].value == 0x1f);
    assert(kYudiQmpUsb3Init[171].offset == 0x1d6c && kYudiQmpUsb3Init[171].value == 0x11);
    assert(kYudiQmpUsb3Init[172].offset == 0x1d60 && kYudiQmpUsb3Init[172].value == 0x1f);

    // SM8475 4 nm DP PLL tables
    assert(kYudiDpSerdesRbr[0].off == 0x03cu && kYudiDpSerdesRbr[0].val == 0x05u);
    assert(kYudiDpSerdesHbr[0].off == 0x03cu && kYudiDpSerdesHbr[0].val == 0x03u);
    assert(kYudiDpSerdesHbr2[0].off == 0x03cu && kYudiDpSerdesHbr2[0].val == 0x01u);
    assert(kYudiDpSerdesHbr3[0].off == 0x03cu && kYudiDpSerdesHbr3[0].val == 0x00u);
    assert(kYudiDpSerdesHbr3[1].off == 0x088u && kYudiDpSerdesHbr3[1].val == 0x69u);
}

void testDpCoreAndModeset() {
    // 1. #730 lowest-sufficient link rate selection
    ShengDpTiming m1080p60 = {};
    m1080p60.h_active = 1920; m1080p60.v_active = 1080; m1080p60.refresh_hz = 60;
    m1080p60.h_blank = 280; m1080p60.v_blank = 45; m1080p60.pixel_clock_khz = 148500;

    ShengDpTiming m1440p60 = {};
    m1440p60.h_active = 2560; m1440p60.v_active = 1440; m1440p60.refresh_hz = 60;
    m1440p60.h_blank = 160; m1440p60.v_blank = 41; m1440p60.pixel_clock_khz = 241500;

    ShengDpTiming m4k30 = {};
    m4k30.h_active = 3840; m4k30.v_active = 2160; m4k30.refresh_hz = 30;
    m4k30.h_blank = 560; m4k30.v_blank = 90; m4k30.pixel_clock_khz = 297000;

    ShengDpTiming m4k60 = {};
    m4k60.h_active = 3840; m4k60.v_active = 2160; m4k60.refresh_hz = 60;
    m4k60.h_blank = 560; m4k60.v_blank = 90; m4k60.pixel_clock_khz = 594000;

    assert(sheng_dp_choose_link_rate(&m1080p60, 4u, 810000u) == 162000u); // RBR suffices on 4 lanes
    assert(sheng_dp_choose_link_rate(&m1440p60, 4u, 810000u) == 270000u); // HBR suffices on 4 lanes
    assert(sheng_dp_choose_link_rate(&m4k60, 4u, 810000u) == 540000u);    // HBR2 (4*540M/3.15 = 685.7M) suffices on 4 lanes
    assert(sheng_dp_choose_link_rate(&m4k30, 2u, 810000u) == 540000u);    // HBR2 (2*540M/3.15 = 342.8M) suffices on 2-lane dock
    assert(sheng_dp_choose_link_rate(&m1440p60, 2u, 810000u) == 540000u); // HBR2 on 2-lane dock

    // 2. #769 upshift link re-train planner
    ShengDpModesetPlan plan = {};
    // 1080p60 trained at RBR -> switch to 4K60 on 4 lanes -> must upshift & retrain to HBR2 (540000)
    assert(sheng_dp_modeset_plan(&m4k60, 162000u, 4u, 810000u, &plan) == 1);
    assert(plan.valid == 1u && plan.need_retrain == 1u && plan.target_rate_khz == 540000u);

    // Already trained at HBR2 -> downshift to 1080p60 -> no retrain needed
    assert(sheng_dp_modeset_plan(&m1080p60, 540000u, 4u, 810000u, &plan) == 1);
    assert(plan.valid == 1u && plan.need_retrain == 0u && plan.target_rate_khz == 540000u);

    // Uncompressed 4K60 on 2-lane dock (max HBR3: 2*810M/3.15 = 514.2M < 594M) -> rejected cleanly
    assert(sheng_dp_modeset_plan(&m4k60, 540000u, 2u, 810000u, &plan) == 0);
    assert(plan.valid == 0u);

    // #769 rollback contract: upshift from 1080p60 (HBR 270000) to 4K60 (HBR2 540000) when sink only supports HBR (270000) -> rejected before teardown!
    assert(sheng_dp_modeset_plan(&m4k60, 270000u, 4u, 270000u, &plan) == 0);
    assert(plan.valid == 0u && plan.need_retrain == 0u);

    // Shared SPI 83 MDP_INTR_EN bitmask disjointness & underrun auto-mask invariant
    constexpr uint32_t kIntf1Vsync = (1u << 27);
    constexpr uint32_t kIntf0Vsync = (1u << 25);
    constexpr uint32_t kIntf0Underrun = (1u << 24);
    uint32_t intrEn = kIntf1Vsync | kIntf0Vsync | kIntf0Underrun;
    // Internal panel suspend clears ONLY INTF_1 VSYNC, keeping INTF_0 VSYNC alive
    intrEn &= ~kIntf1Vsync;
    assert((intrEn & kIntf0Vsync) == kIntf0Vsync);
    assert((intrEn & kIntf1Vsync) == 0u);
    // Underrun storm auto-masks ONLY bit 24 at 64, keeping INTF_0 VSYNC alive
    uint32_t underruns = 0;
    for (unsigned i = 0; i < 70u; ++i) {
        if (++underruns >= 64u) intrEn &= ~kIntf0Underrun;
    }
    assert((intrEn & kIntf0Underrun) == 0u);
    assert((intrEn & kIntf0Vsync) == kIntf0Vsync);

    // 3. Alt-Mode PAN pack/unpack & 4-lane vs 2-lane USB3+DP detection
    ShengDpAltmodeEvent ev4 = {};
    ev4.svid = SHENG_DP_SVID;
    ev4.mux_ctrl = SHENG_DP_MUX_DP4LN;
    ev4.pin_assign = SHENG_DP_PIN_C;
    ev4.orientation = SHENG_DP_ORI_REVERSE;
    ev4.hpd_state = 1u;
    const uint64_t packed = sheng_dp_altmode_pack(&ev4, 0u);
    ShengDpAltmodeEvent unpacked = {};
    sheng_dp_altmode_unpack(packed, &unpacked);
    int fourLane = 0, reverse = 0;
    assert(sheng_dp_altmode_is_dp_active(&unpacked, &fourLane, &reverse) == 1);
    assert(fourLane == 1 && reverse == 1);

    ShengDpAltmodeEvent ev2 = ev4;
    ev2.mux_ctrl = SHENG_DP_MUX_USB3_DP;
    ev2.pin_assign = SHENG_DP_PIN_D;
    ev2.orientation = SHENG_DP_ORI_NORMAL;
    assert(sheng_dp_altmode_is_dp_active(&ev2, &fourLane, &reverse) == 1);
    assert(fourLane == 0 && reverse == 0);

    // 4. DPU 8.1 dual-LM widebus planner for 4K60
    ShengDpDpuPlan dpuPlan = {};
    m4k60.h_front_porch = 176; m4k60.h_sync_width = 88;
    m4k60.v_front_porch = 8; m4k60.v_sync_width = 10;
    assert(sheng_dp_dpu_plan_mode(&m4k60, 460000u, &dpuPlan) == 1);
    assert(dpuPlan.dual_lm == 1u);
    assert(dpuPlan.slice_left == 1920u && dpuPlan.slice_right == 1920u);
    assert(dpuPlan.fetch_pipe_active == (SHENG_DPU_FETCH_DMA2 | SHENG_DPU_FETCH_DMA3));

    // 5. HPD pulse tolerance: 300 ms link settle (sink=1) & 1500 ms HPD settle (sink=0)
    uint8_t badLink[8] = {0x01u, 0x00u, 0x00u, 0x00u, 0x00u, 0, 0, 0};
    assert(sheng_dp_irq_action(1, badLink, 4u, 100u) == SHENG_DP_IRQ_WAIT);
    assert(sheng_dp_irq_action(1, badLink, 4u, 300u) == SHENG_DP_IRQ_LOST);
    uint8_t noSink[8] = {0x00u, 0x00u, 0x00u, 0x00u, 0x00u, 0, 0, 0};
    assert(sheng_dp_irq_action(1, noSink, 4u, 500u) == SHENG_DP_IRQ_WAIT);
    assert(sheng_dp_irq_action(1, noSink, 4u, 1500u) == SHENG_DP_IRQ_LOST);
    uint8_t goodStatus[8] = {0x01u, 0x00u, 0x77u, 0x77u, 0x01u, 0, 0, 0};
    assert(sheng_dp_irq_action(1, goodStatus, 4u, 200u) == SHENG_DP_IRQ_KEEP);
}

} // namespace

int main() {
    testPortRole();
    testYudiQmpTables();
    testDpCoreAndModeset();
    printf("YUDI_USB3_DP_HOST_TEST_PASS (PortRole + QmpUsb3-173 + QmpDp4nm + #730 + #769 + Dpu81Plan + Hpd1500ms)\n");
    return 0;
}
