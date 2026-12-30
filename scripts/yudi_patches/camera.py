"""SM8475 (Xiaomi Pad 6 Max 14 / yudi) Titan 680 CAMSS + Sony IMX596 Front Camera + Virtual UVC 1.1 builder.

Adapts upstream UniXNU/QcomCamera (SM8550 Titan 780) + ShengVirtualUvc to SM8475 (CapeP) Titan 680:
  - CMD-DB 0x80860000, Apps RSC Active TCS 4 (under sm8550_apps_smmu_lock)
  - GCC Camera 0x36000 family (gcc-sm8450.c) + CAMCC 0x0ADE0000 TITAN_TOP_GDSCR=0x131DC (camcc-sm8450.c)
  - yudi RPMh rails (bobc1 3300, smpb12 1350, ldob5 880, ldoc10 1200, ldoc1 1800, ldoc11 2840, ldoc4 1800)
    + TLMM GPIO LDO enables (Front AVDD gpio119=1, Front DVDD gpio74=1, Rear AVDD gpio52=1,
    Rear DVDD gpio85=1, Depth AVDD gpio118=1)
  - Front Sony IMX596 (CCI0 M0 gpio110/111 @ 0x10, ID 0x0596 @ 0x0016, MCLK5 gpio105 19.2 MHz,
    RESET gpio127, CSIPHY2 0x0ACE8000 -> CSID_LITE1 0x0ACCA000 SPI 359 -> VFE_LITE1 0x0ACCB000 SPI 360,
    2592x1472 RAW10 @ 30fps, BGGR after 0x0101=0x03 H+V flip of native RGGB, 678.4 MHz link freq)
  - Rear Samsung S5KJN1 (CCI0 M1 gpio112/113 @ 0x10, ID 0x38E1 @ 0x0000, MCLK2 gpio102 19.2 MHz,
    RESET gpio126, CSIPHY3 0x0ACEA000 -> CSID_LITE1 0x0ACCA000 SPI 359 -> VFE_LITE1 0x0ACCB000 SPI 360,
    4080x2296 RAW10 @ 30fps, GRBG, 857.6 MHz link freq; shares CSID_LITE1/VFE_LITE1 with Front via
    Titan 680 CSI2_RX PHY crossbar mux since both cameras are mutually exclusive on shared DMA)
  - Titan 680 VFE_LITE 32-bit byte PA & byte stride/frame_incr (camss-vfe-680.c) + CSID680 RUP clear
  - 4nm CSIPHY v2.1.3 (0x101C=0x7A 2PH power-up, deskew gated on link_freq >= 750 MHz)
  - 16 KiB PAGE_SIZE-safe MMIO mapping in QcomCameraDarwin.cpp
  - SM8475 EL1-safe apps-smmu@15000000 (< 24 context bank 21..23, <= 120 SMRs, all 8 IFE SIDs)
"""
from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

from . import apply_replacements


SMMU_BYPASS_H_REPLS: list[tuple[str, str]] = [
    (
        "    if (count > 128) count = 128;   // the firmware's reliably accessible groups only\n"
        "    p.bank = banks - 1;",
        "    if (count > 120) count = 120;   // SM8475 TZ traps SMR >= 120 and CB >= 24 from EL1\n"
        "    unsigned maxBank = banks < 24 ? banks : 24;\n"
        "    p.bank = 22u;\n"
        "    for (unsigned cand = 21; cand < maxBank; ++cand) {\n"
        "        uint32_t cs = io->rd(io->ctx, (p.pages + cand) * 4096u);\n"
        "        uint32_t cb = io->rd(io->ctx, 0x1000 + 4 * cand);\n"
        "        uint32_t c2 = io->rd(io->ctx, 0x1800 + 4 * cand);\n"
        "        if (cs == 0 && cb == 0x10000 && (c2 & ~1u) == 0 && (c2 & 1u)) { p.bank = cand; break; }\n"
        "        if (cs == 0 && cb == 0 && c2 == 0) p.bank = cand;\n"
        "    }",
    ),
]


CAM_HW_H_REPLS: list[tuple[str, str]] = [
    ("#define SM8550_CAM_PA_CMD_DB         0x81C60000ULL", "#define SM8550_CAM_PA_CMD_DB         0x80860000ULL"),
    (
        "#define SM8550_CAM_PA_CSID_LITE0     0x0ACCA000ULL\n"
        "#define SM8550_CAM_PA_CSID_LITE1     0x0ACCE000ULL\n"
        "#define SM8550_CAM_SZ_CSID_LITE      0x00000A00U\n"
        "\n"
        "#define SM8550_CAM_PA_VFE_LITE0      0x0ACCB000ULL\n"
        "#define SM8550_CAM_PA_VFE_LITE1      0x0ACCF000ULL\n"
        "#define SM8550_CAM_SZ_VFE_LITE       0x00001800U\n"
        "\n"
        "#define SM8550_CAM_PA_CSIPHY1        0x0ACE6000ULL\n"
        "#define SM8550_CAM_PA_CSIPHY3        0x0ACEA000ULL\n"
        "#define SM8550_CAM_PA_CSIPHY4        0x0ACEC000ULL",
        "#define SM8550_CAM_PA_CSID_LITE0     0x0ACC6000ULL\n"
        "#define SM8550_CAM_PA_CSID_LITE1     0x0ACCA000ULL\n"
        "#define SM8550_CAM_SZ_CSID_LITE      0x00000A00U\n"
        "\n"
        "#define SM8550_CAM_PA_VFE_LITE0      0x0ACC7000ULL\n"
        "#define SM8550_CAM_PA_VFE_LITE1      0x0ACCB000ULL\n"
        "#define SM8550_CAM_SZ_VFE_LITE       0x00001800U\n"
        "\n"
        "#define SM8550_CAM_PA_CSIPHY1        0x0ACE6000ULL\n"
        "#define SM8550_CAM_PA_CSIPHY3        0x0ACEA000ULL\n"
        "#define SM8550_CAM_PA_CSIPHY4        0x0ACE8000ULL /* SM8475 CSIPHY2 (Front IMX596) */",
    ),
    (
        "#define SM8550_CAM_SPI_CCI0          426U\n"
        "#define SM8550_CAM_SPI_CCI1          427U\n"
        "#define SM8550_CAM_SPI_CSID_LITE0    605U\n"
        "#define SM8550_CAM_SPI_CSID_LITE1    376U\n"
        "#define SM8550_CAM_SPI_VFE_LITE0     606U\n"
        "#define SM8550_CAM_SPI_VFE_LITE1     377U\n"
        "#define SM8550_CAM_SPI_CSIPHY1       478U\n"
        "#define SM8550_CAM_SPI_CSIPHY3       448U\n"
        "#define SM8550_CAM_SPI_CSIPHY4       122U",
        "#define SM8550_CAM_SPI_CCI0          460U\n"
        "#define SM8550_CAM_SPI_CCI1          271U\n"
        "#define SM8550_CAM_SPI_CSID_LITE0    468U\n"
        "#define SM8550_CAM_SPI_CSID_LITE1    359U\n"
        "#define SM8550_CAM_SPI_VFE_LITE0     469U\n"
        "#define SM8550_CAM_SPI_VFE_LITE1     360U\n"
        "#define SM8550_CAM_SPI_CSIPHY1       478U\n"
        "#define SM8550_CAM_SPI_CSIPHY3       448U\n"
        "#define SM8550_CAM_SPI_CSIPHY4       479U /* SM8475 CSIPHY2 */",
    ),
    (
        "#define SM8550_GCC_CAM_BCR           0x26000U\n"
        "#define SM8550_GCC_CAM_AHB_CBCR      0x26004U\n"
        "#define SM8550_GCC_CAM_NRT_AHB_CBCR  0x26008U\n"
        "#define SM8550_GCC_CAM_RT_AHB_CBCR   0x2600CU\n"
        "#define SM8550_GCC_CAM_HF_AXI_CBCR   0x26010U\n"
        "#define SM8550_GCC_CAM_SF_AXI_CBCR   0x2601CU\n"
        "#define SM8550_GCC_CAM_XO_CBCR       0x26028U",
        "#define SM8550_GCC_CAM_BCR           0x36000U\n"
        "#define SM8550_GCC_CAM_AHB_CBCR      0x36004U\n"
        "#define SM8550_GCC_CAM_NRT_AHB_CBCR  0x36008U\n"
        "#define SM8550_GCC_CAM_RT_AHB_CBCR   0x3600CU\n"
        "#define SM8550_GCC_CAM_HF_AXI_CBCR   0x36010U\n"
        "#define SM8550_GCC_CAM_SF_AXI_CBCR   0x36018U\n"
        "#define SM8550_GCC_CAM_XO_CBCR       0x36020U",
    ),
    (
        "#define CAMCC_FAST_AHB_RCGR          0x10018U\n"
        "#define CAMCC_SLOW_AHB_RCGR          0x10148U\n"
        "#define CAMCC_CPHY_RX_RCGR           0x11290U\n"
        "#define CAMCC_IFE_LITE_RCGR          0x13000U\n"
        "#define CAMCC_IFE_LITE_CBCR          0x1312CU\n"
        "#define CAMCC_CPAS_IFE_LITE_CBCR     0x13138U\n"
        "#define CAMCC_IFE_LITE_CSID_RCGR     0x1313CU\n"
        "#define CAMCC_IFE_LITE_CSID_CBCR     0x13268U\n"
        "#define CAMCC_IFE_LITE_CPHY_RX_CBCR  0x13274U\n"
        "#define CAMCC_IFE_LITE_AHB_CBCR      0x13278U\n"
        "#define CAMCC_CCI0_RCGR              0x13900U\n"
        "#define CAMCC_CCI0_CBCR              0x13A2CU\n"
        "#define CAMCC_CCI1_RCGR              0x13A30U\n"
        "#define CAMCC_CCI1_CBCR              0x13B5CU\n"
        "#define CAMCC_CPAS_AHB_CBCR          0x13C90U\n"
        "#define CAMCC_CPAS_FAST_AHB_CBCR     0x13C9CU\n"
        "#define CAMCC_CSID_RCGR              0x13CA8U\n"
        "#define CAMCC_CSID_CBCR              0x13DD4U\n"
        "#define CAMCC_CAMNOC_AXI_RCGR        0x13DE0U\n"
        "#define CAMCC_CAMNOC_AXI_CBCR        0x13F0CU\n"
        "#define CAMCC_CAMNOC_DCD_XO_CBCR     0x13F18U\n"
        "#define CAMCC_CAMNOC_XO_CBCR         0x13F1CU\n"
        "#define CAMCC_TITAN_TOP_GDSCR        0x14058U\n"
        "#define CAMCC_CORE_AHB_CBCR          0x1406CU\n"
        "#define CAMCC_XO_RCGR                0x14070U\n"
        "#define CAMCC_GDSC_CLK_CBCR          0x1419CU\n"
        "#define CAMCC_SLEEP_CLK_CBCR         0x142CCU\n"
        "#define CAMCC_MCLK1_RCGR             0x15130U\n"
        "#define CAMCC_MCLK1_CBCR             0x1525CU\n"
        "#define CAMCC_MCLK2_RCGR             0x15260U\n"
        "#define CAMCC_MCLK2_CBCR             0x1538CU\n"
        "#define CAMCC_MCLK4_RCGR             0x154C0U\n"
        "#define CAMCC_MCLK4_CBCR             0x155ECU\n"
        "#define CAMCC_CSID_CSIPHY_RX_CBCR    0x15AB4U\n"
        "#define CAMCC_CSI1PHYTIMER_RCGR      0x15AB8U\n"
        "#define CAMCC_CSI1PHYTIMER_CBCR      0x15BE4U\n"
        "#define CAMCC_CSIPHY1_CBCR           0x15BE8U\n"
        "#define CAMCC_CSI3PHYTIMER_RCGR      0x15D20U\n"
        "#define CAMCC_CSI3PHYTIMER_CBCR      0x15E4CU\n"
        "#define CAMCC_CSIPHY3_CBCR           0x15E50U\n"
        "#define CAMCC_CSI4PHYTIMER_RCGR      0x15E54U\n"
        "#define CAMCC_CSI4PHYTIMER_CBCR      0x15F80U\n"
        "#define CAMCC_CSIPHY4_CBCR           0x15F84U",
        "/* SM8475 / SM8450 CAM_CC register offsets (camcc-sm8450.c) */\n"
        "#define CAMCC_FAST_AHB_RCGR          0x10018U\n"
        "#define CAMCC_SLOW_AHB_RCGR          0x10034U\n"
        "#define CAMCC_CPHY_RX_RCGR           0x1104CU\n"
        "#define CAMCC_IFE_LITE_RCGR          0x13000U\n"
        "#define CAMCC_IFE_LITE_CBCR          0x13018U\n"
        "#define CAMCC_CPAS_IFE_LITE_CBCR     0x13020U\n"
        "#define CAMCC_IFE_LITE_CSID_RCGR     0x13024U\n"
        "#define CAMCC_IFE_LITE_CSID_CBCR     0x1303CU\n"
        "#define CAMCC_IFE_LITE_CPHY_RX_CBCR  0x13044U\n"
        "#define CAMCC_IFE_LITE_AHB_CBCR      0x13048U\n"
        "#define CAMCC_CCI0_RCGR              0x1312CU\n"
        "#define CAMCC_CCI0_CBCR              0x13144U\n"
        "#define CAMCC_CCI1_RCGR              0x13148U\n"
        "#define CAMCC_CCI1_CBCR              0x13160U\n"
        "#define CAMCC_CPAS_AHB_CBCR          0x13164U\n"
        "#define CAMCC_CPAS_FAST_AHB_CBCR     0x1316CU\n"
        "#define CAMCC_CSID_RCGR              0x13174U\n"
        "#define CAMCC_CSID_CBCR              0x1318CU\n"
        "#define CAMCC_CAMNOC_AXI_RCGR        0x13194U\n"
        "#define CAMCC_CAMNOC_AXI_CBCR        0x131ACU\n"
        "#define CAMCC_CAMNOC_DCD_XO_CBCR     0x131B4U\n"
        "#define CAMCC_TITAN_TOP_GDSCR        0x131DCU\n"
        "#define CAMCC_CORE_AHB_CBCR          0x131F0U\n"
        "#define CAMCC_XO_RCGR                0x131F4U\n"
        "#define CAMCC_SLEEP_RCGR             0x13210U\n"
        "#define CAMCC_SLEEP_CLK_CBCR         0x13228U\n"
        "#define CAMCC_MCLK1_RCGR             0x1501CU\n"
        "#define CAMCC_MCLK1_CBCR             0x15034U\n"
        "#define CAMCC_MCLK2_RCGR             0x15038U\n"
        "#define CAMCC_MCLK2_CBCR             0x15050U\n"
        "#define CAMCC_MCLK4_RCGR             0x1508CU /* SM8475 MCLK5 (Front IMX596) */\n"
        "#define CAMCC_MCLK4_CBCR             0x150A4U /* SM8475 MCLK5_CBCR */\n"
        "#define CAMCC_CSID_CSIPHY_RX_CBCR    0x15100U\n"
        "#define CAMCC_CSI1PHYTIMER_RCGR      0x15104U\n"
        "#define CAMCC_CSI1PHYTIMER_CBCR      0x1511CU\n"
        "#define CAMCC_CSIPHY1_CBCR           0x15120U\n"
        "#define CAMCC_CSI3PHYTIMER_RCGR      0x1514CU\n"
        "#define CAMCC_CSI3PHYTIMER_CBCR      0x15164U\n"
        "#define CAMCC_CSIPHY3_CBCR           0x15168U\n"
        "#define CAMCC_CSI4PHYTIMER_RCGR      0x15124U /* SM8475 CSI2PHYTIMER (Front IMX596) */\n"
        "#define CAMCC_CSI4PHYTIMER_CBCR      0x1513CU /* SM8475 CSI2PHYTIMER_CBCR */\n"
        "#define CAMCC_CSIPHY4_CBCR           0x15140U /* SM8475 CSIPHY2_CBCR */",
    ),
    (
        "/* ---- TLMM GPIO assignments for Xiaomi Pad 6S Pro (sheng) ---- */\n"
        "#define SHENG_CAM_GPIO_MCLK2         102U  /* Rear S5KJN1 MCLK (func 1, 4mA) */\n"
        "#define SHENG_CAM_GPIO_MCLK4         104U  /* Front OV32D40 AON MCLK4 (func 1, egpio!) */\n"
        "#define SHENG_CAM_GPIO_CCI0_1_SDA    112U  /* CCI0 bus 1 SDA (func 1, I2C pull-up) */\n"
        "#define SHENG_CAM_GPIO_CCI0_1_SCL    113U  /* CCI0 bus 1 SCL (func 1, I2C pull-up) */\n"
        "#define SHENG_CAM_GPIO_RST_DEPTH     117U  /* Rear OV02B1B RESET_N (active-low) */\n"
        "#define SHENG_CAM_GPIO_RST_REAR      118U  /* Rear S5KJN1 RESET_N (active-low) */\n"
        "#define SHENG_CAM_GPIO_RST_FRONT     120U  /* Front OV32D40 RESET_N (active-low) */\n"
        "#define SHENG_CAM_GPIO_CCI1_1_SDA    208U  /* CCI1 bus 1 AON SDA (func 1, egpio!) */\n"
        "#define SHENG_CAM_GPIO_CCI1_1_SCL    209U  /* CCI1 bus 1 AON SCL (func 1, egpio!) */",
        "/* ---- TLMM GPIO assignments for Xiaomi Pad 6 Max 14 (yudi, SM8475) ---- */\n"
        "#define YUDI_CAM_GPIO_REAR_AVDD      52U   /* Rear S5KJN1 2.8V AVDD LDO enable */\n"
        "#define YUDI_CAM_GPIO_FRONT_DVDD     74U   /* Front IMX596 1.1V DVDD LDO enable */\n"
        "#define YUDI_CAM_GPIO_REAR_DVDD      85U   /* Rear S5KJN1 1.05V DVDD LDO enable */\n"
        "#define YUDI_CAM_GPIO_DEPTH_AVDD     118U  /* Rear SC202CS 2.8V AVDD LDO enable */\n"
        "#define YUDI_CAM_GPIO_FRONT_AVDD     119U  /* Front IMX596 2.9V AVDD LDO enable */\n"
        "#define YUDI_CAM_GPIO_MCLK1          101U  /* Rear Depth SC202CS MCLK1 (19.2 MHz) */\n"
        "#define SHENG_CAM_GPIO_MCLK2         102U  /* Rear S5KJN1 MCLK2 (19.2 MHz, func 1) */\n"
        "#define SHENG_CAM_GPIO_MCLK4         105U  /* Front IMX596 MCLK5 (19.2 MHz, func 1) */\n"
        "#define YUDI_CAM_GPIO_CCI0_0_SDA     110U  /* CCI0 bus 0 SDA (Front IMX596) */\n"
        "#define YUDI_CAM_GPIO_CCI0_0_SCL     111U  /* CCI0 bus 0 SCL (Front IMX596) */\n"
        "#define SHENG_CAM_GPIO_CCI0_1_SDA    112U  /* CCI0 bus 1 SDA (Rear S5KJN1) */\n"
        "#define SHENG_CAM_GPIO_CCI0_1_SCL    113U  /* CCI0 bus 1 SCL (Rear S5KJN1) */\n"
        "#define SHENG_CAM_GPIO_RST_DEPTH     24U   /* Rear Depth SC202CS RESET_N */\n"
        "#define SHENG_CAM_GPIO_RST_REAR      126U  /* Rear S5KJN1 RESET_N */\n"
        "#define SHENG_CAM_GPIO_RST_FRONT     127U  /* Front IMX596 RESET_N */\n"
        "#define SHENG_CAM_GPIO_CCI1_1_SDA    114U  /* CCI1 bus 0 SDA (Rear Depth SC202CS) */\n"
        "#define SHENG_CAM_GPIO_CCI1_1_SCL    115U  /* CCI1 bus 0 SCL (Rear Depth SC202CS) */",
    ),
    (
        "void     qcom_cam_hw_power_down_safe(const QcomCamOps *ops);",
        "void     qcom_cam_hw_power_down_safe(const QcomCamOps *ops);",
    ),
]


