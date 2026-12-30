#!/usr/bin/env python3
"""Host tests for yudi SM8475 camera topology, fail-closed probe, and frame path."""
from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOPOLOGY_H = REPO / "package" / "YudiCamTopology.h"
PROBE_CPP = REPO / "package" / "YudiCameraProbe.cpp"
UVC_CPP = REPO / "package" / "ShengVirtualUvc.cpp"
UVC_PROTO = REPO / "package" / "ShengUvcProto.h"
CAM_PY = REPO / "scripts" / "yudi_patches" / "camera.py"
SENSOR_H = REPO / "package" / "YudiCamSensorTables.h"
ISP_C = REPO / "package" / "YudiCamIsp.c"
BOARD_DTS = REPO / "configs" / "yudi-macos-26C5035r.dts"


def _header_defines(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, value in re.findall(r"#define\s+(YUDI_CAM_[A-Z0-9_]+)\s+(\S+)", text):
        out[name] = value.rstrip("ULul")
    return out


class TestYudiCameraTopology(unittest.TestCase):
    def test_topology_header_matches_stock_yudi_dts(self) -> None:
        defs = _header_defines(TOPOLOGY_H.read_text(encoding="utf-8"))
        expected = {
            "YUDI_CAM_PA_CAMCC": "0x0ADE0000",
            "YUDI_CAM_PA_TITAN_TOP_GDSCR": "0x0ADF31DC",
            "YUDI_CAM_OFF_TITAN_TOP_GDSCR": "0x000131DC",
            "YUDI_CAM_PA_CCI0": "0x0AC15000",
            "YUDI_CAM_PA_CCI1": "0x0AC16000",
            "YUDI_CAM_SPI_CCI0": "460",
            "YUDI_CAM_SPI_CCI1": "271",
            "YUDI_CAM_PA_CSIPHY1": "0x0ACE6000",
            "YUDI_CAM_PA_CSIPHY2": "0x0ACE8000",
            "YUDI_CAM_PA_CSIPHY3": "0x0ACEA000",
            "YUDI_CAM_SPI_CSIPHY1": "478",
            "YUDI_CAM_SPI_CSIPHY2": "479",
            "YUDI_CAM_SPI_CSIPHY3": "448",
            "YUDI_CAM_PA_CSID_LITE0": "0x0ACC6000",
            "YUDI_CAM_PA_VFE_LITE0": "0x0ACC7000",
            "YUDI_CAM_PA_CSID_LITE1": "0x0ACCA000",
            "YUDI_CAM_PA_VFE_LITE1": "0x0ACCB000",
            "YUDI_CAM_SPI_CSID_LITE1": "359",
            "YUDI_CAM_SPI_VFE_LITE1": "360",
            "YUDI_CAM_MCLK_HZ": "19200000",
            "YUDI_CAM_GPIO_MCLK2": "102",
            "YUDI_CAM_GPIO_MCLK5": "105",
            "YUDI_CAM_GPIO_RST_REAR": "126",
            "YUDI_CAM_GPIO_RST_FRONT": "127",
            "YUDI_CAM_GPIO_RST_DEPTH": "24",
            "YUDI_CAM_GPIO_REAR_AVDD": "52",
            "YUDI_CAM_GPIO_REAR_DVDD": "85",
            "YUDI_CAM_GPIO_FRONT_AVDD": "119",
            "YUDI_CAM_GPIO_FRONT_DVDD": "74",
            "YUDI_CAM_GPIO_DEPTH_AVDD": "118",
            "YUDI_CAM_FRONT_CHIP_ID": "0x0596",
            "YUDI_CAM_REAR_CHIP_ID": "0x38E1",
            "YUDI_CAM_FRONT_CSIPHY": "2",
            "YUDI_CAM_REAR_CSIPHY": "3",
            "YUDI_CAM_DEPTH_CSIPHY": "1",
            "YUDI_CAM_FRONT_CCI_MASTER": "0",
            "YUDI_CAM_REAR_CCI_MASTER": "1",
        }
        for key, value in expected.items():
            self.assertEqual(defs.get(key), value, key)

        self.assertEqual(int(defs["YUDI_CAM_PA_CSID_LITE0"], 16) + 0x1000,
                         int(defs["YUDI_CAM_PA_VFE_LITE0"], 16))
        self.assertEqual(int(defs["YUDI_CAM_PA_CSID_LITE1"], 16) + 0x1000,
                         int(defs["YUDI_CAM_PA_VFE_LITE1"], 16))
        self.assertEqual(int(defs["YUDI_CAM_PA_CAMCC"], 16) + int(defs["YUDI_CAM_OFF_TITAN_TOP_GDSCR"], 16),
                         int(defs["YUDI_CAM_PA_TITAN_TOP_GDSCR"], 16))

    def test_board_dts_records_verified_camera_nodes(self) -> None:
        dts = BOARD_DTS.read_text(encoding="utf-8")
        for token in (
            "camcc@ade0000",
            "cci@ac15000",
            "cci@ac16000",
            "csiphy@ace6000",
            "csiphy@ace8000",
            "csiphy@acea000",
            "csid-lite@acc6000",
            "ife-lite@acc7000",
            "csid-lite@acca000",
            "ife-lite@accb000",
            "interrupts = <0 479 1>",
            "interrupts = <0 448 1>",
            "interrupts = <0 359 1>",
        ):
            self.assertIn(token, dts)

    def test_patch_tables_use_yudi_not_sheng_addresses(self) -> None:
        cam = CAM_PY.read_text(encoding="utf-8")
        self.assertIn('shutil.copy2(kits_dir / "YudiCamTopology.h"', cam)
        self.assertIn("0x0ACE8000ULL /* SM8475 CSIPHY2 (Front IMX596) */", cam)
        self.assertIn("#define SM8550_CAM_SPI_CSIPHY4       479U /* SM8475 CSIPHY2 */", cam)
        self.assertIn("#define CAMCC_TITAN_TOP_GDSCR        0x131DCU", cam)
        self.assertIn("#define CAMCC_MCLK4_RCGR             0x1508CU /* SM8475 MCLK5 (Front IMX596) */", cam)
        self.assertIn("#define CAMCC_CSIPHY4_CBCR           0x15140U /* SM8475 CSIPHY2_CBCR */", cam)
        self.assertIn("YUDI_CAM_GPIO_CCI0_0_SDA     110U", cam)
        self.assertIn("0x0596U", cam)
        self.assertIn("0x38E1U", cam)
        self.assertNotIn("out->rear_probed  = 1u;", cam)
        self.assertNotIn("out->front_probed = 1u;", cam)
        self.assertIn("out->rear_probed  = 0u;", cam)
        self.assertIn("out->front_probed = 0u;", cam)
        self.assertNotIn("0x0ACEC000ULL /* SM8475", cam)

    def test_sensor_tables_keep_imx596_and_s5kjn1_ids(self) -> None:
        tables = SENSOR_H.read_text(encoding="utf-8")
        self.assertIn("kImx596InitRegs[364]", tables)
        self.assertIn("kImx596Mode2592x1472Regs[75]", tables)
        self.assertIn("kS5kjn1InitRegs[36]", tables)
        self.assertIn("kS5kjn1Mode4080x2296Regs[277]", tables)
        self.assertIn("{ 0x034CU, 0x000AU, 1U }", tables)  # IMX596 2592
        self.assertIn("{ 0x034EU, 0x0005U, 1U }", tables)  # IMX596 1472
        self.assertIn("{ 0x034CU, 0x0FF0U, 2U }", tables)  # S5KJN1 4080
        self.assertIn("{ 0x034EU, 0x08F8U, 2U }", tables)  # S5KJN1 2296

    def test_probe_and_uvc_fail_closed(self) -> None:
        probe = PROBE_CPP.read_text(encoding="utf-8")
        self.assertIn("qcom_camera_probe()", probe)
        self.assertIn("sheng_uvc_start()", probe)
        self.assertIn("refusing UVC publish", probe)
        self.assertIn("YUDI_CAM_FRONT_CHIP_ID", probe)
        self.assertNotIn("publish Virtual UVC Front/Rear immediately", probe)

        uvc = UVC_CPP.read_text(encoding="utf-8")
        self.assertNotIn("fillNeutralBlackYuy2", uvc)
        self.assertIn("refusing synthetic frame", uvc)
        self.assertIn("kIOReturnUnderrun", uvc)
        self.assertIn("IMX596", uvc)
        self.assertIn("YUDI_CAM_FRONT_CHIP_ID", uvc)
        self.assertIn("YUDI_CAM_REAR_CHIP_ID", uvc)

        proto = UVC_PROTO.read_text(encoding="utf-8")
        self.assertIn("Sony IMX596", proto)
        self.assertIn("CSIPHY2", proto)

    def test_host_c_topology_and_frame_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "cam_topology_test.c"
            exe = Path(td) / "cam_topology_test"
            src.write_text(
                r'''
                #include <assert.h>
                #include "YudiCamTopology.h"
                int main(void) {
                    assert(YUDI_CAM_PA_CAMCC == 0x0ADE0000ULL);
                    assert(YUDI_CAM_PA_TITAN_TOP_GDSCR == YUDI_CAM_PA_CAMCC + YUDI_CAM_OFF_TITAN_TOP_GDSCR);
                    assert(YUDI_CAM_PA_VFE_LITE1 == YUDI_CAM_PA_CSID_LITE1 + 0x1000ULL);
                    assert(YUDI_CAM_FRONT_CSIPHY == 2U);
                    assert(YUDI_CAM_REAR_CSIPHY == 3U);
                    assert(YUDI_CAM_DEPTH_CSIPHY == 1U);
                    assert(YUDI_CAM_FRONT_CHIP_ID == 0x0596U);
                    assert(YUDI_CAM_REAR_CHIP_ID == 0x38E1U);
                    assert(yudi_cam_frame_status(0) == 0);
                    assert(yudi_cam_frame_status(1) == 0);
                    assert(yudi_cam_frame_status(-2) == -1);
                    assert(yudi_cam_sensor_id_ok(0x0596U, YUDI_CAM_FRONT_CHIP_ID) == 0);
                    assert(yudi_cam_sensor_id_ok(0x563244U, YUDI_CAM_FRONT_CHIP_ID) == -1);
                    return 0;
                }
                ''',
                encoding="utf-8",
            )
            subprocess.run(
                ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                 "-I", str(REPO / "package"), str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_host_c_isp_rejects_short_stride_and_emits_yuy2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            (tdp / "QcomCamIsp.h").write_text(
                "#ifndef QCOM_CAM_ISP_H\n#define QCOM_CAM_ISP_H\n"
                "#include <stddef.h>\n#include <stdint.h>\n"
                "#define QCOM_CAM_RO_DATA\n"
                "typedef enum { QCOM_CAM_BAYER_RGGB=0, QCOM_CAM_BAYER_GRBG=1, "
                "QCOM_CAM_BAYER_GBRG=2, QCOM_CAM_BAYER_BGGR=3 } QcomCamBayerFmt;\n"
                "int qcom_cam_debayer_raw10_to_yuy2(const uint8_t *raw, uint32_t rw, uint32_t rh, "
                "uint32_t rs, QcomCamBayerFmt fmt, uint8_t *dst, uint32_t dw, uint32_t dh);\n"
                "#endif\n",
                encoding="utf-8",
            )
            src = tdp / "isp_test.c"
            exe = tdp / "isp_test"
            src.write_text(
                r'''
                #include <assert.h>
                #include <stdint.h>
                #include <string.h>
                #include "QcomCamIsp.h"
                int main(void) {
                    uint8_t raw[4 * 5 * 4];
                    uint8_t yuy2[8 * 4 * 2];
                    memset(raw, 0x80, sizeof(raw));
                    memset(yuy2, 0, sizeof(yuy2));
                    assert(qcom_cam_debayer_raw10_to_yuy2(raw, 16, 4, 4, QCOM_CAM_BAYER_BGGR,
                                                          yuy2, 8, 4) == -2);
                    assert(qcom_cam_debayer_raw10_to_yuy2(raw, 16, 4, 20, QCOM_CAM_BAYER_BGGR,
                                                          yuy2, 8, 4) == 0);
                    int nonzero = 0;
                    for (unsigned i = 0; i < sizeof(yuy2); ++i) nonzero |= yuy2[i];
                    assert(nonzero != 0);
                    return 0;
                }
                ''',
                encoding="utf-8",
            )
            subprocess.run(
                ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                 "-I", str(tdp), str(ISP_C), str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    unittest.main()
