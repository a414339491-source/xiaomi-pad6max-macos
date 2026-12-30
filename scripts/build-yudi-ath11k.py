#!/usr/bin/env python3
"""Build Linux v7.0.14 ath11k PCI/MHI for Xiaomi Pad 6 Max 14 (yudi, SM8475, QCA6490)
using UniXNU's shared Wi-Fi ABI (nw_abi.h) targeting macOS 26/27 (arm64-apple-macos26.0).

Zero proprietary firmware blobs are embedded; runtime firmware is read live
from the device's own UFS modem_a FAT partition (image/qca6490/*).
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def find_llvm_tool(name: str) -> str:
    for cand in (
        Path('/opt/homebrew/opt/llvm/bin') / name,
        Path('/usr/local/opt/llvm/bin') / name,
        Path('/opt/local/bin') / f'{name}-mp-18',
    ):
        if cand.is_file():
            return str(cand)
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError(f'Missing LLVM tool: {name} (install Homebrew llvm)')


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--linux', type=Path, required=True, help='Path to public Linux v7.0.x checkout')
    p.add_argument('--shared', type=Path, required=True, help='Path to UniXNU Ath12kWifi shared ABI checkout')
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--jobs', type=int, default=os.cpu_count() or 4)
    p.add_argument('--target', default='arm64e-apple-ios27.0')
    a = p.parse_args()

    linux = a.linux.resolve()
    shared = a.shared.resolve()
    out = a.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)

    source = linux / 'drivers/net/wireless/ath/ath11k'
    if not (source / 'pci.c').is_file():
        raise RuntimeError(f'Linux ath11k PCI sources missing under {source}')
    for rel in ('include/nw_abi.h', 'shim/src/lx_rt.c', 'src/nw_sta.c', 'src/nw_mac80211.c'):
        if not (shared / rel).is_file():
            raise RuntimeError(f'UniXNU Ath12kWifi shared file missing: {shared / rel}')

    gen = out / 'ath11k'
    gen.mkdir(exist_ok=True)
    for f in source.glob('*'):
        if f.suffix not in ('.c', '.h') or f.name == 'trace.h':
            continue
        dst = gen / f.name
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        dst.symlink_to(f)

    traces = sorted({
        v for f in source.glob('*.[ch]')
        for v in re.findall(r'\btrace_ath11k_[a-z0-9_]+', f.read_text(errors='ignore'))
    })
    (gen / 'trace.h').write_text(
        '\n'.join(
            f'#define {n}(...) ' + ('0' if n.endswith('_enabled') else '((void)0)')
            for n in traces
        ) + '\n'
    )

    spectral = out / 'spectral_common.h'
    if spectral.exists() or spectral.is_symlink():
        spectral.unlink()
    spectral.symlink_to(source.parent / 'spectral_common.h')

    for name in ('core.h', 'dp_rx.c'):
        content = (source / name).read_text().replace(
            'unsigned long jiffies;', 'unsigned long bp_jiffies;'
        ).replace('bp_stats->jiffies', 'bp_stats->bp_jiffies')
        (gen / name).unlink()
        (gen / name).write_text(content)

    pc = (source / 'pci.c').read_text()
    for old, new in (
        ('static int ath11k_pci_init(void)', 'int pong_ath11k_pci_init(void)'),
        ('static void ath11k_pci_exit(void)', 'void pong_ath11k_pci_exit(void)'),
        ('module_init(ath11k_pci_init);', 'module_init(pong_ath11k_pci_init);'),
        ('module_exit(ath11k_pci_exit);', 'module_exit(pong_ath11k_pci_exit);'),
    ):
        if pc.count(old) != 1:
            raise RuntimeError(f'ath11k pci.c entry differs: {old}')
        pc = pc.replace(old, new)
    (gen / 'pci.c').unlink()
    (gen / 'pci.c').write_text(pc)

    # Select board data file by QMI chip/board ID (yudi modem_a falls back to bdwlan.elf).
    core = (gen / 'core.c').read_text()
    needle = '\tbd->fw = ath11k_core_firmware_request(ab, name);'
    replacement = r"""    char yudi_bdf[48];
    if (!strcmp(name, ATH11K_DEFAULT_BOARD_FILE)) {
        u32 id = ab->qmi.target.board_id;
        const char *prefix = (ab->qmi.target.chip_id & 0x10) ? "bdwlang" : "bdwlan";
        if (id == 0xff) snprintf(yudi_bdf, sizeof yudi_bdf, "%s.elf", prefix);
        else if (id < 0xff) snprintf(yudi_bdf, sizeof yudi_bdf, "%s.e%02x", prefix, id);
        else snprintf(yudi_bdf, sizeof yudi_bdf, "bdwlan%02x.e%02x", (id >> 8) & 255, id & 255);
        name = yudi_bdf;
        ath11k_info(ab, "yudi: QMI board firmware request %s\n", name);
    }
""" + needle
    if core.count(needle) != 1:
        raise RuntimeError('ath11k core.c BDF request anchor not found')
    (gen / 'core.c').unlink()
    (gen / 'core.c').write_text(core.replace(needle, replacement))

    # Record firmware crashes and last submitted WMI commands for diagnostics.
    mhi_source = (source / 'mhi.c').read_text()
    mhi_needle = '\tswitch (cb) {\n\tcase MHI_CB_SYS_ERROR:'
    mhi_repl = (
        '    if (cb == MHI_CB_SYS_ERROR || cb == MHI_CB_EE_RDDM || cb == MHI_CB_FATAL_ERROR) {\n'
        '        extern void pong_ath11k_mhi_failed(struct mhi_controller *, int);\n'
        '        pong_ath11k_mhi_failed(mhi_cntrl, cb);\n'
        '        ab_pci->mhi_pre_cb = cb;\n'
        '        return;\n'
        '    }\n'
        + mhi_needle
    )
    if mhi_source.count(mhi_needle) == 1:
        (gen / 'mhi.c').unlink()
        (gen / 'mhi.c').write_text(mhi_source.replace(mhi_needle, mhi_repl))

    wmi_source = (source / 'wmi.c').read_text()
    wmi_needle = '\tstruct ath11k_base *ab = wmi_ab->ab;\n\n\tmight_sleep();'
    wmi_repl = (
        '\tstruct ath11k_base *ab = wmi_ab->ab;\n'
        '\textern void pong_ath11k_wmi_submitted(u32);\n'
        '\tif (test_bit(ATH11K_FLAG_CRASH_FLUSH, &ab->dev_flags)) return -ESHUTDOWN;\n'
        '\tpong_ath11k_wmi_submitted(cmd_id);\n\n'
        '\tmight_sleep();'
    )
    if wmi_source.count(wmi_needle) == 1:
        wmi_source = wmi_source.replace(wmi_needle, wmi_repl, 1)
    # Stage 152 Wi-Fi fast scan/connect: tighten active/passive dwell & connected-state rest window
    # (default max_rest_time=500ms stretches 20-channel connected scans to 6.1s; 150ms cuts scan
    # latency 3.3x while keeping TCP/VoIP responsive, and 110ms passive still covers 102.4ms beacons).
    wmi_dwell_old = (
        '\targ->dwell_time_active = 50;\n'
        '\targ->dwell_time_active_2g = 0;\n'
        '\targ->dwell_time_passive = 150;\n'
        '\targ->dwell_time_active_6g = 40;\n'
        '\targ->dwell_time_passive_6g = 30;\n'
        '\targ->min_rest_time = 50;\n'
        '\targ->max_rest_time = 500;'
    )
    wmi_dwell_new = (
        '\targ->dwell_time_active = 35;\n'
        '\targ->dwell_time_active_2g = 0;\n'
        '\targ->dwell_time_passive = 110;\n'
        '\targ->dwell_time_active_6g = 40;\n'
        '\targ->dwell_time_passive_6g = 30;\n'
        '\targ->min_rest_time = 35;\n'
        '\targ->max_rest_time = 150;'
    )
    assert wmi_dwell_old in wmi_source, 'ath11k wmi.c missing scan dwell anchor'
    wmi_source = wmi_source.replace(wmi_dwell_old, wmi_dwell_new, 1)
    (gen / 'wmi.c').unlink()
    (gen / 'wmi.c').write_text(wmi_source)

    mac = (shared / 'src/nw_mac80211.c').read_text()
    # Wave 5 Wi-Fi RX turbo: enlarge deferred RX queue (512 -> 2048) and rx_work dequeue
    # budget (64 -> 256) so sustained 802.11ac A-MPDU downlink bursts drain without drops
    # or extra workqueue round-trips.
    for old_m, new_m in (
        ('#define RXQ_MAX 512', '#define RXQ_MAX 2048'),
        ('for (unsigned budget = 64; budget && (skb = skb_dequeue(&g_rxq)); budget--) {',
         'for (unsigned budget = 256; budget && (skb = skb_dequeue(&g_rxq)); budget--) {'),
        ('void ieee80211_ready_on_channel(struct ieee80211_hw *hw) { (void)hw; }',
         'void yudi_awdl_roc_ready(void);\nvoid ieee80211_ready_on_channel(struct ieee80211_hw *hw) { (void)hw; yudi_awdl_roc_ready(); }'),
        ('void ieee80211_remain_on_channel_expired(struct ieee80211_hw *hw) { (void)hw; }',
         'void yudi_awdl_roc_expired(void);\nvoid ieee80211_remain_on_channel_expired(struct ieee80211_hw *hw) { (void)hw; yudi_awdl_roc_expired(); }'),
    ):
        assert old_m in mac, f'nw_mac80211.c missing RX anchor: {old_m}'
        mac = mac.replace(old_m, new_m, 1)
    mac += r"""