CAM_HW_C_REPLS: list[tuple[str, str]] = [
    (
        "    static const struct { const char *name; uint32_t mv; } kRails[] QCOM_CAM_RO_DATA = {\n"
        "        { \"bobb2\", 3296U }, /* parent of ldom3 (OV32D40 AVDD) & ldom4 (S5KJN1 AVDD) */\n"
        "        { \"smpg4\", 1350U }, /* parent of ldom1 / ldom2 */\n"
        "        { \"smpg6\", 1900U }, /* parent of ldom5 */\n"
        "        { \"ldoe1\",  880U }, /* CSIPHY 0.88 V */\n"
        "        { \"ldoe3\", 1200U }, /* CSIPLL 1.2 V */\n"
        "        { \"ldob4\", 1800U }, /* S5KJN1 VDDIO */\n"
        "        { \"ldom2\", 1080U }, /* S5KJN1 VDDD */\n"
        "        { \"ldom4\", 2800U }, /* S5KJN1 VDDA */\n"
        "        { \"ldom5\", 1800U }, /* OV32D40 VDDIO */\n"
        "        { \"ldom1\", 1200U }, /* OV32D40 DVDD */\n"
        "        { \"ldom3\", 2800U }, /* OV32D40 AVDD */\n"
        "    };",
        "    static const struct { const char *name; uint32_t mv; } kRails[] QCOM_CAM_RO_DATA = {\n"
        "        { \"bobc1\",  3300U }, /* BOB shared w/ wcd938x-codec */\n"
        "        { \"smpb12\", 1350U }, /* S12B camera rail */\n"
        "        { \"ldob5\",   880U }, /* L5B CSIPHY 0.88 V */\n"
        "        { \"ldoc10\", 1200U }, /* L10C CSIPLL 1.2 V */\n"
        "        { \"ldoc1\",  1800U }, /* L1C cam_vio 1.8 V */\n"
        "        { \"ldoc11\", 2840U }, /* L11C cam_vaf 2.84 V */\n"
        "        { \"ldoc4\",  1800U }, /* L4C depth cam_vio 1.8 V */\n"
        "    };",
    ),
    (
        "    if (qcom_cam_cmd_db_find(cmd_db, db_sz, \"mmcx.lvl\", &res)) {\n"
        "        const uint32_t hl = qcom_cam_arc_hlvl(&res, 256U);\n"
        "        st->mmcx_vlvl = hl;\n"
        "        if (qcom_cam_rpmh_send_tcs(ops, tcs_idx, res.addr, hl)) st->rpmh_mask |= (1U << 2);\n"
        "    }",
        "    if (qcom_cam_cmd_db_find(cmd_db, db_sz, \"mmcx.lvl\", &res)) {\n"
        "        const uint32_t hl = qcom_cam_arc_hlvl(&res, 256U);\n"
        "        st->mmcx_vlvl = hl;\n"
        "        if (qcom_cam_rpmh_send_tcs(ops, tcs_idx, res.addr, hl)) st->rpmh_mask |= (1U << 2);\n"
        "    }\n"
        "    if (qcom_cam_cmd_db_find(cmd_db, db_sz, \"mx.lvl\", &res)) {\n"
        "        const uint32_t hl = qcom_cam_arc_hlvl(&res, 256U);\n"
        "        (void)qcom_cam_rpmh_send_tcs(ops, tcs_idx, res.addr, hl);\n"
        "    }",
    ),
    (
        "    /* Step 3: CAM_CC critical CBCRs, TITAN_TOP_GDSC, PLL0/PLL2, RCGs, and branch clocks. */\n"
        "    wr32(ops, QCOM_CAM_REG_CAMCC, CAMCC_GDSC_CLK_CBCR,\n"
        "         rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_GDSC_CLK_CBCR) | 1U);\n"
        "    wr32(ops, QCOM_CAM_REG_CAMCC, CAMCC_SLEEP_CLK_CBCR,\n"
        "         rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_SLEEP_CLK_CBCR) | 1U);\n"
        "\n"
        "    uint32_t gd = rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR);\n"
        "    const uint32_t wait_mask = (0xFU << 20) | (0xFU << 16) | (0xFU << 12);\n"
        "    gd = (gd & ~(0x6U | wait_mask)) | (2U << 20) | (2U << 16) | (0xFU << 12);\n"
        "    wr32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR, gd & ~1U); /* clear SW_COLLAPSE */\n"
        "    uint32_t gcfg = 0U;\n"
        "    for (uint32_t i = 0; i < 2000U; i++) {\n"
        "        gcfg = rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR + 4U);\n"
        "        if (gcfg & (1U << 16)) break; /* GDSC_POWER_UP_COMPLETE */\n"
        "        uwait(ops, 1U);\n"
        "    }\n"
        "    uwait(ops, 2U);\n"
        "    wr32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR,\n"
        "         rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR) | (1U << 11)); /* RETAIN_FF_ENABLE */\n"
        "    st->titan_gdscr = rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR);\n"
        "    st->titan_cfg   = gcfg;\n"
        "    if ((gcfg & (1U << 16)) == 0U && (st->titan_gdscr & 0x80000000U) == 0U) {\n"
        "        st->error = -3;\n"
        "        return -3;\n"
        "    }\n"
        "\n"
        "    st->pll0_mode = qcom_cam_enable_pll0_lucid_ole(ops);\n"
        "    st->pll2_mode = qcom_cam_enable_pll2_rivian_evo(ops);\n"
        "    const uint32_t pll0_ok = ((st->pll0_mode & (1U << 31)) != 0U) ? 1U : 0U;\n"
        "    const uint32_t pll2_ok = ((st->pll2_mode & (1U << 31)) != 0U) ? 1U : 0U;\n"
        "    st->cci_clk_37m5 = pll0_ok;\n"
        "\n"
        "    qcom_cam_rcg2_set(ops, CAMCC_XO_RCGR, 0U, 1U, 0U, 0U);\n"
        "    if (pll0_ok) {\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_SLOW_AHB_RCGR,      2U, 14U, 0U, 0U); /* 80 MHz = 600 / 7.5 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_FAST_AHB_RCGR,      2U,  3U, 0U, 0U); /* 300 MHz = 600 / 2 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CAMNOC_AXI_RCGR,    2U,  3U, 0U, 0U); /* 300 MHz = 600 / 2 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CCI0_RCGR,          2U, 31U, 0U, 0U); /* 37.5 MHz = 600 / 16 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CCI1_RCGR,          2U, 31U, 0U, 0U); /* 37.5 MHz = 600 / 16 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CPHY_RX_RCGR,       1U,  5U, 0U, 0U); /* 400 MHz = 1200 / 3 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CSID_RCGR,          1U,  5U, 0U, 0U); /* 400 MHz = 1200 / 3 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_IFE_LITE_RCGR,      1U,  5U, 0U, 0U); /* 400 MHz = 1200 / 3 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_IFE_LITE_CSID_RCGR, 1U,  5U, 0U, 0U); /* 400 MHz = 1200 / 3 */\n"
        "        /* camcc-sm8550.c: CSI3PHYTIMER uses ftbl_cam_cc_csi0phytimer_clk_src (PLL0_EVEN/1.5 = 400 MHz). */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CSI3PHYTIMER_RCGR,  2U,  2U, 0U, 0U);\n"
        "        /* camcc-sm8550.c: CSI4PHYTIMER uses ftbl_cam_cc_csi4phytimer_clk_src (PLL0_ODD/1 = 400 MHz). */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CSI4PHYTIMER_RCGR,  3U,  1U, 0U, 0U);\n"
        "    } else {\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_SLOW_AHB_RCGR,      0U,  1U, 0U, 0U);\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_FAST_AHB_RCGR,      0U,  1U, 0U, 0U);\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CAMNOC_AXI_RCGR,    0U,  1U, 0U, 0U);\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CCI0_RCGR,          0U,  1U, 0U, 0U);\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CCI1_RCGR,          0U,  1U, 0U, 0U);\n"
        "    }\n"
        "\n"
        "    if (pll2_ok) {\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_MCLK2_RCGR, 5U, 19U, 1U, 4U); /* 24.000 MHz */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_MCLK4_RCGR, 5U, 19U, 1U, 4U); /* 24.000 MHz */\n"
        "    } else {\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_MCLK2_RCGR, 0U, 1U, 0U, 0U);\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_MCLK4_RCGR, 0U, 1U, 0U, 0U);\n"
        "    }\n"
        "\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CORE_AHB_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CAMNOC_XO_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CAMNOC_DCD_XO_CBCR);\n"
        "    st->cpas_ahb      = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CPAS_AHB_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CPAS_FAST_AHB_CBCR);\n"
        "    st->camnoc_axi    = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CAMNOC_AXI_CBCR);\n"
        "    st->cci0_cbcr     = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CCI0_CBCR);\n"
        "    st->cci1_cbcr     = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CCI1_CBCR);\n"
        "    st->mclk2_cbcr    = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK2_CBCR);\n"
        "    st->mclk4_cbcr    = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK4_CBCR);\n"
        "    st->csid_cbcr     = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSID_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSID_CSIPHY_RX_CBCR);\n"
        "    st->ife_lite_cbcr = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_IFE_LITE_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CPAS_IFE_LITE_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_IFE_LITE_CSID_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_IFE_LITE_CPHY_RX_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_IFE_LITE_AHB_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSI3PHYTIMER_CBCR);\n"
        "    st->csiphy3_cbcr  = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSIPHY3_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSI4PHYTIMER_CBCR);\n"
        "    st->csiphy4_cbcr  = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSIPHY4_CBCR);\n"
        "\n"
        "    /* Step 4: TLMM pinmux (hold resets LOW, wait 5 ms after rails, mux MCLK2/4 & CCI0_1/CCI1_1,\n"
        "     * wait 10 ms after MCLK enable, release resets HIGH, wait 20 ms before sensor chip-ID read). */\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_REAR,  0U, 2U, 0U, 1, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_FRONT, 0U, 2U, 0U, 1, 0, 0);\n"
        "    mwait(ops, 5U);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_MCLK2,     1U, 4U, 0U, 0, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_MCLK4,     1U, 4U, 0U, 0, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_CCI0_1_SDA, 1U, 2U, 3U, 0, 0, 1);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_CCI0_1_SCL, 1U, 2U, 3U, 0, 0, 1);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_CCI1_1_SDA, 1U, 2U, 3U, 0, 0, 1);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_CCI1_1_SCL, 1U, 2U, 3U, 0, 0, 1);\n"
        "    mwait(ops, 10U);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_REAR,  0U, 2U, 0U, 1, 1, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_FRONT, 0U, 2U, 0U, 1, 1, 0);\n"
        "    st->gpio208_ctl = rd32(ops, QCOM_CAM_REG_TLMM, SHENG_CAM_GPIO_CCI1_1_SDA * 0x1000U);\n"
        "    st->gpio209_ctl = rd32(ops, QCOM_CAM_REG_TLMM, SHENG_CAM_GPIO_CCI1_1_SCL * 0x1000U);\n"
        "    mwait(ops, 20U);",
        "    /* Step 3: SM8475 CAM_CC critical CBCRs, TITAN_TOP_GDSC (0x131DC), Lucid EVO PLL0, RCGs, and branches. */\n"
        "    qcom_cam_rcg2_set(ops, CAMCC_XO_RCGR,    0U, 1U, 0U, 0U);\n"
        "    qcom_cam_rcg2_set(ops, CAMCC_SLEEP_RCGR, 0U, 1U, 0U, 0U);\n"
        "    wr32(ops, QCOM_CAM_REG_CAMCC, CAMCC_CORE_AHB_CBCR,\n"
        "         rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_CORE_AHB_CBCR) | 1U);\n"
        "    wr32(ops, QCOM_CAM_REG_CAMCC, CAMCC_SLEEP_CLK_CBCR,\n"
        "         rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_SLEEP_CLK_CBCR) | 1U);\n"
        "\n"
        "    uint32_t gd = rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR);\n"
        "    const uint32_t wait_mask = (0xFU << 20) | (0xFU << 16) | (0xFU << 12);\n"
        "    gd = (gd & ~(0x6U | wait_mask)) | (2U << 20) | (2U << 16) | (0xFU << 12);\n"
        "    wr32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR, gd & ~1U); /* clear SW_COLLAPSE */\n"
        "    uint32_t gcfg = 0U;\n"
        "    for (uint32_t i = 0; i < 2000U; i++) {\n"
        "        gcfg = rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR + 4U);\n"
        "        if ((gcfg & (1U << 16)) || (rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR) & 0x80000000U))\n"
        "            break;\n"
        "        uwait(ops, 1U);\n"
        "    }\n"
        "    uwait(ops, 2U);\n"
        "    wr32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR,\n"
        "         rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR) | (1U << 11)); /* RETAIN_FF_ENABLE */\n"
        "    st->titan_gdscr = rd32(ops, QCOM_CAM_REG_CAMCC, CAMCC_TITAN_TOP_GDSCR);\n"
        "    st->titan_cfg   = gcfg;\n"
        "    if ((gcfg & (1U << 16)) == 0U && (st->titan_gdscr & 0x80000000U) == 0U) {\n"
        "        st->error = -3;\n"
        "        return -3;\n"
        "    }\n"
        "\n"
        "    st->pll0_mode = qcom_cam_enable_pll0_lucid_ole(ops);\n"
        "    st->pll2_mode = 0x80000000U; /* yudi sensors all use 19.2 MHz BI_TCXO directly */\n"
        "    const uint32_t pll0_ok = ((st->pll0_mode & (1U << 31)) != 0U) ? 1U : 0U;\n"
        "    st->cci_clk_37m5 = pll0_ok;\n"
        "\n"
        "    if (pll0_ok) {\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_SLOW_AHB_RCGR,      2U, 14U, 0U, 0U); /* 80 MHz = 600 / 7.5 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_FAST_AHB_RCGR,      1U,  7U, 0U, 0U); /* 300 MHz = 1200 / 4 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CAMNOC_AXI_RCGR,    1U,  5U, 0U, 0U); /* 400 MHz = 1200 / 3 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CCI0_RCGR,          2U, 31U, 0U, 0U); /* 37.5 MHz = 600 / 16 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CCI1_RCGR,          2U, 31U, 0U, 0U); /* 37.5 MHz = 600 / 16 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CPHY_RX_RCGR,       1U,  5U, 0U, 0U); /* 400 MHz = 1200 / 3 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CSID_RCGR,          1U,  5U, 0U, 0U); /* 400 MHz = 1200 / 3 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_IFE_LITE_RCGR,      3U,  1U, 0U, 0U); /* 400 MHz = PLL0_ODD / 1 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_IFE_LITE_CSID_RCGR, 3U,  1U, 0U, 0U); /* 400 MHz = PLL0_ODD / 1 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CSI3PHYTIMER_RCGR,  3U,  1U, 0U, 0U); /* 400 MHz = PLL0_ODD / 1 */\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CSI4PHYTIMER_RCGR,  3U,  1U, 0U, 0U); /* 400 MHz = PLL0_ODD / 1 (CSI2) */\n"
        "    } else {\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_SLOW_AHB_RCGR,      0U,  1U, 0U, 0U);\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_FAST_AHB_RCGR,      0U,  1U, 0U, 0U);\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CAMNOC_AXI_RCGR,    0U,  1U, 0U, 0U);\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CCI0_RCGR,          0U,  1U, 0U, 0U);\n"
        "        qcom_cam_rcg2_set(ops, CAMCC_CCI1_RCGR,          0U,  1U, 0U, 0U);\n"
        "    }\n"
        "\n"
        "    /* yudi: all 3 sensors (S5KJN1 MCLK2, IMX596 MCLK5, SC202CS MCLK1) run at 19.2 MHz BI_TCXO (src=0, hid=1) */\n"
        "    qcom_cam_rcg2_set(ops, CAMCC_MCLK1_RCGR, 0U, 1U, 0U, 0U);\n"
        "    qcom_cam_rcg2_set(ops, CAMCC_MCLK2_RCGR, 0U, 1U, 0U, 0U);\n"
        "    qcom_cam_rcg2_set(ops, CAMCC_MCLK4_RCGR, 0U, 1U, 0U, 0U);\n"
        "\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CORE_AHB_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CAMNOC_DCD_XO_CBCR);\n"
        "    st->cpas_ahb      = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CPAS_AHB_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CPAS_FAST_AHB_CBCR);\n"
        "    st->camnoc_axi    = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CAMNOC_AXI_CBCR);\n"
        "    st->cci0_cbcr     = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CCI0_CBCR);\n"
        "    st->cci1_cbcr     = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CCI1_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK1_CBCR);\n"
        "    st->mclk2_cbcr    = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK2_CBCR);\n"
        "    st->mclk4_cbcr    = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK4_CBCR);\n"
        "    st->csid_cbcr     = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSID_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSID_CSIPHY_RX_CBCR);\n"
        "    st->ife_lite_cbcr = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_IFE_LITE_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CPAS_IFE_LITE_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_IFE_LITE_CSID_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_IFE_LITE_CPHY_RX_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_IFE_LITE_AHB_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSI3PHYTIMER_CBCR);\n"
        "    st->csiphy3_cbcr  = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSIPHY3_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSI4PHYTIMER_CBCR);\n"
        "    st->csiphy4_cbcr  = qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_CSIPHY4_CBCR);\n"
        "\n"
        "    /* Step 4: TLMM GPIO LDO rails + pinmux for yudi Front IMX596 (CCI0 M0), Rear S5KJN1 (CCI0 M1), Depth SC202CS (CCI1 M0) */\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_REAR,   0U, 2U, 0U, 1, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_FRONT,  0U, 2U, 0U, 1, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_DEPTH,  0U, 2U, 0U, 1, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, YUDI_CAM_GPIO_FRONT_AVDD,  0U, 2U, 0U, 1, 1, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, YUDI_CAM_GPIO_FRONT_DVDD,  0U, 2U, 0U, 1, 1, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, YUDI_CAM_GPIO_REAR_AVDD,   0U, 2U, 0U, 1, 1, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, YUDI_CAM_GPIO_REAR_DVDD,   0U, 2U, 0U, 1, 1, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, YUDI_CAM_GPIO_DEPTH_AVDD,  0U, 2U, 0U, 1, 1, 0);\n"
        "    mwait(ops, 5U);\n"
        "    qcom_cam_tlmm_cfg(ops, YUDI_CAM_GPIO_MCLK1,       1U, 4U, 0U, 0, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_MCLK2,      1U, 4U, 0U, 0, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_MCLK4,      1U, 4U, 0U, 0, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, YUDI_CAM_GPIO_CCI0_0_SDA,  1U, 2U, 3U, 0, 0, 1);\n"
        "    qcom_cam_tlmm_cfg(ops, YUDI_CAM_GPIO_CCI0_0_SCL,  1U, 2U, 3U, 0, 0, 1);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_CCI0_1_SDA, 1U, 2U, 3U, 0, 0, 1);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_CCI0_1_SCL, 1U, 2U, 3U, 0, 0, 1);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_CCI1_1_SDA, 1U, 2U, 3U, 0, 0, 1);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_CCI1_1_SCL, 1U, 2U, 3U, 0, 0, 1);\n"
        "    mwait(ops, 10U);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_REAR,   0U, 2U, 0U, 1, 1, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_FRONT,  0U, 2U, 0U, 1, 1, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_DEPTH,  0U, 2U, 0U, 1, 1, 0);\n"
        "    st->gpio208_ctl = rd32(ops, QCOM_CAM_REG_TLMM, YUDI_CAM_GPIO_CCI0_0_SDA * 0x1000U);\n"
        "    st->gpio209_ctl = rd32(ops, QCOM_CAM_REG_TLMM, YUDI_CAM_GPIO_CCI0_0_SCL * 0x1000U);\n"
        "    mwait(ops, 20U);",
    ),
    (
        "void qcom_cam_hw_power_down_safe(const QcomCamOps *ops)\n"
        "{\n"
        "    if (!ops) return;\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_REAR,  0U, 2U, 0U, 1, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_FRONT, 0U, 2U, 0U, 1, 0, 0);\n"
        "    qcom_cam_disable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK2_CBCR);\n"
        "    qcom_cam_disable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK4_CBCR);\n"
        "}",
        "void qcom_cam_hw_power_down_safe(const QcomCamOps *ops)\n"
        "{\n"
        "    if (!ops) return;\n"
        "    /* Safe sensor parking (Stage 146: NEVER collapse TITAN_TOP_GDSCR after bringup —\n"
        "     * bisected in Stage 145 as T+5s freeze; standby power is saved by Lazy Bringup instead). */\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_REAR,  0U, 2U, 0U, 1, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_FRONT, 0U, 2U, 0U, 1, 0, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_DEPTH, 0U, 2U, 0U, 1, 0, 0);\n"
        "    qcom_cam_disable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK1_CBCR);\n"
        "    qcom_cam_disable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK2_CBCR);\n"
        "    qcom_cam_disable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK4_CBCR);\n"
        "}",
    ),
    (
        "void qcom_cam_hw_wake_sensors(const QcomCamOps *ops)\n"
        "{\n"
        "    if (!ops) return;\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK2_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK4_CBCR);\n"
        "    mwait(ops, 10U);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_REAR,  0U, 2U, 0U, 1, 1, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_FRONT, 0U, 2U, 0U, 1, 1, 0);\n"
        "    mwait(ops, 20U);\n"
        "}",
        "void qcom_cam_hw_wake_sensors(const QcomCamOps *ops)\n"
        "{\n"
        "    if (!ops) return;\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK1_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK2_CBCR);\n"
        "    (void)qcom_cam_enable_cbcr(ops, QCOM_CAM_REG_CAMCC, CAMCC_MCLK4_CBCR);\n"
        "    mwait(ops, 10U);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_REAR,  0U, 2U, 0U, 1, 1, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_FRONT, 0U, 2U, 0U, 1, 1, 0);\n"
        "    qcom_cam_tlmm_cfg(ops, SHENG_CAM_GPIO_RST_DEPTH, 0U, 2U, 0U, 1, 1, 0);\n"
        "    mwait(ops, 20U);\n"
        "}",
    ),
]


