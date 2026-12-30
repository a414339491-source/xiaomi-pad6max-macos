/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * YudiCamTopology.h - Xiaomi Pad 6 Max 14 (yudi, SM8475 / CapeP) camera topology.
 *
 * Values are taken from the stock yudi DTB (sm8450-mainline/fdt yudi.dts),
 * Linux camcc-sm8450.c (SM8475 shares the SM8450 CAMCC map), and the public
 * sensor list for 2307BRPDCC: rear S5KJN1, rear depth SC202CS, front IMX596.
 *
 * Host tests include this header directly. The kernel camera path must match
 * these constants; mismatches fail closed instead of inventing a sensor.
 */
#ifndef YUDI_CAM_TOPOLOGY_H
#define YUDI_CAM_TOPOLOGY_H

#include <stdint.h>

#define YUDI_CAM_PA_CAMCC            0x0ADE0000ULL
#define YUDI_CAM_PA_TITAN_TOP_GDSCR  0x0ADF31DCULL /* CAMCC + 0x131DC */
#define YUDI_CAM_OFF_TITAN_TOP_GDSCR 0x000131DCU

#define YUDI_CAM_PA_CCI0             0x0AC15000ULL
#define YUDI_CAM_PA_CCI1             0x0AC16000ULL
#define YUDI_CAM_SZ_CCI              0x00001000U
#define YUDI_CAM_SPI_CCI0            460U /* DTS 0x1cc */
#define YUDI_CAM_SPI_CCI1            271U /* DTS 0x10f */

#define YUDI_CAM_PA_CSIPHY1          0x0ACE6000ULL /* depth SC202CS */
#define YUDI_CAM_PA_CSIPHY2          0x0ACE8000ULL /* front IMX596 */
#define YUDI_CAM_PA_CSIPHY3          0x0ACEA000ULL /* rear S5KJN1 */
#define YUDI_CAM_SZ_CSIPHY           0x00002000U
#define YUDI_CAM_SPI_CSIPHY1         478U /* DTS 0x1de */
#define YUDI_CAM_SPI_CSIPHY2         479U /* DTS 0x1df */
#define YUDI_CAM_SPI_CSIPHY3         448U /* DTS 0x1c0 */

#define YUDI_CAM_PA_CSID_LITE0       0x0ACC6000ULL
#define YUDI_CAM_PA_VFE_LITE0        0x0ACC7000ULL /* CSID lite0 + 0x1000 */
#define YUDI_CAM_PA_CSID_LITE1       0x0ACCA000ULL
#define YUDI_CAM_PA_VFE_LITE1        0x0ACCB000ULL /* CSID lite1 + 0x1000 */
#define YUDI_CAM_SZ_CSID_LITE        0x00000A00U
#define YUDI_CAM_SZ_IFE_LITE_WINDOW  0x00002800U /* vendor ife-lite window */
#define YUDI_CAM_SPI_CSID_LITE0      468U /* DTS 0x1d4 */
#define YUDI_CAM_SPI_VFE_LITE0       469U /* DTS 0x1d5 */
#define YUDI_CAM_SPI_CSID_LITE1      359U /* DTS 0x167 */
#define YUDI_CAM_SPI_VFE_LITE1       360U /* DTS 0x168 */

#define YUDI_CAM_PA_APPS_SMMU        0x15000000ULL
#define YUDI_CAM_MCLK_HZ             19200000U /* DTS clock-rates 0x124f800 */

#define YUDI_CAM_GPIO_MCLK1          101U /* depth SC202CS */
#define YUDI_CAM_GPIO_MCLK2          102U /* rear S5KJN1 */
#define YUDI_CAM_GPIO_MCLK5          105U /* front IMX596 */
#define YUDI_CAM_GPIO_RST_REAR       126U
#define YUDI_CAM_GPIO_RST_FRONT      127U
#define YUDI_CAM_GPIO_RST_DEPTH      24U
#define YUDI_CAM_GPIO_REAR_AVDD      52U  /* camera_wide_avdd_ldo 2.80 V */
#define YUDI_CAM_GPIO_REAR_DVDD      85U  /* camera_wide_dvdd_ldo 1.05 V */
#define YUDI_CAM_GPIO_FRONT_AVDD     119U /* camera_front_avdd_ldo 2.90 V */
#define YUDI_CAM_GPIO_FRONT_DVDD     74U  /* camera_front_vdig_ldo 1.10 V */
#define YUDI_CAM_GPIO_DEPTH_AVDD     118U /* camera_deep_avdd 2.80 V */
#define YUDI_CAM_GPIO_CCI0_M0_SDA    110U
#define YUDI_CAM_GPIO_CCI0_M0_SCL    111U
#define YUDI_CAM_GPIO_CCI0_M1_SDA    112U
#define YUDI_CAM_GPIO_CCI0_M1_SCL    113U
#define YUDI_CAM_GPIO_CCI1_M0_SDA    114U
#define YUDI_CAM_GPIO_CCI1_M0_SCL    115U

#define YUDI_CAM_REAR_CCI            0U
#define YUDI_CAM_REAR_CCI_MASTER     1U
#define YUDI_CAM_REAR_CSIPHY         3U
#define YUDI_CAM_REAR_I2C_ADDR7      0x10U
#define YUDI_CAM_REAR_CHIP_ID        0x38E1U
#define YUDI_CAM_REAR_VDIG_MV        1050U
#define YUDI_CAM_REAR_VANA_MV        2800U

#define YUDI_CAM_FRONT_CCI           0U
#define YUDI_CAM_FRONT_CCI_MASTER    0U
#define YUDI_CAM_FRONT_CSIPHY        2U
#define YUDI_CAM_FRONT_I2C_ADDR7     0x10U
#define YUDI_CAM_FRONT_CHIP_ID       0x0596U
#define YUDI_CAM_FRONT_VDIG_MV       1100U
#define YUDI_CAM_FRONT_VANA_MV       2900U

#define YUDI_CAM_DEPTH_CCI           1U
#define YUDI_CAM_DEPTH_CCI_MASTER    0U
#define YUDI_CAM_DEPTH_CSIPHY        1U
#define YUDI_CAM_DEPTH_VANA_MV       2800U

#define YUDI_CAM_VIO_MV              1800U
#define YUDI_CAM_VAF_MV              2840U
#define YUDI_CAM_CSIPHY_0P9_MV       880U
#define YUDI_CAM_CSIPHY_1P2_MV       1200U

/* UVC / grab path: 0 = deliver the captured frame, negative = fail closed. */
static inline int yudi_cam_frame_status(int grab_rc)
{
    return (grab_rc >= 0) ? 0 : -1;
}

static inline int yudi_cam_sensor_id_ok(uint32_t got, uint32_t expected)
{
    return (got == expected) ? 0 : -1;
}

#endif /* YUDI_CAM_TOPOLOGY_H */