struct ieee80211_sta *ieee80211_find_sta_by_ifaddr(struct ieee80211_hw *hw, const u8 *addr, const u8 *local) {
    if (hw != g_hw || !g_sta || !ether_addr_equal(g_sta->addr, addr)) return 0;
    for (int i = 0; i < g_nvif; ++i)
        if (!local || ether_addr_equal(g_vif[i]->addr, local)) return g_sta;
    return 0;
}
void ieee80211_queue_work(struct ieee80211_hw *hw, struct work_struct *work) {
    if (hw == g_hw) lx_queue_work(work);
}
"""
    (out / 'nw_mac80211_yudi.c').write_text(mac)

    sta = (shared / 'src/nw_sta.c').read_text()
    # Raise in-kernel scan BSS cache (64/96 -> 256, aligned with liuqin UI_BSS_MAX=256)
    # so dense 2.4/5 GHz environments never drop newly-appeared networks or phone hotspots,
    # and allocate g_bss on the heap instead of static .bss (256*456B = 114 KiB in .bss
    # pushes unprelinked __DATA past 0x280000 and spills into LETHAL __NATIVE_DATA!).
    sta, max_bss_subs = re.subn(r'#define\s+MAX_BSS\s+\d+', '#define MAX_BSS 256', sta, count=1)
    assert max_bss_subs == 1, 'nw_sta.c missing MAX_BSS anchor'
    bss_decl_old = 'static struct bss g_bss[MAX_BSS]; static int g_nbss;'
    bss_decl_new = (
        '/* Allocated once on heap (never in static .bss, which would overflow prelinked __DATA into __NATIVE_DATA!).\n'
        ' * Lock-free CAS + release/acquire publication avoids racing leaks and sleeps safely outside spinlock. */\n'
        'static struct bss *g_bss; static int g_nbss; static u64 g_bss_oom_ms;\n'
        'static struct bss *yudi_bss_table_ensure(void) {\n'
        '  struct bss *t = __atomic_load_n(&g_bss, __ATOMIC_ACQUIRE);\n'
        '  if (t) return t;\n'
        '  u64 now = lx_now_ms();\n'
        '  u64 oom_at = __atomic_load_n(&g_bss_oom_ms, __ATOMIC_RELAXED);\n'
        '  if (oom_at && now >= oom_at && now - oom_at < 5000ull) return 0;\n'
        '  if (!lx_plat || !lx_plat->alloc) return 0;\n'
        '  t = lx_plat->alloc(MAX_BSS * sizeof(*t));\n'
        '  if (!t) { __atomic_store_n(&g_bss_oom_ms, now ? now : 1ull, __ATOMIC_RELAXED); return 0; }\n'
        '  memset(t, 0, MAX_BSS * sizeof(*t));\n'
        '  struct bss *expected = 0;\n'
        '  if (!__atomic_compare_exchange_n(&g_bss, &expected, t, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {\n'
        '    lx_free(t);\n'
        '    return expected;\n'
        '  }\n'
        '  return t;\n'
        '}'
    )
    assert bss_decl_old in sta, 'nw_sta.c missing g_bss static declaration'
    sta = sta.replace(bss_decl_old, bss_decl_new, 1)
    note_bss_old = '  b.seen = lx_now_ms(); b.ie_len = len; memcpy(b.ie, ie, len);\n  lock();'
    note_bss_new = (
        '  b.seen = lx_now_ms(); b.ie_len = len; memcpy(b.ie, ie, len);\n'
        '  if (!yudi_bss_table_ensure()) return;\n'
        '  lock();'
    )
    assert note_bss_old in sta, 'nw_sta.c missing note_bss lock anchor'
    sta = sta.replace(note_bss_old, note_bss_new, 1)
    bss_loop_old = 'for (int i = 0; i < g_nbss; i++)'
    assert sta.count(bss_loop_old) >= 2, f'expected >=2 g_nbss loops in nw_sta.c, got {sta.count(bss_loop_old)}'
    sta = sta.replace(bss_loop_old, 'for (int i = 0; __atomic_load_n(&g_bss, __ATOMIC_ACQUIRE) && i < g_nbss; i++)')
    bss_cnt_old = 'int nw_wifi_bss_count(void) { return g_nbss; }'
    bss_cnt_new = 'int nw_wifi_bss_count(void) { lock(); int n = __atomic_load_n(&g_bss, __ATOMIC_ACQUIRE) ? g_nbss : 0; unlock(); return n; }'
    assert bss_cnt_old in sta, 'nw_sta.c missing nw_wifi_bss_count anchor'
    sta = sta.replace(bss_cnt_old, bss_cnt_new, 1)
    sta = sta.replace(
        'if (i >= 0 && i < g_nbss) { struct bss *b = &g_bss[i];',
        'if (__atomic_load_n(&g_bss, __ATOMIC_ACQUIRE) && i >= 0 && i < g_nbss) { struct bss *b = &g_bss[i];',
        1,
    )
    begin = sta.index('static void make_nonce(u8 *out) {')
    end = sta.index('static void derive_ptk(void)', begin)
    sta = (
        sta[:begin]
        + 'extern void PongWifiRandom(void *, size_t);\n'
        + 'static void make_nonce(u8 *out) { PongWifiRandom(out, 32); }\n'
        + sta[end:]
    )
    # 1. IEEE 802.11n/ac RX throughput fixes for QCA6490 / WCN6855:
    #    - Send 9-byte WMM Information Element in AssocReq (required by 802.11n/ac APs to enable
    #      downlink HT/VHT MCS rates and A-MPDU; without WMM IE, APs throttle RX to 6 Mbps legacy!)
    #    - Force SM_PS = DISABLED (3 << 2) in HT_CAP IE (ath11k leaves SM_PS = STATIC/DYNAMIC)
    #    - Strip unsupported VHT TxBF/sounding capability bits from AssocReq VHT_CAP IE
    #    - Use 2x2 MIMO rx_chains=2 and max_rx_aggregation_subframes=64 (was 8)
    #    - Report negotiated PHY mode, bandwidth code, NSS, and bitrate in nw_wifi_status_get()
    ht_cap_old = '    cap.cap_info = cpu_to_le16(sb->ht_cap.cap & ~(wide ? 0 : IEEE80211_HT_CAP_SUP_WIDTH_20_40));'
    ht_cap_new = (
        '    cap.cap_info = cpu_to_le16(((sb->ht_cap.cap & ~(wide ? 0 : IEEE80211_HT_CAP_SUP_WIDTH_20_40))'
        ' & ~IEEE80211_HT_CAP_SM_PS) | (3u << IEEE80211_HT_CAP_SM_PS_SHIFT));'
    )
    assert ht_cap_old in sta, 'nw_sta.c missing build_cap_ies ht cap_info'
    sta = sta.replace(ht_cap_old, ht_cap_new, 1)

    vht_cap_old = '    cap.vht_cap_info = cpu_to_le32(sb->vht_cap.cap);'
    vht_cap_new = (
        '    u32 yudi_vht = sb->vht_cap.cap & ~('
        'IEEE80211_VHT_CAP_SU_BEAMFORMER_CAPABLE | IEEE80211_VHT_CAP_SU_BEAMFORMEE_CAPABLE | '
        'IEEE80211_VHT_CAP_MU_BEAMFORMER_CAPABLE | IEEE80211_VHT_CAP_MU_BEAMFORMEE_CAPABLE | '
        'IEEE80211_VHT_CAP_BEAMFORMEE_STS_MASK | IEEE80211_VHT_CAP_SOUNDING_DIMENSIONS_MASK);\n'
        '    cap.vht_cap_info = cpu_to_le32(yudi_vht);'
    )
    assert vht_cap_old in sta, 'nw_sta.c missing build_cap_ies vht_cap_info'
    sta = sta.replace(vht_cap_old, vht_cap_new, 1)

    assoc_vht_old = '  if (g_vht_ie_len) skb_put_data(skb, g_vht_ie, g_vht_ie_len);\n  tx_frame(skb); }'
    assoc_vht_new = (
        '  if (g_vht_ie_len) skb_put_data(skb, g_vht_ie, g_vht_ie_len);\n'
        '  /* WMM Information Element (OUI 00:50:f2, type 2, subtype 0, version 1, QoS info 0): mandatory for HT/VHT downlink. */\n'
        '  { static const u8 wmm_ie[] = { WLAN_EID_VENDOR_SPECIFIC, 7, 0x00, 0x50, 0xf2, 0x02, 0x00, 0x01, 0x00 };\n'
        '    skb_put_data(skb, wmm_ie, sizeof wmm_ie); }\n'
        '  tx_frame(skb); }'
    )
    assert assoc_vht_old in sta, 'nw_sta.c missing send_assoc vht/tx_frame anchor'
    sta = sta.replace(assoc_vht_old, assoc_vht_new, 1)

    rx_chains_old = '  ctx->min_def = ctx->def; ctx->ap = ctx->def; ctx->rx_chains_static = 1; ctx->rx_chains_dynamic = 1;'
    rx_chains_new = '  ctx->min_def = ctx->def; ctx->ap = ctx->def; ctx->rx_chains_static = 2; ctx->rx_chains_dynamic = 2;'
    assert rx_chains_old in sta, 'nw_sta.c missing rx_chains_static anchor'
    sta = sta.replace(rx_chains_old, rx_chains_new, 1)

    ampdu_sub_old = '  sta->link[0] = &sta->deflink; sta->max_rx_aggregation_subframes = 8;'
    ampdu_sub_new = '  sta->link[0] = &sta->deflink; sta->max_rx_aggregation_subframes = 64;'
    assert ampdu_sub_old in sta, 'nw_sta.c missing max_rx_aggregation_subframes anchor'
    sta = sta.replace(ampdu_sub_old, ampdu_sub_new, 1)

    # Also mark bss_conf.qos = true and notify BSS_CHANGED_QOS so firmware/driver enable WMM QoS queues.
    qos_old = '    g_vif->bss_conf.assoc_capability = C.ap.caps; g_vif->bss_conf.use_short_slot = true;'
    qos_new = '    g_vif->bss_conf.assoc_capability = C.ap.caps; g_vif->bss_conf.use_short_slot = true; g_vif->bss_conf.qos = true;'
    assert qos_old in sta, 'nw_sta.c missing bss_conf.use_short_slot anchor'
    sta = sta.replace(qos_old, qos_new, 1)
    qos_chg_old = 'BSS_CHANGED_BSSID | BSS_CHANGED_BASIC_RATES | BSS_CHANGED_BEACON_INT | BSS_CHANGED_ERP_SLOT'
    qos_chg_new = 'BSS_CHANGED_BSSID | BSS_CHANGED_BASIC_RATES | BSS_CHANGED_BEACON_INT | BSS_CHANGED_ERP_SLOT | BSS_CHANGED_QOS'
    assert qos_chg_old in sta, 'nw_sta.c missing BSS_CHANGED_ERP_SLOT anchor'
    sta = sta.replace(qos_chg_old, qos_chg_new, 1)

    # Populate negotiated bitrate in nw_wifi_status_get() (compatible with both pinned 61c3fac
    # and newer nw_abi.h) so macOS CWWiFiClient / YudiStats display real 802.11ac/n link rate.
    status_old = '  if (C.state >= NW_STA_AUTH) { memcpy(st->bssid, C.ap.bssid, 6); st->ssid_len = C.ssid_len; memcpy(st->ssid, C.ssid, 32); st->freq_mhz = C.ap.freq; st->signal_dbm = C.ap.signal; }'
    status_new = (
        '  if (C.state >= NW_STA_AUTH) {\n'
        '    memcpy(st->bssid, C.ap.bssid, 6); st->ssid_len = C.ssid_len; memcpy(st->ssid, C.ssid, 32);\n'
        '    st->freq_mhz = C.ap.freq; st->signal_dbm = C.ap.signal;\n'
        '    if (C.state == NW_STA_UP && C.sta) {\n'
        '      u32 nss = C.sta->deflink.rx_nss ? (u32)C.sta->deflink.rx_nss : 1u;\n'
        '      if (C.sta->deflink.vht_cap.vht_supported) {\n'
        '        st->tx_rate_100kbps = (g_width == NL80211_CHAN_WIDTH_80 || g_width == NL80211_CHAN_WIDTH_160 ? 4333u\n'
        '                             : g_width == NL80211_CHAN_WIDTH_40 ? 2000u : 867u) * nss;\n'
        '      } else if (C.sta->deflink.ht_cap.ht_supported) {\n'
        '        st->tx_rate_100kbps = (g_width == NL80211_CHAN_WIDTH_40 ? 1500u : 722u) * nss;\n'
        '      } else {\n'
        '        st->tx_rate_100kbps = 540u;\n'
        '      }\n'
        '    }\n'
        '  }'
    )
    assert status_old in sta, 'nw_sta.c missing nw_wifi_status_get anchor'
    sta = sta.replace(status_old, status_new, 1)

    # Wave 4 Wi-Fi turbo:
    # (a) Replace malloc-per-packet txq_item list (512 cap -> 819 Oerrs on bulk UL) with a
    #     2048-slot zero-malloc static ring buffer + interleaved lx_plat->poll() every 32 TX frames
    #     so hardware TX completions & RX frames drain continuously mid-burst!
    # (b) Wire QCA6490 hardware RX checksum offload (CHECKSUM_UNNECESSARY -> nw_wifi_take_rx_csum_valid).
    # (c) Fast initial boot scan: skip passive-only DFS channels on scan #1 (subsequent scans cover all).
    # (d) Silence 10-second steady-state heartbeat dmesg spam when frames flow normally.
    txq_def_old = 'struct txq_item { struct txq_item *next; u16 len; u8 data[]; };\nstatic struct txq_item *g_txq_head, *g_txq_tail; static unsigned g_txq_n;'
    txq_def_new = (
        '#define YUDI_TX_RING_CAP 2048u\n'
        '#define YUDI_TX_RING_MASK (YUDI_TX_RING_CAP - 1u)\n'
        'struct yudi_tx_slot { u16 len; u8 data[2000]; };\n'
        '/* Allocated once on heap (never in kernel .bss, which would overflow prelinked __DATA into __NATIVE_DATA!).\n'
        ' * Lock-free CAS + release/acquire publication prevents concurrent 4.1 MiB leaks and ARM64 reordering. */\n'
        'static struct yudi_tx_slot *g_tx_ring;\n'
        'static u64 g_tx_ring_oom_ms;\n'
        'static unsigned g_tx_head, g_tx_tail, g_txq_n;\n'
        'static int g_yudi_rx_csum_valid;\n'
        'int nw_wifi_take_rx_csum_valid(void) { int v = g_yudi_rx_csum_valid; g_yudi_rx_csum_valid = 0; return v; }\n'
        'static struct yudi_tx_slot *yudi_tx_ring_ensure(void) {\n'
        '  struct yudi_tx_slot *r = __atomic_load_n(&g_tx_ring, __ATOMIC_ACQUIRE);\n'
        '  if (r) return r;\n'
        '  u64 now = lx_now_ms();\n'
        '  u64 oom_at = __atomic_load_n(&g_tx_ring_oom_ms, __ATOMIC_RELAXED);\n'
        '  if (oom_at && now >= oom_at && now - oom_at < 5000ull) return 0;\n'
        '  if (!lx_plat || !lx_plat->alloc) return 0;\n'
        '  r = lx_plat->alloc(YUDI_TX_RING_CAP * sizeof(*r));\n'
        '  if (!r) { __atomic_store_n(&g_tx_ring_oom_ms, now ? now : 1ull, __ATOMIC_RELAXED); return 0; }\n'
        '  struct yudi_tx_slot *expected = 0;\n'
        '  if (!__atomic_compare_exchange_n(&g_tx_ring, &expected, r, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {\n'
        '    lx_free(r);\n'
        '    return expected;\n'
        '  }\n'
        '  return r;\n'
        '}'
    )
    assert txq_def_old in sta, 'nw_sta.c missing txq_item definition anchor'
    sta = sta.replace(txq_def_old, txq_def_new, 1)

    send_q_old = (
        'static void send_queued(void) {\n'
        '  for (;;) {\n'
        '    lock(); struct txq_item *it = g_txq_head; if (it) { g_txq_head = it->next; if (!g_txq_head) g_txq_tail = 0; g_txq_n--; } unlock();\n'
        '    if (!it) return;\n'
        '    if (C.state == NW_STA_UP && it->len >= 14) tx_eth(it->data, it->len);\n'
        '    lx_free(it); } }\n'
        'int nw_sta_tx_pending(void) { return g_txq_n != 0; }\n'
        'int nw_wifi_tx(const uint8_t *eth, size_t len) {\n'
        '  if (len < 14 || len > 2000) return -1; if (g_txq_n >= 128) return -2;\n'
        '  struct txq_item *it = lx_plat->alloc(sizeof *it + len); if (!it) return -3; it->len = len; it->next = 0; memcpy(it->data, eth, len);\n'
        '  lock(); if (g_txq_tail) g_txq_tail->next = it; else g_txq_head = it; g_txq_tail = it; g_txq_n++; unlock(); return 0; }'
    )
    send_q_new = (
        'static void send_queued(void) {\n'
        '  static u8 tx_scratch[2000];\n'
        '  struct yudi_tx_slot *ring = __atomic_load_n(&g_tx_ring, __ATOMIC_ACQUIRE);\n'
        '  if (!ring) return;\n'
        '  unsigned sent = 0;\n'
        '  while (sent < 256u) {\n'
        '    u16 len = 0;\n'
        '    lock();\n'
        '    if (g_txq_n) {\n'
        '      struct yudi_tx_slot *s = &ring[g_tx_head];\n'
        '      len = s->len;\n'
        '      if (len <= sizeof tx_scratch) memcpy(tx_scratch, s->data, len);\n'
        '      g_tx_head = (g_tx_head + 1u) & YUDI_TX_RING_MASK;\n'
        '      __atomic_store_n(&g_txq_n, g_txq_n - 1u, __ATOMIC_RELEASE);\n'
        '    }\n'
        '    unlock();\n'
        '    if (!len) return;\n'
        '    if (C.state == NW_STA_UP && len >= 14u && len <= sizeof tx_scratch) tx_eth(tx_scratch, len);\n'
        '    sent++;\n'
        '    if ((sent & 31u) == 0u && lx_plat && lx_plat->poll) lx_plat->poll();\n'
        '  }\n'
        '}\n'
        'int nw_sta_tx_pending(void) { return __atomic_load_n(&g_txq_n, __ATOMIC_ACQUIRE) != 0u; }\n'
        'int nw_wifi_tx(const uint8_t *eth, size_t len) {\n'
        '  if (len < 14 || len > 2000) return -1;\n'
        '  struct yudi_tx_slot *ring = yudi_tx_ring_ensure();\n'
        '  if (!ring) return -3;\n'
        '  lock();\n'
        '  if (g_txq_n >= YUDI_TX_RING_CAP) { unlock(); return -2; }\n'
        '  struct yudi_tx_slot *s = &ring[g_tx_tail];\n'
        '  s->len = (u16)len;\n'
        '  memcpy(s->data, eth, len);\n'
        '  g_tx_tail = (g_tx_tail + 1u) & YUDI_TX_RING_MASK;\n'
        '  __atomic_store_n(&g_txq_n, g_txq_n + 1u, __ATOMIC_RELEASE);\n'
        '  unlock();\n'
        '  return 0;\n'
        '}'
    )
    assert send_q_old in sta, 'nw_sta.c missing send_queued/nw_wifi_tx anchor'
    sta = sta.replace(send_q_old, send_q_new, 1)

    ready_old = '  INIT_DELAYED_WORK(&g_timer, timer_fn);\n  g_req.kind = REQ_SCAN; g_scan_directed = 0; }'
    ready_new = (
        '  (void)yudi_bss_table_ensure();\n'
        '  (void)yudi_tx_ring_ensure();\n'
        '  INIT_DELAYED_WORK(&g_timer, timer_fn);\n'
        '  g_req.kind = REQ_SCAN; g_scan_directed = 0; }'
    )
    assert ready_old in sta, 'nw_sta.c missing nw_sta_ready anchor'
    sta = sta.replace(ready_old, ready_new, 1)

    rx_8023_old = '      if (skb->len >= 14 && !(skb->data[12] == 0x88 && skb->data[13] == 0x8e) && C.state >= NW_STA_KEYS && nw_events.rx) nw_events.rx(skb->data, skb->len);'
    rx_8023_new = (
        '      if (skb->len >= 14 && skb->data[12] == 0x88 && skb->data[13] == 0x8e) {\n'
        '        if (C.secure && C.state >= NW_STA_KEYS) handle_eapol(skb->data + 14, skb->len - 14);\n'
        '        return;\n'
        '      }\n'
        '      if (skb->len >= 14 && C.state >= NW_STA_KEYS && nw_events.rx) {\n'
        '        g_yudi_rx_csum_valid = (skb->ip_summed == CHECKSUM_UNNECESSARY);\n'
        '        nw_events.rx(skb->data, skb->len);\n'
        '        g_yudi_rx_csum_valid = 0;\n'
        '      }'
    )
    assert rx_8023_old in sta, 'nw_sta.c missing RX_FLAG_8023 delivery anchor'
    sta = sta.replace(rx_8023_old, rx_8023_new, 1)

    # Stage 152 Wi-Fi 40x faster targeted auto-join scan:
    # (1) Honor airportd's frequency list (nw_wifi_scan_frequencies -> nw_sta_scan_frequencies)
    #     instead of scanning all 20+ channels (~80-150ms for 1-ch saved 5GHz vs 6,075ms full scan).
    # (2) Queue scans arriving while a scan is running (g_scan_pending) instead of silently dropping
    #     them, and preempt unsolicited wildcard boot scans via cancel_hw_scan when a targeted/directed
    #     scan arrives, suppressing premature scan_done(0) until the targeted scan completes.
    scan_vars_old = 'static int g_scan_running; static int g_connect_waits; static int g_scan_directed; static u8 g_scan_ssid[32]; static u8 g_scan_ssid_len;'
    scan_vars_new = (
        '#ifndef NW_WIFI_SCAN_FREQUENCIES_MAX\n'
        '#define NW_WIFI_SCAN_FREQUENCIES_MAX 64\n'
        '#endif\n'
        'static int g_scan_running; static int g_connect_waits; static int g_scan_directed; static u8 g_scan_ssid[32]; static u8 g_scan_ssid_len;\n'
        'static uint32_t g_scan_freqs[NW_WIFI_SCAN_FREQUENCIES_MAX]; static size_t g_scan_nfreqs;\n'
        'static int g_scan_active_targeted;\n'
        'static int g_scan_pending; static int g_scan_pend_directed; static u8 g_scan_pend_ssid[32]; static u8 g_scan_pend_ssid_len;\n'
        'static uint32_t g_scan_pend_freqs[NW_WIFI_SCAN_FREQUENCIES_MAX]; static size_t g_scan_pend_nfreqs;\n'
        'static int yudi_freq_requested(u16 mhz, const uint32_t *freqs, size_t nfreqs) {\n'
        '  for (size_t i = 0; i < nfreqs; i++) if (freqs[i] == (uint32_t)mhz) return 1;\n'
        '  return 0;\n'
        '}'
    )
    assert scan_vars_old in sta, 'nw_sta.c missing scan state variables anchor'
    sta = sta.replace(scan_vars_old, scan_vars_new, 1)

    scan_ch_old = (
        '  for (int b = 0; b < NUM_NL80211_BANDS; b++) { struct ieee80211_supported_band *sb = g_hw->wiphy->bands[b]; if (!sb || b == NL80211_BAND_6GHZ) continue;\n'
        '    for (int i = 0; i < sb->n_channels; i++) if (!(sb->channels[i].flags & IEEE80211_CHAN_DISABLED)) rq->req.channels[k++] = &sb->channels[i]; }\n'
        '  rq->req.n_channels = k; rq->req.wiphy = g_hw->wiphy; rq->req.flags = 0;\n'
        '  rq->req.n_ssids = 0; ss[rq->req.n_ssids].ssid_len = 0; rq->req.n_ssids++;      /* the wildcard: every network answers */\n'
        '  if (len) { memcpy(ss[1].ssid, ssid, len); ss[1].ssid_len = len; rq->req.n_ssids++; }\n'
        '  rq->req.ssids = ss;\n'
        '  g_scan_running = 1; nw_wifi_stats.stage = 5;\n'
        '  lx_log(6, "wifi: scan starts on %d channels", k);'
    )
    scan_ch_new = (
        '  uint32_t req_freqs[NW_WIFI_SCAN_FREQUENCIES_MAX]; size_t req_nfreqs = 0;\n'
        '  lock();\n'
        '  req_nfreqs = g_scan_nfreqs;\n'
        '  if (req_nfreqs > NW_WIFI_SCAN_FREQUENCIES_MAX) req_nfreqs = NW_WIFI_SCAN_FREQUENCIES_MAX;\n'
        '  if (req_nfreqs) memcpy(req_freqs, g_scan_freqs, req_nfreqs * sizeof(uint32_t));\n'
        '  unlock();\n'
        '  for (int b = 0; b < NUM_NL80211_BANDS; b++) { struct ieee80211_supported_band *sb = g_hw->wiphy->bands[b]; if (!sb || b == NL80211_BAND_6GHZ) continue;\n'
        '    for (int i = 0; i < sb->n_channels; i++) {\n'
        '      u32 fl = sb->channels[i].flags;\n'
        '      if (fl & IEEE80211_CHAN_DISABLED) continue;\n'
        '      if (req_nfreqs > 0u) {\n'
        '        if (!yudi_freq_requested(sb->channels[i].center_freq, req_freqs, req_nfreqs)) continue;\n'
        '      } else {\n'
        '        /* Fast boot scan (#1) and connected background wildcard scans skip passive/DFS channels to avoid 2.9s off-channel stalls. */\n'
        '        if ((nw_wifi_stats.scans == 0u || (C.state == NW_STA_UP && len == 0u)) && (fl & (IEEE80211_CHAN_NO_IR | IEEE80211_CHAN_RADAR))) continue;\n'
        '      }\n'
        '      rq->req.channels[k++] = &sb->channels[i];\n'
        '    } }\n'
        '  if (k == 0) {\n'
        '    for (int b = 0; b < NUM_NL80211_BANDS; b++) { struct ieee80211_supported_band *sb = g_hw->wiphy->bands[b]; if (!sb || b == NL80211_BAND_6GHZ) continue;\n'
        '      for (int i = 0; i < sb->n_channels; i++) if (!(sb->channels[i].flags & IEEE80211_CHAN_DISABLED)) rq->req.channels[k++] = &sb->channels[i]; }\n'
        '  }\n'
        '  rq->req.n_channels = k; rq->req.wiphy = g_hw->wiphy; rq->req.flags = 0;\n'
        '  rq->req.n_ssids = 0; ss[rq->req.n_ssids].ssid_len = 0; rq->req.n_ssids++;      /* the wildcard: every network answers */\n'
        '  if (len) { memcpy(ss[1].ssid, ssid, len); ss[1].ssid_len = len; rq->req.n_ssids++; }\n'
        '  rq->req.ssids = ss;\n'
        '  g_scan_running = 1; g_scan_active_targeted = (req_nfreqs > 0u || len > 0u); nw_wifi_stats.stage = 5;\n'
        '  lx_log(6, "wifi: scan starts on %d channels (targeted=%u)", k, (unsigned)req_nfreqs);'
    )
    assert scan_ch_old in sta, 'nw_sta.c missing do_scan channel loop anchor'
    sta = sta.replace(scan_ch_old, scan_ch_new, 1)

    scan_done_hdr_old = '  g_scan_running = 0; nw_wifi_stats.scans++; nw_wifi_stats.stage = 6;'
    scan_done_hdr_new = '  g_scan_running = 0; g_scan_active_targeted = 0; nw_wifi_stats.scans++; nw_wifi_stats.stage = 6;'
    assert scan_done_hdr_old in sta, 'nw_sta.c missing nw_sta_scan_done header anchor'
    sta = sta.replace(scan_done_hdr_old, scan_done_hdr_new, 1)

    if '  if (nw_events.scan_done) nw_events.scan_done(); }' in sta:
        sta = sta.replace(
            '  if (nw_events.scan_done) nw_events.scan_done(); }',
            '  if (!g_scan_pending && nw_events.scan_done) nw_events.scan_done(); }',
            1,
        )
    elif '  if (nw_events.scan_done) nw_events.scan_done(aborted ? 0 : 1); }' in sta:
        sta = sta.replace(
            '  if (nw_events.scan_done) nw_events.scan_done(aborted ? 0 : 1); }',
            '  if (!g_scan_pending && nw_events.scan_done) nw_events.scan_done(aborted ? 0 : 1); }',
            1,
        )
    else:
        raise AssertionError('nw_sta.c missing nw_sta_scan_done callback anchor')

    scan_api_old = 'int nw_wifi_scan(const uint8_t *ssid, size_t len) { lock(); g_req.kind = REQ_SCAN; g_scan_directed = len != 0; g_scan_ssid_len = len > 32 ? 32 : len; if (ssid) memcpy(g_scan_ssid, ssid, g_scan_ssid_len); unlock(); return 0; }'
    scan_api_new = (
        'int nw_sta_scan_frequencies(const uint8_t *ssid, size_t len, const uint32_t *mhz, size_t count) {\n'
        '  if (len > 32u) len = 32u;\n'
        '  if (count > NW_WIFI_SCAN_FREQUENCIES_MAX) count = NW_WIFI_SCAN_FREQUENCIES_MAX;\n'
        '  lock();\n'
        '  if (g_req.kind != REQ_CONNECT) g_req.kind = REQ_SCAN;\n'
        '  g_scan_directed = len != 0u; g_scan_ssid_len = (u8)len;\n'
        '  if (ssid && len) memcpy(g_scan_ssid, ssid, len);\n'
        '  g_scan_nfreqs = (mhz && count) ? count : 0u;\n'
        '  if (g_scan_nfreqs) memcpy(g_scan_freqs, mhz, g_scan_nfreqs * sizeof(uint32_t));\n'
        '  unlock();\n'
        '  return 0;\n'
        '}\n'
        'int nw_wifi_scan(const uint8_t *ssid, size_t len) { return nw_sta_scan_frequencies(ssid, len, 0, 0); }'
    )
    assert scan_api_old in sta, 'nw_sta.c missing nw_wifi_scan anchor'
    sta = sta.replace(scan_api_old, scan_api_new, 1)

    scan_run_old = (
        '    if (kind == REQ_SCAN) do_scan(g_scan_directed ? g_scan_ssid : 0, g_scan_directed ? g_scan_ssid_len : 0);\n'
        '    else if (kind == REQ_CONNECT && g_scan_running) {   /* the radio leaves the channel while it scans: the join waits for the scan\'s end */\n'
        '      if (!g_connect_waits) { g_connect_waits = 1; lx_log(6, "wifi: join waits for the running scan, which is cancelled"); g_ops->cancel_hw_scan(g_hw, g_vif); } }\n'
        '    else if (kind == REQ_CONNECT) start_connect();\n'
        '    if (g_connect_waits && !g_scan_running) { g_connect_waits = 0; start_connect(); }'
    )
    scan_run_new = (
        '    if (kind == REQ_SCAN) {\n'
        '      if (g_scan_running) {\n'
        '        int want_preempt = 0;\n'
        '        lock();\n'
        '        g_scan_pending = 1;\n'
        '        g_scan_pend_directed = g_scan_directed;\n'
        '        g_scan_pend_ssid_len = g_scan_ssid_len;\n'
        '        if (g_scan_ssid_len) memcpy(g_scan_pend_ssid, g_scan_ssid, g_scan_ssid_len);\n'
        '        g_scan_pend_nfreqs = g_scan_nfreqs;\n'
        '        if (g_scan_nfreqs) memcpy(g_scan_pend_freqs, g_scan_freqs, g_scan_nfreqs * sizeof(uint32_t));\n'
        '        want_preempt = (!g_scan_active_targeted && (g_scan_nfreqs > 0u || g_scan_directed));\n'
        '        unlock();\n'
        '        if (want_preempt && g_ops && g_ops->cancel_hw_scan) {\n'
        '          lx_log(6, "wifi: preempting wildcard scan for targeted scan (%u ch)", (unsigned)g_scan_pend_nfreqs);\n'
        '          g_ops->cancel_hw_scan(g_hw, g_vif);\n'
        '        }\n'
        '      } else {\n'
        '        do_scan(g_scan_directed ? g_scan_ssid : 0, g_scan_directed ? g_scan_ssid_len : 0);\n'
        '      }\n'
        '    }\n'
        '    else if (kind == REQ_CONNECT && g_scan_running) {   /* the radio leaves the channel while it scans: the join waits for the scan\'s end */\n'
        '      g_scan_pending = 0;\n'
        '      if (!g_connect_waits) { g_connect_waits = 1; lx_log(6, "wifi: join waits for the running scan, which is cancelled"); g_ops->cancel_hw_scan(g_hw, g_vif); } }\n'
        '    else if (kind == REQ_CONNECT) { g_scan_pending = 0; start_connect(); }\n'
        '    if (g_connect_waits && !g_scan_running) { g_connect_waits = 0; start_connect(); }\n'
        '    else if (g_scan_pending && !g_scan_running && !g_connect_waits) {\n'
        '      lock();\n'
        '      g_scan_pending = 0;\n'
        '      g_scan_directed = g_scan_pend_directed;\n'
        '      g_scan_ssid_len = g_scan_pend_ssid_len;\n'
        '      if (g_scan_ssid_len) memcpy(g_scan_ssid, g_scan_pend_ssid, g_scan_ssid_len);\n'
        '      g_scan_nfreqs = g_scan_pend_nfreqs;\n'
        '      if (g_scan_nfreqs) memcpy(g_scan_freqs, g_scan_pend_freqs, g_scan_nfreqs * sizeof(uint32_t));\n'
        '      unlock();\n'
        '      do_scan(g_scan_directed ? g_scan_ssid : 0, g_scan_directed ? g_scan_ssid_len : 0);\n'
        '    }'
    )
    assert scan_run_old in sta, 'nw_sta.c missing nw_sta_run scan/connect anchor'
    sta = sta.replace(scan_run_old, scan_run_new, 1)

    hb_old = '  if (f || bc) { if (C.hb_quiet) lx_log(6, "wifi: frames arrive again after %u quiet seconds", C.hb_quiet); C.hb_quiet = 0; if (n % 10) return; nw_wifi_htt_stats(37); }'
    hb_new = '  if (f || bc) { if (C.hb_quiet) lx_log(6, "wifi: frames arrive again after %u quiet seconds", C.hb_quiet); C.hb_quiet = 0; return; }'
    assert hb_old in sta, 'nw_sta.c missing heartbeat anchor'
    sta = sta.replace(hb_old, hb_new, 1)

    ready_old = '  INIT_DELAYED_WORK(&g_timer, timer_fn);\n  g_req.kind = REQ_SCAN;'
    ready_new = '  (void)yudi_tx_ring_ensure();\n  INIT_DELAYED_WORK(&g_timer, timer_fn);\n  g_req.kind = REQ_SCAN;'
    assert ready_old in sta, 'nw_sta.c missing nw_sta_ready anchor'
    sta = sta.replace(ready_old, ready_new, 1)

    # Linux v7.0 ath11k implements .bss_info_changed (NOT .link_info_changed or .vif_cfg_changed,
    # which are ath12k MLO-only ops and NULL in ath11k_ops -> EL1 NULL jump panic on join!).
    # Keep IE_MAX=384 matching upstream Ath12kWifi (raising IE_MAX to 1024 caused ath11k
    # WCN6855 to negotiate 80MHz VHT peer_assoc where EAPOL/multicast worked but DHCP TX/RX
    # received 0 replies on stage51-v7), while keeping yudi_copy_bss_ies() TLV-safe bounds check.
    ie_packer = (
        'static void yudi_copy_bss_ies(u8 *dst, u16 cap, const u8 *src, u16 slen, u16 *out_len) {\n'
        '    if (slen <= cap) { memcpy(dst, src, slen); *out_len = slen; return; }\n'
        '    u16 d = 0;\n'
        '    for (u16 o = 0; o + 2u <= slen; ) {\n'
        '        u16 tlen = (u16)(2u + src[o + 1u]);\n'
        '        if (o + tlen > slen) break;\n'
        '        int keep = (src[o] != 221u) ||\n'
        '                   (tlen >= 6u && src[o + 2u] == 0x00u && src[o + 3u] == 0x50u && src[o + 4u] == 0xf2u);\n'
        '        if (keep && d + tlen <= cap) { memcpy(dst + d, src + o, tlen); d += tlen; }\n'
        '        o += tlen;\n'
        '    }\n'
        '    for (u16 o = 0; o + 2u <= slen; ) {\n'
        '        u16 tlen = (u16)(2u + src[o + 1u]);\n'
        '        if (o + tlen > slen) break;\n'
        '        int other = (src[o] == 221u) &&\n'
        '                    !(tlen >= 6u && src[o + 2u] == 0x00u && src[o + 3u] == 0x50u && src[o + 4u] == 0xf2u);\n'
        '        if (other && d + tlen <= cap) { memcpy(dst + d, src + o, tlen); d += tlen; }\n'
        '        o += tlen;\n'
        '    }\n'
        '    *out_len = d;\n'
        '}\n'
    )
    old_bss_copy = 'o->ie_len = b->ie_len; memcpy(o->ie, b->ie, b->ie_len);'
    new_bss_copy = 'yudi_copy_bss_ies(o->ie, (u16)sizeof(o->ie), b->ie, b->ie_len, &o->ie_len);'
    assert old_bss_copy in sta, 'nw_sta.c missing nw_wifi_bss_get ie copy'
    sta = sta.replace(old_bss_copy, new_bss_copy, 1)
    sta_helper = (
        ie_packer
        + 'static inline void yudi_link_info_changed(struct ieee80211_hw *hw, struct ieee80211_vif *vif, '
        'struct ieee80211_bss_conf *conf, u64 changed) {\n'
        '    if (g_ops->link_info_changed) g_ops->link_info_changed(hw, vif, conf, changed);\n'
        '    else if (g_ops->bss_info_changed) g_ops->bss_info_changed(hw, vif, conf, changed);\n'
        '}\n'
        'static inline void yudi_vif_cfg_changed(struct ieee80211_hw *hw, struct ieee80211_vif *vif, u64 changed) {\n'
        '    if (g_ops->vif_cfg_changed) g_ops->vif_cfg_changed(hw, vif, changed);\n'
        '    else if (g_ops->bss_info_changed) g_ops->bss_info_changed(hw, vif, &vif->bss_conf, changed);\n'
        '}\n'
    )
    sta = sta.replace('static void tx_frame(', sta_helper + 'static void tx_frame(', 1)
    assert 'g_ops->link_info_changed(' in sta and 'g_ops->vif_cfg_changed(' in sta
    sta = sta.replace('g_ops->link_info_changed(', 'yudi_link_info_changed(')
    sta = sta.replace('g_ops->vif_cfg_changed(', 'yudi_vif_cfg_changed(')
    # 802.11n/ac Block Ack (ADDBA Request / DELBA) support so the 5GHz AP enables
    # A-MPDU RX aggregation instead of throttling downloads to unaggregated single MPDUs!
    addba_anchor = '  if ((ieee80211_is_deauth(m->frame_control) || ieee80211_is_disassoc(m->frame_control)) && C.state >= NW_STA_AUTH) {'
    addba_handler = (
        '  if (ieee80211_is_action(m->frame_control) && C.state == NW_STA_UP && C.sta && skb->len >= 26) {\n'
        '    const u8 *act = skb->data + 24;\n'
        '    if (act[0] == 3u && act[1] == 0u && skb->len >= 33) { /* WLAN_CATEGORY_BACK / ADDBA_REQ */\n'
        '      u8 dialog = act[2];\n'
        '      u16 capab = (u16)act[3] | ((u16)act[4] << 8);\n'
        '      u16 timeout = (u16)act[5] | ((u16)act[6] << 8);\n'
        '      u16 ssn = (u16)(((u16)act[7] | ((u16)act[8] << 8)) >> 4);\n'
        '      u16 tid = (capab >> 2) & 0xfu;\n'
        '      u16 buf = (capab >> 6) & 0x3ffu;\n'
        '      if (buf == 0u || buf > 64u) buf = 64u;\n'
        '      int rc = -EOPNOTSUPP;\n'
        '      if (g_ops->ampdu_action) {\n'
        '        struct ieee80211_ampdu_params ap;\n'
        '        memset(&ap, 0, sizeof ap);\n'
        '        ap.action = IEEE80211_AMPDU_RX_START;\n'
        '        ap.sta = C.sta; ap.tid = tid; ap.ssn = ssn; ap.buf_size = buf;\n'
        '        ap.amsdu = (capab & 1u) != 0u; ap.timeout = timeout;\n'
        '        rc = g_ops->ampdu_action(g_hw, g_vif, &ap);\n'
        '      }\n'
        '      lx_log(6, "wifi: addba tid %u buf %u ssn %u rc %d", tid, buf, ssn, rc);\n'
        '      struct sk_buff *resp = new_frame(64);\n'
        '      if (resp) {\n'
        '        mgmt_header(resp, IEEE80211_FTYPE_MGMT | IEEE80211_STYPE_ACTION);\n'
        '        u8 *p = skb_put(resp, 9);\n'
        '        u16 status = (rc == 0) ? 0u : 37u;\n'
        '        u16 rcap = (u16)((capab & 0x3fu) | ((buf & 0x3ffu) << 6));\n'
        '        p[0] = 3u; p[1] = 1u; p[2] = dialog;\n'
        '        p[3] = (u8)(status & 0xffu); p[4] = (u8)(status >> 8);\n'
        '        p[5] = (u8)(rcap & 0xffu); p[6] = (u8)(rcap >> 8);\n'
        '        p[7] = (u8)(timeout & 0xffu); p[8] = (u8)(timeout >> 8);\n'
        '        tx_frame(resp);\n'
        '      }\n'
        '      return;\n'
        '    } else if (act[0] == 3u && act[1] == 2u && skb->len >= 30 && g_ops->ampdu_action) { /* DELBA */\n'
        '      u16 dparam = (u16)act[2] | ((u16)act[3] << 8);\n'
        '      struct ieee80211_ampdu_params ap;\n'
        '      memset(&ap, 0, sizeof ap);\n'
        '      ap.action = IEEE80211_AMPDU_RX_STOP;\n'
        '      ap.sta = C.sta; ap.tid = (dparam >> 12) & 0xfu;\n'
        '      (void)g_ops->ampdu_action(g_hw, g_vif, &ap);\n'
        '      return;\n'
        '    }\n'
        '  }\n'
    )
    assert addba_anchor in sta, 'nw_sta.c missing deauth/disassoc anchor for ADDBA'
    sta = sta.replace(addba_anchor, addba_handler + addba_anchor, 1)

    # Stage 140: WCN6855 hardware 802.11 Dynamic Power Save hook driven strictly from top-level
    # wifiWorker() (NEVER inside finish_authorized() / pollWorker() where WMI wait reenters lx_pump).
    ps_ctrl = (
        'static int g_yudi_wifi_ps = 0;\n'
        'void nw_wifi_set_ps(int enable) {\n'
        '  g_yudi_wifi_ps = enable ? 1 : 0;\n'
        '  if (C.state == NW_STA_UP && g_hw && g_vif) {\n'
        '    bool want = g_yudi_wifi_ps != 0;\n'
        '    if (g_vif->cfg.ps != want) {\n'
        '      g_hw->conf.dynamic_ps_timeout = 100;\n'
        '      g_vif->cfg.ps = want;\n'
        '      yudi_vif_cfg_changed(g_hw, g_vif, BSS_CHANGED_PS);\n'
        '      lx_log(6, "wifi: 802.11 dynamic PS %s (100 ms)", want ? "enabled" : "disabled");\n'
        '    }\n'
        '  }\n'
        '}\n'
    )
    finish_old = '  lx_log(6, "wifi: connected"); connect_done(NW_RES_OK); }'
    assert finish_old in sta, 'nw_sta.c missing finish_authorized anchor for 802.11 PS'
    sta = sta.replace('static void finish_authorized(void) {', ps_ctrl + 'static void finish_authorized(void) {', 1)

    teardown_ps_old = 'if (g_vif->cfg.assoc) { g_vif->cfg.assoc = false; g_vif->cfg.aid = 0; yudi_vif_cfg_changed(g_hw, g_vif, BSS_CHANGED_ASSOC); }'
    teardown_ps_new = (
        'if (g_vif->cfg.ps) { g_vif->cfg.ps = false; yudi_vif_cfg_changed(g_hw, g_vif, BSS_CHANGED_PS); }\n'
        '    if (g_vif->cfg.assoc) { g_vif->cfg.assoc = false; g_vif->cfg.aid = 0; yudi_vif_cfg_changed(g_hw, g_vif, BSS_CHANGED_ASSOC); }'
    )
    assert teardown_ps_old in sta, 'nw_sta.c missing teardown assoc anchor for 802.11 PS'
    sta = sta.replace(teardown_ps_old, teardown_ps_new, 1)

    # Stage 138b/139: clean up previous GTK/PTK key slot on WPA2 rekey AND encrypt Group Key
    # Handshake M2 replies with PTK via tx_eth() once authorized (C.state == NW_STA_UP && C.ptk_key).
    send_eapol_old = 'static void send_eapol(const struct eapol_key *k, unsigned total) {\n  struct sk_buff *skb = new_frame(total + 64); if (!skb) return;'
    send_eapol_new = (
        'static void send_eapol(const struct eapol_key *k, unsigned total) {\n'
        '  if (C.state == NW_STA_UP && C.ptk_key && total <= 512u) {\n'
        '    u8 eth[14 + 512];\n'
        '    memcpy(eth, C.ap.bssid, 6); memcpy(eth + 6, g_vif->addr, 6);\n'
        '    eth[12] = 0x88; eth[13] = 0x8e;\n'
        '    memcpy(eth + 14, k, total);\n'
        '    tx_eth(eth, 14u + total);\n'
        '    return;\n'
        '  }\n'
        '  struct sk_buff *skb = new_frame(total + 64); if (!skb) return;'
    )
    assert send_eapol_old in sta, 'nw_sta.c missing send_eapol anchor'
    sta = sta.replace(send_eapol_old, send_eapol_new, 1)

    gtk_rekey_old = '  if (pairwise) { C.ptk_key = kc; } else { C.gtk_key = kc; }'
    gtk_rekey_new = (
        '  if (pairwise) {\n'
        '    if (C.ptk_key && C.ptk_key != kc) lx_free(C.ptk_key);\n'
        '    C.ptk_key = kc;\n'
        '  } else {\n'
        '    if (C.gtk_key && C.gtk_key != kc) {\n'
        '      if (C.gtk_key->keyidx != idx) (void)g_ops->set_key(g_hw, DISABLE_KEY, g_vif, 0, C.gtk_key);\n'
        '      lx_free(C.gtk_key);\n'
        '    }\n'
        '    C.gtk_key = kc;\n'
        '  }'
    )
    assert gtk_rekey_old in sta, 'nw_sta.c missing install_key gtk anchor'
    sta = sta.replace(gtk_rekey_old, gtk_rekey_new, 1)

    sta += (
        '\nstruct ieee80211_vif *nw_wifi_sta_vif(void) { return g_vif; }\n'
    )
    (out / 'nw_sta_yudi.c').write_text(sta)

    # Boost lx_rt.c per-pump timer/hrtimer/work budgets (64 -> 256) so heavy RX/TX NAPI + CE
    # bursts never stall mid-transfer.
    lx_rt = (shared / 'shim/src/lx_rt.c').read_text()
    for old_b, new_b in (
        ('for (unsigned budget = 0; budget < 64; budget++) {', 'for (unsigned budget = 0; budget < 256; budget++) {'),
        ('for (int budget = 64; budget > 0; budget--) {', 'for (int budget = 256; budget > 0; budget--) {'),
    ):
        assert old_b in lx_rt, f'lx_rt.c missing budget anchor: {old_b}'
        lx_rt = lx_rt.replace(old_b, new_b)
    (out / 'lx_rt_yudi.c').write_text(lx_rt)

    pinned = out / 'pinned'
    pinned.mkdir(exist_ok=True)
    # Match Ath12kWifi tools/pin-headers.sh: public Linux headers used as-is.
    inputs = {
        'linux/mhi.h': 'linux/mhi.h',
        'linux/ieee80211.h': 'linux/ieee80211.h',
        'linux/soc/qcom/qmi.h': 'linux/soc/qcom/qmi.h',
        'linux/jhash.h': 'linux/jhash.h',
        'linux/netdev_features.h': 'linux/netdev_features.h',
        'linux/kconfig.h': 'linux/kconfig.h',
        'linux/rbtree.h': 'linux/rbtree.h',
        'linux/rbtree_types.h': 'linux/rbtree_types.h',
        'linux/rbtree_augmented.h': 'linux/rbtree_augmented.h',
        'linux/once_lite.h': 'linux/once_lite.h',
        'linux/fips.h': 'linux/fips.h',
        'linux/if_arp.h': 'linux/if_arp.h',
        'uapi/linux/if_arp.h': 'uapi/linux/if_arp.h',
        'kunit/visibility.h': 'kunit/visibility.h',
        'kunit/static_stub.h': 'kunit/static_stub.h',
        'crypto/arc4.h': 'crypto/arc4.h',
        'crypto/aes.h': 'crypto/aes.h',
        'linux/acpi_amd_wbrf.h': 'linux/acpi_amd_wbrf.h',
        'linux/mpls.h': 'linux/mpls.h',
        'uapi/linux/mpls.h': 'uapi/linux/mpls.h',
        'linux/device/faux.h': 'linux/device/faux.h',
        'linux/units.h': 'linux/units.h',
        'net/cfg80211-wext.h': 'net/cfg80211-wext.h',
        'net/cfg80211.h': 'net/cfg80211.h',
        'net/regulatory.h': 'net/regulatory.h',
        'net/codel.h': 'net/codel.h',
        'net/codel_impl.h': 'net/codel_impl.h',
        'net/ieee80211_radiotap.h': 'net/ieee80211_radiotap.h',
        'net/fq.h': 'net/fq.h',
        'net/fq_impl.h': 'net/fq_impl.h',
        'net/dropreason.h': 'net/dropreason.h',
        'net/dropreason-core.h': 'net/dropreason-core.h',
        'linux/nl80211.h': 'uapi/linux/nl80211.h',
        'linux/rfkill.h': 'uapi/linux/rfkill.h',
        'uapi/linux/rfkill.h': 'uapi/linux/rfkill.h',
        'net/mac80211.real.h': 'net/mac80211.h',
    }
    inputs.update({
        str(f.relative_to(linux / 'include')): str(f.relative_to(linux / 'include'))
        for f in (linux / 'include/linux').glob('ieee80211-*.h')
    })
    for target_rel, src_rel in inputs.items():
        src = linux / 'include' / src_rel
        if not src.is_file():
            raise RuntimeError(f'Missing Linux header: {src}')
        dest = pinned / target_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() or dest.is_symlink():
            dest.unlink()
        dest.symlink_to(src)

    netdevice = (linux / 'include/linux/netdevice.h').read_text()
    blocks = []
    for name in ('netdev_priv_flags', 'netdev_stat_type', 'netdev_cmd'):
        match = re.search(r'enum ' + name + r'\s*\{.*?\};', netdevice, re.S)
        if not match:
            raise RuntimeError(f'missing upstream netdevice enum: {name}')
        blocks.append(match.group())
    enums = pinned / 'linux/netdevice_enums.h'
    enums.parent.mkdir(parents=True, exist_ok=True)
    if enums.exists() or enums.is_symlink():
        enums.unlink()
    enums.write_text(
        '/* SPDX-License-Identifier: GPL-2.0 */\n'
        '#ifndef NW_NETDEVICE_ENUMS_H\n#define NW_NETDEVICE_ENUMS_H\n'
        + '\n'.join(blocks)
        + '\n#endif\n'
    )

    mhi = out / 'mhi'
    mhi.mkdir(exist_ok=True)
    for name in ('init.c', 'main.c', 'pm.c', 'boot.c', 'internal.h'):
        dest = mhi / name
        if dest.exists() or dest.is_symlink():
            dest.unlink()
        dest.symlink_to(linux / 'drivers/bus/mhi/host' / name)
    (mhi / 'trace.h').write_text((shared / 'shim/mhi/trace.h').read_text())

    common = out / 'common.h'
    if common.exists() or common.is_symlink():
        common.unlink()
    common.symlink_to(linux / 'drivers/bus/mhi/common.h')

    clang = subprocess.check_output(['xcrun', '-f', 'clang'], text=True).strip()
    resource = subprocess.check_output([clang, '-print-resource-dir'], text=True).strip() + '/include'
    overlay = ROOT / 'drivers/YudiAth11k/compat'
    flags = [
        '-target', a.target, '-mkernel', '-O2', '-g0', '-ffreestanding',
        '-fno-builtin', '-fno-common', '-fno-strict-aliasing', '-fwrapv', '-fno-stack-protector',
        '-fno-delete-null-pointer-checks', '-mgeneral-regs-only', '-std=gnu11',
        '-Wno-incompatible-pointer-types', '-Wno-error', '-Wno-unused-value',
        '-nostdinc', '-isystem', str(shared / 'shim/libc'), '-isystem', resource,
        '-I', str(overlay), '-include', 'PongCompat.h',
        '-I', str(shared / 'shim/include'),
        '-I', str(shared / 'include'),
        '-I', str(pinned),
        '-I', str(shared / 'src'),
        '-I', str(gen),
        '-I', str(out),
        '-I', str(source.parent),
        '-DCONFIG_ATH11K_PCI=1',
        '-DLX_BOOT_SETTLE_MS=0',
    ]

    ath = 'core hal hal_tx hal_rx wmi mac reg htc qmi dp dp_tx dp_rx ce peer dbring hw pcic fw p2p mhi pci'.split()
    jobs = [(gen / f'{n}.c', out / f'ath11k_{n}.o', []) for n in ath]
    jobs += [(mhi / f'{n}.c', out / f'mhi_{n}.o', ['-I', str(mhi)]) for n in ('init', 'main', 'pm', 'boot')]
    common_sources = [
        'src/nw_crypto.c', 'src/nw_mac80211.c', 'src/nw_net.c', 'src/nw_netdev.c',
        'src/nw_events.c', 'src/nw_pci.c',
        'src/nw_qrtr.c', 'src/nw_qrtr_mhi.c', 'src/nw_sta.c',
        'shim/src/lx_rt.c', 'shim/src/mhi_hook.c',
    ]
    jobs += [
        (
            (out / 'nw_sta_yudi.c') if n == 'src/nw_sta.c'
            else (out / 'nw_mac80211_yudi.c') if n == 'src/nw_mac80211.c'
            else (out / 'lx_rt_yudi.c') if n == 'shim/src/lx_rt.c'
            else shared / n,
            out / f'shared_{Path(n).stem}.o',
            [],
        )
        for n in common_sources
    ]
    jobs += [(linux / f'drivers/soc/qcom/{n}.c', out / f'{n}.o', []) for n in ('qmi_interface', 'qmi_encdec')]
    jobs += [(linux / 'lib/rbtree.c', out / 'rbtree.o', [])]
    jobs += [(ROOT / 'drivers/YudiAth11k/PongAth11k.c', out / 'PongAth11k.o', ['-I', str(ROOT / 'package'), '-I', str(ROOT / 'drivers/YudiAth11k')])]
    jobs += [(ROOT / 'drivers/YudiAth11k/YudiWifiAbi.c', out / 'YudiWifiAbi.o', [])]
    jobs += [(ROOT / 'drivers/YudiAth11k/YudiAwdlRadio.c', out / 'YudiAwdlRadio.o',
              ['-I', str(ROOT / 'package'), '-I', str(ROOT / 'drivers/YudiAth11k')])]

    def compile_one(job):
        src, obj, extra = job
        cmd = [clang, *flags, *extra, '-c', str(src), '-o', str(obj)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        (out / f'{obj.stem}.log').write_text(r.stdout + r.stderr)
        return obj.name if r.returncode else None

    with ThreadPoolExecutor(a.jobs) as pool:
        failed = [r for r in pool.map(compile_one, jobs) if r]
    if failed:
        for name in failed:
            logf = out / f'{Path(name).stem}.log'
            if logf.is_file():
                sys.stderr.write(f'=== {name} compile log ===\n{logf.read_text()}\n')
        raise SystemExit('ath11k compile failures: ' + ', '.join(failed))

    linked = out / 'ath11k-combined.o'
    ld_arch = 'arm64e' if a.target.startswith('arm64e') else 'arm64'
    subprocess.run(['xcrun', 'ld', '-r', '-arch', ld_arch, *[str(o) for _, o, _ in jobs], '-o', str(linked)], check=True)

    nm = find_llvm_tool('llvm-nm')
    objcopy = find_llvm_tool('llvm-objcopy')
    undefined = subprocess.check_output([nm, '-u', '-j', str(linked)], text=True).splitlines()
    allowed = {
        '_PongWifiRandom', '_bzero', '_memcmp', '_memcpy', '_memmove', '_memset',
        '_snprintf', '_strchr', '_strcmp', '_strlen', '_strncmp', '_strncpy', '_strtoul', '_vsnprintf',
    }
    extra_undef = set(undefined) - allowed
    if extra_undef:
        raise RuntimeError(f'Unimplemented ath11k imports: {sorted(extra_undef)}')

    exports = {'_PongWifiRandom', '_nw_wifi_where'}
    defined = subprocess.check_output([nm, '--defined-only', '--extern-only', '-j', str(linked)], text=True).splitlines()
    renames = {n: '_pong11_' + n[1:] for n in defined if not n.startswith('_nw_wifi_') and n not in exports}
    mapping = out / 'symbol-map.txt'
    mapping.write_text(''.join(f'{k} {v}\n' for k, v in renames.items()))

    namespaced = out / 'YudiAth11k-linked.o'
    subprocess.run([objcopy, f'--redefine-syms={mapping}', str(linked), str(namespaced)], check=True)

    archive = out / 'libYudiAth11k.a'
    archive.unlink(missing_ok=True)
    subprocess.run(['xcrun', 'libtool', '-static', '-o', str(archive), str(namespaced)], check=True)
    (out / 'build-report.json').write_text(json.dumps({
        'board': 'Xiaomi Pad 6 Max 14 (yudi, SM8475, QCA6490)',
        'target': a.target,
        'archive': str(archive),
        'firmware_source': 'live UFS modem_a FAT (zero embedded blobs)',
    }, indent=2) + '\n')
    print(f'OBJ {namespaced}')
    print(f'ARCHIVE {archive}')


if __name__ == '__main__':
    main()