CAM_CSIPHY_C_REPLS: list[tuple[str, str]] = [
    (
        "    { 0x0094U, 0xD7U, 0x00U, 0U }, { 0x005CU, 0x04U, 0x00U, 0U }, { 0x0060U, 0xBDU, 0x00U, 0U },\n"
        "    { 0x0064U, 0x7FU, 0x00U, 0U }, { 0x0494U, 0xD7U, 0x00U, 0U }, { 0x045CU, 0x04U, 0x00U, 0U },\n"
        "    { 0x0460U, 0xBDU, 0x00U, 0U }, { 0x0464U, 0x7FU, 0x00U, 0U }, { 0x0894U, 0xD7U, 0x00U, 0U },\n"
        "    { 0x085CU, 0x04U, 0x00U, 0U }, { 0x0860U, 0xBDU, 0x00U, 0U }, { 0x0864U, 0x7FU, 0x00U, 0U },\n"
        "    { 0x0C94U, 0xD7U, 0x00U, 0U }, { 0x0C5CU, 0x04U, 0x00U, 0U }, { 0x0C60U, 0xBDU, 0x00U, 0U },\n"
        "    { 0x0C64U, 0x7FU, 0x00U, 0U },",
        "    /* 4nm CSIPHY v2.1.2/v2.1.3 skew-cal (type=2): only programmed when link_freq >= 750 MHz (1.5 Gbps/lane) */\n"
        "    { 0x0094U, 0xD7U, 0x00U, 2U }, { 0x005CU, 0x04U, 0x00U, 2U }, { 0x0060U, 0xBDU, 0x00U, 2U },\n"
        "    { 0x0064U, 0x7FU, 0x00U, 2U }, { 0x0494U, 0xD7U, 0x00U, 2U }, { 0x045CU, 0x04U, 0x00U, 2U },\n"
        "    { 0x0460U, 0xBDU, 0x00U, 2U }, { 0x0464U, 0x7FU, 0x00U, 2U }, { 0x0894U, 0xD7U, 0x00U, 2U },\n"
        "    { 0x085CU, 0x04U, 0x00U, 2U }, { 0x0860U, 0xBDU, 0x00U, 2U }, { 0x0864U, 0x7FU, 0x00U, 2U },\n"
        "    { 0x0C94U, 0xD7U, 0x00U, 2U }, { 0x0C5CU, 0x04U, 0x00U, 2U }, { 0x0C60U, 0xBDU, 0x00U, 2U },\n"
        "    { 0x0C64U, 0x7FU, 0x00U, 2U },",
    ),
    (
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(5U), lmask);\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(6U), 0x01U); /* COMMON_PWRDN_B */\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(7U), 0x02U);\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(0U), 0x00U);\n"
        "\n"
        "    for (uint32_t i = 0; i < 100U; i++) {\n"
        "        const uint32_t val = (kCsiphySm8550Regs[i].type == CSIPHY_PARAM_SETTLE_CNT_LOWER)\n"
        "                                 ? (uint32_t)settle\n"
        "                                 : (uint32_t)kCsiphySm8550Regs[i].val;\n"
        "        ops->wr32(ops->ctx, region, kCsiphySm8550Regs[i].addr, val);\n"
        "        if (kCsiphySm8550Regs[i].delay_us && ops->udelay) {\n"
        "            ops->udelay(ops->ctx, kCsiphySm8550Regs[i].delay_us);\n"
        "        }\n"
        "    }",
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(5U), lmask);\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(7U), 0x7AU); /* 4nm 2PH DPHY lane power-up */\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(6U), 0x01U); /* COMMON_PWRDN_B */\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(0U), 0x00U);\n"
        "\n"
        "    for (uint32_t i = 0; i < 100U; i++) {\n"
        "        if (kCsiphySm8550Regs[i].type == 2U && link_freq_hz < 750000000ULL) {\n"
        "            continue; /* MIPI D-PHY v1.2 initial deskew burst only exists >= 1.5 Gbps/lane */\n"
        "        }\n"
        "        const uint32_t val = (kCsiphySm8550Regs[i].type == CSIPHY_PARAM_SETTLE_CNT_LOWER)\n"
        "                                 ? (uint32_t)settle\n"
        "                                 : (uint32_t)kCsiphySm8550Regs[i].val;\n"
        "        ops->wr32(ops->ctx, region, kCsiphySm8550Regs[i].addr, val);\n"
        "        if (kCsiphySm8550Regs[i].delay_us && ops->udelay) {\n"
        "            ops->udelay(ops->ctx, kCsiphySm8550Regs[i].delay_us);\n"
        "        }\n"
        "    }",
    ),
    (
        "void qcom_cam_csiphy_disable(const QcomCamOps *ops, uint32_t region)\n"
        "{\n"
        "    if (!ops) return;\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(5U), 0U);\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(6U), 0U);\n"
        "}",
        "void qcom_cam_csiphy_disable(const QcomCamOps *ops, uint32_t region)\n"
        "{\n"
        "    if (!ops) return;\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(5U), 0U);\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(6U), 0U);\n"
        "    ops->wr32(ops->ctx, region, CSIPHY_SM8550_CMN_CTRL(7U), 0U);\n"
        "}",
    ),
]


CAM_CSID_C_REPLS: list[tuple[str, str]] = [
    (
        "    const uint32_t bd_bit = CSID780_LITE_BUF_DONE_RDI(rdi);\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_CLEAR, 1U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_IRQ_CMD, CSID780_IRQ_CMD_CLEAR);\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_MASK, 1U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_CLEAR, bd_bit);\n"
        "    ops->wr32(ops->ctx, region, CSID780_IRQ_CMD, CSID780_IRQ_CMD_CLEAR);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_MASK, bd_bit);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_MASK(rdi), CSID780_RDI_IRQ_RUP_DONE);\n"
        "\n"
        "    ops->wr32(ops->ctx, region, CSID780_RST_CFG, CSID780_RST_LOCATION | CSID780_RST_MODE);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RST_CMD, CSID780_SELECT_HW_RST | CSID780_SELECT_IRQ_RST);",
        "    const uint32_t bd_bit = CSID780_LITE_BUF_DONE_RDI(rdi);\n"
        "    /* Titan 680 safe reset (camss-csid-680.c): mask ALL IRQs first, clear all pending\n"
        "     * statuses, enable ONLY RESET_DONE during reset, and use HW_RST | SW_RST (0x3). */\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_MASK, 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_MASK, 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RX_IRQ_MASK, 0U);\n"
        "    for (uint8_t k = 0U; k < 4U; k++) {\n"
        "        ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_MASK(k), 0U);\n"
        "        ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_CLEAR(k), 0xFFFFFFFFU);\n"
        "    }\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RX_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_IRQ_CMD, CSID780_IRQ_CMD_CLEAR);\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_MASK, CSID780_TOP_IRQ_RESET_DONE);\n"
        "\n"
        "    ops->wr32(ops->ctx, region, CSID780_RST_CFG, CSID780_RST_LOCATION | CSID780_RST_MODE);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RST_CMD, CSID780_SELECT_HW_RST | (1U << 1));",
    ),
    (
        "    /* Re-arm masks after reset */\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_MASK, 1U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_CLEAR, bd_bit);\n"
        "    ops->wr32(ops->ctx, region, CSID780_IRQ_CMD, CSID780_IRQ_CMD_CLEAR);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_MASK, bd_bit);",
        "    /* Re-arm ONLY minimal handled Titan 680 IRQ bits after reset (never 0xFFFFFFFFU!).\n"
        "     * TOP: BIT(0)=RESET | BIT(8+rdi)=RDI(rdi) | BIT(13)=BUF_DONE; BUF_DONE: bd_bit; RDI: RUP_DONE. */\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_MASK, 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RX_IRQ_MASK, 0U);\n"
        "    for (uint8_t k = 0U; k < 4U; k++) {\n"
        "        ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_MASK(k), 0U);\n"
        "        ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_CLEAR(k), 0xFFFFFFFFU);\n"
        "    }\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RX_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_IRQ_CMD, CSID780_IRQ_CMD_CLEAR);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_MASK(rdi), CSID780_RDI_IRQ_RUP_DONE);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_MASK, bd_bit);\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_MASK,\n"
        "              CSID780_TOP_IRQ_RESET_DONE | (1U << (8U + (uint32_t)rdi)) | (1U << 13));",
    ),
    (
        "    /* 1. Configure RDI stream (camss-csid-gen3.c::__csid_configure_rdi_stream) */\n"
        "    uint32_t rdi_cfg0 = CSID780_RDI_CFG0_TS_EN |\n"
        "                        CSID780_RDI_CFG0_TS_STB_SEL |\n"
        "                        (CSID780_DECODE_PAYLOAD_ONLY << 12) |\n"
        "                        ((uint32_t)cfg->data_type << 16) |\n"
        "                        ((uint32_t)(cfg->vc & 0x1FU) << 22) |\n"
        "                        ((uint32_t)dt_id << 27);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RDI_CFG0(rdi), rdi_cfg0);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RDI_CFG1(rdi),\n"
        "              (1U << 15) | (1U << 10) | (1U << 5) | (1U << 6) | (1U << 7) | (1U << 8));",
        "    /* 1. Configure Titan 680 RDI stream (camss-csid-680.c::__csid_configure_rdi_stream) */\n"
        "    ops->wr32(ops->ctx, region, 0x0544U + 0x100U * (uint32_t)rdi, 0U); /* FRM_DROP_PERIOD */\n"
        "    uint32_t rdi_cfg0 = (CSID780_DECODE_PAYLOAD_ONLY << 12) |\n"
        "                        ((uint32_t)cfg->data_type << 16) |\n"
        "                        ((uint32_t)(cfg->vc & 0x1FU) << 22) |\n"
        "                        ((uint32_t)dt_id << 27);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RDI_CFG0(rdi), rdi_cfg0);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RDI_CFG1(rdi),\n"
        "              (1U << 15) | (1U << 8) | (1U << 7) | (1U << 6) | (1U << 5) | (1U << 4) | (1U << 2) | (1U << 0));",
    ),
    (
        "void qcom_cam_csid_stop(const QcomCamOps *ops, uint32_t region, uint8_t rdi)\n"
        "{\n"
        "    if (!ops) return;\n"
        "    ops->wr32(ops->ctx, region, CSID780_RDI_CTRL(rdi), 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RDI_CFG0(rdi), 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_MASK, 0U);\n"
        "}",
        "void qcom_cam_csid_stop(const QcomCamOps *ops, uint32_t region, uint8_t rdi)\n"
        "{\n"
        "    if (!ops) return;\n"
        "    /* Titan 680 clean stop: halt RDI, disconnect RX PHY mux, mask/clear ALL IRQs,\n"
        "     * and issue a clean HW+SW+IRQ reset so the idle CSID_LITE never wedges the\n"
        "     * shared IFE_LITE/CAMNOC bus when switching to the other camera. */\n"
        "    ops->wr32(ops->ctx, region, CSID780_RDI_CTRL(rdi), 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RDI_CFG0(rdi), 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RX_CFG0, 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RX_CFG1, 0U);\n"
        "    for (uint8_t k = 0U; k < 4U; k++) {\n"
        "        ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_MASK(k), 0U);\n"
        "        ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_CLEAR(k), 0xFFFFFFFFU);\n"
        "    }\n"
        "    ops->wr32(ops->ctx, region, CSID780_RX_IRQ_MASK, 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_MASK, 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_MASK, 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RX_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_IRQ_CMD, CSID780_IRQ_CMD_CLEAR);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RST_CFG, CSID780_RST_LOCATION | CSID780_RST_MODE);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RST_CMD, CSID780_SELECT_HW_RST | (1U << 1));\n"
        "    for (uint32_t t = 0; t < 200U; t++) {\n"
        "        if (ops->rd32(ops->ctx, region, CSID780_TOP_IRQ_STATUS) & CSID780_TOP_IRQ_RESET_DONE) {\n"
        "            break;\n"
        "        }\n"
        "        if (ops->udelay) ops->udelay(ops->ctx, 50U);\n"
        "    }\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_MASK, 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_MASK, 0U);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RX_IRQ_MASK, 0U);\n"
        "    for (uint8_t k = 0U; k < 4U; k++) {\n"
        "        ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_MASK(k), 0U);\n"
        "        ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_CLEAR(k), 0xFFFFFFFFU);\n"
        "    }\n"
        "    ops->wr32(ops->ctx, region, CSID780_TOP_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_BUF_DONE_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_RX_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, region, CSID780_IRQ_CMD, CSID780_IRQ_CMD_CLEAR);\n"
        "}",
    ),
    (
        "    ev->rdi_status = ops->rd32(ops->ctx, region, CSID780_RDI_IRQ_STATUS(rdi));\n"
        "    if (ev->rdi_status) ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_CLEAR(rdi), ev->rdi_status);\n"
        "\n"
        "    if ((ev->top_status | ev->rx_status | ev->buf_done_status | ev->rdi_status) == 0U) {\n"
        "        return 0;\n"
        "    }",
        "    uint32_t any_rdi = 0U;\n"
        "    for (uint8_t k = 0U; k < 4U; k++) {\n"
        "        const uint32_t st = ops->rd32(ops->ctx, region, CSID780_RDI_IRQ_STATUS(k));\n"
        "        if (st) ops->wr32(ops->ctx, region, CSID780_RDI_IRQ_CLEAR(k), st);\n"
        "        if (k == rdi) ev->rdi_status = st;\n"
        "        any_rdi |= st;\n"
        "    }\n"
        "\n"
        "    if ((ev->top_status | ev->rx_status | ev->buf_done_status | any_rdi) == 0U) {\n"
        "        return 0;\n"
        "    }",
    ),
    (
        "    ev->rup_done   = (ev->rdi_status & CSID780_RDI_IRQ_RUP_DONE) ? 1 : 0;\n"
        "    ev->buf_done   = (ev->buf_done_status & CSID780_LITE_BUF_DONE_RDI(rdi)) ? 1 : 0;\n"
        "    return 1;",
        "    ev->rup_done   = (ev->rdi_status & CSID780_RDI_IRQ_RUP_DONE) ? 1 : 0;\n"
        "    if (ev->rup_done) {\n"
        "        /* camss-csid-680.c::csid_rup_complete clears CSID_REG_UPDATE_CMD for next frame RUP edge */\n"
        "        ops->wr32(ops->ctx, region, CSID780_RUP_AUP_CMD, 0U);\n"
        "    }\n"
        "    ev->buf_done   = (ev->buf_done_status & CSID780_LITE_BUF_DONE_RDI(rdi)) ? 1 : 0;\n"
        "    return 1;",
    ),
]


