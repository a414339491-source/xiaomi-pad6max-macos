#!/usr/bin/env python3
"""Host tests for yudi WCN6855 full Bluetooth policy: framing, NVM, BD_ADDR, IBS, credits."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
POLICY = REPO / "package" / "YudiBluetoothPolicy.h"


def run_host_c(code: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "test.c"
        exe = Path(td) / "test"
        src.write_text(code, encoding="utf-8")
        subprocess.run(
            ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(POLICY.parent), str(src), "-o", str(exe)],
            check=True,
        )
        subprocess.run([str(exe)], check=True)


class YudiBluetoothFullTests(unittest.TestCase):
    def test_policy_header_hardware_constants(self) -> None:
        text = POLICY.read_text(encoding="utf-8")
        self.assertIn("YUDI_BT_UART_BASE 0x00894000ULL", text)
        self.assertIn("YUDI_BT_UART_INTID 619u", text)
        self.assertIn("YUDI_BT_GPIO_BT_EN 81u", text)
        self.assertIn("YUDI_BT_GPIO_SW_CTRL 82u", text)
        self.assertIn("YUDI_BT_OPER_BAUD 3200000u", text)
        dts = (REPO / "installer/kernel/sm8475-xiaomi-yudi.dts").read_text(encoding="utf-8")
        self.assertIn('compatible = "qcom,wcn6855-bt"', dts)
        self.assertIn("max-speed = <3200000>", dts)
        self.assertIn("enable-gpios = <&tlmm 81 GPIO_ACTIVE_HIGH>", dts)
        self.assertIn("bt-enable-gpios = <&tlmm 81 GPIO_ACTIVE_HIGH>", dts)
        self.assertIn("wlan-enable-gpios = <&tlmm 80 GPIO_ACTIVE_HIGH>", dts)

    def test_bluetooth_builder_fail_closed_and_serror_safe(self) -> None:
        bt_py = (REPO / "scripts/yudi_patches/bluetooth.py").read_text(encoding="utf-8")
        self.assertIn("yudi_bt_validate_ready", bt_py)
        self.assertIn("yudi_bt_bdaddr_valid", bt_py)
        self.assertIn("armcpu_spi_attach(SM8550_UART14_INTID", bt_py)
        # SM8475 SError-safe invariants (AT-1):
        # 1. bt-irq stays opt-in (default 0)
        self.assertIn('unsigned btIrq=0;PE_parse_boot_argn("bt-irq",&btIrq,sizeof(btIrq));', bt_py)
        # 2. Wrapper 0x8c0004 (bt.wrapper.va[1]) skipped in replacement
        self.assertIn("(skipped wrapper 0x8c0004)", bt_py)
        self.assertIn("native_bluetooth_stats[12]=0x20050000u;", bt_py)
        # 3. Runtime SE5 UART clockVote stays live (no unclocked SE5 SError)
        self.assertIn("(void)enabled;", bt_py)
        self.assertIn("yudi_bt_sleep_quiesce", bt_py)
        self.assertIn("acknowledgeSleepWakeNotification", bt_py)
        self.assertIn("WITHOUT gating SM8475 QUP2 SE5 UART clock", bt_py)
        self.assertIn("wcnhpbtfw", bt_py)
        self.assertIn("QCA_WCN6855", bt_py)
        self.assertNotIn('if(nlen==13 && !strncmp(name,"hmtbtfw"', bt_py)
        self.assertIn("YUDI_SB_OPT_BT_NS", bt_py)
        self.assertIn("YUDI_BT_GPIO_RX", bt_py)

    def test_firmware_baud_bdaddr_nvm_c(self) -> None:
        run_host_c(
            r"""
            #include <assert.h>
            #include <stdint.h>
            #include <string.h>
            #include "YudiBluetoothPolicy.h"
            int main(void) {
                uint32_t m=0,n=0,hz=0;
                assert(yudi_bt_firmware_name("qca/hpbtfw21.tlv"));
                assert(yudi_bt_firmware_name("qca/wcnhpbtfw21.tlv"));
                assert(yudi_bt_firmware_name("qca/hpnv21.bin"));
                assert(yudi_bt_firmware_name("qca/hpnv21g.bin"));
                assert(yudi_bt_firmware_name("qca/hpnv21g.b8c"));
                assert(yudi_bt_firmware_name("qca/wcnhpnv21.bin"));
                assert(yudi_bt_firmware_name("qca/wcnhpnv21g.b8c"));
                assert(!yudi_bt_firmware_name("qca/hmtbtfw20.tlv"));
                assert(!yudi_bt_firmware_name("qca/hmtnv20.bin"));
                assert(!yudi_bt_firmware_name("qca/../etc/passwd"));
                assert(!yudi_bt_firmware_name("hpbtfw21.tlv"));
                assert(!yudi_bt_firmware_name("qca/hpbtfw21.bin"));
                assert(yudi_bt_baud_supported(115200));
                assert(yudi_bt_baud_supported(3200000));
                assert(!yudi_bt_baud_supported(2000000));
                assert(yudi_bt_rcg_mn(3200000, &m, &n, &hz));
                assert(m==64 && n==375 && hz==51200000);
                assert(!yudi_bt_rcg_mn(123, &m, &n, &hz));
                uint8_t zero[6] = {0};
                uint8_t mcast[6] = {0x03,0x11,0x22,0x33,0x44,0x55};
                uint8_t qca[6] = {0x00,0x03,0x7f,0x11,0x22,0x33};
                uint8_t good[6] = {0x02,0x11,0x22,0x33,0x44,0x55};
                uint8_t bcast[6] = {0xff,0xff,0xff,0xff,0xff,0xff};
                assert(!yudi_bt_bdaddr_valid(zero));
                assert(!yudi_bt_bdaddr_valid(mcast));
                assert(!yudi_bt_bdaddr_valid(qca));
                assert(!yudi_bt_bdaddr_valid(bcast));
                assert(yudi_bt_bdaddr_valid(good));
                uint8_t seed[8] = {1,2,3,4,5,6,7,8};
                uint8_t derived[6];
                assert(yudi_bt_bdaddr_from_chip_id(seed, 8, derived));
                assert(yudi_bt_bdaddr_valid(derived));
                assert((derived[0] & 1u) == 0);
                assert((derived[0] & 2u) == 2u);
                uint8_t derived2[6];
                assert(yudi_bt_bdaddr_from_chip_id(seed, 8, derived2));
                assert(memcmp(derived, derived2, 6)==0);
                uint8_t tlv[28];
                memset(tlv, 0, sizeof tlv);
                tlv[0] = 1; /* type 1, payload length 0 in this header check */
                assert(yudi_bt_tlv_header_ok(tlv, sizeof tlv, 1));
                assert(!yudi_bt_tlv_header_ok(tlv, 16, 1));
                uint8_t badtlv[28];
                memset(badtlv, 0, sizeof badtlv);
                badtlv[0] = 2;
                assert(!yudi_bt_tlv_header_ok(badtlv, sizeof badtlv, 1));
                uint8_t nvm[12];
                memset(nvm, 0, sizeof nvm);
                nvm[0] = 2;
                nvm[1] = 8; /* length = 8 */
                assert(yudi_bt_nvm_ok(nvm, sizeof nvm));
                assert(!yudi_bt_nvm_ok(nvm, 6));
                uint8_t wrapped[16];
                memset(wrapped, 0, sizeof wrapped);
                wrapped[0] = 4;
                wrapped[4] = 2;
                wrapped[5] = 8;
                assert(yudi_bt_nvm_ok(wrapped, sizeof wrapped));
                assert(yudi_bt_firmware_matches_rom("hpbtfw21.tlv", 0x21));
                assert(yudi_bt_firmware_matches_rom("qca/wcnhpbtfw21.tlv", 0x21));
                assert(!yudi_bt_firmware_matches_rom("hmtbtfw20.tlv", 0x21));
                assert(yudi_bt_validate_ready(3200000, 0x0b, 0x00121a, 0x21, "HastingsPrime", good)==0);
                assert(yudi_bt_validate_ready(115200, 0x0b, 0x00121a, 0x21, "HastingsPrime", good)!=0);
                assert(yudi_bt_validate_ready(3200000, 0x0b, 0, 0x21, "HastingsPrime", good)!=0);
                assert(yudi_bt_validate_ready(3200000, 0, 0x00121a, 0x21, "HastingsPrime", good)!=0);
                assert(yudi_bt_validate_ready(3200000, 0x0b, 0x00121a, 0x21, "", good)!=0);
                assert(yudi_bt_validate_ready(3200000, 0x0b, 0x00121a, 0x21, "HastingsPrime", qca)!=0);
                return 0;
            }
            """
        )

    def test_h4_acl_sco_event_flow_and_ibs_credits_c(self) -> None:
        run_host_c(
            r"""
            #include <assert.h>
            #include <stdint.h>
            #include <string.h>
            #include "YudiBluetoothPolicy.h"
            int main(void) {
                struct yudi_bt_h4_parser p;
                unsigned complete=0;
                yudi_bt_h4_reset(&p);
                /* HCI Reset command */
                uint8_t cmd[] = {0x01, 0x03, 0x0c, 0x00};
                assert(yudi_bt_h4_feed(&p, cmd, sizeof cmd, &complete)==0);
                assert(complete==1 && p.packets==1);
                /* ACL packet length 4 */
                uint8_t acl[] = {0x02, 0x01, 0x20, 0x04, 0x00, 0xaa, 0xbb, 0xcc, 0xdd};
                complete=0;
                assert(yudi_bt_h4_feed(&p, acl, 3, &complete)==0);
                assert(complete==0);
                assert(yudi_bt_h4_feed(&p, acl+3, sizeof(acl)-3, &complete)==0);
                assert(complete==1 && p.packets==2);
                /* SCO packet */
                uint8_t sco[] = {0x03, 0x01, 0x00, 0x02, 0x11, 0x22};
                complete=0;
                assert(yudi_bt_h4_feed(&p, sco, sizeof sco, &complete)==0);
                assert(complete==1 && p.packets==3);
                /* Command complete event */
                uint8_t evt[] = {0x04, 0x0e, 0x04, 0x01, 0x03, 0x0c, 0x00};
                complete=0;
                assert(yudi_bt_h4_feed(&p, evt, sizeof evt, &complete)==0);
                assert(complete==1 && p.packets==4);
                /* IBS bytes are not H4 packets */
                uint8_t ibs[] = {0xfd, 0xfc, 0xfe};
                complete=0;
                assert(yudi_bt_h4_feed(&p, ibs, sizeof ibs, &complete)==0);
                assert(complete==0 && p.packets==4);
                uint8_t junk[] = {0x99};
                assert(yudi_bt_h4_feed(&p, junk, 1, &complete)!=0);

                struct yudi_bt_ibs ibs_st;
                yudi_bt_ibs_reset(&ibs_st);
                assert(ibs_st.tx_state==YUDI_BT_IBS_ASLEEP);
                assert(yudi_bt_ibs_tx_need_wake(&ibs_st)==1);
                assert(ibs_st.tx_state==YUDI_BT_IBS_WAKING && ibs_st.wake_ind==1);
                assert(yudi_bt_ibs_rx(&ibs_st, YUDI_BT_IBS_WAKE_ACK)==1);
                assert(ibs_st.tx_state==YUDI_BT_IBS_AWAKE);
                assert(yudi_bt_ibs_rx(&ibs_st, YUDI_BT_IBS_WAKE)==1);
                assert(ibs_st.rx_awake && ibs_st.wake_ack==1);
                assert(yudi_bt_ibs_clock_off(&ibs_st, true)!=0);
                assert(yudi_bt_ibs_rx(&ibs_st, YUDI_BT_IBS_SLEEP)==1);
                assert(!ibs_st.rx_awake);
                assert(yudi_bt_ibs_idle_sleep(&ibs_st)==1);
                assert(ibs_st.tx_state==YUDI_BT_IBS_ASLEEP);
                assert(yudi_bt_ibs_clock_off(&ibs_st, false)!=0);
                assert(yudi_bt_ibs_clock_off(&ibs_st, true)==0);
                assert(!ibs_st.clock_on);

                struct yudi_bt_acl_credits cr;
                yudi_bt_acl_init(&cr, 1021, 8, 64, 4);
                assert(yudi_bt_acl_tx(&cr, 1021)==0);
                assert(cr.acl_avail==7);
                assert(yudi_bt_acl_tx(&cr, 1022)!=0);
                for (int i=0;i<7;i++) assert(yudi_bt_acl_tx(&cr, 100)==0);
                assert(yudi_bt_acl_tx(&cr, 100)!=0);
                assert(cr.acl_avail==0);
                assert(yudi_bt_acl_completed(&cr, 3)==0);
                assert(cr.acl_avail==3);
                assert(yudi_bt_acl_completed(&cr, 9)!=0);
                assert(yudi_bt_sco_tx(&cr, 64)==0);
                assert(yudi_bt_sco_tx(&cr, 65)!=0);
                yudi_bt_acl_init(&cr, 1021, 8, 0, 0);
                assert(yudi_bt_sco_tx(&cr, 10)!=0);
                return 0;
            }
            """
        )


if __name__ == "__main__":
    unittest.main()