CAM_VFE_H_REPLS: list[tuple[str, str]] = [
    (
        "#define VFE780_MAX_PA                 0x0000010000000000ULL /* 40-bit PA (pa >> 8 in 32-bit reg) */",
        "#define VFE780_MAX_PA                 0x0000000100000000ULL /* SM8475 Titan 680: 32-bit byte PA (< 4 GiB) */",
    ),
]


CAM_VFE_C_REPLS: list[tuple[str, str]] = [
    (
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_CGC_OVERRIDE, VFE780_WM_CGC_OVERRIDE_ALL);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_TEST_BUS_CTRL, 0U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IMAGE_ADDR(wm), (uint32_t)(initial_pa >> 8));\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_FRAME_INCR(wm), (uint32_t)(frame_bytes >> 8));\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IMAGE_CFG_0(wm), VFE780_WM_IMAGE_CFG_DEFAULT);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IMAGE_CFG_2(wm), VFE780_WM_IMAGE_CFG_DEFAULT);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_PACKER_CFG(wm), 0U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_FRAMEDROP_PER(wm), 0U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_FRAMEDROP_PAT(wm), 1U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IRQ_SUB_PER(wm), 0U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IRQ_SUB_PAT(wm), 1U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_MMU_PREF_CFG(wm), 1U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_MMU_PREF_MAX(wm), 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_CFG(wm), VFE780_WM_CFG_EN | VFE780_WM_CFG_MODE);",
        "    /* SM8475 Titan 680 VFE_LITE (camss-vfe-680.c::vfe_wm_start): 32-bit byte PA & byte stride/frame_incr */\n"
        "    ops->wr32(ops->ctx, vfe_region, 0x0024U, 0U); /* VFE_TOP_IRQ0_MASK */\n"
        "    ops->wr32(ops->ctx, vfe_region, 0x0028U, 0U); /* VFE_TOP_IRQ1_MASK */\n"
        "    ops->wr32(ops->ctx, vfe_region, 0x0218U, 0U); /* VFE_BUS_IRQ0_MASK */\n"
        "    ops->wr32(ops->ctx, vfe_region, 0x021CU, 0U); /* VFE_BUS_IRQ1_MASK */\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IMAGE_CFG_0(wm), ((height & 0xFFFFU) << 16) | (aligned_stride >> 4));\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_LITE_BUS_BASE + 0x210U + 0x100U * (uint32_t)wm, 0U); /* IMAGE_CFG1 */\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IMAGE_CFG_2(wm), aligned_stride);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_PACKER_CFG(wm), 0U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_FRAME_INCR(wm), (uint32_t)frame_bytes);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_MMU_PREF_CFG(wm), 1U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_MMU_PREF_MAX(wm), 0xFFFFFFFFU);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_FRAMEDROP_PAT(wm), 1U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_FRAMEDROP_PER(wm), 0U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IRQ_SUB_PAT(wm), 1U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IRQ_SUB_PER(wm), 0U);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IMAGE_ADDR(wm), (uint32_t)initial_pa);\n"
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_CFG(wm), VFE780_WM_CFG_EN);",
    ),
    (
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IMAGE_ADDR(wm), (uint32_t)(pa >> 8));",
        "    ops->wr32(ops->ctx, vfe_region, VFE780_BUS_WM_IMAGE_ADDR(wm), (uint32_t)pa);",
    ),
    (
        "    if (num_smr > 128U) num_smr = 128U;\n"
        "\n"
        "    const uint32_t pg_size = 0x1000U;\n"
        "    const uint32_t cb_base = num_page * pg_size;\n"
        "    /* Shared pass-through context bank is always num_cb - 1 (matches board SMMU contract). */\n"
        "    const uint32_t cb_idx  = num_cb - 1U;\n"
        "    const uint32_t cb_off  = cb_base + cb_idx * pg_size;\n"
        "\n"
        "    const uint32_t sids[2] = {\n"
        "        SM8550_CAM_SMMU_SID,\n"
        "        SM8550_CAM_SMMU_SID | SM8550_CAM_SMMU_MASK,\n"
        "    };\n"
        "    const uint32_t sid_count = (sids[0] == sids[1]) ? 1U : 2U;\n"
        "\n"
        "    uint32_t slots[2]  = { 0xFFFFFFFFU, 0xFFFFFFFFU };\n"
        "    int      reused[2] = { 0, 0 };",
        "    /* SM8475 TZ/EL2 traps EL1 accesses to SMR >= 120 and context bank >= 24 (only 21..23 are EL1-safe)! */\n"
        "    if (num_smr > 120U) num_smr = 120U;\n"
        "    const uint32_t max_cb  = (num_cb < 24U) ? num_cb : 24U;\n"
        "    const uint32_t pg_size = 0x1000U;\n"
        "    const uint32_t cb_base = num_page * pg_size;\n"
        "    uint64_t used_banks = 0ULL;\n"
        "    for (uint32_t i = 0U; i < num_smr; i++) {\n"
        "        const uint32_t smr0 = ops->rd32(ops->ctx, QCOM_CAM_REG_APPS_SMMU, 0x0800U + 4U * i);\n"
        "        if ((smr0 & 0x80000000U) == 0U) continue;\n"
        "        const uint32_t s2cr0 = ops->rd32(ops->ctx, QCOM_CAM_REG_APPS_SMMU, 0x0C00U + 4U * i);\n"
        "        if (((s2cr0 >> 16) & 3U) == 0U) {\n"
        "            const uint32_t b0 = s2cr0 & 0x7FU;\n"
        "            if (b0 < 64U) used_banks |= (1ULL << b0);\n"
        "        }\n"
        "    }\n"
        "    uint32_t cb_idx = 22U;\n"
        "    int found_cb = 0;\n"
        "    for (uint32_t cand = 21U; cand < max_cb; cand++) {\n"
        "        const uint32_t cs = ops->rd32(ops->ctx, QCOM_CAM_REG_APPS_SMMU, cb_base + cand * pg_size);\n"
        "        const uint32_t cb = ops->rd32(ops->ctx, QCOM_CAM_REG_APPS_SMMU, pg_size + 4U * cand);\n"
        "        const uint32_t c2 = ops->rd32(ops->ctx, QCOM_CAM_REG_APPS_SMMU, pg_size + 0x800U + 4U * cand);\n"
        "        if (cs == 0U && cb == 0x00010000U && (c2 & ~1U) == 0U && (c2 & 1U) != 0U) {\n"
        "            cb_idx = cand;\n"
        "            found_cb = 1;\n"
        "            break;\n"
        "        }\n"
        "    }\n"
        "    if (!found_cb) {\n"
        "        for (uint32_t cand = 21U; cand < max_cb; cand++) {\n"
        "            if ((used_banks & (1ULL << cand)) != 0ULL) continue;\n"
        "            const uint32_t cs = ops->rd32(ops->ctx, QCOM_CAM_REG_APPS_SMMU, cb_base + cand * pg_size);\n"
        "            if ((cs & 1U) == 0U) { cb_idx = cand; found_cb = 1; break; }\n"
        "        }\n"
        "    }\n"
        "    const uint32_t cb_off  = cb_base + cb_idx * pg_size;\n"
        "\n"
        "    /* SM8475 msm_cam_smmu_ife (capep.dts): all 8 IFE / IFE_LITE SIDs across cam_0_tbu & cam_1_tbu */\n"
        "    const uint32_t sids[8] = {\n"
        "        0x0800U, 0x0820U, 0x0840U, 0x0860U,\n"
        "        0x0C00U, 0x0C20U, 0x0C40U, 0x0C60U,\n"
        "    };\n"
        "    const uint32_t sid_count = 8U;\n"
        "\n"
        "    uint32_t slots[8]  = {\n"
        "        0xFFFFFFFFU, 0xFFFFFFFFU, 0xFFFFFFFFU, 0xFFFFFFFFU,\n"
        "        0xFFFFFFFFU, 0xFFFFFFFFU, 0xFFFFFFFFU, 0xFFFFFFFFU\n"
        "    };\n"
        "    int      reused[8] = { 0, 0, 0, 0, 0, 0, 0, 0 };",
    ),
    (
        "        if ((smr & 0x80000000U) == 0U) {\n"
        "            if (smr == 0U && (s2cr == 0x00020000U || s2cr == 0U)) {\n"
        "                for (uint32_t k = 0U; k < sid_count; k++) {\n"
        "                    if (!reused[k] && slots[k] == 0xFFFFFFFFU &&\n"
        "                        (k == 0U || i != slots[0])) {\n"
        "                        slots[k] = i;\n"
        "                        break;\n"
        "                    }\n"
        "                }\n"
        "            }\n"
        "            continue;\n"
        "        }",
        "        if ((smr & 0x80000000U) == 0U) {\n"
        "            for (uint32_t k = 0U; k < sid_count; k++) {\n"
        "                if (!reused[k] && slots[k] == 0xFFFFFFFFU) {\n"
        "                    int taken = 0;\n"
        "                    for (uint32_t j = 0U; j < k; j++) {\n"
        "                        if (slots[j] == i) { taken = 1; break; }\n"
        "                    }\n"
        "                    if (!taken) {\n"
        "                        slots[k] = i;\n"
        "                        break;\n"
        "                    }\n"
        "                }\n"
        "            }\n"
        "            continue;\n"
        "        }",
    ),
    (
        "            const uint32_t sctlr = (s2type == 0U && cb < num_cb)",
        "            const uint32_t sctlr = (s2type == 0U && cb >= 21U && cb < max_cb)",
    ),
]


CAM_SENSOR_H_REPLS: list[tuple[str, str]] = [
    (
        "#define OV32D40_RAW_WIDTH    3264U\n"
        "#define OV32D40_RAW_HEIGHT   1836U\n"
        "#define OV32D40_RAW_STRIDE   4080U /* ALIGN(3264 * 10 / 8 = 4080, 16) */\n"
        "#define OV32D40_RAW_BYTES    (OV32D40_RAW_STRIDE * OV32D40_RAW_HEIGHT)",
        "/* Xiaomi Pad 6 Max 14 (yudi) Front Sony IMX596 Mode 2 (2592x1472 RAW10 @ 30fps) */\n"
        "#define OV32D40_RAW_WIDTH    2592U\n"
        "#define OV32D40_RAW_HEIGHT   1472U\n"
        "#define OV32D40_RAW_STRIDE   3248U /* ALIGN(2592 * 10 / 8 = 3240, 16) */\n"
        "#define OV32D40_RAW_BYTES    (OV32D40_RAW_STRIDE * OV32D40_RAW_HEIGHT)",
    ),
]


CAM_SENSOR_C_REPLS: list[tuple[str, str]] = [
    ('#include "QcomCamSensorTables.h"', '#include "YudiCamSensorTables.h"'),
    (
        "        .csiphy_id         = 3,\n"
        "        .csiphy_region     = QCOM_CAM_REG_CSIPHY3,\n"
        "        .csid_region       = QCOM_CAM_REG_CSID_LITE0,\n"
        "        .vfe_region        = QCOM_CAM_REG_VFE_LITE0,\n"
        "        .csi_lanes         = 4,\n"
        "        .lane_pos          = { 0, 1, 2, 3 },\n"
        "        .lane_assign       = 0x3210U,\n"
        "        .reset_gpio        = SHENG_CAM_GPIO_RST_REAR,\n"
        "        .mclk_hz           = 24000000U,\n"
        "        .link_freq_hz      = 857600000ULL,\n"
        "        .raw_width         = S5KJN1_RAW_WIDTH,\n"
        "        .raw_height        = S5KJN1_RAW_HEIGHT,\n"
        "        .raw_stride        = S5KJN1_RAW_STRIDE,\n"
        "        .raw_bytes         = S5KJN1_RAW_BYTES,\n"
        "        .bayer_fmt         = QCOM_CAM_BAYER_GRBG,\n"
        "        .chip_id_reg       = 0x0000U,\n"
        "        .chip_id_reg_bytes = 2U,\n"
        "        .chip_id_val_bytes = 2U,\n"
        "        .expected_chip_id  = 0x38E1U,\n"
        "        .csid_spi          = SM8550_CAM_SPI_CSID_LITE0,\n"
        "        .vfe_spi           = SM8550_CAM_SPI_VFE_LITE0,",
        "        .csiphy_id         = 3,\n"
        "        .csiphy_region     = QCOM_CAM_REG_CSIPHY3,\n"
        "        .csid_region       = QCOM_CAM_REG_CSID_LITE1,\n"
        "        .vfe_region        = QCOM_CAM_REG_VFE_LITE1,\n"
        "        .csi_lanes         = 4,\n"
        "        .lane_pos          = { 0, 1, 2, 3 },\n"
        "        .lane_assign       = 0x3210U,\n"
        "        .reset_gpio        = SHENG_CAM_GPIO_RST_REAR,\n"
        "        .mclk_hz           = 19200000U,\n"
        "        .link_freq_hz      = 857600000ULL,\n"
        "        .raw_width         = S5KJN1_RAW_WIDTH,\n"
        "        .raw_height        = S5KJN1_RAW_HEIGHT,\n"
        "        .raw_stride        = S5KJN1_RAW_STRIDE,\n"
        "        .raw_bytes         = S5KJN1_RAW_BYTES,\n"
        "        .bayer_fmt         = QCOM_CAM_BAYER_GRBG,\n"
        "        .chip_id_reg       = 0x0000U,\n"
        "        .chip_id_reg_bytes = 2U,\n"
        "        .chip_id_val_bytes = 2U,\n"
        "        .expected_chip_id  = 0x38E1U,\n"
        "        .csid_spi          = SM8550_CAM_SPI_CSID_LITE1,\n"
        "        .vfe_spi           = SM8550_CAM_SPI_VFE_LITE1,",
    ),
    (
        "    {\n"
        "        .id                = QCOM_CAM_FRONT,\n"
        "        .name              = \"OmniVision OV32D40 (Front 32MP)\",\n"
        "        .facing            = 0,\n"
        "        .cci_idx           = 1,\n"
        "        .cci_region        = QCOM_CAM_REG_CCI1,\n"
        "        .cci_master        = 1,\n"
        "        .i2c_addr7         = 0x10U,\n"
        "        .csiphy_id         = 4,\n"
        "        .csiphy_region     = QCOM_CAM_REG_CSIPHY4,\n"
        "        .csid_region       = QCOM_CAM_REG_CSID_LITE1,\n"
        "        .vfe_region        = QCOM_CAM_REG_VFE_LITE1,\n"
        "        .csi_lanes         = 4,\n"
        "        .lane_pos          = { 0, 1, 2, 3 },\n"
        "        .lane_assign       = 0x3210U,\n"
        "        .reset_gpio        = SHENG_CAM_GPIO_RST_FRONT,\n"
        "        .mclk_hz           = 24000000U,\n"
        "        .link_freq_hz      = 842400000ULL,\n"
        "        .raw_width         = OV32D40_RAW_WIDTH,\n"
        "        .raw_height        = OV32D40_RAW_HEIGHT,\n"
        "        .raw_stride        = OV32D40_RAW_STRIDE,\n"
        "        .raw_bytes         = OV32D40_RAW_BYTES,\n"
        "        .bayer_fmt         = QCOM_CAM_BAYER_BGGR,\n"
        "        .chip_id_reg       = 0x300AU,\n"
        "        .chip_id_reg_bytes = 2U,\n"
        "        .chip_id_val_bytes = 3U,\n"
        "        .expected_chip_id  = 0x563244U,\n"
        "        .csid_spi          = SM8550_CAM_SPI_CSID_LITE1,\n"
        "        .vfe_spi           = SM8550_CAM_SPI_VFE_LITE1,\n"
        "        .csiphy_spi        = SM8550_CAM_SPI_CSIPHY4,\n"
        "    },\n"
        "    {\n"
        "        .id                = QCOM_CAM_REAR_DEPTH,\n"
        "        .name              = \"OmniVision OV02B1B (Rear 2MP Depth)\",\n"
        "        .facing            = 1,\n"
        "        .cci_idx           = 1,\n"
        "        .cci_region        = QCOM_CAM_REG_CCI1,\n"
        "        .cci_master        = 0,\n"
        "        .i2c_addr7         = 0x3CU,\n"
        "        .csiphy_id         = 1,\n"
        "        .csiphy_region     = QCOM_CAM_REG_CSIPHY3, /* unused until depth CSI path attached */\n"
        "        .csid_region       = QCOM_CAM_REG_CSID_LITE0,\n"
        "        .vfe_region        = QCOM_CAM_REG_VFE_LITE0,\n"
        "        .csi_lanes         = 1,\n"
        "        .lane_pos          = { 0, 0, 0, 0 },\n"
        "        .lane_assign       = 0x0000U,\n"
        "        .reset_gpio        = SHENG_CAM_GPIO_RST_DEPTH,\n"
        "        .mclk_hz           = 24000000U,\n"
        "        .link_freq_hz      = 332800000ULL,\n"
        "        .raw_width         = OV02B1B_RAW_WIDTH,\n"
        "        .raw_height        = OV02B1B_RAW_HEIGHT,\n"
        "        .raw_stride        = OV02B1B_RAW_STRIDE,\n"
        "        .raw_bytes         = OV02B1B_RAW_BYTES,\n"
        "        .bayer_fmt         = QCOM_CAM_BAYER_BGGR,\n"
        "        .chip_id_reg       = 0x0002U,\n"
        "        .chip_id_reg_bytes = 1U,\n"
        "        .chip_id_val_bytes = 2U,\n"
        "        .expected_chip_id  = 0x002BU,\n"
        "        .csid_spi          = 0U,\n"
        "        .vfe_spi           = 0U,\n"
        "        .csiphy_spi        = SM8550_CAM_SPI_CSIPHY1,\n"
        "    },",
        "    {\n"
        "        .id                = QCOM_CAM_FRONT,\n"
        "        .name              = \"Sony IMX596 (Front 20MP)\",\n"
        "        .facing            = 0,\n"
        "        .cci_idx           = 0,\n"
        "        .cci_region        = QCOM_CAM_REG_CCI0,\n"
        "        .cci_master        = 0,\n"
        "        .i2c_addr7         = 0x10U,\n"
        "        .csiphy_id         = 2,\n"
        "        .csiphy_region     = QCOM_CAM_REG_CSIPHY4, /* SM8475 CSIPHY2 @ 0x0ACE8000 */\n"
        "        .csid_region       = QCOM_CAM_REG_CSID_LITE1,\n"
        "        .vfe_region        = QCOM_CAM_REG_VFE_LITE1,\n"
        "        .csi_lanes         = 4,\n"
        "        .lane_pos          = { 0, 1, 2, 3 },\n"
        "        .lane_assign       = 0x3210U,\n"
        "        .reset_gpio        = SHENG_CAM_GPIO_RST_FRONT,\n"
        "        .mclk_hz           = 19200000U,\n"
        "        .link_freq_hz      = 678400000ULL,\n"
        "        .raw_width         = OV32D40_RAW_WIDTH,\n"
        "        .raw_height        = OV32D40_RAW_HEIGHT,\n"
        "        .raw_stride        = OV32D40_RAW_STRIDE,\n"
        "        .raw_bytes         = OV32D40_RAW_BYTES,\n"
        "        .bayer_fmt         = QCOM_CAM_BAYER_BGGR,\n"
        "        .chip_id_reg       = 0x0016U,\n"
        "        .chip_id_reg_bytes = 2U,\n"
        "        .chip_id_val_bytes = 2U,\n"
        "        .expected_chip_id  = 0x0596U,\n"
        "        .csid_spi          = SM8550_CAM_SPI_CSID_LITE1,\n"
        "        .vfe_spi           = SM8550_CAM_SPI_VFE_LITE1,\n"
        "        .csiphy_spi        = SM8550_CAM_SPI_CSIPHY4,\n"
        "    },\n"
        "    {\n"
        "        .id                = QCOM_CAM_REAR_DEPTH,\n"
        "        .name              = \"SmartSens SC202CS (Rear 2MP Depth)\",\n"
        "        .facing            = 1,\n"
        "        .cci_idx           = 1,\n"
        "        .cci_region        = QCOM_CAM_REG_CCI1,\n"
        "        .cci_master        = 0,\n"
        "        .i2c_addr7         = 0x36U,\n"
        "        .csiphy_id         = 1,\n"
        "        .csiphy_region     = QCOM_CAM_REG_CSIPHY3,\n"
        "        .csid_region       = QCOM_CAM_REG_CSID_LITE0,\n"
        "        .vfe_region        = QCOM_CAM_REG_VFE_LITE0,\n"
        "        .csi_lanes         = 1,\n"
        "        .lane_pos          = { 0, 0, 0, 0 },\n"
        "        .lane_assign       = 0x0000U,\n"
        "        .reset_gpio        = SHENG_CAM_GPIO_RST_DEPTH,\n"
        "        .mclk_hz           = 19200000U,\n"
        "        .link_freq_hz      = 360000000ULL,\n"
        "        .raw_width         = OV02B1B_RAW_WIDTH,\n"
        "        .raw_height        = OV02B1B_RAW_HEIGHT,\n"
        "        .raw_stride        = OV02B1B_RAW_STRIDE,\n"
        "        .raw_bytes         = OV02B1B_RAW_BYTES,\n"
        "        .bayer_fmt         = QCOM_CAM_BAYER_GBRG,\n"
        "        .chip_id_reg       = 0x3107U,\n"
        "        .chip_id_reg_bytes = 2U,\n"
        "        .chip_id_val_bytes = 2U,\n"
        "        .expected_chip_id  = 0xEB52U,\n"
        "        .csid_spi          = 0U,\n"
        "        .vfe_spi           = 0U,\n"
        "        .csiphy_spi        = SM8550_CAM_SPI_CSIPHY1,\n"
        "    },",
    ),
    (
        "const QcomCamSensorReg *qcom_cam_ov32d40_init_regs(uint32_t *out_count)\n"
        "{\n"
        "    if (out_count) *out_count = (uint32_t)(sizeof(kOv32d40InitRegs) / sizeof(kOv32d40InitRegs[0]));\n"
        "    return kOv32d40InitRegs;\n"
        "}\n"
        "\n"
        "const QcomCamSensorReg *qcom_cam_ov32d40_mode_regs(uint32_t *out_count)\n"
        "{\n"
        "    if (out_count) *out_count = (uint32_t)(sizeof(kOv32d40Mode3264x1836Regs) / sizeof(kOv32d40Mode3264x1836Regs[0]));\n"
        "    return kOv32d40Mode3264x1836Regs;\n"
        "}",
        "const QcomCamSensorReg *qcom_cam_ov32d40_init_regs(uint32_t *out_count)\n"
        "{\n"
        "    if (out_count) *out_count = (uint32_t)(sizeof(kImx596InitRegs) / sizeof(kImx596InitRegs[0]));\n"
        "    return kImx596InitRegs;\n"
        "}\n"
        "\n"
        "const QcomCamSensorReg *qcom_cam_ov32d40_mode_regs(uint32_t *out_count)\n"
        "{\n"
        "    if (out_count) *out_count = (uint32_t)(sizeof(kImx596Mode2592x1472Regs) / sizeof(kImx596Mode2592x1472Regs[0]));\n"
        "    return kImx596Mode2592x1472Regs;\n"
        "}",
    ),
    (
        "    if (id == QCOM_CAM_FRONT) {\n"
        "        /* OV32D40 24-bit coarse integration time in 0x3500..0x3502 */\n"
        "        const uint32_t clamped = (lines > 0xFFFFFFU) ? 0xFFFFFFU : lines;\n"
        "        uint32_t err = qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7,\n"
        "                                              0x3500U, (uint16_t)((clamped >> 16) & 0xFFU), 1U);\n"
        "        if (err) return err;\n"
        "        err = qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7,\n"
        "                                     0x3501U, (uint16_t)((clamped >> 8) & 0xFFU), 1U);\n"
        "        if (err) return err;\n"
        "        return qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7,\n"
        "                                      0x3502U, (uint16_t)(clamped & 0xFFU), 1U);\n"
        "    }",
        "    if (id == QCOM_CAM_FRONT) {\n"
        "        /* Sony IMX596 16-bit coarse integration time at 0x0202 */\n"
        "        const uint16_t clamped = (lines > 6270U) ? 6270U : (uint16_t)lines;\n"
        "        return qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7,\n"
        "                                      0x0202U, clamped, 2U);\n"
        "    }",
    ),
    (
        "    if (id == QCOM_CAM_FRONT) {\n"
        "        const uint32_t err = qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7,\n"
        "                                                    0x3508U, (uint16_t)((gain_reg >> 8) & 0xFFU), 1U);\n"
        "        if (err) return err;\n"
        "        return qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7,\n"
        "                                      0x3509U, (uint16_t)(gain_reg & 0xFFU), 1U);\n"
        "    }",
        "    if (id == QCOM_CAM_FRONT) {\n"
        "        /* Sony IMX596 16-bit analog global gain at 0x0204 (gain = 1024 / (1024 - reg), max 960 = 16x) */\n"
        "        const uint16_t clamped = (gain_reg > 960U) ? 960U : gain_reg;\n"
        "        return qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7,\n"
        "                                      0x0204U, clamped, 2U);\n"
        "    }",
    ),
    (
        "    } else if (id == QCOM_CAM_FRONT) {\n"
        "        /* OV32D40 stream-on sequence */\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x1001U, 0x0004U, 1U);\n"
        "        sensor_msleep(ops, 2U);\n"
        "\n"
        "        first_err = qcom_cam_sensor_write_table(ops, d, kOv32d40InitRegs,\n"
        "                        (uint32_t)(sizeof(kOv32d40InitRegs) / sizeof(kOv32d40InitRegs[0])), out_ok);\n"
        "        const uint32_t e2 = qcom_cam_sensor_write_table(ops, d, kOv32d40Mode3264x1836Regs,\n"
        "                        (uint32_t)(sizeof(kOv32d40Mode3264x1836Regs) / sizeof(kOv32d40Mode3264x1836Regs[0])), out_ok);\n"
        "        if (first_err == 0U) first_err = e2;\n"
        "\n"
        "        (void)qcom_cam_sensor_set_exposure(ops, id, 1024U);\n"
        "        (void)qcom_cam_sensor_set_gain(ops, id, 7936U);\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x3716U, 0x0000U, 1U);\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x3717U, 0x0000U, 1U);\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x3729U, 0x007CU, 1U);\n"
        "        const uint32_t es = qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7,\n"
        "                                                   0x0100U, 0x0001U, 1U);\n"
        "        if (first_err == 0U) first_err = es;\n"
        "    } else {",
        "    } else if (id == QCOM_CAM_FRONT) {\n"
        "        /* Sony IMX596 19.2 MHz init (364 regs) + Mode 2 2592x1472@30fps (75 regs) + stream-on */\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x0100U, 0x0000U, 1U);\n"
        "        sensor_msleep(ops, 2U);\n"
        "\n"
        "        first_err = qcom_cam_sensor_write_table(ops, d, kImx596InitRegs,\n"
        "                        (uint32_t)(sizeof(kImx596InitRegs) / sizeof(kImx596InitRegs[0])), out_ok);\n"
        "        const uint32_t e2 = qcom_cam_sensor_write_table(ops, d, kImx596Mode2592x1472Regs,\n"
        "                        (uint32_t)(sizeof(kImx596Mode2592x1472Regs) / sizeof(kImx596Mode2592x1472Regs[0])), out_ok);\n"
        "        if (first_err == 0U) first_err = e2;\n"
        "\n"
        "        (void)qcom_cam_sensor_set_exposure(ops, id, 5200U);\n"
        "        (void)qcom_cam_sensor_set_gain(ops, id, 704U); /* 3.2x clean analog gain; live AE adjusts */\n"
        "        /* Chromatix streamOnSettings #0x419: 0x0100 = 0x0103 (2B -> 0x0101=0x03 H+V flip, 0x0100=0x01 stream) */\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x0101U, 0x0003U, 1U);\n"
        "        const uint32_t es = qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7,\n"
        "                                                   0x0100U, 0x0001U, 1U);\n"
        "        if (first_err == 0U) first_err = es;\n"
        "    } else {",
    ),
    (
        "    } else if (id == QCOM_CAM_FRONT) {\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x3716U, 0x0008U, 1U);\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x3717U, 0x0020U, 1U);\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x3729U, 0x007EU, 1U);\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x0100U, 0x0000U, 1U);\n"
        "    }",
        "    } else if (id == QCOM_CAM_FRONT) {\n"
        "        (void)qcom_cam_cci_write_reg(ops, d->cci_region, d->cci_master, d->i2c_addr7, 0x0100U, 0x0000U, 1U);\n"
        "    }",
    ),
]


CAM_PIPELINE_C_REPLS: list[tuple[str, str]] = [
    (
        "    if (cci_bus_on && (p->bringup.cci0_cbcr & 0x80000001U) == 1U) {\n"
        "        p->cci0_ver    = p->ops.rd32(p->ops.ctx, QCOM_CAM_REG_CCI0, CCI2_HW_VERSION);\n"
        "        p->cci0_rst_ok = (uint32_t)qcom_cam_cci_reset_init(&p->ops, QCOM_CAM_REG_CCI0, is_37m5, QCOM_CAM_CCI_FAST);\n"
        "        p->streams[0].probe_err = qcom_cam_sensor_probe(&p->ops, QCOM_CAM_REAR_MAIN, &p->streams[0].chip_id);\n"
        "        p->streams[0].probed    = (p->streams[0].probe_err == 0U) ? 1U : 0U;\n"
        "    }\n"
        "\n"
        "    if (cci_bus_on && (p->bringup.cci1_cbcr & 0x80000001U) == 1U) {\n"
        "        p->cci1_ver    = p->ops.rd32(p->ops.ctx, QCOM_CAM_REG_CCI1, CCI2_HW_VERSION);\n"
        "        p->cci1_rst_ok = (uint32_t)qcom_cam_cci_reset_init(&p->ops, QCOM_CAM_REG_CCI1, is_37m5, QCOM_CAM_CCI_FAST);\n"
        "        p->streams[1].probe_err = qcom_cam_sensor_probe(&p->ops, QCOM_CAM_FRONT, &p->streams[1].chip_id);\n"
        "        p->streams[1].probed    = (p->streams[1].probe_err == 0U) ? 1U : 0U;\n"
        "\n"
        "        /* Optional rear depth probe (non-fatal if absent or unpowered) */\n"
        "        p->depth_err    = qcom_cam_sensor_probe(&p->ops, QCOM_CAM_REAR_DEPTH, &p->depth_chip_id);\n"
        "        p->depth_probed = (p->depth_err == 0U) ? 1U : 0U;\n"
        "    }",
        "    if (cci_bus_on && (p->bringup.cci0_cbcr & 0x80000001U) == 1U) {\n"
        "        p->cci0_ver    = p->ops.rd32(p->ops.ctx, QCOM_CAM_REG_CCI0, CCI2_HW_VERSION);\n"
        "        p->cci0_rst_ok = (uint32_t)qcom_cam_cci_reset_init(&p->ops, QCOM_CAM_REG_CCI0, is_37m5, QCOM_CAM_CCI_FAST);\n"
        "        /* yudi: BOTH Rear S5KJN1 (CCI0 M1) and Front IMX596 (CCI0 M0) live on CCI0! */\n"
        "        p->streams[0].probe_err = qcom_cam_sensor_probe(&p->ops, QCOM_CAM_REAR_MAIN, &p->streams[0].chip_id);\n"
        "        p->streams[0].probed    = (p->streams[0].probe_err == 0U) ? 1U : 0U;\n"
        "        p->streams[1].probe_err = qcom_cam_sensor_probe(&p->ops, QCOM_CAM_FRONT, &p->streams[1].chip_id);\n"
        "        p->streams[1].probed    = (p->streams[1].probe_err == 0U) ? 1U : 0U;\n"
        "    }\n"
        "\n"
        "    if (cci_bus_on && (p->bringup.cci1_cbcr & 0x80000001U) == 1U) {\n"
        "        p->cci1_ver    = p->ops.rd32(p->ops.ctx, QCOM_CAM_REG_CCI1, CCI2_HW_VERSION);\n"
        "        p->cci1_rst_ok = (uint32_t)qcom_cam_cci_reset_init(&p->ops, QCOM_CAM_REG_CCI1, is_37m5, QCOM_CAM_CCI_FAST);\n"
        "        /* Optional rear depth SC202CS probe on CCI1 M0 (non-fatal) */\n"
        "        p->depth_err    = qcom_cam_sensor_probe(&p->ops, QCOM_CAM_REAR_DEPTH, &p->depth_chip_id);\n"
        "        p->depth_probed = (p->depth_err == 0U) ? 1U : 0U;\n"
        "    }\n"
        "    /* Pre-configure static apps-smmu camera IFE bypass SMRs at probe time (T+5s)\n"
        "     * BEFORE Hexagon v69 CDSP starts (T+35s) so runtime camera open/close never\n"
        "     * mutates apps-smmu SMRs while CDSP DMA is live. */\n"
        "    {\n"
        "        uint32_t cb = 0xFFFFFFFFU;\n"
        "        if (qcom_cam_smmu_ensure_bypass(&p->ops, &cb) == 0) {\n"
        "            p->smmu_cb = cb;\n"
        "            p->bringup.smmu_cb = cb;\n"
        "        }\n"
        "    }",
    ),
    (
        "void qcom_cam_pipeline_stop(QcomCamPipeline *p, uint32_t idx)\n"
        "{\n"
        "    if (!p || idx >= QCOM_CAM_ACTIVE_STREAMS) return;\n"
        "    QcomCamStreamState *s = &p->streams[idx];\n"
        "    if (__atomic_exchange_n(&s->streaming, 0, __ATOMIC_ACQ_REL) == 0) return;\n"
        "\n"
        "    const QcomCamSensorDesc *d = qcom_cam_sensor_desc(s->sensor_id);\n"
        "    if (!d) return;\n"
        "    qcom_cam_sensor_stop_stream(&p->ops, s->sensor_id);\n"
        "    qcom_cam_vfe_wm_stop(&p->ops, d->vfe_region, 0U);\n"
        "    qcom_cam_csid_stop(&p->ops, d->csid_region, 0U);\n"
        "    qcom_cam_csiphy_disable(&p->ops, d->csiphy_region);\n"
        "\n"
        "    if (s->dma_shared) {\n"
        "        if (p->ops.udelay) p->ops.udelay(p->ops.ctx, 200U); /* drain in-flight burst */\n"
        "        s->dma_va[0] = s->dma_va[1] = NULL;\n"
        "        s->dma_pa[0] = s->dma_pa[1] = 0ULL;\n"
        "        s->dma_bytes  = 0U;\n"
        "        s->dma_shared = 0U;\n"
        "        if (p->shared_dma_owner == idx + 1U) p->shared_dma_owner = 0U;\n"
        "    }\n"
        "}",
        "void qcom_cam_pipeline_stop(QcomCamPipeline *p, uint32_t idx)\n"
        "{\n"
        "    if (!p || idx >= QCOM_CAM_ACTIVE_STREAMS) return;\n"
        "    QcomCamStreamState *s = &p->streams[idx];\n"
        "    if (!__atomic_load_n(&s->streaming, __ATOMIC_ACQUIRE)) return;\n"
        "\n"
        "    const QcomCamSensorDesc *d = qcom_cam_sensor_desc(s->sensor_id);\n"
        "    if (!d) {\n"
        "        __atomic_store_n(&s->streaming, 0, __ATOMIC_RELEASE);\n"
        "        return;\n"
        "    }\n"
        "    /* 1. Stop sensor MIPI output first and drain final in-flight frame (~1.5 frame times @ 30fps)\n"
        "     *    while streaming=1 so the final EOF completes cleanly instead of wedging VFE/CSID mid-burst. */\n"
        "    qcom_cam_sensor_stop_stream(&p->ops, s->sensor_id);\n"
        "    if (p->ops.msleep) p->ops.msleep(p->ops.ctx, 45U);\n"
        "    else if (p->ops.udelay) p->ops.udelay(p->ops.ctx, 45000U);\n"
        "\n"
        "    if (__atomic_exchange_n(&s->streaming, 0, __ATOMIC_ACQ_REL) == 0) return;\n"
        "\n"
        "    /* 2. Disable VFE_LITE WM0 and latch via RUP/AUP, then stop+reset CSID_LITE, then power down CSIPHY. */\n"
        "    qcom_cam_vfe_wm_stop(&p->ops, d->vfe_region, 0U);\n"
        "    qcom_cam_csid_rup_aup(&p->ops, d->csid_region, 0U);\n"
        "    if (p->ops.udelay) p->ops.udelay(p->ops.ctx, 1000U);\n"
        "    qcom_cam_csid_stop(&p->ops, d->csid_region, 0U);\n"
        "    if (p->ops.udelay) p->ops.udelay(p->ops.ctx, 1000U);\n"
        "    qcom_cam_csiphy_disable(&p->ops, d->csiphy_region);\n"
        "\n"
        "    if (s->dma_shared) {\n"
        "        if (p->ops.udelay) p->ops.udelay(p->ops.ctx, 500U);\n"
        "        s->dma_va[0] = s->dma_va[1] = NULL;\n"
        "        s->dma_pa[0] = s->dma_pa[1] = 0ULL;\n"
        "        s->dma_bytes  = 0U;\n"
        "        s->dma_shared = 0U;\n"
        "        if (p->shared_dma_owner == idx + 1U) p->shared_dma_owner = 0U;\n"
        "    }\n"
        "}",
    ),
    (
        "    if (!__atomic_load_n(&s->streaming, __ATOMIC_ACQUIRE)) return 0;\n"
        "\n"
        "    const QcomCamSensorDesc *d = qcom_cam_sensor_desc(s->sensor_id);\n"
        "    if (!d) return 0;",
        "    const QcomCamSensorDesc *d = qcom_cam_sensor_desc(s->sensor_id);\n"
        "    if (!d) return 0;\n"
        "    if (!__atomic_load_n(&s->streaming, __ATOMIC_ACQUIRE)) {\n"
        "        /* Mask and clear any stray post-stop/pre-start IRQ so it can never storm. */\n"
        "        p->ops.wr32(p->ops.ctx, d->csid_region, CSID780_TOP_IRQ_MASK, 0U);\n"
        "        p->ops.wr32(p->ops.ctx, d->csid_region, CSID780_BUF_DONE_IRQ_MASK, 0U);\n"
        "        p->ops.wr32(p->ops.ctx, d->csid_region, CSID780_RX_IRQ_MASK, 0U);\n"
        "        for (uint8_t k = 0U; k < 4U; k++) {\n"
        "            p->ops.wr32(p->ops.ctx, d->csid_region, CSID780_RDI_IRQ_MASK(k), 0U);\n"
        "            p->ops.wr32(p->ops.ctx, d->csid_region, CSID780_RDI_IRQ_CLEAR(k), 0xFFFFFFFFU);\n"
        "        }\n"
        "        p->ops.wr32(p->ops.ctx, d->csid_region, CSID780_TOP_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "        p->ops.wr32(p->ops.ctx, d->csid_region, CSID780_BUF_DONE_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "        p->ops.wr32(p->ops.ctx, d->csid_region, CSID780_RX_IRQ_CLEAR, 0xFFFFFFFFU);\n"
        "        p->ops.wr32(p->ops.ctx, d->csid_region, CSID780_IRQ_CMD, CSID780_IRQ_CMD_CLEAR);\n"
        "        return 0;\n"
        "    }",
    ),
]


CAM_DARWIN_H_REPLS: list[tuple[str, str]] = [
    (
        "int  qcom_camera_probe(void);",
        "int  qcom_camera_prepare_smmu_only(void);\n"
        "int  qcom_camera_probe(void);",
    ),
]


CAM_DARWIN_CPP_REPLS: list[tuple[str, str]] = [
    (
        "#include <kern/clock.h>\n"
        "#include <string.h>",
        "#include <kern/clock.h>\n"
        "#include <mach/vm_param.h>\n"
        "#include <pexpert/pexpert.h>\n"
        "#include <string.h>",
    ),
    (
        "constexpr uint64_t kDmaMask40      = 0x000000FFFFFFFF00ull; /* 40-bit PA, 256 B aligned */\n"
        "constexpr uint32_t kDefaultTcsIdx  = 2u; /* Shared active TCS 2 (under AppsSmmuLock; TCS 1 is AdspProbe) */",
        "constexpr uint64_t kDmaMask40      = 0x00000000FFFFFF00ull; /* SM8475 Titan 680: 32-bit PA (< 4 GiB), 256 B aligned */\n"
        "constexpr uint32_t kDefaultTcsIdx  = 4u; /* SM8475 Active TCS 4 (serialized under AppsSmmuLock) */",
    ),
    (
        "    bool             initialized = false;\n"
        "    volatile uint32_t frameSeq[QCOM_CAM_ACTIVE_STREAMS]{};",
        "    bool             initialized = false;\n"
        "    bool             lazyMode = false;\n"
        "    uint32_t         lazySmmuCb = 0xFFFFFFFFu;\n"
        "    volatile uint32_t probeInProgress = 0u;\n"
        "    volatile uint8_t irqBusy[QCOM_CAM_ACTIVE_STREAMS]{};\n"
        "    volatile uint32_t pollRunning = 0u;\n"
        "    volatile uint32_t pollStopReq = 0u;\n"
        "    volatile uint32_t pollActiveIdx = 0u;\n"
        "    volatile uint32_t frameSeq[QCOM_CAM_ACTIVE_STREAMS]{};\n"
        "    uint32_t         aeExpLines[QCOM_CAM_ACTIVE_STREAMS]{ 1024u, 5200u };\n"
        "    uint16_t         aeGainReg[QCOM_CAM_ACTIVE_STREAMS]{ 256u, 704u };\n"
        "    uint32_t         aeFrameCount[QCOM_CAM_ACTIVE_STREAMS]{};\n"
        "    bool             ispDiagLogged[QCOM_CAM_ACTIVE_STREAMS]{};",
    ),
    (
        "    for (; p < end; p += line) {\n"
        "        __asm__ volatile(\"dc ivac, %0\" :: \"r\"(p) : \"memory\");\n"
        "    }",
        "    for (; p < end; p += line) {\n"
        "        __asm__ volatile(\"dc civac, %0\" :: \"r\"(p) : \"memory\");\n"
        "    }",
    ),
    (
        "extern \"C\" {\n"
        "bool sm8550_apps_smmu_lock(void) __attribute__((weak_import));",
        "struct YudiCamIspStats {\n"
        "    uint32_t avg_r, avg_g, avg_b, gain_r, gain_g, gain_b;\n"
        "    uint16_t raw_quad[4];\n"
        "    uint16_t raw_row4[8];\n"
        "    uint32_t chroma_dev;\n"
        "};\n"
        "extern \"C\" {\n"
        "extern volatile YudiCamIspStats yudi_cam_isp_stats;\n"
        "bool sm8550_apps_smmu_lock(void) __attribute__((weak_import));",
    ),
    (
        "bool mapRegion(MmioRegion &r, uint64_t pa, size_t sz)\n"
        "{\n"
        "    IODeviceMemory *mem = IODeviceMemory::withRange(pa, sz);\n"
        "    if (!mem) return false;\n"
        "    const IOOptionBits opts = static_cast<IOOptionBits>(kIOMapAnywhere) |\n"
        "                              static_cast<IOOptionBits>(kIOMapInhibitCache);\n"
        "    r.map = mem->map(opts);\n"
        "    mem->release();\n"
        "    if (!r.map) return false;\n"
        "    r.va = static_cast<uintptr_t>(r.map->getVirtualAddress());\n"
        "    r.sz = sz;\n"
        "    return r.va != 0u;\n"
        "}",
        "bool mapRegion(MmioRegion &r, uint64_t pa, size_t sz)\n"
        "{\n"
        "    /* Align down to PAGE_SIZE (16 KiB on 16K hybrid XNU) and add page offset to r.va */\n"
        "    const uint64_t mask = static_cast<uint64_t>(PAGE_SIZE) - 1ull;\n"
        "    const uint64_t alignedPa = pa & ~mask;\n"
        "    const size_t pageOff = static_cast<size_t>(pa - alignedPa);\n"
        "    const size_t alignedSz = (sz + pageOff + static_cast<size_t>(mask)) & ~static_cast<size_t>(mask);\n"
        "    IODeviceMemory *mem = IODeviceMemory::withRange(alignedPa, alignedSz);\n"
        "    if (!mem) return false;\n"
        "    const IOOptionBits opts = static_cast<IOOptionBits>(kIOMapAnywhere) |\n"
        "                              static_cast<IOOptionBits>(kIOMapInhibitCache);\n"
        "    r.map = mem->map(opts);\n"
        "    mem->release();\n"
        "    if (!r.map) return false;\n"
        "    const uintptr_t baseVa = static_cast<uintptr_t>(r.map->getVirtualAddress());\n"
        "    if (!baseVa) { r.map->release(); r.map = nullptr; return false; }\n"
        "    r.va = baseVa + pageOff;\n"
        "    r.sz = sz;\n"
        "    return true;\n"
        "}",
    ),
    (
        "bool allocSharedDma(DmaBuf &d, size_t bytes)\n"
        "{\n"
        "    const IOOptionBits opts = static_cast<IOOptionBits>(kIODirectionInOut) |\n"
        "                              static_cast<IOOptionBits>(kIOMemoryPhysicallyContiguous);\n"
        "    d.desc = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task, opts, bytes, kDmaMask40);\n"
        "    if (!d.desc) return false;\n"
        "    if (d.desc->prepare() != kIOReturnSuccess) {\n"
        "        d.desc->release();\n"
        "        d.desc = nullptr;\n"
        "        return false;\n"
        "    }\n"
        "    IOByteCount segLen = 0u;\n"
        "    const addr64_t pa = d.desc->getPhysicalSegment(0u, &segLen, static_cast<IOOptionBits>(kIOMemoryMapperNone));\n"
        "    if (!pa || (pa & 0xFFull) != 0ull || segLen < bytes || pa + bytes > VFE780_MAX_PA) {\n"
        "        d.desc->complete();\n"
        "        d.desc->release();\n"
        "        d.desc = nullptr;\n"
        "        return false;\n"
        "    }\n"
        "    const IOOptionBits mopts = static_cast<IOOptionBits>(kIOMapAnywhere);\n"
        "    d.map = d.desc->createMappingInTask(kernel_task, 0u, mopts);\n"
        "    if (!d.map) {\n"
        "        d.desc->complete();\n"
        "        d.desc->release();\n"
        "        d.desc = nullptr;\n"
        "        return false;\n"
        "    }\n"
        "    d.va = reinterpret_cast<uint8_t *>(d.map->getVirtualAddress());\n"
        "    d.pa = static_cast<uint64_t>(pa);\n"
        "    d.bytes = bytes;\n"
        "    if (!d.va) {\n"
        "        d.map->release();\n"
        "        d.map = nullptr;\n"
        "        d.desc->complete();\n"
        "        d.desc->release();\n"
        "        d.desc = nullptr;\n"
        "        d.pa = 0ull;\n"
        "        d.bytes = 0u;\n"
        "        return false;\n"
        "    }\n"
        "    memset(d.va, 0, bytes);\n"
        "    dcacheCleanInv(d.va, bytes);\n"
        "    return true;\n"
        "}",
        "bool allocSharedDma(DmaBuf &d, size_t bytes)\n"
        "{\n"
        "    /* SM8475 (yudi): XNU's managed vm_page pool lives in high DRAM (>= 0x800000000),\n"
        "     * so inTaskWithPhysicalMask(< 4 GiB) always fails and triggers global zone_gc()!\n"
        "     * Map two dedicated < 4 GiB ping-pong slots inside verified unreserved DXE Heap\n"
        "     * Conventional DRAM (0xF8000000..0xFFC00000, WRITE_BACK_XN; 0xFB000000+ is Audio/DSP):\n"
        "     *   sharedDma[0] = 0xF8000000 (11.22 MiB <= 16 MiB)\n"
        "     *   sharedDma[1] = 0xF9400000 (11.22 MiB <= 12 MiB, ends at 0xF9F38000 < 0xFA000000) */\n"
        "    (void)kDmaMask40;\n"
        "    if (d.va && d.map && d.bytes >= bytes) return true;\n"
        "    const uint64_t slotPa = (&d == &gCam.sharedDma[0]) ? 0xF8000000ULL\n"
        "                          : ((&d == &gCam.sharedDma[1]) ? 0xF9400000ULL : 0ULL);\n"
        "    const size_t pmask = static_cast<size_t>(PAGE_SIZE) - 1u;\n"
        "    const size_t mapBytes = (bytes + pmask) & ~pmask;\n"
        "    if (!slotPa || !bytes || mapBytes > 0x00C00000u || slotPa + mapBytes > 0xFA000000ULL) {\n"
        "        return false;\n"
        "    }\n"
        "    IODeviceMemory *mem = IODeviceMemory::withRange(slotPa, mapBytes);\n"
        "    if (!mem) return false;\n"
        "    const IOOptionBits mopts = static_cast<IOOptionBits>(kIOMapAnywhere) |\n"
        "                               static_cast<IOOptionBits>(kIOMapCopybackCache);\n"
        "    d.map = mem->map(mopts);\n"
        "    mem->release();\n"
        "    d.desc = nullptr;\n"
        "    if (!d.map) return false;\n"
        "    d.va = reinterpret_cast<uint8_t *>(d.map->getVirtualAddress());\n"
        "    if (!d.va) {\n"
        "        d.map->release();\n"
        "        d.map = nullptr;\n"
        "        return false;\n"
        "    }\n"
        "    d.pa = slotPa;\n"
        "    d.bytes = bytes;\n"
        "    memset(d.va, 0, bytes);\n"
        "    dcacheCleanInv(d.va, bytes);\n"
        "    return true;\n"
        "}",
    ),
    (
        "    const int arc = qcom_cam_pipeline_attach_dma(\n"
        "        &gCam.pipe, idx,\n"
        "        gCam.sharedDma[0].va, gCam.sharedDma[0].pa,\n"
        "        gCam.sharedDma[1].va, gCam.sharedDma[1].pa,\n"
        "        static_cast<uint32_t>(kSharedDmaBytes), 1);",
        "    /* Ensure the other camera and poller are cleanly stopped before taking the shared DMA pool. */\n"
        "    const uint32_t other = idx ^ 1u;\n"
        "    if (other < QCOM_CAM_ACTIVE_STREAMS && gCam.pipe.streams[other].streaming) {\n"
        "        stopCamPoller();\n"
        "        qcom_cam_pipeline_stop(&gCam.pipe, other);\n"
        "    }\n"
        "    const int arc = qcom_cam_pipeline_attach_dma(\n"
        "        &gCam.pipe, idx,\n"
        "        gCam.sharedDma[0].va, gCam.sharedDma[0].pa,\n"
        "        gCam.sharedDma[1].va, gCam.sharedDma[1].pa,\n"
        "        static_cast<uint32_t>(kSharedDmaBytes), 1);",
    ),
    (
        "    const int rc = qcom_cam_pipeline_start(&gCam.pipe, idx);\n"
        "    syncStats();\n"
        "    IOLockUnlock(gCam.lock);\n"
        "    return rc;",
        "    gCam.aeExpLines[idx]    = (idx == 1u) ? 5200u : 1024u;\n"
        "    gCam.aeGainReg[idx]     = (idx == 1u) ? 704u  : 256u;\n"
        "    gCam.aeFrameCount[idx]  = 0u;\n"
        "    gCam.ispDiagLogged[idx] = false;\n"
        "    stopCamPoller();\n"
        "    const int rc = qcom_cam_pipeline_start(&gCam.pipe, idx);\n"
        "    if (rc == 0) {\n"
        "        startCamPoller(idx);\n"
        "    }\n"
        "    syncStats();\n"
        "    IOLog(\"[YUDI-CAM] start(%u) rc=%d smmu=%u wr_ok=%u wr_err=0x%x csid_ver=0x%x dma=(0x%llx,0x%llx)\\n\",\n"
        "          idx, rc, gCam.pipe.smmu_cb, gCam.pipe.streams[idx].sensor_wr_ok,\n"
        "          gCam.pipe.streams[idx].sensor_wr_err, gCam.pipe.streams[idx].csid_ver,\n"
        "          (unsigned long long)gCam.sharedDma[0].pa, (unsigned long long)gCam.sharedDma[1].pa);\n"
        "    IOLockUnlock(gCam.lock);\n"
        "    return rc;",
    ),
    (
        "extern \"C\" void qcom_camera_shutdown(void)\n"
        "{\n"
        "    if (!gCam.initialized && !gCam.lock) return;\n"
        "    if (gCam.lock) IOLockLock(gCam.lock);\n"
        "    qcom_cam_pipeline_idle(&gCam.pipe);",
        "extern \"C\" void qcom_camera_shutdown(void)\n"
        "{\n"
        "    if (!gCam.initialized && !gCam.lock) return;\n"
        "    if (gCam.lock) IOLockLock(gCam.lock);\n"
        "    stopCamPoller();\n"
        "    qcom_cam_pipeline_idle(&gCam.pipe);",
    ),
    (
        "extern \"C\" void qcom_camera_stop(uint32_t idx)\n"
        "{\n"
        "    if (!gCam.initialized || idx >= QCOM_CAM_ACTIVE_STREAMS) return;\n"
        "    IOLockLock(gCam.lock);\n"
        "    qcom_cam_pipeline_stop(&gCam.pipe, idx);\n"
        "    syncStats();\n"
        "    IOLockUnlock(gCam.lock);\n"
        "}",
        "extern \"C\" void qcom_camera_stop(uint32_t idx)\n"
        "{\n"
        "    if (!gCam.initialized || idx >= QCOM_CAM_ACTIVE_STREAMS) return;\n"
        "    IOLockLock(gCam.lock);\n"
        "    const bool wasStreaming = (gCam.pipe.streams[idx].streaming != 0);\n"
        "    if (wasStreaming || __atomic_load_n(&gCam.pollActiveIdx, __ATOMIC_ACQUIRE) == idx) {\n"
        "        stopCamPoller();\n"
        "    }\n"
        "    if (wasStreaming) {\n"
        "        qcom_cam_pipeline_stop(&gCam.pipe, idx);\n"
        "    }\n"
        "    if (!gCam.pipe.streams[0].streaming && !gCam.pipe.streams[1].streaming) {\n"
        "        qcom_cam_pipeline_idle(&gCam.pipe);\n"
        "    }\n"
        "    syncStats();\n"
        "    IOLog(\"[YUDI-CAM] stop(%u) active=%u fr=%u isr=%u rx=0x%x rdi=0x%x\\n\",\n"
        "          idx, wasStreaming ? 1u : 0u,\n"
        "          gCam.pipe.streams[idx].hw_frames, gCam.pipe.streams[idx].isr_count,\n"
        "          gCam.pipe.streams[idx].rx_irq_last, gCam.pipe.streams[idx].rdi_irq_last);\n"
        "    IOLockUnlock(gCam.lock);\n"
        "}",
    ),
    (
        "extern \"C\" void qcom_camera_idle(void)\n"
        "{\n"
        "    if (!gCam.initialized) return;\n"
        "    IOLockLock(gCam.lock);\n"
        "    qcom_cam_pipeline_idle(&gCam.pipe);",
        "extern \"C\" void qcom_camera_idle(void)\n"
        "{\n"
        "    if (!gCam.initialized) return;\n"
        "    IOLockLock(gCam.lock);\n"
        "    stopCamPoller();\n"
        "    qcom_cam_pipeline_idle(&gCam.pipe);",
    ),
    (
        "void csidIrqDispatch(uint32_t idx)\n"
        "{\n"
        "    int frameReady = 0;\n"
        "    if (qcom_cam_pipeline_isr(&gCam.pipe, idx, &frameReady) && frameReady) {\n"
        "        __atomic_fetch_add(&gCam.frameSeq[idx], 1u, __ATOMIC_RELEASE);\n"
        "        thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gCam.frameSeq[idx])));\n"
        "    }\n"
        "    syncStats();\n"
        "}",
        "void csidIrqDispatch(uint32_t idx)\n"
        "{\n"
        "    if (idx >= QCOM_CAM_ACTIVE_STREAMS) return;\n"
        "    if (__atomic_exchange_n(&gCam.irqBusy[idx], 1u, __ATOMIC_ACQUIRE) != 0u) return;\n"
        "    int frameReady = 0;\n"
        "    if (qcom_cam_pipeline_isr(&gCam.pipe, idx, &frameReady) && frameReady) {\n"
        "        __atomic_fetch_add(&gCam.frameSeq[idx], 1u, __ATOMIC_RELEASE);\n"
        "        thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gCam.frameSeq[idx])));\n"
        "    }\n"
        "    syncStats();\n"
        "    __atomic_store_n(&gCam.irqBusy[idx], 0u, __ATOMIC_RELEASE);\n"
        "}\n"
        "\n"
        "void cameraPollThread(void *, wait_result_t)\n"
        "{\n"
        "    uint32_t lastIdx = 0xFFFFFFFFu;\n"
        "    uint32_t lastFr  = 0u;\n"
        "    uint32_t stallTicks = 0u;\n"
        "    while (!__atomic_load_n(&gCam.pollStopReq, __ATOMIC_ACQUIRE)) {\n"
        "        const uint32_t idx = __atomic_load_n(&gCam.pollActiveIdx, __ATOMIC_ACQUIRE);\n"
        "        if (idx < QCOM_CAM_ACTIVE_STREAMS &&\n"
        "            __atomic_load_n(&gCam.pipe.streams[idx].streaming, __ATOMIC_ACQUIRE)) {\n"
        "            csidIrqDispatch(idx);\n"
        "            const uint32_t fr = gCam.pipe.streams[idx].hw_frames;\n"
        "            if (idx != lastIdx || fr != lastFr) {\n"
        "                lastIdx = idx;\n"
        "                lastFr = fr;\n"
        "                stallTicks = 0u;\n"
        "            } else if (++stallTicks == 60u) {\n"
        "                /* Tier 1 (~120 ms stall): re-arm VFE WM addr + CSID RUP/AUP without dropping stream. */\n"
        "                if (__atomic_exchange_n(&gCam.irqBusy[idx], 1u, __ATOMIC_ACQUIRE) == 0u) {\n"
        "                    const QcomCamStreamState &s = gCam.pipe.streams[idx];\n"
        "                    const QcomCamSensorDesc *d = qcom_cam_sensor_desc(s.sensor_id);\n"
        "                    if (d && __atomic_load_n(&s.streaming, __ATOMIC_ACQUIRE)) {\n"
        "                        const uint64_t pa = s.dma_pa[s.active_buf & 1u];\n"
        "                        IOLog(\"[YUDI-CAM] stall(%u) tier=1 fr=%u isr=%u rx=0x%x rdi=0x%x -> rearm RUP/AUP\\n\",\n"
        "                              idx, s.hw_frames, s.isr_count, s.rx_irq_last, s.rdi_irq_last);\n"
        "                        gCam.pipe.ops.wr32(gCam.pipe.ops.ctx, d->csid_region, CSID780_RUP_AUP_CMD, 0U);\n"
        "                        if (pa) (void)qcom_cam_vfe_wm_update(&gCam.pipe.ops, d->vfe_region, 0U, pa);\n"
        "                        qcom_cam_csid_rup_aup(&gCam.pipe.ops, d->csid_region, 0U);\n"
        "                    }\n"
        "                    __atomic_store_n(&gCam.irqBusy[idx], 0u, __ATOMIC_RELEASE);\n"
        "                }\n"
        "            } else if (stallTicks == 150u) {\n"
        "                /* Tier 2 (~300 ms stall): restart VFE WM write master under TryLock (deadlock-free). */\n"
        "                if (IOLockTryLock(gCam.lock)) {\n"
        "                    const QcomCamStreamState &s = gCam.pipe.streams[idx];\n"
        "                    const QcomCamSensorDesc *d = qcom_cam_sensor_desc(s.sensor_id);\n"
        "                    if (d && !__atomic_load_n(&gCam.pollStopReq, __ATOMIC_ACQUIRE) &&\n"
        "                        __atomic_load_n(&s.streaming, __ATOMIC_ACQUIRE)) {\n"
        "                        const uint64_t pa = s.dma_pa[s.active_buf & 1u];\n"
        "                        IOLog(\"[YUDI-CAM] stall(%u) tier=2 fr=%u isr=%u rx=0x%x rdi=0x%x -> restart VFE WM\\n\",\n"
        "                              idx, s.hw_frames, s.isr_count, s.rx_irq_last, s.rdi_irq_last);\n"
        "                        qcom_cam_vfe_wm_stop(&gCam.pipe.ops, d->vfe_region, 0U);\n"
        "                        qcom_cam_csid_rup_aup(&gCam.pipe.ops, d->csid_region, 0U);\n"
        "                        IODelay(500u);\n"
        "                        if (pa) {\n"
        "                            (void)qcom_cam_vfe_wm_start(&gCam.pipe.ops, d->vfe_region, 0U, pa,\n"
        "                                                        d->raw_stride, d->raw_height);\n"
        "                            qcom_cam_csid_rup_aup(&gCam.pipe.ops, d->csid_region, 0U);\n"
        "                        }\n"
        "                    }\n"
        "                    IOLockUnlock(gCam.lock);\n"
        "                }\n"
        "            } else if (stallTicks >= 300u) {\n"
        "                /* Tier 3 (~600 ms stall): full clean pipeline bounce under TryLock (deadlock-free). */\n"
        "                if (IOLockTryLock(gCam.lock)) {\n"
        "                    if (!__atomic_load_n(&gCam.pollStopReq, __ATOMIC_ACQUIRE) &&\n"
        "                        __atomic_load_n(&gCam.pipe.streams[idx].streaming, __ATOMIC_ACQUIRE) &&\n"
        "                        gCam.sharedDma[0].va && gCam.sharedDma[1].va) {\n"
        "                        IOLog(\"[YUDI-CAM] stall(%u) tier=3 fr=%u isr=%u rx=0x%x rdi=0x%x -> bounce pipeline\\n\",\n"
        "                              idx, gCam.pipe.streams[idx].hw_frames, gCam.pipe.streams[idx].isr_count,\n"
        "                              gCam.pipe.streams[idx].rx_irq_last, gCam.pipe.streams[idx].rdi_irq_last);\n"
        "                        qcom_cam_pipeline_stop(&gCam.pipe, idx);\n"
        "                        if (qcom_cam_pipeline_attach_dma(&gCam.pipe, idx,\n"
        "                                gCam.sharedDma[0].va, gCam.sharedDma[0].pa,\n"
        "                                gCam.sharedDma[1].va, gCam.sharedDma[1].pa,\n"
        "                                static_cast<uint32_t>(kSharedDmaBytes), 1) == 0) {\n"
        "                            (void)qcom_cam_pipeline_start(&gCam.pipe, idx);\n"
        "                        }\n"
        "                        lastFr = gCam.pipe.streams[idx].hw_frames;\n"
        "                    }\n"
        "                    IOLockUnlock(gCam.lock);\n"
        "                }\n"
        "                stallTicks = 0u;\n"
        "            }\n"
        "        } else {\n"
        "            stallTicks = 0u;\n"
        "        }\n"
        "        IOSleep(2u);\n"
        "    }\n"
        "    __atomic_store_n(&gCam.pollRunning, 0u, __ATOMIC_RELEASE);\n"
        "    thread_terminate(current_thread());\n"
        "}\n"
        "\n"
        "void startCamPoller(uint32_t idx)\n"
        "{\n"
        "    __atomic_store_n(&gCam.pollActiveIdx, idx, __ATOMIC_RELEASE);\n"
        "    __atomic_store_n(&gCam.pollStopReq, 0u, __ATOMIC_RELEASE);\n"
        "    if (__atomic_exchange_n(&gCam.pollRunning, 1u, __ATOMIC_ACQ_REL) == 0u) {\n"
        "        thread_t thr = nullptr;\n"
        "        if (kernel_thread_start(cameraPollThread, nullptr, &thr) == KERN_SUCCESS) {\n"
        "            thread_deallocate(thr);\n"
        "        } else {\n"
        "            __atomic_store_n(&gCam.pollRunning, 0u, __ATOMIC_RELEASE);\n"
        "        }\n"
        "    }\n"
        "}\n"
        "\n"
        "void stopCamPoller()\n"
        "{\n"
        "    __atomic_store_n(&gCam.pollStopReq, 1u, __ATOMIC_RELEASE);\n"
        "    for (uint32_t w = 0u; w < 200u && __atomic_load_n(&gCam.pollRunning, __ATOMIC_ACQUIRE); ++w) {\n"
        "        IOSleep(1u);\n"
        "    }\n"
        "}",
    ),
    (
        "void csidLite0Isr(void *) { csidIrqDispatch(0u); }\n"
        "void csidLite1Isr(void *) { csidIrqDispatch(1u); }",
        "/* SM8475 Titan 680: GIC SPI unmask on CSID_LITE0/1 freezes XNU ArmCpu::interrupt().\n"
        " * Streaming-only 3 ms kernel poller (cameraPollThread) delivers full 30 fps with 0% idle CPU. */",
    ),
    (
        "    if (&armcpu_spi_attach) {\n"
        "        uint64_t flags = 0u;\n"
        "        if (armcpu_spi_attach(32u + SM8550_CAM_SPI_CSID_LITE0, true, csidLite0Isr, nullptr,\n"
        "                              &gCam.irqIntid[0], &flags) == 0) {\n"
        "            gCam.irqAttached[0] = true;\n"
        "        }\n"
        "        if (armcpu_spi_attach(32u + SM8550_CAM_SPI_CSID_LITE1, true, csidLite1Isr, nullptr,\n"
        "                              &gCam.irqIntid[1], &flags) == 0) {\n"
        "            gCam.irqAttached[1] = true;\n"
        "        }\n"
        "    }",
        "    /* Do NOT attach GIC SPI for CSID_LITE0/1 on SM8475 (bisected: unmasking SPI 359/468 freezes SoC).\n"
        "     * CSID_TOP/BUF_DONE status latches cleanly for cameraPollThread (verified 32 fps, 0 freezes). */\n"
        "    gCam.irqAttached[0] = false;\n"
        "    gCam.irqAttached[1] = false;",
    ),
    (
        "extern \"C\" int qcom_camera_probe(void)\n"
        "{\n"
        "    if (gCam.initialized) return 0;\n"
        "    gCam.lock = IOLockAlloc();",
        "extern \"C\" int qcom_camera_prepare_smmu_only(void)\n"
        "{\n"
        "    if (gCam.initialized || gCam.lazyMode) return 0;\n"
        "    MmioRegion smmu{};\n"
        "    if (!mapRegion(smmu, SM8550_CAM_PA_APPS_SMMU, SM8550_CAM_SZ_APPS_SMMU)) {\n"
        "        return -2;\n"
        "    }\n"
        "    gCam.reg[QCOM_CAM_REG_APPS_SMMU] = smmu;\n"
        "    const QcomCamOps ops = {\n"
        "        &gCam, mmioRd32, mmioWr32, opsUdelay, opsMsleep,\n"
        "        nullptr, nullptr, opsSmmuLock, opsSmmuUnlock,\n"
        "    };\n"
        "    uint32_t cb = 0xFFFFFFFFu;\n"
        "    const int rc = qcom_cam_smmu_ensure_bypass_range(&ops, 0ULL, 0ULL, &cb);\n"
        "    unmapRegion(gCam.reg[QCOM_CAM_REG_APPS_SMMU]);\n"
        "    if (rc != 0) {\n"
        "        IOLog(\"[YUDI-CAM] lazy SMMU pre-arm failed rc=%d\\n\", rc);\n"
        "        return rc;\n"
        "    }\n"
        "    gCam.lazySmmuCb = cb;\n"
        "    gCam.lazyMode = true;\n"
        "    native_camera_stats[0] = 3; /* lazy-armed (0 mW hardware off until first capture) */\n"
        "    native_camera_stats[14] = static_cast<int32_t>(cb);\n"
        "    IOLog(\"[YUDI-CAM] lazy armed: apps-smmu cb=%u (0 mW until first capture)\\n\", cb);\n"
        "    return 0;\n"
        "}\n"
        "\n"
        "extern \"C\" int qcom_camera_probe(void)\n"
        "{\n"
        "    if (gCam.initialized) return 0;\n"
        "    if (__atomic_exchange_n(&gCam.probeInProgress, 1u, __ATOMIC_ACQ_REL) != 0u) {\n"
        "        for (unsigned w = 0u; w < 200u && __atomic_load_n(&gCam.probeInProgress, __ATOMIC_ACQUIRE); ++w) {\n"
        "            IOSleep(10u);\n"
        "        }\n"
        "        return gCam.initialized ? 0 : -11;\n"
        "    }\n"
        "    gCam.lock = IOLockAlloc();",
    ),
    (
        "        native_camera_stats[0] = -1;\n"
        "        return -1;\n"
        "    }\n"
        "    if (!mapAllHardware()) {\n"
        "        unmapAllHardware();\n"
        "        IOLockFree(gCam.lock);\n"
        "        gCam.lock = nullptr;\n"
        "        native_camera_stats[0] = -2;\n"
        "        return -2;\n"
        "    }\n"
        "\n"
        "    uint8_t *dbCopy = static_cast<uint8_t *>(IOMallocData(SM8550_CAM_SZ_CMD_DB));\n"
        "    if (!dbCopy) {\n"
        "        unmapAllHardware();\n"
        "        IOLockFree(gCam.lock);\n"
        "        gCam.lock = nullptr;\n"
        "        native_camera_stats[0] = -3;\n"
        "        return -3;\n"
        "    }",
        "        native_camera_stats[0] = -1;\n"
        "        __atomic_store_n(&gCam.probeInProgress, 0u, __ATOMIC_RELEASE);\n"
        "        return -1;\n"
        "    }\n"
        "    if (!mapAllHardware()) {\n"
        "        unmapAllHardware();\n"
        "        IOLockFree(gCam.lock);\n"
        "        gCam.lock = nullptr;\n"
        "        native_camera_stats[0] = -2;\n"
        "        __atomic_store_n(&gCam.probeInProgress, 0u, __ATOMIC_RELEASE);\n"
        "        return -2;\n"
        "    }\n"
        "\n"
        "    uint8_t *dbCopy = static_cast<uint8_t *>(IOMallocData(SM8550_CAM_SZ_CMD_DB));\n"
        "    if (!dbCopy) {\n"
        "        unmapAllHardware();\n"
        "        IOLockFree(gCam.lock);\n"
        "        gCam.lock = nullptr;\n"
        "        native_camera_stats[0] = -3;\n"
        "        __atomic_store_n(&gCam.probeInProgress, 0u, __ATOMIC_RELEASE);\n"
        "        return -3;\n"
        "    }",
    ),
    (
        "        IOLockFree(gCam.lock);\n"
        "        gCam.lock = nullptr;\n"
        "        return rc;\n"
        "    }",
        "        IOLockFree(gCam.lock);\n"
        "        gCam.lock = nullptr;\n"
        "        __atomic_store_n(&gCam.probeInProgress, 0u, __ATOMIC_RELEASE);\n"
        "        return rc;\n"
        "    }",
    ),
    (
        "extern \"C\" int qcom_camera_start(uint32_t idx)\n"
        "{\n"
        "    if (!gCam.initialized || idx >= QCOM_CAM_ACTIVE_STREAMS) return -1;",
        "extern \"C\" int qcom_camera_start(uint32_t idx)\n"
        "{\n"
        "    if (idx >= QCOM_CAM_ACTIVE_STREAMS) return -1;\n"
        "    if (!gCam.initialized && gCam.lazyMode) {\n"
        "        IOLog(\"[YUDI-CAM] lazy bringup triggered by start(%u)\\n\", idx);\n"
        "        const int prc = qcom_camera_probe();\n"
        "        if (prc != 0) return prc;\n"
        "    }\n"
        "    if (!gCam.initialized) return -1;",
    ),
    (
        "    out->rear_probed     = gCam.pipe.streams[0].probed;\n"
        "    out->rear_chip_id    = gCam.pipe.streams[0].chip_id;\n"
        "    out->rear_probe_err  = gCam.pipe.streams[0].probe_err;\n"
        "    out->front_probed    = gCam.pipe.streams[1].probed;",
        "    if (!gCam.initialized && gCam.lazyMode) {\n"
        "        /* SMMU is armed, sensors have not been read. Never report a fake probe. */\n"
        "        out->smmu_cb      = gCam.lazySmmuCb;\n"
        "        out->rear_probed  = 0u;\n"
        "        out->front_probed = 0u;\n"
        "        return;\n"
        "    }\n"
        "    out->rear_probed     = gCam.pipe.streams[0].probed;\n"
        "    out->rear_chip_id    = gCam.pipe.streams[0].chip_id;\n"
        "    out->rear_probe_err  = gCam.pipe.streams[0].probe_err;\n"
        "    out->front_probed    = gCam.pipe.streams[1].probed;",
    ),
    (
        "    /* Park both sensors safely in low-power reset with MCLK2/MCLK4 gated until streaming starts */\n"
        "    qcom_cam_pipeline_idle(&gCam.pipe);\n"
        "    gCam.initialized = true;\n"
        "    native_camera_stats[0] = 2;\n"
        "    syncStats();\n"
        "    return 0;",
        "    /* Park both sensors safely in low-power reset with MCLK1/2/5 gated until streaming starts */\n"
        "    qcom_cam_pipeline_idle(&gCam.pipe);\n"
        "    if (gCam.lazySmmuCb != 0xFFFFFFFFu && gCam.pipe.smmu_cb == 0xFFFFFFFFu) {\n"
        "        gCam.pipe.smmu_cb = gCam.lazySmmuCb;\n"
        "        gCam.pipe.bringup.smmu_cb = gCam.lazySmmuCb;\n"
        "    }\n"
        "    gCam.initialized = true;\n"
        "    __atomic_store_n(&gCam.probeInProgress, 0u, __ATOMIC_RELEASE);\n"
        "    native_camera_stats[0] = 2;\n"
        "    syncStats();\n"
        "    IOLog(\"[YUDI-CAM] Titan 680 probed: rpmh=0x%x gdscr=0x%x pll0=0x%x cci0=0x%x \"\n"
        "          \"cbcr=(p3=0x%x p4=0x%x ife=0x%x csid=0x%x) \"\n"
        "          \"front=%u(id=0x%x err=0x%x) rear=%u(id=0x%x err=0x%x) depth=%u(id=0x%x) mode=poll3ms\\n\",\n"
        "          gCam.pipe.bringup.rpmh_mask, gCam.pipe.bringup.titan_gdscr, gCam.pipe.bringup.pll0_mode,\n"
        "          gCam.pipe.cci0_ver, gCam.pipe.bringup.csiphy3_cbcr, gCam.pipe.bringup.csiphy4_cbcr,\n"
        "          gCam.pipe.bringup.ife_lite_cbcr, gCam.pipe.bringup.csid_cbcr,\n"
        "          gCam.pipe.streams[1].probed, gCam.pipe.streams[1].chip_id,\n"
        "          gCam.pipe.streams[1].probe_err, gCam.pipe.streams[0].probed, gCam.pipe.streams[0].chip_id,\n"
        "          gCam.pipe.streams[0].probe_err, gCam.pipe.depth_probed, gCam.pipe.depth_chip_id);\n"
        "    return 0;",
    ),
    (
        "extern \"C\" int qcom_camera_copy_yuy2(uint32_t idx, uint8_t *yuy2_dst, uint32_t dst_w, uint32_t dst_h)\n"
        "{\n"
        "    if (!gCam.initialized || idx >= QCOM_CAM_ACTIVE_STREAMS || !yuy2_dst) return -1;\n"
        "    IOLockLock(gCam.lock);\n"
        "    const QcomCamStreamState &s = gCam.pipe.streams[idx];\n"
        "    if (s.hw_frames == 0u || !s.dma_va[s.ready_buf & 1u]) {\n"
        "        IOLockUnlock(gCam.lock);\n"
        "        return -2;\n"
        "    }\n"
        "    dcacheInval(s.dma_va[s.ready_buf & 1u], frameInvalBytes(s));\n"
        "    const int rc = qcom_cam_pipeline_copy_yuy2(&gCam.pipe, idx, yuy2_dst, dst_w, dst_h);\n"
        "    IOLockUnlock(gCam.lock);\n"
        "    return rc;\n"
        "}",
        "extern \"C\" int qcom_camera_copy_yuy2(uint32_t idx, uint8_t *yuy2_dst, uint32_t dst_w, uint32_t dst_h)\n"
        "{\n"
        "    if (!gCam.initialized || idx >= QCOM_CAM_ACTIVE_STREAMS || !yuy2_dst) return -1;\n"
        "    /* Snapshot ready DMA buffer under gCam.lock, then invalidate + debayer lock-free for 30 fps! */\n"
        "    IOLockLock(gCam.lock);\n"
        "    const QcomCamStreamState &s = gCam.pipe.streams[idx];\n"
        "    const QcomCamSensorDesc *d = qcom_cam_sensor_desc(s.sensor_id);\n"
        "    const uint8_t *raw = (s.hw_frames > 0u) ? s.dma_va[s.ready_buf & 1u] : nullptr;\n"
        "    const size_t invalLen = raw ? frameInvalBytes(s) : 0u;\n"
        "    const bool ok = (raw != nullptr && d != nullptr && s.dma_bytes >= d->raw_bytes);\n"
        "    IOLockUnlock(gCam.lock);\n"
        "    if (!ok) return -2;\n"
        "\n"
        "    dcacheInval(raw, invalLen);\n"
        "    const int rc = qcom_cam_debayer_raw10_to_yuy2(raw, d->raw_width, d->raw_height,\n"
        "                                                  d->raw_stride, d->bayer_fmt,\n"
        "                                                  yuy2_dst, dst_w, dst_h);\n"
        "    if (rc == 0) {\n"
        "        const uint32_t fc = ++gCam.aeFrameCount[idx];\n"
        "        if ((fc == 8u || fc == 40u) && !gCam.ispDiagLogged[idx]) {\n"
        "            if (fc == 40u) gCam.ispDiagLogged[idx] = true;\n"
        "            IOLog(\"[YUDI-CAM-ISP] cam=%u avg=(%u,%u,%u) gain=(%u,%u,%u) quad=(%u,%u,%u,%u) \"\n"
        "                  \"r0=(%u,%u,%u,%u) r1=(%u,%u,%u,%u) cdev=%u exp=%u again=%u\\n\",\n"
        "                  idx, yudi_cam_isp_stats.avg_r, yudi_cam_isp_stats.avg_g, yudi_cam_isp_stats.avg_b,\n"
        "                  yudi_cam_isp_stats.gain_r, yudi_cam_isp_stats.gain_g, yudi_cam_isp_stats.gain_b,\n"
        "                  yudi_cam_isp_stats.raw_quad[0], yudi_cam_isp_stats.raw_quad[1],\n"
        "                  yudi_cam_isp_stats.raw_quad[2], yudi_cam_isp_stats.raw_quad[3],\n"
        "                  yudi_cam_isp_stats.raw_row4[0], yudi_cam_isp_stats.raw_row4[1],\n"
        "                  yudi_cam_isp_stats.raw_row4[2], yudi_cam_isp_stats.raw_row4[3],\n"
        "                  yudi_cam_isp_stats.raw_row4[4], yudi_cam_isp_stats.raw_row4[5],\n"
        "                  yudi_cam_isp_stats.raw_row4[6], yudi_cam_isp_stats.raw_row4[7],\n"
        "                  yudi_cam_isp_stats.chroma_dev, gCam.aeExpLines[idx], gCam.aeGainReg[idx]);\n"
        "        }\n"
        "        /* Smooth closed-loop hardware AE every 8 frames (Front IMX596 & Rear S5KJN1): avg_g in [120..360] */\n"
        "        if ((fc & 7u) == 0u) {\n"
        "            const uint32_t avgG = yudi_cam_isp_stats.avg_g;\n"
        "            const uint32_t maxExp = (idx == 1u) ? 6260u : 2200u;\n"
        "            const uint32_t minExp = (idx == 1u) ? 160u  : 80u;\n"
        "            const uint16_t maxAg  = (idx == 1u) ? 960u  : 512u;\n"
        "            const uint16_t minAg  = (idx == 1u) ? 0u    : 32u;\n"
        "            const uint16_t stepAg = (idx == 1u) ? 48u   : 32u;\n"
        "            uint32_t exp = gCam.aeExpLines[idx];\n"
        "            uint16_t ag  = gCam.aeGainReg[idx];\n"
        "            bool changed = false;\n"
        "            if (avgG < 120u) {\n"
        "                if (exp < maxExp) { exp = (exp * 5u) / 4u; if (exp > maxExp) exp = maxExp; changed = true; }\n"
        "                else if (ag < maxAg) { ag = static_cast<uint16_t>(ag + stepAg); if (ag > maxAg) ag = maxAg; changed = true; }\n"
        "            } else if (avgG > 360u) {\n"
        "                if (ag > minAg) { ag = (ag > minAg + stepAg) ? static_cast<uint16_t>(ag - stepAg) : minAg; changed = true; }\n"
        "                else if (exp > minExp) { exp = (exp * 4u) / 5u; if (exp < minExp) exp = minExp; changed = true; }\n"
        "            }\n"
        "            if (changed) {\n"
        "                gCam.aeExpLines[idx] = exp;\n"
        "                gCam.aeGainReg[idx]  = ag;\n"
        "                IOLockLock(gCam.lock);\n"
        "                if (gCam.pipe.streams[idx].streaming) {\n"
        "                    (void)qcom_cam_sensor_set_exposure(&gCam.pipe.ops, d->id, exp);\n"
        "                    (void)qcom_cam_sensor_set_gain(&gCam.pipe.ops, d->id, ag);\n"
        "                }\n"
        "                IOLockUnlock(gCam.lock);\n"
        "            }\n"
        "        }\n"
        "    }\n"
        "    return rc;\n"
        "}",
    ),
    (
        "    if (last_seq && cur == prev && timeout_ms > 0u) {\n"
        "        event_t ev = reinterpret_cast<event_t>(const_cast<uint32_t *>(&gCam.frameSeq[idx]));\n"
        "        (void)assert_wait_timeout(ev, THREAD_UNINT, timeout_ms, 1000000u);\n"
        "        cur = __atomic_load_n(&gCam.frameSeq[idx], __ATOMIC_ACQUIRE);\n"
        "        if (cur != prev) {\n"
        "            (void)thread_wakeup_thread(ev, current_thread());\n"
        "        }\n"
        "        (void)thread_block(THREAD_CONTINUE_NULL);\n"
        "        cur = __atomic_load_n(&gCam.frameSeq[idx], __ATOMIC_ACQUIRE);\n"
        "    }",
        "    if (last_seq && cur == prev && timeout_ms > 0u) {\n"
        "        if (gCam.irqAttached[idx] || __atomic_load_n(&gCam.pollRunning, __ATOMIC_ACQUIRE)) {\n"
        "            /* Streaming poller (3 ms) or GIC SPI wakes us directly on BUF_DONE. */\n"
        "            event_t ev = reinterpret_cast<event_t>(const_cast<uint32_t *>(&gCam.frameSeq[idx]));\n"
        "            (void)assert_wait_timeout(ev, THREAD_UNINT, timeout_ms, 1000000u);\n"
        "            cur = __atomic_load_n(&gCam.frameSeq[idx], __ATOMIC_ACQUIRE);\n"
        "            if (cur != prev) {\n"
        "                (void)thread_wakeup_thread(ev, current_thread());\n"
        "            }\n"
        "            (void)thread_block(THREAD_CONTINUE_NULL);\n"
        "            cur = __atomic_load_n(&gCam.frameSeq[idx], __ATOMIC_ACQUIRE);\n"
        "            if (cur == prev) {\n"
        "                csidIrqDispatch(idx);\n"
        "                cur = __atomic_load_n(&gCam.frameSeq[idx], __ATOMIC_ACQUIRE);\n"
        "            }\n"
        "        } else {\n"
        "            /* Fallback poll only when GIC SPI failed to attach */\n"
        "            for (uint32_t waited = 0u; waited < timeout_ms; waited += 4u) {\n"
        "                csidIrqDispatch(idx);\n"
        "                cur = __atomic_load_n(&gCam.frameSeq[idx], __ATOMIC_ACQUIRE);\n"
        "                if (cur != prev) break;\n"
        "                IOSleep(4u);\n"
        "            }\n"
        "        }\n"
        "    }",
    ),
]


UVC_PROTO_H_REPLS: list[tuple[str, str]] = [
    (
        "constexpr uint16_t kUsbProductFront  = 0x8550u;\n"
        "constexpr uint16_t kUsbProductRear   = 0x8551u;",
        "constexpr uint16_t kUsbProductFront  = 0x8475u;\n"
        "constexpr uint16_t kUsbProductRear   = 0x8476u;",
    ),
    (
        "    else if (idx == 2) s = (camIdx == kCamRear) ? \"Xiaomi Pad 6S Pro Rear Camera\"\n"
        "                                                : \"Xiaomi Pad 6S Pro Front Camera\";\n"
        "    else if (idx == 3) s = (camIdx == kCamRear) ? \"SHENG-S5KJN1-REAR\"\n"
        "                                                : \"SHENG-OV32D40-FRONT\";",
        "    else if (idx == 2) s = (camIdx == kCamRear) ? \"Xiaomi Pad 6 Max 14 Rear Camera\"\n"
        "                                                : \"Xiaomi Pad 6 Max 14 Front Camera\";\n"
        "    else if (idx == 3) s = (camIdx == kCamRear) ? \"YUDI-S5KJN1-REAR\"\n"
        "                                                : \"YUDI-IMX596-FRONT\";",
    ),
]


def patch_camera_tree(cam_dst: Path, pkg_dst: Path, kits_dir: Path) -> None:
    """Apply SM8475 Titan 680 + yudi IMX596/S5KJN1 + 16K + EL1 SMMU + 10-bit Color ISP patches."""
    shutil.copy2(kits_dir / "YudiCamSensorTables.h", cam_dst / "src" / "YudiCamSensorTables.h")
    shutil.copy2(kits_dir / "YudiCamIsp.c", cam_dst / "src" / "QcomCamIsp.c")
    for rel, repls in (
        ("include/QcomCamHw.h", CAM_HW_H_REPLS),
        ("src/QcomCamHw.c", CAM_HW_C_REPLS),
        ("src/QcomCamCsiphy.c", CAM_CSIPHY_C_REPLS),
        ("src/QcomCamCsid.c", CAM_CSID_C_REPLS),
        ("include/QcomCamVfe.h", CAM_VFE_H_REPLS),
        ("src/QcomCamVfe.c", CAM_VFE_C_REPLS),
        ("include/QcomCamSensor.h", CAM_SENSOR_H_REPLS),
        ("src/QcomCamSensor.c", CAM_SENSOR_C_REPLS),
        ("src/QcomCamPipeline.c", CAM_PIPELINE_C_REPLS),
        ("kernel/QcomCameraDarwin.h", CAM_DARWIN_H_REPLS),
        ("kernel/QcomCameraDarwin.cpp", CAM_DARWIN_CPP_REPLS),
    ):
        p = cam_dst / rel
        p.write_text(apply_replacements(p.read_text(), repls, f"QcomCamera/{rel}"))

    uvc_proto = pkg_dst / "ShengUvcProto.h"
    uvc_proto.write_text(apply_replacements(uvc_proto.read_text(), UVC_PROTO_H_REPLS, "ShengUvcProto.h"))


def build_camera(
    *,
    out_root: Path,
    root_dir: Path,
    device_dir: Path,
    kits_dir: Path,
    cam_src_dir: Path,
    abi_sha256: str,
    triple: str,
    sdk: str,
    llvm_dir: Path,
    slide: int,
    py_exe: str,
    run_fn,
    require_fn,
    compile_cpp_fn,
    object_symbols_fn,
    object_vtable_fn,
    discriminator_fn,
) -> list[Path]:
    """Compile SM8475 Titan 680 QcomCamera + Virtual UVC 1.1 objects for libNativeLegacyDisplay.late.a."""
    if not (cam_src_dir / "include/QcomCamPipeline.h").is_file():
        print(f"Camera: skipping ({cam_src_dir} not present)")
        return []

    cam_out = out_root / "yudi-camera"
    if cam_out.exists():
        shutil.rmtree(cam_out)
    cam_work = cam_out / "QcomCamera"
    shutil.copytree(cam_src_dir, cam_work)

    uvc_dev = cam_out / "uvc-device"
    (uvc_dev / "package").mkdir(parents=True, exist_ok=True)
    (uvc_dev / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(kits_dir / "ShengVirtualUvc.cpp", uvc_dev / "package" / "ShengVirtualUvc.cpp")
    shutil.copy2(kits_dir / "ShengUvcProto.h", uvc_dev / "package" / "ShengUvcProto.h")
    shutil.copy2(kits_dir / "YudiCamTopology.h", uvc_dev / "package" / "YudiCamTopology.h")
    shutil.copy2(device_dir / "scripts" / "usb-uvc-26C5035r.json", uvc_dev / "scripts" / "usb-uvc-26C5035r.json")

    patch_camera_tree(cam_work, uvc_dev / "package", kits_dir)

    objs: list[Path] = []
    c_out = run_fn(
        [py_exe, device_dir / "scripts" / "build-qcom-camera.py", cam_work, cam_out / "c", "--tree", root_dir],
        text=True,
    )
    for line in c_out.splitlines():
        if line.startswith("OBJ "):
            objs.append(Path(line.split(" ", 1)[1]))

    cam_flags = (
        "-I", str(cam_work / "include"),
        "-I", str(cam_work / "kernel"),
        "-I", str(kits_dir),
        "-DXNU_TARGET_OS_OSX=1",
        "-mgeneral-regs-only",
        "-Oz",
    )
    cam_probe_src = (kits_dir / "YudiCameraProbe.cpp") if (kits_dir / "YudiCameraProbe.cpp").is_file() else (kits_dir / "CameraProbe.cpp")
    compile_cpp_fn(cam_work / "kernel" / "QcomCameraDarwin.cpp", cam_out / "QcomCameraDarwin.o", cam_flags)
    compile_cpp_fn(cam_probe_src, cam_out / "CameraProbe.o", cam_flags)
    objs.extend([cam_out / "QcomCameraDarwin.o", cam_out / "CameraProbe.o"])

    uvc_script = device_dir / "scripts" / "build-sheng-uvc.py"
    require_fn(uvc_script.is_file(), f"Missing {uvc_script}")
    uvc_spec = importlib.util.spec_from_file_location("build_sheng_uvc", uvc_script)
    uvc_mod = importlib.util.module_from_spec(uvc_spec)
    assert uvc_spec.loader is not None
    uvc_spec.loader.exec_module(uvc_mod)

    def compile_uvc_cpp(src, dst, extra):
        compile_cpp_fn(src, dst, tuple(extra) + ("-DXNU_TARGET_OS_OSX=1", "-mgeneral-regs-only"))

    uvc_objs = uvc_mod.build_virtual_uvc(
        uvc_dev, root_dir, cam_work, abi_sha256, compile_uvc_cpp,
        triple, sdk, llvm_dir, slide, object_symbols_fn, object_vtable_fn, discriminator_fn, require_fn,
    )
    objs.extend(uvc_objs)
    print("Camera: compiled SM8475 Titan 680 CAMSS (Front IMX596 + Rear S5KJN1) + Virtual UVC 1.1")
    return objs
