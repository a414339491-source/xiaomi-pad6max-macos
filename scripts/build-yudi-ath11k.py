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


def _replace_once(text: str, old: str, new: str, label: str) -> str:
    n = text.count(old)
    if n != 1:
        raise RuntimeError(f'{label}: expected 1 anchor match, found {n}')
    return text.replace(old, new, 1)


def patch_ath11k_core_h(core_h_source: str) -> str:
    """Add per-skb AWDL HWDP flags and per-vif awdl_dp flag to ath11k core.h."""
    core_h_source = _replace_once(
        core_h_source,
        '\tATH11K_SKB_HW_80211_ENCAP = BIT(0),\n'
        '\tATH11K_SKB_CIPHER_SET = BIT(1),\n'
        '};',
        '\tATH11K_SKB_HW_80211_ENCAP = BIT(0),\n'
        '\tATH11K_SKB_CIPHER_SET = BIT(1),\n'
        '\tATH11K_SKB_AWDL_DP = BIT(6),\n'
        '\tATH11K_SKB_AWDL_RAW = BIT(7),\n'
        '};',
        'core.h ath11k_skb_flags AWDL_DP/AWDL_RAW',
    )
    core_h_source = _replace_once(
        core_h_source,
        '\tbool is_started;\n'
        '\tbool is_up;',
        '\tbool is_started;\n'
        '\tbool is_up;\n'
        '\tbool awdl_dp;',
        'core.h ath11k_vif awdl_dp',
    )
    return core_h_source


def patch_ath11k_peer(peer_source: str) -> str:
    """Preserve BSS anchor ast_hash/ast_idx when adding TDLS/unicast AWDL HWDP peers in peer.c."""
    peer_source = _replace_once(
        peer_source,
        '\tif (arvif->vif->type == NL80211_IFTYPE_STATION) {\n'
        '\t\tarvif->ast_hash = peer->ast_hash;\n'
        '\t\tarvif->ast_idx = peer->hw_peer_id;\n'
        '\t}',
        '\tif (arvif->vif->type == NL80211_IFTYPE_STATION &&\n'
        '\t    (!arvif->awdl_dp || ether_addr_equal(param->peer_addr, arvif->bssid))) {\n'
        '\t\tarvif->ast_hash = peer->ast_hash;\n'
        '\t\tarvif->ast_idx = peer->hw_peer_id;\n'
        '\t}',
        'peer.c ath11k_peer_create awdl_dp ast_hash guard',
    )
    return peer_source


def patch_ath11k_dp_tx(dp_tx_source: str) -> str:
    """Enable per-skb AWDL HWDP TX encap & safe completion interception in dp_tx.c."""
    dp_tx_source = _replace_once(
        dp_tx_source,
        '\tif (test_bit(ATH11K_FLAG_RAW_MODE, &ab->dev_flags))\n'
        '\t\treturn HAL_TCL_ENCAP_TYPE_RAW;',
        '\tif (test_bit(ATH11K_FLAG_RAW_MODE, &ab->dev_flags) ||\n'
        '\t    (ATH11K_SKB_CB(skb)->flags & ATH11K_SKB_AWDL_RAW))\n'
        '\t\treturn HAL_TCL_ENCAP_TYPE_RAW;',
        'dp_tx.c ath11k_dp_tx_get_encap_type AWDL_RAW',
    )
    dp_tx_source = _replace_once(
        dp_tx_source,
        '\tcase HAL_TCL_ENCAP_TYPE_RAW:\n'
        '\t\tif (!test_bit(ATH11K_FLAG_RAW_MODE, &ab->dev_flags)) {',
        '\tcase HAL_TCL_ENCAP_TYPE_RAW:\n'
        '\t\tif (!test_bit(ATH11K_FLAG_RAW_MODE, &ab->dev_flags) &&\n'
        '\t\t    !(skb_cb->flags & ATH11K_SKB_AWDL_RAW)) {',
        'dp_tx.c ath11k_dp_tx RAW case AWDL_RAW',
    )
    dp_tx_source = _replace_once(
        dp_tx_source,
        '\t\t} else {\n'
        '\t\t\tti.encrypt_type = HAL_ENCRYPT_TYPE_OPEN;\n'
        '\t\t}\n'
        '\t}\n'
        '\n'
        '\tti.addr_search_flags = arvif->hal_addr_search_flags;',
        '\t\t} else {\n'
        '\t\t\tti.encrypt_type = HAL_ENCRYPT_TYPE_OPEN;\n'
        '\t\t}\n'
        '\t} else if (skb_cb->flags & ATH11K_SKB_AWDL_DP) {\n'
        '\t\tti.encrypt_type = HAL_ENCRYPT_TYPE_OPEN;\n'
        '\t}\n'
        '\n'
        '\tti.addr_search_flags = arvif->hal_addr_search_flags;',
        'dp_tx.c ath11k_dp_tx AWDL_DP open encrypt_type',
    )
    dp_tx_source = _replace_once(
        dp_tx_source,
        '\tdma_unmap_single(ab->dev, skb_cb->paddr, msdu->len, DMA_TO_DEVICE);\n'
        '\tdev_kfree_skb_any(msdu);\n'
        '\n'
        '\tar = ab->pdevs[mac_id].ar;',
        '\tdma_unmap_single(ab->dev, skb_cb->paddr, msdu->len, DMA_TO_DEVICE);\n'
        '\tif (skb_cb->flags & ATH11K_SKB_AWDL_DP) {\n'
        '\t\textern void yudi_awdl_hw_dp_tx_compl_hook(int status_code);\n'
        '\t\tyudi_awdl_hw_dp_tx_compl_hook(2);\n'
        '\t}\n'
        '\tdev_kfree_skb_any(msdu);\n'
        '\n'
        '\tar = ab->pdevs[mac_id].ar;',
        'dp_tx.c ath11k_dp_tx_free_txbuf AWDL_DP compl hook',
    )
    dp_tx_source = _replace_once(
        dp_tx_source,
        '\tdma_unmap_single(ab->dev, skb_cb->paddr, msdu->len, DMA_TO_DEVICE);\n'
        '\n'
        '\tif (!skb_cb->vif) {\n'
        '\t\tieee80211_free_txskb(ar->hw, msdu);\n'
        '\t\treturn;\n'
        '\t}',
        '\tdma_unmap_single(ab->dev, skb_cb->paddr, msdu->len, DMA_TO_DEVICE);\n'
        '\n'
        '\tif (skb_cb->flags & ATH11K_SKB_AWDL_DP) {\n'
        '\t\textern void yudi_awdl_hw_dp_tx_compl_hook(int status_code);\n'
        '\t\tyudi_awdl_hw_dp_tx_compl_hook(ts->acked ? 0 : 2);\n'
        '\t\tdev_kfree_skb_any(msdu);\n'
        '\t\treturn;\n'
        '\t}\n'
        '\n'
        '\tif (!skb_cb->vif) {\n'
        '\t\tieee80211_free_txskb(ar->hw, msdu);\n'
        '\t\treturn;\n'
        '\t}',
        'dp_tx.c ath11k_dp_tx_htt_tx_complete_buf AWDL_DP intercept',
    )
    dp_tx_source = _replace_once(
        dp_tx_source,
        '\tdma_unmap_single(ab->dev, skb_cb->paddr, msdu->len, DMA_TO_DEVICE);\n'
        '\n'
        '\tif (unlikely(!rcu_access_pointer(ab->pdevs_active[ar->pdev_idx]))) {',
        '\tdma_unmap_single(ab->dev, skb_cb->paddr, msdu->len, DMA_TO_DEVICE);\n'
        '\n'
        '\tif (skb_cb->flags & ATH11K_SKB_AWDL_DP) {\n'
        '\t\textern void yudi_awdl_hw_dp_tx_compl_ext_hook(int status_code, u32 ppdu_id,\n'
        '\t\t\t\t\t\t\t      u16 peer_id, u8 try_cnt, int rate_valid,\n'
        '\t\t\t\t\t\t\t      u8 pkt_type, u8 mcs, u8 bw, u8 sgi);\n'
        '\t\tint y_st = (ts->status == HAL_WBM_TQM_REL_REASON_FRAME_ACKED) ? 0 :\n'
        '\t\t\t   (ts->status == HAL_WBM_TQM_REL_REASON_CMD_REMOVE_TX ||\n'
        '\t\t\t    ts->status == HAL_WBM_TQM_REL_REASON_CMD_REMOVE_MPDU) ? 1 :\n'
        '\t\t\t   (ts->status == HAL_WBM_TQM_REL_REASON_CMD_REMOVE_AGED_FRAMES) ? 3 : 2;\n'
        '\t\tbool y_rv = !!(ts->rate_stats & HAL_TX_RATE_STATS_INFO0_VALID);\n'
        '\t\tu8 y_pt = FIELD_GET(HAL_TX_RATE_STATS_INFO0_PKT_TYPE, ts->rate_stats);\n'
        '\t\tu8 y_mcs = FIELD_GET(HAL_TX_RATE_STATS_INFO0_MCS, ts->rate_stats);\n'
        '\t\tu8 y_bw = FIELD_GET(HAL_TX_RATE_STATS_INFO0_BW, ts->rate_stats);\n'
        '\t\tu8 y_sgi = FIELD_GET(HAL_TX_RATE_STATS_INFO0_SGI, ts->rate_stats);\n'
        '\t\tyudi_awdl_hw_dp_tx_compl_ext_hook(y_st, ts->ppdu_id, (u16)ts->peer_id,\n'
        '\t\t\t\t\t\t  (u8)ts->try_cnt, y_rv ? 1 : 0,\n'
        '\t\t\t\t\t\t  y_pt, y_mcs, y_bw, y_sgi);\n'
        '\t\tdev_kfree_skb_any(msdu);\n'
        '\t\treturn;\n'
        '\t}\n'
        '\n'
        '\tif (unlikely(!rcu_access_pointer(ab->pdevs_active[ar->pdev_idx]))) {',
        'dp_tx.c ath11k_dp_tx_complete_msdu AWDL_DP intercept',
    )
    dp_tx_source = _replace_once(
        dp_tx_source,
        '\t} else if (pkt_type == HAL_TX_RATE_STATS_PKT_TYPE_11AC) {\n'
        '\t\tif (mcs > 9) {\n'
        '\t\t\tath11k_warn(ab, "Invalid VHT mcs index %d\\n", mcs);\n'
        '\t\t\tgoto err_out;\n'
        '\t\t}\n'
        '\n'
        '\t\tarsta->txrate.mcs = mcs;\n'
        '\t\tarsta->txrate.flags = RATE_INFO_FLAGS_VHT_MCS;\n'
        '\t\tif (sgi)\n'
        '\t\t\tarsta->txrate.flags |= RATE_INFO_FLAGS_SHORT_GI;\n'
        '\t} else if (pkt_type == HAL_TX_RATE_STATS_PKT_TYPE_11AX) {\n'
        '\t\tif (mcs > 11) {\n'
        '\t\t\tath11k_warn(ab, "Invalid HE mcs index %d\\n", mcs);\n'
        '\t\t\tgoto err_out;\n'
        '\t\t}\n'
        '\n'
        '\t\tarsta->txrate.mcs = mcs;\n'
        '\t\tarsta->txrate.flags = RATE_INFO_FLAGS_HE_MCS;\n'
        '\t\tarsta->txrate.he_gi = ath11k_mac_he_gi_to_nl80211_he_gi(sgi);\n'
        '\t}',
        '\t} else if (pkt_type == HAL_TX_RATE_STATS_PKT_TYPE_11AC) {\n'
        '\t\tif (mcs > 11) {\n'
        '\t\t\tath11k_warn(ab, "Invalid VHT mcs index %d\\n", mcs);\n'
        '\t\t\tgoto err_out;\n'
        '\t\t}\n'
        '\n'
        '\t\tarsta->txrate.mcs = min_t(u8, mcs, ATH11K_VHT_MCS_MAX);\n'
        '\t\tarsta->txrate.flags = RATE_INFO_FLAGS_VHT_MCS;\n'
        '\t\tif (sgi)\n'
        '\t\t\tarsta->txrate.flags |= RATE_INFO_FLAGS_SHORT_GI;\n'
        '\t} else if (pkt_type == HAL_TX_RATE_STATS_PKT_TYPE_11AX) {\n'
        '\t\tif (mcs > 13) {\n'
        '\t\t\tath11k_warn(ab, "Invalid HE mcs index %d\\n", mcs);\n'
        '\t\t\tgoto err_out;\n'
        '\t\t}\n'
        '\n'
        '\t\tarsta->txrate.mcs = min_t(u8, mcs, ATH11K_HE_MCS_MAX);\n'
        '\t\tarsta->txrate.flags = RATE_INFO_FLAGS_HE_MCS;\n'
        '\t\tarsta->txrate.he_gi = ath11k_mac_he_gi_to_nl80211_he_gi(sgi);\n'
        '\t}',
        'dp_tx.c ath11k_dp_tx_update_txcompl 1024QAM/4096QAM clamp',
    )
    return dp_tx_source


def patch_ath11k_wmi(wmi_source: str) -> str:
    """Apply fail-fast Track A AWDL off-channel TX/RX/scan patches to Linux v7.0 ath11k wmi.c."""
    # 1. WMI TLV policy for WMI_TAG_OFFCHAN_DATA_TX_COMPL_EVENT
    wmi_source = _replace_once(
        wmi_source,
        '\t[WMI_TAG_MGMT_TX_COMPL_EVENT]\n\t\t= { .min_len = sizeof(struct wmi_mgmt_tx_compl_event) },',
        '\t[WMI_TAG_MGMT_TX_COMPL_EVENT]\n\t\t= { .min_len = sizeof(struct wmi_mgmt_tx_compl_event) },\n'
        '\t[WMI_TAG_OFFCHAN_DATA_TX_COMPL_EVENT]\n\t\t= { .min_len = 3 * sizeof(u32) },',
        'wmi.c wmi_tlv_policies OFFCHAN_DATA_TX_COMPL_EVENT',
    )

    # 2. ath11k_wmi_mgmt_send: off-channel unicast data -> WMI_OFFCHAN_DATA_TX_SEND_CMDID + chanfreq fallback
    wmi_source = _replace_once(
        wmi_source,
        '\tcmd = (struct wmi_mgmt_send_cmd *)skb->data;\n'
        '\tcmd->tlv_header = FIELD_PREP(WMI_TLV_TAG, WMI_TAG_MGMT_TX_SEND_CMD) |\n'
        '\t\t\t  FIELD_PREP(WMI_TLV_LEN, sizeof(*cmd) - TLV_HDR_SIZE);\n'
        '\tcmd->vdev_id = vdev_id;\n'
        '\tcmd->desc_id = buf_id;\n'
        '\tcmd->chanfreq = ath11k_wmi_mgmt_get_freq(ar, info);\n'
        '\tcmd->paddr_lo = lower_32_bits(ATH11K_SKB_CB(frame)->paddr);\n'
        '\tcmd->paddr_hi = upper_32_bits(ATH11K_SKB_CB(frame)->paddr);\n'
        '\tcmd->frame_len = frame->len;\n'
        '\tcmd->buf_len = buf_len;\n'
        '\tcmd->tx_params_valid = !!tx_params_valid;\n'
        '\n'
        '\tframe_tlv = (struct wmi_tlv *)(skb->data + sizeof(*cmd));\n'
        '\tframe_tlv->header = FIELD_PREP(WMI_TLV_TAG, WMI_TAG_ARRAY_BYTE) |\n'
        '\t\t\t    FIELD_PREP(WMI_TLV_LEN, buf_len);\n'
        '\n'
        '\tmemcpy(frame_tlv->value, frame->data, buf_len);\n'
        '\n'
        '\tath11k_ce_byte_swap(frame_tlv->value, buf_len);\n'
        '\n'
        '\tif (tx_params_valid) {\n'
        '\t\tparams =\n'
        '\t\t(struct wmi_mgmt_send_params *)(skb->data + (len - sizeof(*params)));\n'
        '\t\tparams->tlv_header = FIELD_PREP(WMI_TLV_TAG, WMI_TAG_TX_SEND_PARAMS) |\n'
        '\t\t\t\t     FIELD_PREP(WMI_TLV_LEN,\n'
        '\t\t\t\t\t\tsizeof(*params) - TLV_HDR_SIZE);\n'
        '\t\tparams->tx_params_dword1 |= WMI_TX_PARAMS_DWORD1_CFR_CAPTURE;\n'
        '\t}\n'
        '\n'
        '\tret = ath11k_wmi_cmd_send(wmi, skb, WMI_MGMT_TX_SEND_CMDID);',
        '\t{\n'
        '\t\textern u32 yudi_awdl_active_roc_freq(void);\n'
        '\t\tconst struct ieee80211_hdr *y_hdr = (const struct ieee80211_hdr *)frame->data;\n'
        '\t\tbool y_offchan = !!(info->flags & IEEE80211_TX_CTL_TX_OFFCHAN);\n'
        '\t\tbool y_ucast_data = y_offchan && frame->len >= 24 &&\n'
        '\t\t\t\t    ieee80211_is_data(y_hdr->frame_control) &&\n'
        '\t\t\t\t    !is_multicast_ether_addr(y_hdr->addr1) &&\n'
        '\t\t\t\t    (test_bit(WMI_TLV_SERVICE_OFFCHAN_TX_WMI, ar->ab->wmi_ab.svc_map) ||\n'
        '\t\t\t\t     test_bit(WMI_TLV_SERVICE_OFFCHAN_DATA_TID_SUPPORT, ar->ab->wmi_ab.svc_map));\n'
        '\t\tu32 y_tlv_tag = y_ucast_data ? WMI_TAG_OFFCHAN_DATA_TX_SEND_CMD : WMI_TAG_MGMT_TX_SEND_CMD;\n'
        '\t\tu32 y_cmd_id = y_ucast_data ? WMI_OFFCHAN_DATA_TX_SEND_CMDID : WMI_MGMT_TX_SEND_CMDID;\n'
        '\t\tu32 y_freq = ath11k_wmi_mgmt_get_freq(ar, info);\n'
        '\t\tif (y_offchan && !y_freq) {\n'
        '\t\t\ty_freq = ar->scan.roc_freq ? ar->scan.roc_freq : yudi_awdl_active_roc_freq();\n'
        '\t\t}\n'
        '\t\tcmd = (struct wmi_mgmt_send_cmd *)skb->data;\n'
        '\t\tcmd->tlv_header = FIELD_PREP(WMI_TLV_TAG, y_tlv_tag) |\n'
        '\t\t\t\t  FIELD_PREP(WMI_TLV_LEN, sizeof(*cmd) - TLV_HDR_SIZE);\n'
        '\t\tcmd->vdev_id = vdev_id;\n'
        '\t\tcmd->desc_id = buf_id;\n'
        '\t\tcmd->chanfreq = y_freq;\n'
        '\t\tcmd->paddr_lo = lower_32_bits(ATH11K_SKB_CB(frame)->paddr);\n'
        '\t\tcmd->paddr_hi = upper_32_bits(ATH11K_SKB_CB(frame)->paddr);\n'
        '\t\tcmd->frame_len = frame->len;\n'
        '\t\tcmd->buf_len = buf_len;\n'
        '\t\tcmd->tx_params_valid = !!tx_params_valid;\n'
        '\n'
        '\t\tframe_tlv = (struct wmi_tlv *)(skb->data + sizeof(*cmd));\n'
        '\t\tframe_tlv->header = FIELD_PREP(WMI_TLV_TAG, WMI_TAG_ARRAY_BYTE) |\n'
        '\t\t\t\t    FIELD_PREP(WMI_TLV_LEN, buf_len);\n'
        '\n'
        '\t\tmemcpy(frame_tlv->value, frame->data, buf_len);\n'
        '\n'
        '\t\tath11k_ce_byte_swap(frame_tlv->value, buf_len);\n'
        '\n'
        '\t\tif (tx_params_valid) {\n'
        '\t\t\tparams =\n'
        '\t\t\t(struct wmi_mgmt_send_params *)(skb->data + (len - sizeof(*params)));\n'
        '\t\t\tparams->tlv_header = FIELD_PREP(WMI_TLV_TAG, WMI_TAG_TX_SEND_PARAMS) |\n'
        '\t\t\t\t\t     FIELD_PREP(WMI_TLV_LEN,\n'
        '\t\t\t\t\t\t\tsizeof(*params) - TLV_HDR_SIZE);\n'
        '\t\t\tparams->tx_params_dword1 |= WMI_TX_PARAMS_DWORD1_CFR_CAPTURE;\n'
        '\t\t}\n'
        '\n'
        '\t\tret = ath11k_wmi_cmd_send(wmi, skb, y_cmd_id);\n'
        '\t}',
        'wmi.c ath11k_wmi_mgmt_send offchan data dispatch',
    )

    # 3. wmi_process_mgmt_tx_comp completion hook + ATH11K_SKB_AWDL_DP safe free
    #    D-02: capture ATH11K_SKB_AWDL_DP BEFORE memset(&info->status, 0, ...) overwrites
    #    info->driver_data (ATH11K_SKB_CB union!).
    wmi_source = _replace_once(
        wmi_source,
        '\tinfo = IEEE80211_SKB_CB(msdu);\n'
        '\tmemset(&info->status, 0, sizeof(info->status));',
        '\tbool y_awdl_dp = !!(skb_cb->flags & ATH11K_SKB_AWDL_DP);\n'
        '\tinfo = IEEE80211_SKB_CB(msdu);\n'
        '\tmemset(&info->status, 0, sizeof(info->status));',
        'wmi.c wmi_process_mgmt_tx_comp capture AWDL_DP before memset',
    )
    wmi_source = _replace_once(
        wmi_source,
        '\tieee80211_tx_status_irqsafe(ar->hw, msdu);',
        '\t{\n'
        '\t\textern void yudi_awdl_wmi_tx_compl_hook(u32 status, int offchan);\n'
        '\t\tyudi_awdl_wmi_tx_compl_hook(tx_compl_param->status, !!(info->flags & IEEE80211_TX_CTL_TX_OFFCHAN));\n'
        '\t}\n'
        '\tif (y_awdl_dp)\n'
        '\t\tdev_kfree_skb_any(msdu);\n'
        '\telse\n'
        '\t\tieee80211_tx_status_irqsafe(ar->hw, msdu);',
        'wmi.c wmi_process_mgmt_tx_comp hook',
    )

    # 4. ath11k_wmi_event_scan_started: do NOT mark AWDL ROC ready on SCAN_EVENT_STARTED
    wmi_source = _replace_once(
        wmi_source,
        '\tcase ATH11K_SCAN_STARTING:\n'
        '\t\tar->scan.state = ATH11K_SCAN_RUNNING;\n'
        '\t\tif (ar->scan.is_roc)\n'
        '\t\t\tieee80211_ready_on_channel(ar->hw);\n'
        '\t\tcomplete(&ar->scan.started);\n'
        '\t\tbreak;',
        '\tcase ATH11K_SCAN_STARTING:\n'
        '\t\tar->scan.state = ATH11K_SCAN_RUNNING;\n'
        '\t\tif (ar->scan.is_roc) {\n'
        '\t\t\textern int yudi_awdl_is_p2p_vdev(u32 vdev_id);\n'
        '\t\t\tif (!yudi_awdl_is_p2p_vdev(ar->scan.vdev_id))\n'
        '\t\t\t\tieee80211_ready_on_channel(ar->hw);\n'
        '\t\t}\n'
        '\t\tcomplete(&ar->scan.started);\n'
        '\t\tbreak;',
        'wmi.c ath11k_wmi_event_scan_started AWDL guard',
    )

    # 5. ath11k_wmi_event_scan_foreign_chan: gate AWDL roc_ready strictly on FOREIGN_CHAN (lock-free latch only!)
    wmi_source = _replace_once(
        wmi_source,
        '\tcase ATH11K_SCAN_RUNNING:\n'
        '\tcase ATH11K_SCAN_ABORTING:\n'
        '\t\tar->scan_channel = ieee80211_get_channel(ar->hw->wiphy, freq);\n'
        '\t\tif (ar->scan.is_roc && ar->scan.roc_freq == freq)\n'
        '\t\t\tcomplete(&ar->scan.on_channel);\n'
        '\t\tbreak;',
        '\tcase ATH11K_SCAN_RUNNING:\n'
        '\tcase ATH11K_SCAN_ABORTING:\n'
        '\t\tar->scan_channel = ieee80211_get_channel(ar->hw->wiphy, freq);\n'
        '\t\tif (ar->scan.is_roc && ar->scan.roc_freq == freq) {\n'
        '\t\t\textern int yudi_awdl_is_p2p_vdev(u32 vdev_id);\n'
        '\t\t\textern void yudi_awdl_scan_event_hook(int event_kind, u32 freq_mhz);\n'
        '\t\t\tcomplete(&ar->scan.on_channel);\n'
        '\t\t\tif (yudi_awdl_is_p2p_vdev(ar->scan.vdev_id)) {\n'
        '\t\t\t\tyudi_awdl_scan_event_hook(1, freq);\n'
        '\t\t\t}\n'
        '\t\t}\n'
        '\t\tbreak;',
        'wmi.c ath11k_wmi_event_scan_foreign_chan AWDL hook',
    )

    # 6. ath11k_mgmt_rx_event: route Apple AWDL Action frames directly into YudiAwdlRadio
    wmi_source = _replace_once(
        wmi_source,
        '\tieee80211_rx_ni(ar->hw, skb);\n\nexit:\n\trcu_read_unlock();\n}\n\nstatic void ath11k_mgmt_tx_compl_event(',
        '\t{\n'
        '\t\textern int yudi_awdl_is_active(void);\n'
        '\t\textern int yudi_awdl_wmi_mgmt_rx_hook(const u8 *frame, size_t len, u32 freq_mhz, s8 rssi_dbm);\n'
        '\t\tstatic u8 y_mgmt_rx_log_cnt;\n'
        '\t\tif (yudi_awdl_is_active() && skb->len >= 26 && y_mgmt_rx_log_cnt < 8) {\n'
        '\t\t\tconst struct ieee80211_hdr *y_hdr = (const struct ieee80211_hdr *)skb->data;\n'
        '\t\t\tu8 y_cat = skb->data[24];\n'
        '\t\t\tif (ieee80211_is_action(y_hdr->frame_control) && (y_cat == 3 || y_cat == 127)) {\n'
        '\t\t\t\ty_mgmt_rx_log_cnt++;\n'
        '\t\t\t\tath11k_info(ab, "awdl_wmi: mgmt_rx len=%u freq=%u cat=%u act=%u a1=%02x:%02x:%02x a2=%02x:%02x:%02x\\n",\n'
        '\t\t\t\t\t    skb->len, status->freq, y_cat, skb->data[25],\n'
        '\t\t\t\t\t    y_hdr->addr1[0], y_hdr->addr1[1], y_hdr->addr1[2],\n'
        '\t\t\t\t\t    y_hdr->addr2[0], y_hdr->addr2[1], y_hdr->addr2[2]);\n'
        '\t\t\t}\n'
        '\t\t}\n'
        '\t\tif (yudi_awdl_wmi_mgmt_rx_hook(skb->data, skb->len, status->freq, status->signal)) {\n'
        '\t\t\tdev_kfree_skb(skb);\n'
        '\t\t\tgoto exit;\n'
        '\t\t}\n'
        '\t}\n'
        '\tieee80211_rx_ni(ar->hw, skb);\n\nexit:\n\trcu_read_unlock();\n}\n\n'
        'static void yudi_ath11k_log_awdl_wmi_ev(struct ath11k_base *ab, u32 id, struct sk_buff *skb)\n'
        '{\n'
        '\textern int yudi_awdl_is_active(void);\n'
        '\tstatic u8 y_wmi_ev_log_cnt;\n'
        '\tu32 w[6] = { 0 };\n'
        '\tsize_t copy_len;\n'
        '\tu32 tag, tlen;\n'
        '\n'
        '\tif (!yudi_awdl_is_active() || y_wmi_ev_log_cnt >= 16 || !skb || !skb->data)\n'
        '\t\treturn;\n'
        '\ty_wmi_ev_log_cnt++;\n'
        '\tcopy_len = min_t(size_t, skb->len, sizeof(w));\n'
        '\tmemcpy(w, skb->data, copy_len);\n'
        '\ttag = FIELD_GET(WMI_TLV_TAG, w[0]);\n'
        '\ttlen = FIELD_GET(WMI_TLV_LEN, w[0]);\n'
        '\tath11k_info(ab, "awdl_wmi: ev=0x%x len=%u tag=%u/%u w=%08x,%08x,%08x,%08x,%08x\\n",\n'
        '\t\t    id, skb->len, tag, tlen, w[1], w[2], w[3], w[4], w[5]);\n'
        '}\n\n'
        'static void ath11k_offchan_data_tx_compl_event(struct ath11k_base *ab, struct sk_buff *skb)\n'
        '{\n'
        '\tconst void **tb;\n'
        '\tconst struct {\n'
        '\t\tu32 desc_id;\n'
        '\t\tu32 status;\n'
        '\t\tu32 pdev_id;\n'
        '\t} __packed *ev;\n'
        '\tstruct wmi_mgmt_tx_compl_event tx_compl_param = {};\n'
        '\tstruct ath11k *ar;\n'
        '\n'
        '\ttb = ath11k_wmi_tlv_parse_alloc(ab, skb, GFP_ATOMIC);\n'
        '\tif (IS_ERR(tb)) {\n'
        '\t\tath11k_warn(ab, "failed to parse offchan data tx compl tlv: %ld\\n", PTR_ERR(tb));\n'
        '\t\treturn;\n'
        '\t}\n'
        '\tev = tb[WMI_TAG_OFFCHAN_DATA_TX_COMPL_EVENT];\n'
        '\tif (!ev) {\n'
        '\t\tkfree(tb);\n'
        '\t\treturn;\n'
        '\t}\n'
        '\ttx_compl_param.pdev_id = ev->pdev_id;\n'
        '\ttx_compl_param.desc_id = ev->desc_id;\n'
        '\ttx_compl_param.status = ev->status;\n'
        '\ttx_compl_param.ack_rssi = 0;\n'
        '\tkfree(tb);\n'
        '\n'
        '\trcu_read_lock();\n'
        '\tar = ath11k_mac_get_ar_by_pdev_id(ab, tx_compl_param.pdev_id);\n'
        '\tif (ar)\n'
        '\t\twmi_process_mgmt_tx_comp(ar, &tx_compl_param);\n'
        '\trcu_read_unlock();\n'
        '}\n\n'
        'static void ath11k_mgmt_tx_compl_event(',
        'wmi.c ath11k_mgmt_rx_event + ath11k_offchan_data_tx_compl_event',
    )

    # 7. WMI RX switch: handle WMI_OFFCHAN_DATA_TX_COMPLETION_EVENTID
    wmi_source = _replace_once(
        wmi_source,
        '\tcase WMI_MGMT_TX_COMPLETION_EVENTID:\n'
        '\t\tath11k_mgmt_tx_compl_event(ab, skb);\n'
        '\t\tbreak;',
        '\tcase WMI_MGMT_TX_COMPLETION_EVENTID:\n'
        '\t\tath11k_mgmt_tx_compl_event(ab, skb);\n'
        '\t\tbreak;\n'
        '\tcase WMI_OFFCHAN_DATA_TX_COMPLETION_EVENTID:\n'
        '\t\tath11k_offchan_data_tx_compl_event(ab, skb);\n'
        '\t\tbreak;\n'
        '\tcase WMI_TX_ADDBA_COMPLETE_EVENTID:\n'
        '\tcase WMI_TDLS_PEER_EVENTID:\n'
        '\t\tyudi_ath11k_log_awdl_wmi_ev(ab, id, skb);\n'
        '\t\tbreak;',
        'wmi.c WMI_OFFCHAN_DATA_TX_COMPLETION_EVENTID case',
    )

    # 8. ath11k_roam_event: isolate HWDP vdev BEACON_MISS so en0 is never disconnected
    wmi_source = _replace_once(
        wmi_source,
        '\tcase WMI_ROAM_REASON_BEACON_MISS:\n'
        '\t\tath11k_mac_handle_beacon_miss(ar, roam_ev.vdev_id);\n'
        '\t\tbreak;',
        '\tcase WMI_ROAM_REASON_BEACON_MISS:\n'
        '\t\t{\n'
        '\t\t\textern int yudi_awdl_is_hwdp_vdev(u32 vdev_id);\n'
        '\t\t\textern void yudi_awdl_hw_dp_bmiss_hook(void);\n'
        '\t\t\tif (yudi_awdl_is_hwdp_vdev(roam_ev.vdev_id)) {\n'
        '\t\t\t\tyudi_awdl_hw_dp_bmiss_hook();\n'
        '\t\t\t\tbreak;\n'
        '\t\t\t}\n'
        '\t\t}\n'
        '\t\tath11k_mac_handle_beacon_miss(ar, roam_ev.vdev_id);\n'
        '\t\tbreak;',
        'wmi.c ath11k_roam_event HWDP BEACON_MISS guard',
    )

    # 9. ath11k_peer_sta_kickout_event: route HWDP peer kickout to YudiAwdlRadio
    wmi_source = _replace_once(
        wmi_source,
        '\tif (!sta) {\n'
        '\t\tath11k_warn(ab, "Spurious quick kickout for STA %pM\\n",\n'
        '\t\t\t    arg.mac_addr);\n'
        '\t\tgoto exit;\n'
        '\t}',
        '\tif (!sta) {\n'
        '\t\textern int yudi_awdl_hw_dp_peer_kickout_hook(const u8 peer_mac[6]);\n'
        '\t\tif (yudi_awdl_hw_dp_peer_kickout_hook(arg.mac_addr))\n'
        '\t\t\tgoto exit;\n'
        '\t\tath11k_warn(ab, "Spurious quick kickout for STA %pM\\n",\n'
        '\t\t\t    arg.mac_addr);\n'
        '\t\tgoto exit;\n'
        '\t}',
        'wmi.c ath11k_peer_sta_kickout_event HWDP kickout hook',
    )
    # 10. ath11k_bcn_tx_status_event: drop beacon status events for AP-mode AWDL HWDP vdev
    wmi_source = _replace_once(
        wmi_source,
        '\tarvif = ath11k_mac_get_arvif_by_vdev_id(ab, vdev_id);\n'
        '\tif (!arvif) {\n'
        '\t\tath11k_warn(ab, "invalid vdev id %d in bcn_tx_status",',
        '\tarvif = ath11k_mac_get_arvif_by_vdev_id(ab, vdev_id);\n'
        '\tif (arvif && arvif->awdl_dp) {\n'
        '\t\trcu_read_unlock();\n'
        '\t\treturn;\n'
        '\t}\n'
        '\tif (!arvif) {\n'
        '\t\tath11k_warn(ab, "invalid vdev id %d in bcn_tx_status",',
        'wmi.c ath11k_bcn_tx_status_event awdl_dp guard',
    )
    return wmi_source


def patch_ath11k_mac(mac_source: str) -> str:
    """Apply fail-fast Track A AWDL P2P_DEVICE ROC, TX, 11d guard, and accessor patches to ath11k mac.c."""
    # 1. __ath11k_mac_scan_finish: skip ieee80211_remain_on_channel_expired under ar->data_lock for P2P_DEVICE
    #    and notify AWDL scan completion/error strictly via lock-free latch
    mac_source = _replace_once(
        mac_source,
        '\tcase ATH11K_SCAN_RUNNING:\n'
        '\tcase ATH11K_SCAN_ABORTING:\n'
        '\t\tif (ar->scan.is_roc && ar->scan.roc_notify)\n'
        '\t\t\tieee80211_remain_on_channel_expired(ar->hw);\n'
        '\t\tfallthrough;\n'
        '\tcase ATH11K_SCAN_STARTING:\n'
        '\t\tif (!ar->scan.is_roc) {',
        '\tcase ATH11K_SCAN_RUNNING:\n'
        '\tcase ATH11K_SCAN_ABORTING:\n'
        '\t\tif (ar->scan.is_roc && ar->scan.roc_notify) {\n'
        '\t\t\textern int yudi_awdl_is_p2p_vdev(u32 vdev_id);\n'
        '\t\t\tif (!yudi_awdl_is_p2p_vdev(ar->scan.vdev_id))\n'
        '\t\t\t\tieee80211_remain_on_channel_expired(ar->hw);\n'
        '\t\t}\n'
        '\t\tfallthrough;\n'
        '\tcase ATH11K_SCAN_STARTING:\n'
        '\t\tif (ar->scan.is_roc) {\n'
        '\t\t\textern int yudi_awdl_is_p2p_vdev(u32 vdev_id);\n'
        '\t\t\textern void yudi_awdl_scan_event_hook(int event_kind, u32 freq_mhz);\n'
        '\t\t\tif (yudi_awdl_is_p2p_vdev(ar->scan.vdev_id))\n'
        '\t\t\t\tyudi_awdl_scan_event_hook(ar->scan.state == ATH11K_SCAN_STARTING ? 3 : 2, ar->scan.roc_freq);\n'
        '\t\t}\n'
        '\t\tif (!ar->scan.is_roc) {',
        'mac.c __ath11k_mac_scan_finish AWDL hook',
    )

    # 2. 150 ms ROC bounds in ath11k_scan_stop & ath11k_start_scan
    mac_source = _replace_once(
        mac_source,
        '\tret = wait_for_completion_timeout(&ar->scan.completed, 3 * HZ);',
        '\tret = wait_for_completion_timeout(&ar->scan.completed,\n'
        '\t\t\t\t\t  ar->scan.is_roc ? msecs_to_jiffies(150) : 3 * HZ);',
        'mac.c ath11k_scan_stop 150ms ROC timeout',
    )
    mac_source = _replace_once(
        mac_source,
        '\tif (test_bit(WMI_TLV_SERVICE_11D_OFFLOAD, ar->ab->wmi_ab.svc_map)) {\n'
        '\t\ttimeout = 5 * HZ;\n'
        '\n'
        '\t\tif (ar->supports_6ghz)\n'
        '\t\t\ttimeout += 5 * HZ;\n'
        '\t}\n'
        '\n'
        '\tret = wait_for_completion_timeout(&ar->scan.started, timeout);',
        '\tif (ar->scan.is_roc) {\n'
        '\t\ttimeout = msecs_to_jiffies(150);\n'
        '\t} else if (test_bit(WMI_TLV_SERVICE_11D_OFFLOAD, ar->ab->wmi_ab.svc_map)) {\n'
        '\t\ttimeout = 5 * HZ;\n'
        '\n'
        '\t\tif (ar->supports_6ghz)\n'
        '\t\t\ttimeout += 5 * HZ;\n'
        '\t}\n'
        '\n'
        '\tret = wait_for_completion_timeout(&ar->scan.started, timeout);',
        'mac.c ath11k_start_scan 150ms ROC timeout',
    )

    # 3. ath11k_mac_op_tx: route P2P_DEVICE Action + AWDL Data frames via ath11k_mac_mgmt_tx()
    mac_source = _replace_once(
        mac_source,
        '\tif (info_flags & IEEE80211_TX_CTL_HW_80211_ENCAP) {\n'
        '\t\tskb_cb->flags |= ATH11K_SKB_HW_80211_ENCAP;\n'
        '\t} else if (ieee80211_is_mgmt(hdr->frame_control)) {\n'
        '\t\tis_prb_rsp = ieee80211_is_probe_resp(hdr->frame_control);\n'
        '\t\tret = ath11k_mac_mgmt_tx(ar, skb, is_prb_rsp);\n'
        '\t\tif (ret) {\n'
        '\t\t\tath11k_warn(ar->ab, "failed to queue management frame %d\\n",\n'
        '\t\t\t\t    ret);\n'
        '\t\t\tieee80211_free_txskb(ar->hw, skb);\n'
        '\t\t}\n'
        '\t\treturn;\n'
        '\t}',
        '\tif (info_flags & IEEE80211_TX_CTL_HW_80211_ENCAP) {\n'
        '\t\tskb_cb->flags |= ATH11K_SKB_HW_80211_ENCAP;\n'
        '\t} else if (ieee80211_is_mgmt(hdr->frame_control) ||\n'
        '\t\t   (vif && vif->type == NL80211_IFTYPE_P2P_DEVICE)) {\n'
        '\t\textern int yudi_awdl_is_dot11_data(const u8 *frame, size_t len);\n'
        '\t\tif (!ieee80211_is_mgmt(hdr->frame_control) &&\n'
        '\t\t    !yudi_awdl_is_dot11_data(skb->data, skb->len)) {\n'
        '\t\t\tieee80211_free_txskb(ar->hw, skb);\n'
        '\t\t\treturn;\n'
        '\t\t}\n'
        '\t\tis_prb_rsp = ieee80211_is_mgmt(hdr->frame_control) &&\n'
        '\t\t\t     ieee80211_is_probe_resp(hdr->frame_control);\n'
        '\t\tret = ath11k_mac_mgmt_tx(ar, skb, is_prb_rsp);\n'
        '\t\tif (ret) {\n'
        '\t\t\tath11k_warn(ar->ab, "failed to queue management/p2p frame %d\\n",\n'
        '\t\t\t\t    ret);\n'
        '\t\t\tieee80211_free_txskb(ar->hw, skb);\n'
        '\t\t}\n'
        '\t\treturn;\n'
        '\t}',
        'mac.c ath11k_mac_op_tx P2P_DEVICE WMI routing',
    )

    # 4. Guard 11d STA state on add_interface and remove_interface so P2P_DEVICE never corrupts en0 11d state
    mac_source = _replace_once(
        mac_source,
        '\t\tif (test_bit(WMI_TLV_SERVICE_11D_OFFLOAD, ab->wmi_ab.svc_map)) {\n'
        '\t\t\treinit_completion(&ar->completed_11d_scan);\n'
        '\t\t\tar->state_11d = ATH11K_11D_PREPARING;\n'
        '\t\t}',
        '\t\tif (arvif->vdev_subtype == WMI_VDEV_SUBTYPE_NONE &&\n'
        '\t\t    test_bit(WMI_TLV_SERVICE_11D_OFFLOAD, ab->wmi_ab.svc_map)) {\n'
        '\t\t\treinit_completion(&ar->completed_11d_scan);\n'
        '\t\t\tar->state_11d = ATH11K_11D_PREPARING;\n'
        '\t\t}',
        'mac.c add_interface 11d vdev_subtype guard',
    )
    mac_source = _replace_once(
        mac_source,
        '\tif (arvif->vdev_type == WMI_VDEV_TYPE_STA)\n'
        '\t\tath11k_mac_11d_scan_stop(ar);',
        '\tif (arvif->vdev_type == WMI_VDEV_TYPE_STA &&\n'
        '\t    arvif->vdev_subtype == WMI_VDEV_SUBTYPE_NONE)\n'
        '\t\tath11k_mac_11d_scan_stop(ar);',
        'mac.c remove_interface 11d vdev_subtype guard',
    )

    # 5. Non-blocking P2P_DEVICE remain_on_channel with promisc + offchan mgmt/data flags
    mac_source = _replace_once(
        mac_source,
        '\targ->vdev_id = arvif->vdev_id;\n'
        '\targ->scan_id = ATH11K_SCAN_ID;\n'
        '\targ->chan_list[0] = chan->center_freq;\n'
        '\targ->dwell_time_active = scan_time_msec;\n'
        '\targ->dwell_time_passive = scan_time_msec;\n'
        '\targ->max_scan_time = scan_time_msec;\n'
        '\targ->scan_f_passive = 1;\n'
        '\targ->burst_duration = duration;\n'
        '\n'
        '\tif (!ar->ab->hw_params.single_pdev_only)\n'
        '\t\targ->scan_f_filter_prb_req = 1;\n'
        '\n'
        '\tret = ath11k_start_scan(ar, arg);\n'
        '\tif (ret) {\n'
        '\t\tath11k_warn(ar->ab, "failed to start roc scan: %d\\n", ret);\n'
        '\n'
        '\t\tspin_lock_bh(&ar->data_lock);\n'
        '\t\tar->scan.state = ATH11K_SCAN_IDLE;\n'
        '\t\tspin_unlock_bh(&ar->data_lock);\n'
        '\t\tgoto free_chan_list;\n'
        '\t}\n'
        '\n'
        '\tret = wait_for_completion_timeout(&ar->scan.on_channel, 3 * HZ);\n'
        '\tif (ret == 0) {\n'
        '\t\tath11k_warn(ar->ab, "failed to switch to channel for roc scan\\n");\n'
        '\t\tret = ath11k_scan_stop(ar);\n'
        '\t\tif (ret)\n'
        '\t\t\tath11k_warn(ar->ab, "failed to stop scan: %d\\n", ret);\n'
        '\t\tret = -ETIMEDOUT;\n'
        '\t\tgoto free_chan_list;\n'
        '\t}\n'
        '\n'
        '\tieee80211_queue_delayed_work(ar->hw, &ar->scan.timeout,\n'
        '\t\t\t\t     msecs_to_jiffies(duration));\n'
        '\n'
        '\tret = 0;',
        '\tif (vif->type == NL80211_IFTYPE_P2P_DEVICE) {\n'
        '\t\textern int yudi_awdl_roc_flags(void);\n'
        '\t\tconst u32 stay = min_t(u32, max_t(u32, (u32)(duration > 0 ? duration : 50), 16u), scan_time_msec);\n'
        '\t\tconst int y_rf = yudi_awdl_roc_flags();\n'
        '\t\targ->vdev_id = arvif->vdev_id;\n'
        '\t\targ->scan_id = ATH11K_SCAN_ID;\n'
        '\t\targ->chan_list[0] = chan->center_freq;\n'
        '\t\targ->dwell_time_active = stay;\n'
        '\t\targ->dwell_time_active_2g = stay;\n'
        '\t\targ->dwell_time_passive = stay;\n'
        '\t\targ->max_scan_time = min_t(u32, stay + 16u, scan_time_msec);\n'
        '\t\targ->adaptive_dwell_time_mode = SCAN_DWELL_MODE_STATIC;\n'
        '\t\targ->scan_f_promisc_mode = !(y_rf & 1);\n'
        '\t\targ->scan_f_passive = !(y_rf & 2);\n'
        '\t\targ->scan_f_offchan_mgmt_tx = 1;\n'
        '\t\targ->scan_f_offchan_data_tx = 1;\n'
        '\t\targ->burst_duration = 0;\n'
        '\t\tif (!ar->ab->hw_params.single_pdev_only)\n'
        '\t\t\targ->scan_f_filter_prb_req = 1;\n'
        '\t\tret = ath11k_start_scan(ar, arg);\n'
        '\t\tif (ret) {\n'
        '\t\t\tath11k_warn(ar->ab, "failed to start awdl roc scan: %d\\n", ret);\n'
        '\t\t\tspin_lock_bh(&ar->data_lock);\n'
        '\t\t\tar->scan.state = ATH11K_SCAN_IDLE;\n'
        '\t\t\tar->scan.roc_freq = 0;\n'
        '\t\t\tspin_unlock_bh(&ar->data_lock);\n'
        '\t\t\tgoto free_chan_list;\n'
        '\t\t}\n'
        '\t\tieee80211_queue_delayed_work(ar->hw, &ar->scan.timeout,\n'
        '\t\t\t\t\t     msecs_to_jiffies(stay + 40u));\n'
        '\t\tret = 0;\n'
        '\t\tgoto free_chan_list;\n'
        '\t}\n'
        '\n'
        '\targ->vdev_id = arvif->vdev_id;\n'
        '\targ->scan_id = ATH11K_SCAN_ID;\n'
        '\targ->chan_list[0] = chan->center_freq;\n'
        '\targ->dwell_time_active = scan_time_msec;\n'
        '\targ->dwell_time_passive = scan_time_msec;\n'
        '\targ->max_scan_time = scan_time_msec;\n'
        '\targ->scan_f_passive = 1;\n'
        '\targ->burst_duration = duration;\n'
        '\n'
        '\tif (!ar->ab->hw_params.single_pdev_only)\n'
        '\t\targ->scan_f_filter_prb_req = 1;\n'
        '\n'
        '\tret = ath11k_start_scan(ar, arg);\n'
        '\tif (ret) {\n'
        '\t\tath11k_warn(ar->ab, "failed to start roc scan: %d\\n", ret);\n'
        '\n'
        '\t\tspin_lock_bh(&ar->data_lock);\n'
        '\t\tar->scan.state = ATH11K_SCAN_IDLE;\n'
        '\t\tspin_unlock_bh(&ar->data_lock);\n'
        '\t\tgoto free_chan_list;\n'
        '\t}\n'
        '\n'
        '\tret = wait_for_completion_timeout(&ar->scan.on_channel, 3 * HZ);\n'
        '\tif (ret == 0) {\n'
        '\t\tath11k_warn(ar->ab, "failed to switch to channel for roc scan\\n");\n'
        '\t\tret = ath11k_scan_stop(ar);\n'
        '\t\tif (ret)\n'
        '\t\t\tath11k_warn(ar->ab, "failed to stop scan: %d\\n", ret);\n'
        '\t\tret = -ETIMEDOUT;\n'
        '\t\tgoto free_chan_list;\n'
        '\t}\n'
        '\n'
        '\tieee80211_queue_delayed_work(ar->hw, &ar->scan.timeout,\n'
        '\t\t\t\t     msecs_to_jiffies(duration));\n'
        '\n'
        '\tret = 0;',
        'mac.c ath11k_mac_op_remain_on_channel non-blocking P2P_DEVICE',
    )

    # 5b. ath11k_mgmt_over_wmi_tx_drop & ath11k_mac_tx_mgmt_free:
    #     D-02: preserve ATH11K_SKB_AWDL_DP across info->status union before drop, and free via dev_kfree_skb_any.
    mac_source = _replace_once(
        mac_source,
        'static void ath11k_mgmt_over_wmi_tx_drop(struct ath11k *ar, struct sk_buff *skb)\n'
        '{\n'
        '\tint num_mgmt;\n'
        '\n'
        '\tieee80211_free_txskb(ar->hw, skb);',
        'static void ath11k_mgmt_over_wmi_tx_drop(struct ath11k *ar, struct sk_buff *skb)\n'
        '{\n'
        '\tint num_mgmt;\n'
        '\n'
        '\tif (ATH11K_SKB_CB(skb)->flags & ATH11K_SKB_AWDL_DP)\n'
        '\t\tdev_kfree_skb_any(skb);\n'
        '\telse\n'
        '\t\tieee80211_free_txskb(ar->hw, skb);',
        'mac.c ath11k_mgmt_over_wmi_tx_drop AWDL_DP free',
    )
    mac_source = _replace_once(
        mac_source,
        '\tinfo = IEEE80211_SKB_CB(msdu);\n'
        '\tmemset(&info->status, 0, sizeof(info->status));\n'
        '\n'
        '\tath11k_mgmt_over_wmi_tx_drop(ar, msdu);',
        '\tbool y_awdl_dp = !!(ATH11K_SKB_CB(msdu)->flags & ATH11K_SKB_AWDL_DP);\n'
        '\tinfo = IEEE80211_SKB_CB(msdu);\n'
        '\tif (!y_awdl_dp)\n'
        '\t\tmemset(&info->status, 0, sizeof(info->status));\n'
        '\n'
        '\tath11k_mgmt_over_wmi_tx_drop(ar, msdu);',
        'mac.c ath11k_mac_tx_mgmt_free preserve AWDL_DP before memset',
    )

    # 5b2. Scrub ar->wmi_mgmt_tx_queue inside ath11k_mac_op_remove_interface before vdev_delete & txmgmt_idr
    mac_source = _replace_once(
        mac_source,
        'static void ath11k_mac_op_remove_interface(struct ieee80211_hw *hw,\n'
        '\t\t\t\t\t   struct ieee80211_vif *vif)',
        'static void yudi_ath11k_scrub_vif_mgmt_queue(struct ath11k *ar,\n'
        '\t\t\t\t\t     struct ieee80211_vif *vif)\n'
        '{\n'
        '\tstruct sk_buff_head drop_q;\n'
        '\tstruct sk_buff *qskb, *tmp;\n'
        '\tunsigned long flags;\n'
        '\n'
        '\tif (!ar || !vif)\n'
        '\t\treturn;\n'
        '\t__skb_queue_head_init(&drop_q);\n'
        '\tspin_lock_irqsave(&ar->wmi_mgmt_tx_queue.lock, flags);\n'
        '\tskb_queue_walk_safe(&ar->wmi_mgmt_tx_queue, qskb, tmp) {\n'
        '\t\tif (ATH11K_SKB_CB(qskb)->vif == vif) {\n'
        '\t\t\t__skb_unlink(qskb, &ar->wmi_mgmt_tx_queue);\n'
        '\t\t\t__skb_queue_tail(&drop_q, qskb);\n'
        '\t\t}\n'
        '\t}\n'
        '\tspin_unlock_irqrestore(&ar->wmi_mgmt_tx_queue.lock, flags);\n'
        '\twhile ((qskb = __skb_dequeue(&drop_q)) != NULL)\n'
        '\t\tath11k_mgmt_over_wmi_tx_drop(ar, qskb);\n'
        '}\n\n'
        'static void ath11k_mac_op_remove_interface(struct ieee80211_hw *hw,\n'
        '\t\t\t\t\t   struct ieee80211_vif *vif)',
        'mac.c yudi_ath11k_scrub_vif_mgmt_queue helper',
    )
    mac_source = _replace_once(
        mac_source,
        '\tret = ath11k_mac_vdev_delete(ar, arvif);',
        '\tyudi_ath11k_scrub_vif_mgmt_queue(ar, vif);\n'
        '\tret = ath11k_mac_vdev_delete(ar, arvif);',
        'mac.c remove_interface scrub mgmt queue before vdev_delete',
    )
    mac_source = _replace_once(
        mac_source,
        '\tath11k_peer_cleanup(ar, arvif->vdev_id);\n\n'
        '\tidr_for_each(&ar->txmgmt_idr,\n'
        '\t\t     ath11k_mac_vif_txmgmt_idr_remove, vif);',
        '\tath11k_peer_cleanup(ar, arvif->vdev_id);\n\n'
        '\tyudi_ath11k_scrub_vif_mgmt_queue(ar, vif);\n'
        '\tidr_for_each(&ar->txmgmt_idr,\n'
        '\t\t     ath11k_mac_vif_txmgmt_idr_remove, vif);',
        'mac.c remove_interface scrub mgmt queue before txmgmt_idr',
    )

    # 5c. Register/unregister WCN6855 AWDL HWDP ops in ath11k_mac_register / ath11k_mac_unregister
    mac_source = _replace_once(
        mac_source,
        'void ath11k_mac_unregister(struct ath11k_base *ab)\n'
        '{\n'
        '\tstruct ath11k *ar;\n'
        '\tstruct ath11k_pdev *pdev;\n'
        '\tint i;\n'
        '\n'
        '\tfor (i = 0; i < ab->num_radios; i++) {',
        'static void yudi_ath11k_awdl_dp_unregister(struct ath11k_base *ab);\n'
        'static void yudi_ath11k_awdl_dp_register(struct ath11k_base *ab);\n\n'
        'void ath11k_mac_unregister(struct ath11k_base *ab)\n'
        '{\n'
        '\tstruct ath11k *ar;\n'
        '\tstruct ath11k_pdev *pdev;\n'
        '\tint i;\n'
        '\n'
        '\tyudi_ath11k_awdl_dp_unregister(ab);\n'
        '\n'
        '\tfor (i = 0; i < ab->num_radios; i++) {',
        'mac.c ath11k_mac_unregister HWDP unregister',
    )
    mac_source = _replace_once(
        mac_source,
        '\t\tinit_waitqueue_head(&ar->txmgmt_empty_waitq);\n'
        '\t}\n'
        '\n'
        '\treturn 0;',
        '\t\tinit_waitqueue_head(&ar->txmgmt_empty_waitq);\n'
        '\t}\n'
        '\n'
        '\tyudi_ath11k_awdl_dp_register(ab);\n'
        '\n'
        '\treturn 0;',
        'mac.c ath11k_mac_register HWDP register',
    )

    # 5d. ath11k_mac_get_arvif: resolve awdl_dp vdev from ar->arvifs without registering in mac80211
    mac_source = _replace_once(
        mac_source,
        '\tif (!arvif_iter.arvif) {\n'
        '\t\tath11k_warn(ar->ab, "No VIF found for vdev %d\\n", vdev_id);\n'
        '\t\treturn NULL;\n'
        '\t}',
        '\tif (!arvif_iter.arvif) {\n'
        '\t\tstruct ath11k_vif *y_arvif;\n'
        '\t\tspin_lock_bh(&ar->data_lock);\n'
        '\t\tlist_for_each_entry(y_arvif, &ar->arvifs, list) {\n'
        '\t\t\tif (y_arvif->vdev_id == vdev_id && y_arvif->awdl_dp) {\n'
        '\t\t\t\tarvif_iter.arvif = y_arvif;\n'
        '\t\t\t\tbreak;\n'
        '\t\t\t}\n'
        '\t\t}\n'
        '\t\tspin_unlock_bh(&ar->data_lock);\n'
        '\t}\n'
        '\tif (!arvif_iter.arvif) {\n'
        '\t\tath11k_warn(ar->ab, "No VIF found for vdev %d\\n", vdev_id);\n'
        '\t\treturn NULL;\n'
        '\t}',
        'mac.c ath11k_mac_get_arvif awdl_dp ar->arvifs fallback',
    )

    # 5e. Fix 5 GHz MHI_CB_EE_RDDM (reason=4) crash & auth timeout on 2.4 -> 5 GHz switch:
    #     Linux v7.0 ath11k caches ar->hw_rate_code (1 Mbps CCK on 2.4 GHz) in
    #     ath11k_recalculate_mgmt_rate() and never clears it on vdev_stop/disassoc.
    #     ath11k_mac_start_vdev_delay() then sends WMI_VDEV_PARAM_MGMT_RATE = CCK 1 Mbps
    #     immediately after starting a 5 GHz vdev, causing APs to ignore Auth and WCN6855
    #     firmware to assert (MHI reason=4) on WMI_MGMT_TX_SEND_CMDID retry.
    mac_source = _replace_once(
        mac_source,
        '\tsband = ar->hw->wiphy->bands[def->chan->band];\n'
        '\tbasic_rate_idx = ffs(vif->bss_conf.basic_rates) - 1;\n'
        '\tbitrate = sband->bitrates[basic_rate_idx].bitrate;\n'
        '\n'
        '\thw_rate_code = ath11k_mac_get_rate_hw_value(bitrate);',
        '\tsband = ar->hw->wiphy->bands[def->chan->band];\n'
        '\tif (!vif->bss_conf.basic_rates)\n'
        '\t\treturn;\n'
        '\tbasic_rate_idx = ffs(vif->bss_conf.basic_rates) - 1;\n'
        '\tbitrate = sband->bitrates[basic_rate_idx].bitrate;\n'
        '\tif (def->chan->band != NL80211_BAND_2GHZ && ath11k_mac_bitrate_is_cck(bitrate))\n'
        '\t\treturn;\n'
        '\n'
        '\thw_rate_code = ath11k_mac_get_rate_hw_value(bitrate);',
        'mac.c ath11k_recalculate_mgmt_rate band/basic_rates guard',
    )
    mac_source = _replace_once(
        mac_source,
        '\tmemset(&arvif->rekey_data, 0, sizeof(arvif->rekey_data));\n'
        '\n'
        '\tcancel_delayed_work_sync(&arvif->connection_loss_work);',
        '\tmemset(&arvif->rekey_data, 0, sizeof(arvif->rekey_data));\n'
        '\tar->hw_rate_code = 0;\n'
        '\n'
        '\tcancel_delayed_work_sync(&arvif->connection_loss_work);',
        'mac.c ath11k_bss_disassoc clear hw_rate_code',
    )
    mac_source = _replace_once(
        mac_source,
        '\tar->num_started_vdevs--;\n'
        '\tath11k_dbg(ar->ab, ATH11K_DBG_MAC, "vdev %pM stopped, vdev_id %d\\n",',
        '\tar->num_started_vdevs--;\n'
        '\tar->hw_rate_code = 0;\n'
        '\tath11k_dbg(ar->ab, ATH11K_DBG_MAC, "vdev %pM stopped, vdev_id %d\\n",',
        'mac.c ath11k_mac_vdev_stop clear hw_rate_code',
    )
    mac_source = _replace_once(
        mac_source,
        '\tif (ar->hw_rate_code > 0) {\n'
        '\t\tu32 vdev_param = WMI_VDEV_PARAM_MGMT_RATE;\n'
        '\n'
        '\t\tret = ath11k_wmi_vdev_set_param_cmd(ar, arvif->vdev_id, vdev_param,\n'
        '\t\t\t\t\t\t    ar->hw_rate_code);',
        '\tif (ar->hw_rate_code > 0 &&\n'
        '\t    !(arvif->chanctx.def.chan &&\n'
        '\t      arvif->chanctx.def.chan->band != NL80211_BAND_2GHZ &&\n'
        '\t      (((ar->hw_rate_code >> ATH11K_RC_PREAMBLE_OFFSET) & 0x7) == WMI_RATE_PREAMBLE_CCK))) {\n'
        '\t\tu32 vdev_param = WMI_VDEV_PARAM_MGMT_RATE;\n'
        '\n'
        '\t\tret = ath11k_wmi_vdev_set_param_cmd(ar, arvif->vdev_id, vdev_param,\n'
        '\t\t\t\t\t\t    ar->hw_rate_code);',
        'mac.c ath11k_mac_start_vdev_delay guard CCK on 5GHz',
    )

    # 6. Helper accessors + WCN6855 HWDP VHT80 backend for YudiAwdlRadio.c
    mac_source += r"""
extern struct ieee80211_hw *nw_wifi_hw(void);

struct ath11k *yudi_ath11k_primary_ar(void)
{
	struct ieee80211_hw *hw = nw_wifi_hw();
	return hw ? (struct ath11k *)hw->priv : NULL;
}

int yudi_ath11k_vdev_id_for_vif(struct ieee80211_vif *vif)
{
	if (!vif)
		return -1;
	return (int)ath11k_vif_to_arvif(vif)->vdev_id;
}

static bool yudi_alpha2_valid(const u8 *a)
{
	return a && a[0] >= 'A' && a[0] <= 'Z' && a[1] >= 'A' && a[1] <= 'Z' &&
	       !(a[0] == 'X' && a[1] == 'X');
}

int yudi_ath11k_reg_alpha2(char out[3])
{
	struct ath11k *ar = yudi_ath11k_primary_ar();
	struct ath11k_base *ab;
	const u8 *cc = NULL;

	if (!out)
		return -EINVAL;
	out[0] = 'X';
	out[1] = 'X';
	out[2] = '\0';
	if (!ar || !ar->ab)
		return -ENODEV;
	ab = ar->ab;
	if (yudi_alpha2_valid(ar->alpha2))
		cc = ar->alpha2;
	else if (yudi_alpha2_valid(ab->new_alpha2))
		cc = ab->new_alpha2;
	else if (ar->pdev_idx < MAX_RADIOS && ab->new_regd[ar->pdev_idx] &&
		 yudi_alpha2_valid((const u8 *)ab->new_regd[ar->pdev_idx]->alpha2))
		cc = (const u8 *)ab->new_regd[ar->pdev_idx]->alpha2;
	else if (ar->pdev_idx < MAX_RADIOS && ab->default_regd[ar->pdev_idx] &&
		 yudi_alpha2_valid((const u8 *)ab->default_regd[ar->pdev_idx]->alpha2))
		cc = (const u8 *)ab->default_regd[ar->pdev_idx]->alpha2;
	else if (ab->reg_info_store && ar->pdev_idx < MAX_RADIOS &&
		 yudi_alpha2_valid(ab->reg_info_store[ar->pdev_idx].alpha2))
		cc = ab->reg_info_store[ar->pdev_idx].alpha2;
	if (!cc)
		return -ENOENT;
	out[0] = (char)cc[0];
	out[1] = (char)cc[1];
	out[2] = '\0';
	return 0;
}

int yudi_ath11k_offchan_data_supported(void)
{
	struct ath11k *ar = yudi_ath11k_primary_ar();
	if (!ar || !ar->ab)
		return 0;
	return test_bit(WMI_TLV_SERVICE_OFFCHAN_TX_WMI, ar->ab->wmi_ab.svc_map) ||
	       test_bit(WMI_TLV_SERVICE_OFFCHAN_DATA_TID_SUPPORT, ar->ab->wmi_ab.svc_map);
}

#define YUDI_AWDL_HWDP_MAX_PEERS 8

struct yudi_awdl_hw_dp_ops {
	int (*sync_vdev)(void *hw_ctx, const u8 self_mac[6], u32 freq_mhz, u8 bw_mhz);
	int (*ensure_peer)(void *hw_ctx, const u8 peer_mac[6], int is_vht80, u8 max_nss);
	int (*reset_peer)(void *hw_ctx, const u8 peer_mac[6]);
	int (*setup_rx_ba)(void *hw_ctx, const u8 peer_mac[6], u8 tid, u16 win_sz, u16 ssn);
	int (*tx_data)(void *hw_ctx, const u8 *dot11_qos_frame, size_t frame_len, u8 tid, int raw_encap);
	int (*tx_mgmt)(void *hw_ctx, const u8 *dot11_mgmt_frame, size_t frame_len, int no_ack);
	void (*teardown)(void *hw_ctx);
};

struct yudi_ath11k_awdl_dp_peer {
	bool used;
	bool is_vht80;
	bool tdls_peering;
	u8 max_nss;
	u32 peer_type;
	u16 peer_id;
	u16 hw_peer_id;
	u16 ast_hash;
	u8 mac[ETH_ALEN];
};

struct yudi_ath11k_awdl_dp {
	struct ath11k_base *ab;
	struct ath11k *ar;
	struct ieee80211_vif *vif;
	int vdev_id;
	bool is_started;
	bool is_up;
	bool ready;
	bool anchor_created;
	bool anchor_assoc_done;
	bool anchor_authorized;
	bool is_ap;
	bool ap_awdl_bssid;
	bool is_p2p_client;
	bool en0_ps_forced;
	int en0_ps_vdev_id;
	u8 en0_susp_mode;
	int en0_susp_vdev_id;
	u32 en0_susp_aid;
	u8 en0_susp_bssid[ETH_ALEN];
	bool en0_susp_ps;
	struct ieee80211_chanctx_conf en0_susp_chanctx;
	bool wmi_burst_on;
	bool tx_encap_raw;
	bool tdls_vdev_enabled;
	u16 anchor_peer_id;
	u16 anchor_hw_peer_id;
	u16 anchor_ast_hash;
	u32 freq_mhz;
	u32 sta_bcn_tu;
	u8 bw_mhz;
	u8 self_mac[ETH_ALEN];
	struct yudi_ath11k_awdl_dp_peer peers[YUDI_AWDL_HWDP_MAX_PEERS];
};

/* Single heap pointer keeps ath11k_mac.o .bss/.data well under 2048 B. */
static struct yudi_ath11k_awdl_dp *g_yudi_awdl_dp;
static int g_yudi_awdl_en0_suspended;
static const u8 yudi_awdl_bss_mac[ETH_ALEN] = { 0x00, 0x25, 0x00, 0xff, 0x94, 0x73 };

extern void yudi_awdl_register_hw_dp(const struct yudi_awdl_hw_dp_ops *ops, void *hw_ctx);
extern void yudi_awdl_register_hw_dp_addba(int (*fn)(void *hw_ctx, const u8 peer_mac[6]));
extern void yudi_awdl_set_hwdp_vdev_id(int vdev_id);
extern int yudi_awdl_hwdp_raw_encap(void);
extern int yudi_awdl_hwdp_wmi_addba(void);
extern int yudi_awdl_hwdp_rxcfg(void);
extern void yudi_awdl_get_peer_phy_caps(const u8 mac[6], u16 *ht_cap, u8 *mpdu_dens, u32 *vht_cap);
extern void yudi_ath11k_awdl_dp_stop_peer_rx_ba_locked(struct ath11k *ar, int vdev_id, const u8 *mac);

struct yudi_wmi_tdls_set_state_cmd {
	u32 tlv_header;
	u32 vdev_id;
	u32 state;
	u32 notification_interval_ms;
	u32 tx_discovery_threshold;
	u32 tx_teardown_threshold;
	u32 rssi_teardown_threshold;
	u32 rssi_delta;
	u32 tdls_options;
	u32 tdls_peer_traffic_ind_window;
	u32 tdls_peer_traffic_response_timeout_ms;
	u32 tdls_puapsd_mask;
	u32 tdls_puapsd_inactivity_time_ms;
	u32 tdls_puapsd_rx_frame_threshold;
} __packed;

struct yudi_wmi_tdls_peer_update_cmd {
	u32 tlv_header;
	u32 vdev_id;
	struct wmi_mac_addr peer_macaddr;
	u32 peer_state;
} __packed;

struct yudi_wmi_tdls_peer_capab {
	u32 tlv_header;
	u32 peer_qos;
	u32 buff_sta_support;
	u32 off_chan_support;
	u32 peer_curr_operclass;
	u32 self_curr_operclass;
	u32 peer_chan_len;
	u32 peer_operclass_len;
	u8 peer_operclass[32];
	u32 is_peer_responder;
	u32 pref_offchan_num;
	u32 pref_offchan_bw;
} __packed;

static int yudi_ath11k_wmi_tdls_set_state(struct ath11k *ar, u32 vdev_id, u32 state)
{
	struct ath11k_pdev_wmi *wmi = ar->wmi;
	struct yudi_wmi_tdls_set_state_cmd *cmd;
	struct sk_buff *skb;
	int ret;

	skb = ath11k_wmi_alloc_skb(wmi->wmi_ab, sizeof(*cmd));
	if (!skb)
		return -ENOMEM;

	cmd = (struct yudi_wmi_tdls_set_state_cmd *)skb->data;
	cmd->tlv_header = FIELD_PREP(WMI_TLV_TAG, WMI_TAG_TDLS_SET_STATE_CMD) |
			  FIELD_PREP(WMI_TLV_LEN, sizeof(*cmd) - TLV_HDR_SIZE);
	cmd->vdev_id = vdev_id;
	cmd->state = state;

	ret = ath11k_wmi_cmd_send(wmi, skb, WMI_TDLS_SET_STATE_CMDID);
	if (ret)
		dev_kfree_skb(skb);
	return ret;
}

struct yudi_wmi_vdev_set_custom_aggr_size_cmd {
	u32 tlv_header;
	u32 vdev_id;
	u32 tx_aggr_size;
	u32 rx_aggr_size;
	u32 enable_bitmap;
} __packed;

static int yudi_ath11k_wmi_vdev_set_custom_aggr_size(struct ath11k *ar, u32 vdev_id,
						     u32 tx_aggr, u32 rx_aggr,
						     u32 enable_bitmap)
{
	struct ath11k_pdev_wmi *wmi = ar->wmi;
	struct yudi_wmi_vdev_set_custom_aggr_size_cmd *cmd;
	struct sk_buff *skb;
	int ret;

	skb = ath11k_wmi_alloc_skb(wmi->wmi_ab, sizeof(*cmd));
	if (!skb)
		return -ENOMEM;

	cmd = (struct yudi_wmi_vdev_set_custom_aggr_size_cmd *)skb->data;
	cmd->tlv_header = FIELD_PREP(WMI_TLV_TAG, WMI_TAG_VDEV_SET_CUSTOM_AGGR_SIZE_CMD) |
			  FIELD_PREP(WMI_TLV_LEN, sizeof(*cmd) - TLV_HDR_SIZE);
	cmd->vdev_id = vdev_id;
	cmd->tx_aggr_size = tx_aggr;
	cmd->rx_aggr_size = rx_aggr;
	cmd->enable_bitmap = enable_bitmap;

	ret = ath11k_wmi_cmd_send(wmi, skb, WMI_VDEV_SET_CUSTOM_AGGR_SIZE_CMDID);
	if (ret)
		dev_kfree_skb(skb);
	return ret;
}

static int yudi_ath11k_wmi_tdls_peer_update(struct ath11k *ar, u32 vdev_id,
					    const u8 *mac, u32 peer_state,
					    bool active_mode)
{
	struct ath11k_pdev_wmi *wmi = ar->wmi;
	struct yudi_wmi_tdls_peer_update_cmd *cmd;
	struct yudi_wmi_tdls_peer_capab *cap;
	struct wmi_tlv *tlv;
	struct sk_buff *skb;
	size_t len = sizeof(*cmd) + sizeof(*cap) + sizeof(*tlv);
	void *ptr;
	int ret;

	(void)active_mode;
	skb = ath11k_wmi_alloc_skb(wmi->wmi_ab, len);
	if (!skb)
		return -ENOMEM;

	ptr = skb->data;
	cmd = ptr;
	cmd->tlv_header = FIELD_PREP(WMI_TLV_TAG, WMI_TAG_TDLS_PEER_UPDATE_CMD) |
			  FIELD_PREP(WMI_TLV_LEN, sizeof(*cmd) - TLV_HDR_SIZE);
	cmd->vdev_id = vdev_id;
	ether_addr_copy(cmd->peer_macaddr.addr, mac);
	cmd->peer_state = peer_state;

	ptr += sizeof(*cmd);
	cap = ptr;
	cap->tlv_header = FIELD_PREP(WMI_TLV_TAG, WMI_TAG_TDLS_PEER_CAPABILITIES) |
			  FIELD_PREP(WMI_TLV_LEN, sizeof(*cap) - TLV_HDR_SIZE);
	cap->peer_qos = 1u;
	cap->buff_sta_support = 0;
	cap->off_chan_support = 0;
	cap->peer_curr_operclass = 0;
	cap->self_curr_operclass = 0;
	cap->peer_chan_len = 0;
	cap->peer_operclass_len = 0;
	cap->is_peer_responder = 1u;
	cap->pref_offchan_num = 0;
	cap->pref_offchan_bw = 0;

	ptr += sizeof(*cap);
	tlv = ptr;
	tlv->header = FIELD_PREP(WMI_TLV_TAG, WMI_TAG_ARRAY_STRUCT) |
		      FIELD_PREP(WMI_TLV_LEN, 0);

	ret = ath11k_wmi_cmd_send(wmi, skb, WMI_TDLS_PEER_UPDATE_CMDID);
	if (ret)
		dev_kfree_skb(skb);
	return ret;
}

static void yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(struct ath11k *ar,
							struct ieee80211_vif *vif)
{
	yudi_ath11k_scrub_vif_mgmt_queue(ar, vif);
}

static int yudi_ath11k_awdl_dp_create_peer_locked(struct ath11k *ar,
						  struct ath11k_vif *arvif,
						  const u8 *addr, u32 peer_type)
{
	struct peer_create_params parg = {};
	int ret;

	parg.vdev_id = arvif->vdev_id;
	parg.peer_addr = addr;
	parg.peer_type = peer_type;
	ret = ath11k_peer_create(ar, arvif, NULL, &parg);
	if (ret)
		return ret;

	ret = ath11k_dp_peer_setup(ar, arvif->vdev_id, addr);
	if (ret) {
		ath11k_peer_delete(ar, arvif->vdev_id, (u8 *)addr);
		return ret;
	}
	return 0;
}

static void yudi_ath11k_awdl_dp_sync_en0_ps_locked(struct ath11k *ar,
						   struct yudi_ath11k_awdl_dp *dp,
						   bool want_ps)
{
	struct ath11k_vif *iter;

	if (!ar || !dp)
		return;

	if (want_ps) {
		int en0_id = -1;
		bool already_live = false;

		spin_lock_bh(&ar->data_lock);
		list_for_each_entry(iter, &ar->arvifs, list) {
			if (!iter->awdl_dp &&
			    iter->vdev_type == WMI_VDEV_TYPE_STA &&
			    iter->vdev_subtype == WMI_VDEV_SUBTYPE_NONE &&
			    iter->is_up) {
				if (dp->en0_ps_forced && (int)iter->vdev_id == dp->en0_ps_vdev_id)
					already_live = true;
				if (en0_id < 0)
					en0_id = (int)iter->vdev_id;
			}
		}
		spin_unlock_bh(&ar->data_lock);

		if (already_live)
			return;
		if (dp->en0_ps_forced)
			yudi_ath11k_awdl_dp_sync_en0_ps_locked(ar, dp, false);
		if (en0_id >= 0) {
			(void)ath11k_wmi_set_sta_ps_param(ar, (u32)en0_id,
							  WMI_STA_PS_PARAM_INACTIVITY_TIME, 25);
			if (!ath11k_wmi_pdev_set_ps_mode(ar, (u32)en0_id, WMI_STA_PS_MODE_ENABLED)) {
				dp->en0_ps_forced = true;
				dp->en0_ps_vdev_id = en0_id;
			}
		}
	} else {
		int target_id;
		bool found = false;

		if (!dp->en0_ps_forced)
			return;
		target_id = dp->en0_ps_vdev_id;
		spin_lock_bh(&ar->data_lock);
		list_for_each_entry(iter, &ar->arvifs, list) {
			if (!iter->awdl_dp &&
			    (int)iter->vdev_id == target_id &&
			    iter->vdev_type == WMI_VDEV_TYPE_STA &&
			    iter->vdev_subtype == WMI_VDEV_SUBTYPE_NONE) {
				found = true;
				break;
			}
		}
		spin_unlock_bh(&ar->data_lock);
		if (found)
			(void)ath11k_wmi_pdev_set_ps_mode(ar, (u32)target_id, WMI_STA_PS_MODE_DISABLED);
		dp->en0_ps_forced = false;
		dp->en0_ps_vdev_id = -1;
	}
}

static int yudi_ath11k_awdl_dp_delete_one_unicast_peer_locked(struct ath11k *ar,
							      struct yudi_ath11k_awdl_dp *dp,
							      int slot)
{
	u8 mac[ETH_ALEN];
	bool was_tdls;
	struct peer_flush_params fp = {};

	if (!dp || dp->vdev_id < 0 || slot < 0 || slot >= YUDI_AWDL_HWDP_MAX_PEERS ||
	    !READ_ONCE(dp->peers[slot].used))
		return 0;

	ether_addr_copy(mac, dp->peers[slot].mac);
	was_tdls = dp->peers[slot].tdls_peering;
	/* Unpublish for lock-free RCU tx_data readers BEFORE zeroing metadata. */
	WRITE_ONCE(dp->peers[slot].used, false);
	synchronize_rcu();
	memset(&dp->peers[slot], 0, sizeof(dp->peers[slot]));

	if (dp->is_up) {
		if (was_tdls)
			(void)yudi_ath11k_wmi_tdls_peer_update(ar, dp->vdev_id, mac, 2 /* TEARDOWN */, false);
		(void)ath11k_wmi_set_peer_param(ar, mac, dp->vdev_id, WMI_PEER_AUTHORIZE, 0);
		yudi_ath11k_awdl_dp_stop_peer_rx_ba_locked(ar, dp->vdev_id, mac);
	}
	ath11k_dp_peer_cleanup(ar, dp->vdev_id, mac);
	fp.vdev_id = (u8)dp->vdev_id;
	fp.peer_tid_bitmap = 0xffffffffu;
	(void)ath11k_wmi_send_peer_flush_tids_cmd(ar, mac, &fp);
	return ath11k_peer_delete(ar, dp->vdev_id, mac);
}

static void yudi_ath11k_awdl_dp_delete_unicast_peers_locked(struct ath11k *ar,
							    struct yudi_ath11k_awdl_dp *dp)
{
	int i;

	if (!dp || dp->vdev_id < 0)
		return;
	for (i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
		if (!READ_ONCE(dp->peers[i].used))
			continue;
		(void)yudi_ath11k_awdl_dp_delete_one_unicast_peer_locked(ar, dp, i);
	}
	if (dp->is_up && dp->tdls_vdev_enabled) {
		(void)yudi_ath11k_wmi_tdls_set_state(ar, dp->vdev_id, 0 /* DISABLE */);
		dp->tdls_vdev_enabled = false;
	}
}

static void yudi_ath11k_awdl_dp_delete_anchor_peer_locked(struct ath11k *ar,
							  struct yudi_ath11k_awdl_dp *dp)
{
	u8 mac[ETH_ALEN];
	struct peer_flush_params fp = {};

	if (!dp || dp->vdev_id < 0 || !dp->anchor_created)
		return;
	ether_addr_copy(mac, dp->is_ap ? dp->self_mac : yudi_awdl_bss_mac);
	dp->anchor_created = false;
	ath11k_dp_peer_cleanup(ar, dp->vdev_id, mac);
	fp.vdev_id = (u8)dp->vdev_id;
	fp.peer_tid_bitmap = 0xffffffffu;
	(void)ath11k_wmi_send_peer_flush_tids_cmd(ar, mac, &fp);
	(void)ath11k_peer_delete(ar, dp->vdev_id, mac);
}

static void yudi_ath11k_awdl_dp_sync_en0_suspend_locked(struct ath11k *ar,
							struct yudi_ath11k_awdl_dp *dp,
							u8 want_mode)
{
	struct ath11k_vif *iter, *en0_arvif = NULL;
	int ret;

	if (!ar || !dp)
		return;
	/* Cycle 12: retire coex_mode == 1 (EN0_SUSPEND_DOWN) as strict no-op; only 0 (resume) and 2 (STOP) are valid. */
	if (want_mode != 0u && want_mode != 2u)
		want_mode = 0u;

	/* Resume first whenever suspended and target mode differs (including want_mode == 0). */
	if (dp->en0_susp_mode != 0 && dp->en0_susp_mode != want_mode) {
		int target_id = dp->en0_susp_vdev_id;

		spin_lock_bh(&ar->data_lock);
		list_for_each_entry(iter, &ar->arvifs, list) {
			if (!iter->awdl_dp &&
			    (int)iter->vdev_id == target_id &&
			    iter->vdev_type == WMI_VDEV_TYPE_STA &&
			    iter->vdev_subtype == WMI_VDEV_SUBTYPE_NONE) {
				en0_arvif = iter;
				break;
			}
		}
		spin_unlock_bh(&ar->data_lock);

		if (dp->en0_susp_mode == 2) {
			/* CRITICAL Dual-VDEV bcn=30000 Guard: restore AWDL STA bcn=100 BEFORE restarting vdev=0! */
			if (dp->vdev_id >= 0 && dp->is_up && !dp->is_ap && dp->sta_bcn_tu != 100u) {
				(void)ath11k_wmi_vdev_set_param_cmd(ar, (u32)dp->vdev_id,
								    WMI_VDEV_PARAM_BEACON_INTERVAL, 100u);
				dp->sta_bcn_tu = 100u;
			}
			if (en0_arvif && !en0_arvif->is_started) {
				ret = ath11k_mac_vdev_start(en0_arvif, &dp->en0_susp_chanctx);
				if (!ret)
					en0_arvif->is_started = true;
			}
		}
		if (en0_arvif && en0_arvif->is_started && !en0_arvif->is_up) {
			ret = ath11k_wmi_vdev_up(ar, en0_arvif->vdev_id, dp->en0_susp_aid,
						 dp->en0_susp_bssid, NULL, 0, 0);
			if (!ret)
				en0_arvif->is_up = true;
		}
		if (en0_arvif) {
			(void)ath11k_wmi_pdev_set_ps_mode(ar, en0_arvif->vdev_id,
							  dp->en0_susp_ps ? WMI_STA_PS_MODE_ENABLED
									  : WMI_STA_PS_MODE_DISABLED);
		}
		dp->en0_susp_mode = 0;
		dp->en0_susp_vdev_id = -1;
		WRITE_ONCE(g_yudi_awdl_en0_suspended, 0);
	}

	if (want_mode != 0 && dp->en0_susp_mode == 0) {
		struct ieee80211_chanctx_conf saved_ctx = {};
		int en0_id = -1;
		u32 en0_aid = 0;
		u8 en0_bssid[ETH_ALEN] = {};
		bool en0_ps = false;

		yudi_ath11k_awdl_dp_sync_en0_ps_locked(ar, dp, false);

		en0_arvif = NULL;
		spin_lock_bh(&ar->data_lock);
		list_for_each_entry(iter, &ar->arvifs, list) {
			if (!iter->awdl_dp &&
			    iter->vdev_type == WMI_VDEV_TYPE_STA &&
			    iter->vdev_subtype == WMI_VDEV_SUBTYPE_NONE &&
			    iter->is_started && iter->is_up &&
			    iter->aid > 0 && is_valid_ether_addr(iter->bssid)) {
				struct ieee80211_chanctx_conf *cptr =
					iter->vif ? rcu_access_pointer(iter->vif->bss_conf.chanctx_conf) : NULL;
				en0_arvif = iter;
				en0_id = (int)iter->vdev_id;
				en0_aid = iter->aid;
				ether_addr_copy(en0_bssid, iter->bssid);
				en0_ps = iter->ps;
				if (cptr && cptr->def.chan)
					saved_ctx = *cptr;
				else if (iter->chanctx.def.chan)
					saved_ctx = iter->chanctx;
				break;
			}
		}
		spin_unlock_bh(&ar->data_lock);

		if (!en0_arvif || en0_id < 0)
			return;
		if (want_mode == 2 && !saved_ctx.def.chan)
			return;
		if (want_mode == 2 && en0_arvif->vif)
			yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(ar, en0_arvif->vif);

		WRITE_ONCE(g_yudi_awdl_en0_suspended, 1);
		(void)ath11k_wmi_pdev_set_ps_mode(ar, (u32)en0_id, WMI_STA_PS_MODE_ENABLED);
		ret = ath11k_wmi_vdev_down(ar, (u32)en0_id);
		if (ret) {
			(void)ath11k_wmi_pdev_set_ps_mode(ar, (u32)en0_id,
							  en0_ps ? WMI_STA_PS_MODE_ENABLED
								 : WMI_STA_PS_MODE_DISABLED);
			WRITE_ONCE(g_yudi_awdl_en0_suspended, 0);
			return;
		}
		en0_arvif->is_up = false;

		if (want_mode == 2) {
			ret = ath11k_mac_vdev_stop(en0_arvif);
			if (ret) {
				/* Immediate rollback: bring vdev=0 back UP and restore PS. */
				if (!ath11k_wmi_vdev_up(ar, (u32)en0_id, en0_aid, en0_bssid, NULL, 0, 0))
					en0_arvif->is_up = true;
				(void)ath11k_wmi_pdev_set_ps_mode(ar, (u32)en0_id,
								  en0_ps ? WMI_STA_PS_MODE_ENABLED
									 : WMI_STA_PS_MODE_DISABLED);
				WRITE_ONCE(g_yudi_awdl_en0_suspended, 0);
				return;
			}
			en0_arvif->is_started = false;
			dp->en0_susp_chanctx = saved_ctx;
		}

		dp->en0_susp_vdev_id = en0_id;
		dp->en0_susp_aid = en0_aid;
		ether_addr_copy(dp->en0_susp_bssid, en0_bssid);
		dp->en0_susp_ps = en0_ps;
		dp->en0_susp_mode = want_mode;
	}
}

static void yudi_ath11k_awdl_dp_sync_wmi_burst_locked(struct ath11k *ar,
						      struct yudi_ath11k_awdl_dp *dp,
						      bool want_burst)
{
	if (!ar || !dp)
		return;
	if (want_burst && !dp->wmi_burst_on) {
		(void)ath11k_wmi_pdev_set_param(ar, WMI_PDEV_PARAM_BURST_DUR, 8000, ar->pdev->pdev_id);
		(void)ath11k_wmi_pdev_set_param(ar, WMI_PDEV_PARAM_BURST_ENABLE, 1, ar->pdev->pdev_id);
		if (dp->vdev_id >= 0 && dp->is_up)
			(void)ath11k_wmi_vdev_set_param_cmd(ar, (u32)dp->vdev_id,
							    WMI_VDEV_PARAM_DISABLE_DYN_BW_RTS, 1);
		dp->wmi_burst_on = true;
	} else if (!want_burst && dp->wmi_burst_on) {
		(void)ath11k_wmi_pdev_set_param(ar, WMI_PDEV_PARAM_BURST_ENABLE, 0, ar->pdev->pdev_id);
		if (dp->vdev_id >= 0 && dp->is_up)
			(void)ath11k_wmi_vdev_set_param_cmd(ar, (u32)dp->vdev_id,
							    WMI_VDEV_PARAM_DISABLE_DYN_BW_RTS, 0);
		dp->wmi_burst_on = false;
	}
}

int yudi_ath11k_en0_is_suspended(void)
{
	return READ_ONCE(g_yudi_awdl_en0_suspended);
}

void yudi_ath11k_awdl_dp_force_resume_en0(void)
{
	struct ath11k *ar = yudi_ath11k_primary_ar();
	struct ath11k_base *ab;

	if (!READ_ONCE(g_yudi_awdl_en0_suspended))
		return;
	if (!ar || !ar->ab) {
		WRITE_ONCE(g_yudi_awdl_en0_suspended, 0);
		return;
	}
	ab = ar->ab;
	if (test_bit(ATH11K_FLAG_RECOVERY, &ab->dev_flags) ||
	    test_bit(ATH11K_FLAG_CRASH_FLUSH, &ab->dev_flags)) {
		WRITE_ONCE(g_yudi_awdl_en0_suspended, 0);
		return;
	}
	mutex_lock(&ar->conf_mutex);
	if (g_yudi_awdl_dp)
		yudi_ath11k_awdl_dp_sync_en0_suspend_locked(ar, g_yudi_awdl_dp, 0);
	else
		WRITE_ONCE(g_yudi_awdl_en0_suspended, 0);
	mutex_unlock(&ar->conf_mutex);
}

static void yudi_ath11k_awdl_dp_teardown_locked(struct ath11k *ar)
{
	struct ath11k_base *ab = ar->ab;
	struct yudi_ath11k_awdl_dp *dp = g_yudi_awdl_dp;
	struct ieee80211_vif *vif;
	struct ath11k_vif *arvif;
	int vdev_id, i;

	if (!dp)
		return;
	yudi_ath11k_awdl_dp_sync_en0_suspend_locked(ar, dp, 0);
	yudi_ath11k_awdl_dp_sync_wmi_burst_locked(ar, dp, false);
	yudi_ath11k_awdl_dp_sync_en0_ps_locked(ar, dp, false);
	WRITE_ONCE(dp->ready, false);
	synchronize_rcu();

	vdev_id = dp->vdev_id;
	vif = dp->vif;
	if (vdev_id < 0 || !vif)
		return;

	arvif = ath11k_vif_to_arvif(vif);

	/* WCN6855 strict LIFO asymmetric teardown order:
	 *   1. Scrub queued wmi_mgmt_tx_queue skbs
	 *   2. Delete all secondary unicast TDLS peers BEFORE vdev_down / vdev_stop
	 *   3. vdev_down -> vdev_stop + sync
	 *   4. Flush & delete BSS anchor peer AFTER vdev_stop
	 *   5. peer_cleanup -> re-scrub mgmt queue -> idr scrub -> list_del -> vdev_delete -> kfree(vif) */
	yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(ar, vif);
	yudi_ath11k_awdl_dp_delete_unicast_peers_locked(ar, dp);

	if (dp->is_up) {
		if (dp->anchor_authorized) {
			(void)ath11k_wmi_set_peer_param(ar, yudi_awdl_bss_mac, vdev_id,
							WMI_PEER_AUTHORIZE, 0);
			dp->anchor_authorized = false;
		}
		ath11k_wmi_vdev_down(ar, vdev_id);
		dp->is_up = false;
		arvif->is_up = false;
	}
	if (dp->is_started) {
		reinit_completion(&ar->vdev_setup_done);
		if (!ath11k_wmi_vdev_stop(ar, vdev_id))
			ath11k_mac_vdev_setup_sync(ar);
		dp->is_started = false;
		arvif->is_started = false;
		if (ar->num_started_vdevs > 0)
			ar->num_started_vdevs--;
	}

	yudi_ath11k_awdl_dp_delete_anchor_peer_locked(ar, dp);
	ath11k_peer_cleanup(ar, vdev_id);

	/* Re-scrub mgmt queue before IDR/vif teardown without blocking workqueue flush under ar->conf_mutex. */
	yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(ar, vif);

	idr_for_each(&ar->txmgmt_idr, ath11k_mac_vif_txmgmt_idr_remove, vif);
	for (i = 0; i < ab->hw_params.hal_params->num_tx_rings; i++) {
		spin_lock_bh(&ab->dp.tx_ring[i].tx_idr_lock);
		idr_for_each(&ab->dp.tx_ring[i].txbuf_idr, ath11k_mac_vif_unref, vif);
		spin_unlock_bh(&ab->dp.tx_ring[i].tx_idr_lock);
	}

	spin_lock_bh(&ar->data_lock);
	list_del(&arvif->list);
	spin_unlock_bh(&ar->data_lock);

	reinit_completion(&ar->vdev_delete_done);
	if (!ath11k_wmi_vdev_delete(ar, vdev_id))
		wait_for_completion_timeout(&ar->vdev_delete_done,
					    ATH11K_VDEV_DELETE_TIMEOUT_HZ);
	ab->free_vdev_map |= 1LL << vdev_id;
	ar->allocated_vdev_map &= ~(1LL << vdev_id);
	if (ar->num_created_vdevs > 0)
		ar->num_created_vdevs--;

	yudi_awdl_set_hwdp_vdev_id(-1);
	kfree(vif);
	dp->vif = NULL;
	dp->vdev_id = -1;
	dp->freq_mhz = 0;
	dp->sta_bcn_tu = 0;
	dp->bw_mhz = 0;
	dp->tx_encap_raw = false;
	dp->tdls_vdev_enabled = false;
	dp->anchor_assoc_done = false;
	dp->anchor_authorized = false;
	dp->is_ap = false;
	dp->ap_awdl_bssid = false;
	dp->is_p2p_client = false;
	dp->en0_ps_forced = false;
	dp->en0_ps_vdev_id = -1;
	dp->en0_susp_mode = 0;
	dp->en0_susp_vdev_id = -1;
	dp->en0_susp_aid = 0;
	memset(dp->en0_susp_bssid, 0, sizeof(dp->en0_susp_bssid));
	dp->en0_susp_ps = false;
	memset(&dp->en0_susp_chanctx, 0, sizeof(dp->en0_susp_chanctx));
	dp->wmi_burst_on = false;
	WRITE_ONCE(g_yudi_awdl_en0_suspended, 0);
	dp->anchor_peer_id = 0;
	dp->anchor_hw_peer_id = 0;
	dp->anchor_ast_hash = 0;
	dp->ar = NULL;
	memset(dp->self_mac, 0, sizeof(dp->self_mac));
}

static int yudi_ath11k_awdl_dp_send_peer_assoc_locked(struct ath11k *ar,
						      struct ath11k_vif *arvif,
						      u32 freq_mhz, u8 bw_mhz,
						      const u8 peer_mac[6],
						      u16 associd, bool new_assoc,
						      bool is_vht80, u8 max_nss,
						      bool do_authorize)
{
	enum nl80211_band band = (freq_mhz >= 4000) ? NL80211_BAND_5GHZ : NL80211_BAND_2GHZ;
	const struct ieee80211_supported_band *sband = ar->hw->wiphy->bands[band];
	struct peer_assoc_params *arg;
	u8 nss = max_nss >= 2 ? min_t(u8, 2, ar->num_tx_chains ? : 1) : 1;
	bool use_vht = (band == NL80211_BAND_5GHZ) && is_vht80 && (bw_mhz >= 80);
	u16 peer_ht = 0x086f;
	u8 peer_dens = 0;
	u32 peer_vht = 0x038001b2;
	int i, ret;

	if (do_authorize)
		yudi_awdl_get_peer_phy_caps(peer_mac, &peer_ht, &peer_dens, &peer_vht);

	arg = kzalloc(sizeof(*arg), GFP_KERNEL);
	if (!arg)
		return -ENOMEM;

	ether_addr_copy(arg->peer_mac, peer_mac);
	ether_addr_copy(arg->peer_macaddr.addr, peer_mac);
	arg->vdev_id = arvif->vdev_id;
	arg->peer_new_assoc = new_assoc ? 1 : 0;
	arg->peer_associd = associd;
	arg->auth_flag = true;
	arg->is_assoc = true;
	arg->peer_caps = 0x0421;
	arg->peer_listen_intval = 1;
	arg->is_wme_set = true;
	arg->qos_flag = true;
	arg->ht_flag = true;
	arg->ldpc_flag = true;
	arg->spatial_mux_flag = (nss >= 2);
	arg->static_mimops_flag = (nss < 2);
	arg->peer_nss = nss;
	arg->peer_ht_caps = (band == NL80211_BAND_5GHZ) ? peer_ht : (peer_ht & ~0x0842u);
	arg->peer_max_mpdu = 65535;
	arg->peer_mpdu_density = peer_dens;
	arg->peer_rate_caps = WMI_HOST_RC_HT_FLAG | WMI_HOST_RC_SGI_FLAG;
	if (band == NL80211_BAND_5GHZ) {
		arg->bw_40 = true;
		arg->peer_rate_caps |= WMI_HOST_RC_CW40_FLAG;
	}
	if (nss >= 2)
		arg->peer_rate_caps |= WMI_HOST_RC_DS_FLAG;

	if (sband) {
		int nr = min_t(int, sband->n_bitrates, ARRAY_SIZE(arg->peer_legacy_rates.rates));
		arg->peer_legacy_rates.num_rates = nr;
		for (i = 0; i < nr; i++)
			arg->peer_legacy_rates.rates[i] =
				ath11k_mac_bitrate_to_rate(sband->bitrates[i].bitrate);
	}

	arg->peer_ht_rates.num_rates = nss * 8;
	for (i = 0; i < arg->peer_ht_rates.num_rates; i++)
		arg->peer_ht_rates.rates[i] = i;

	if (use_vht) {
		arg->vht_flag = true;
		arg->vht_capable = 1;
		arg->bw_80 = true;
		if (peer_vht & 0x00000180u) {
			arg->stbc_flag = true;
			if (peer_vht & 0x00000080u)
				arg->peer_rate_caps |= WMI_HOST_RC_TX_STBC_FLAG;
			if (peer_vht & 0x00000100u)
				arg->peer_rate_caps |= (1u << WMI_HOST_RC_RX_STBC_FLAG_S);
		}
		arg->peer_vht_caps = peer_vht;
		arg->peer_max_mpdu = 1048575;
		arg->rx_mcs_set = (nss >= 2) ? 0xfffa : 0xfffe;
		arg->tx_mcs_set = (arg->rx_mcs_set & ~IEEE80211_VHT_MCS_SUPPORT_0_11_MASK) |
				  IEEE80211_DISABLE_VHT_MCS_SUPPORT_0_11;
		arg->rx_max_rate = 867;
		arg->tx_max_rate = 867;
		arg->tx_max_mcs_nss = 0xff;
		arg->peer_phymode = MODE_11AC_VHT80;
	} else {
		arg->peer_phymode = (band == NL80211_BAND_5GHZ) ? MODE_11NA_HT20 : MODE_11NG_HT20;
	}

	reinit_completion(&ar->peer_assoc_done);
	ret = ath11k_wmi_send_peer_assoc_cmd(ar, arg);
	if (!ret && !wait_for_completion_timeout(&ar->peer_assoc_done, HZ))
		ret = -ETIMEDOUT;

	kfree(arg);
	if (ret)
		return ret;

	(void)ath11k_wmi_set_peer_param(ar, peer_mac, arvif->vdev_id,
					WMI_PEER_MIMO_PS_STATE,
					(nss >= 2) ? WMI_PEER_SMPS_PS_NONE : WMI_PEER_SMPS_STATIC);
	if (do_authorize && (yudi_awdl_hwdp_rxcfg() & 0x100000))
		(void)ath11k_wmi_set_peer_param(ar, peer_mac, arvif->vdev_id,
						WMI_PEER_AMPDU, 64);
	if (!do_authorize)
		return 0;
	ret = ath11k_wmi_set_peer_param(ar, peer_mac, arvif->vdev_id,
					WMI_PEER_AUTHORIZE, 1);
	if (!ret && yudi_awdl_hwdp_wmi_addba())
		(void)ath11k_wmi_addba_send(ar, arvif->vdev_id, peer_mac, 0, 64);
	return ret;
}

static bool yudi_ath11k_awdl_80mhz_valid(struct wiphy *wiphy, u32 center1)
{
	static const s32 offs[4] = { -30, -10, 10, 30 };
	int i;

	for (i = 0; i < 4; i++) {
		struct ieee80211_channel *c = ieee80211_get_channel(wiphy, (int)center1 + offs[i]);
		if (!c || (c->flags & (IEEE80211_CHAN_DISABLED | IEEE80211_CHAN_RADAR | IEEE80211_CHAN_NO_80MHZ)))
			return false;
	}
	return true;
}

static void yudi_ath11k_awdl_dp_build_chandef(struct ieee80211_hw *hw, u32 freq_mhz,
					      u8 bw_mhz, struct cfg80211_chan_def *def)
{
	struct ieee80211_channel *chan = ieee80211_get_channel(hw->wiphy, freq_mhz);

	memset(def, 0, sizeof(*def));
	if (!chan || (chan->flags & IEEE80211_CHAN_DISABLED))
		return;

	def->chan = chan;
	def->width = NL80211_CHAN_WIDTH_20;
	def->center_freq1 = freq_mhz;

	if (bw_mhz >= 80 && chan->band == NL80211_BAND_5GHZ) {
		u32 c1 = 0;
		if (freq_mhz >= 5745 && freq_mhz <= 5805)
			c1 = 5775;
		else if (freq_mhz >= 5180 && freq_mhz <= 5240)
			c1 = 5210;
		if (c1 && yudi_ath11k_awdl_80mhz_valid(hw->wiphy, c1)) {
			def->width = NL80211_CHAN_WIDTH_80;
			def->center_freq1 = c1;
		}
	}
}

static int yudi_ath11k_awdl_dp_install_ap_bcn_locked(struct ath11k *ar, u32 vdev_id,
						     const u8 self_mac[6], const u8 bssid[6])
{
	static const u8 rates_ie[10] = { 0x01, 0x08, 0x8c, 0x12, 0x98, 0x24, 0xb0, 0x48, 0x60, 0x6c };
	static const u8 tim_ie[6] = { 0x05, 0x04, 0x00, 0x01, 0x00, 0x00 };
	struct ieee80211_mutable_offsets offs = {};
	struct sk_buff *bcn;
	u8 *p;
	int ret;

	(void)ath11k_wmi_pdev_set_param(ar, WMI_PDEV_PARAM_BEACON_TX_MODE,
					WMI_BEACON_STAGGERED_MODE, ar->pdev->pdev_id);

	bcn = alloc_skb(64, GFP_KERNEL);
	if (!bcn)
		return -ENOMEM;

	p = skb_put_zero(bcn, 54);
	/* 802.11 Beacon header (24 B) */
	*(__le16 *)(p + 0) = cpu_to_le16(IEEE80211_FTYPE_MGMT | IEEE80211_STYPE_BEACON);
	memset(p + 4, 0xff, ETH_ALEN);
	ether_addr_copy(p + 10, self_mac);
	ether_addr_copy(p + 16, bssid);
	/* Fixed params (12 B, offset 24..35): TSF=0, beacon_int=5000, capab=0x0401 */
	*(__le16 *)(p + 32) = cpu_to_le16(5000);
	*(__le16 *)(p + 34) = cpu_to_le16(0x0401);
	/* Hidden SSID IE (2 B, offset 36..37) = { 0x00, 0x00 } (already zeroed) */
	/* Supported Rates IE (10 B, offset 38..47) */
	memcpy(p + 38, rates_ie, sizeof(rates_ie));
	/* TIM IE (6 B, offset 48..53) */
	memcpy(p + 48, tim_ie, sizeof(tim_ie));

	offs.tim_offset = 48;
	offs.tim_length = 6;

	ret = ath11k_wmi_bcn_tmpl(ar, vdev_id, &offs, bcn, 0);
	kfree_skb(bcn);
	return ret;
}

static int yudi_ath11k_awdl_dp_create_vdev_locked(struct ath11k *ar,
						  struct yudi_ath11k_awdl_dp *dp,
						  const u8 self_mac[6])
{
	struct ath11k_base *ab = ar->ab;
	struct ieee80211_vif *vif;
	struct ath11k_vif *arvif;
	struct vdev_create_params varg = {};
	int rxcfg = yudi_awdl_hwdp_rxcfg();
	bool want_ap = !!(rxcfg & 0x40000);
	bool want_ap_awdl_bssid = want_ap && !!(rxcfg & 0x80000);
	bool want_p2p_cli = !want_ap && !!(rxcfg & 0x40000000);
	const u8 *anchor_mac = want_ap ? self_mac : yudi_awdl_bss_mac;
	const u8 *vdev_bssid = (!want_ap || want_ap_awdl_bssid) ? yudi_awdl_bss_mac : self_mac;
	int vdev_id, ret;
	u16 nss;

	if (!ab->free_vdev_map || ar->num_created_vdevs >= TARGET_NUM_VDEVS(ab))
		return -EBUSY;

	vif = kzalloc(sizeof(*vif) + sizeof(*arvif), GFP_KERNEL);
	if (!vif)
		return -ENOMEM;

	vif->type = want_ap ? NL80211_IFTYPE_AP : NL80211_IFTYPE_STATION;
	ether_addr_copy(vif->addr, self_mac);

	arvif = ath11k_vif_to_arvif(vif);
	arvif->ar = ar;
	arvif->vif = vif;
	arvif->awdl_dp = true;
	arvif->vdev_type = want_ap ? WMI_VDEV_TYPE_AP : WMI_VDEV_TYPE_STA;
	arvif->vdev_subtype = want_p2p_cli ? WMI_VDEV_SUBTYPE_P2P_CLIENT : WMI_VDEV_SUBTYPE_NONE;
	arvif->beacon_interval = want_ap ? 5000 : 1000;
	arvif->dtim_period = 1;
	ether_addr_copy(arvif->bssid, vdev_bssid);

	vdev_id = __ffs64(ab->free_vdev_map);
	arvif->vdev_id = vdev_id;

	varg.if_id = vdev_id;
	varg.type = arvif->vdev_type;
	varg.subtype = arvif->vdev_subtype;
	varg.pdev_id = ar->pdev->pdev_id;
	varg.mbssid_flags = WMI_HOST_VDEV_FLAGS_NON_MBSSID_AP;
	if (ar->pdev->cap.supported_bands & WMI_HOST_WLAN_2G_CAP) {
		varg.chains[NL80211_BAND_2GHZ].tx = ar->num_tx_chains ? : 1;
		varg.chains[NL80211_BAND_2GHZ].rx = ar->num_rx_chains ? : 1;
	}
	if (ar->pdev->cap.supported_bands & WMI_HOST_WLAN_5G_CAP) {
		varg.chains[NL80211_BAND_5GHZ].tx = ar->num_tx_chains ? : 1;
		varg.chains[NL80211_BAND_5GHZ].rx = ar->num_rx_chains ? : 1;
	}

	ret = ath11k_wmi_vdev_create(ar, (u8 *)self_mac, &varg);
	if (ret) {
		kfree(vif);
		return ret;
	}

	ar->num_created_vdevs++;
	ar->allocated_vdev_map |= 1LL << vdev_id;
	ab->free_vdev_map &= ~(1LL << vdev_id);

	spin_lock_bh(&ar->data_lock);
	list_add(&arvif->list, &ar->arvifs);
	spin_unlock_bh(&ar->data_lock);

	dp->ar = ar;
	dp->vif = vif;
	dp->vdev_id = vdev_id;
	dp->is_ap = want_ap;
	dp->ap_awdl_bssid = want_ap_awdl_bssid;
	dp->is_p2p_client = want_p2p_cli;
	ether_addr_copy(dp->self_mac, self_mac);
	yudi_awdl_set_hwdp_vdev_id(vdev_id);

	ath11k_dp_vdev_tx_attach(ar, arvif);
	{
		arvif->hal_addr_search_flags = (rxcfg & 0x0800) ? HAL_TX_ADDRY_EN : HAL_TX_ADDRX_EN;
		arvif->search_type = HAL_TX_ADDR_SEARCH_DEFAULT;

		nss = hweight32(ar->cfg_tx_chainmask) ? : 1;
		bool want_raw = !!yudi_awdl_hwdp_raw_encap();
		ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_NSS, nss);
		ret = ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_TX_ENCAP_TYPE,
						    want_raw ? ATH11K_HW_TXRX_RAW : ATH11K_HW_TXRX_NATIVE_WIFI);
		if (ret) {
			yudi_ath11k_awdl_dp_teardown_locked(ar);
			return ret;
		}
		WRITE_ONCE(dp->tx_encap_raw, want_raw);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_RTS_THRESHOLD,
						    ar->hw->wiphy->rts_threshold ? : 2347);
	}
	ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_RX_DECAP_TYPE,
				      ATH11K_HW_TXRX_NATIVE_WIFI);
	if (want_ap) {
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_BEACON_INTERVAL, 5000);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_DTIM_PERIOD, 1);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id,
						    WMI_VDEV_PARAM_AP_KEEPALIVE_MIN_IDLE_INACTIVE_TIME_SECS,
						    65535);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id,
						    WMI_VDEV_PARAM_AP_KEEPALIVE_MAX_IDLE_INACTIVE_TIME_SECS,
						    65535);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id,
						    WMI_VDEV_PARAM_AP_KEEPALIVE_MAX_UNRESPONSIVE_TIME_SECS,
						    65535);
	}

	/* CRITICAL WCN6855 vdev_start_delay=true ORDER:
	 * Create BSS anchor / AP self-peer BEFORE ath11k_wmi_vdev_start()! */
	ret = yudi_ath11k_awdl_dp_create_peer_locked(ar, arvif, anchor_mac,
						     WMI_PEER_TYPE_DEFAULT);
	if (ret) {
		yudi_ath11k_awdl_dp_teardown_locked(ar);
		return ret;
	}
	{
		struct ath11k_peer *ap;
		spin_lock_bh(&ab->base_lock);
		ap = ath11k_peer_find(ab, vdev_id, anchor_mac);
		if (ap) {
			dp->anchor_peer_id = (u16)ap->peer_id;
			dp->anchor_hw_peer_id = ap->hw_peer_id;
			dp->anchor_ast_hash = ap->ast_hash;
		}
		spin_unlock_bh(&ab->base_lock);
	}
	dp->anchor_created = true;
	return 0;
}

static inline u32 yudi_ath11k_awdl_dp_sta_bcn_tu_locked(struct ath11k *ar,
							struct yudi_ath11k_awdl_dp *dp,
							int rxcfg)
{
	int other_started = ar->num_started_vdevs - (dp->is_started ? 1 : 0);

	if (rxcfg & 0x2000000)
		return 30000u;
	if (rxcfg & 0x4000000)
		return 100u;
	return (other_started > 0) ? 100u : 30000u;
}

static void yudi_ath11k_awdl_dp_apply_wmm_locked(struct ath11k *ar,
						 struct yudi_ath11k_awdl_dp *dp,
						 int rxcfg);

static void yudi_ath11k_awdl_dp_apply_post_up_locked(struct ath11k *ar,
						     struct yudi_ath11k_awdl_dp *dp,
						     int rxcfg)
{
	u32 vdev_id = (u32)dp->vdev_id;
	u32 coex_mode = ((u32)rxcfg & 0x18000000u) >> 27;
	u8 want_susp = (coex_mode == 2u) ? 2u : 0u;
	bool want_burst = (coex_mode == 3u);

	yudi_ath11k_awdl_dp_sync_en0_suspend_locked(ar, dp, want_susp);

	if (!dp->is_ap) {
		u32 bcn_tu = yudi_ath11k_awdl_dp_sta_bcn_tu_locked(ar, dp, rxcfg);

		if (!ath11k_wmi_set_peer_param(ar, yudi_awdl_bss_mac, vdev_id,
					       WMI_PEER_AUTHORIZE, 1))
			dp->anchor_authorized = true;
		(void)ath11k_wmi_set_sta_ps_param(ar, vdev_id, WMI_STA_PS_PARAM_RX_WAKE_POLICY,
						  WMI_STA_PS_RX_WAKE_POLICY_WAKE);
		(void)ath11k_wmi_set_sta_ps_param(ar, vdev_id, WMI_STA_PS_PARAM_TX_WAKE_THRESHOLD,
						  WMI_STA_PS_TX_WAKE_THRESHOLD_ALWAYS);
		(void)ath11k_wmi_set_sta_ps_param(ar, vdev_id, WMI_STA_PS_PARAM_PSPOLL_COUNT,
						  WMI_STA_PS_PSPOLL_COUNT_NO_MAX);
		(void)ath11k_wmi_pdev_set_ps_mode(ar, vdev_id, WMI_STA_PS_MODE_DISABLED);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_BEACON_INTERVAL, bcn_tu);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_DTIM_PERIOD, 1);
		dp->sta_bcn_tu = bcn_tu;
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_EARLY_RX_ADJUST_ENABLE, 0);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_STA_QUICKKICKOUT, 0);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_ROAM_FW_OFFLOAD, 0);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_IS_POWER_COLLAPSE_ALLOWED, 0);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_IS_AWAKE_ON_TXRX_ENABLED, 1);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_BMISS_COUNT_MAX, 255);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_BMISS_FIRST_BCNT, 255);
		(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_BMISS_FINAL_BCNT, 255);
		if (!(rxcfg & 0x0004) &&
		    test_bit(WMI_TLV_SERVICE_TDLS, ar->ab->wmi_ab.svc_map) &&
		    !dp->tdls_vdev_enabled) {
			u32 tdls_state = (rxcfg & 0x0008) ? 3u : 1u;
			if (!yudi_ath11k_wmi_tdls_set_state(ar, vdev_id, tdls_state))
				dp->tdls_vdev_enabled = true;
		}
	}

	yudi_ath11k_awdl_dp_sync_en0_ps_locked(ar, dp, !!(rxcfg & 0x20000000) && dp->en0_susp_mode == 0);
	(void)ath11k_wmi_pdev_set_param(ar, WMI_PDEV_PARAM_DYNAMIC_BW, 1, ar->pdev->pdev_id);
	(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_BA_MODE,
					    WMI_BA_MODE_BUFFER_SIZE_256);
	(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_FEATURE_WMM, 1);
	yudi_ath11k_awdl_dp_apply_wmm_locked(ar, dp, rxcfg);
	(void)ath11k_wmi_vdev_set_param_cmd(ar, vdev_id, WMI_VDEV_PARAM_AMPDU_PER_AC, 0xFu);
	(void)yudi_ath11k_wmi_vdev_set_custom_aggr_size(ar, vdev_id, 64u, 64u, 0u);
	yudi_ath11k_awdl_dp_sync_wmi_burst_locked(ar, dp, want_burst);
}

static void yudi_ath11k_awdl_dp_apply_wmm_locked(struct ath11k *ar,
						 struct yudi_ath11k_awdl_dp *dp,
						 int rxcfg)
{
	struct wmi_wmm_params_all_arg wmm = {};
	u32 vdev_id = (u32)dp->vdev_id;
	int other_started = ar->num_started_vdevs - (dp->is_started ? 1 : 0);

	if (rxcfg & 0x8000) {
		wmm.ac_be.aifs = 3; wmm.ac_be.cwmin = 15; wmm.ac_be.cwmax = 1023; wmm.ac_be.txop = 0;
	} else if (other_started <= 0 || dp->en0_ps_forced || dp->en0_susp_mode != 0) {
		wmm.ac_be.aifs = 2; wmm.ac_be.cwmin = 7;  wmm.ac_be.cwmax = 15;   wmm.ac_be.txop = 94;
	} else {
		wmm.ac_be.aifs = 3; wmm.ac_be.cwmin = 15; wmm.ac_be.cwmax = 1023; wmm.ac_be.txop = 64;
	}
	wmm.ac_bk.aifs = 7; wmm.ac_bk.cwmin = 15; wmm.ac_bk.cwmax = 1023; wmm.ac_bk.txop = 0;
	wmm.ac_vi.aifs = 2; wmm.ac_vi.cwmin = 7;  wmm.ac_vi.cwmax = 15;   wmm.ac_vi.txop = 94;
	wmm.ac_vo.aifs = 2; wmm.ac_vo.cwmin = 3;  wmm.ac_vo.cwmax = 7;    wmm.ac_vo.txop = 47;
	(void)ath11k_wmi_send_wmm_update_cmd_tlv(ar, vdev_id, &wmm, WMI_WMM_PARAM_TYPE_LEGACY);
}

static int yudi_ath11k_awdl_dp_sync_vdev(void *hw_ctx, const u8 self_mac[6],
					 u32 freq_mhz, u8 bw_mhz)
{
	struct ath11k_base *ab = hw_ctx;
	struct ath11k *ar;
	struct yudi_ath11k_awdl_dp *dp;
	struct cfg80211_chan_def def;
	struct wmi_vdev_start_req_arg sarg = {};
	struct ath11k_vif *arvif;
	int rxcfg = yudi_awdl_hwdp_rxcfg();
	bool want_raw = !!yudi_awdl_hwdp_raw_encap();
	u32 want_bcn_tu;
	u8 eff_bw;
	int ret = 0;

	if (!ab || ab->num_radios < 1 || !ab->pdevs[0].ar || !self_mac)
		return -ENODEV;
	if (test_bit(ATH11K_FLAG_RECOVERY, &ab->dev_flags) ||
	    test_bit(ATH11K_FLAG_CRASH_FLUSH, &ab->dev_flags))
		return -ESHUTDOWN;

	ar = ab->pdevs[0].ar;
	if (bw_mhz == 0)
		bw_mhz = 80;
	yudi_ath11k_awdl_dp_build_chandef(ar->hw, freq_mhz, bw_mhz, &def);
	if (!def.chan)
		return -EINVAL;
	eff_bw = (def.width == NL80211_CHAN_WIDTH_80) ? 80 : 20;

	mutex_lock(&ar->conf_mutex);
	if (!g_yudi_awdl_dp) {
		g_yudi_awdl_dp = kzalloc(sizeof(*g_yudi_awdl_dp), GFP_KERNEL);
		if (!g_yudi_awdl_dp) {
			mutex_unlock(&ar->conf_mutex);
			return -ENOMEM;
		}
		g_yudi_awdl_dp->vdev_id = -1;
		g_yudi_awdl_dp->en0_ps_vdev_id = -1;
		g_yudi_awdl_dp->en0_susp_vdev_id = -1;
	}
	dp = g_yudi_awdl_dp;
	dp->ab = ab;

	if (dp->vdev_id >= 0 && dp->is_up &&
	    ether_addr_equal(dp->self_mac, self_mac) &&
	    dp->freq_mhz == freq_mhz && dp->bw_mhz == eff_bw) {
		u32 coex_mode = ((u32)rxcfg & 0x18000000u) >> 27;
		u8 want_susp = (coex_mode == 2u) ? 2u : 0u;
		bool want_burst = (coex_mode == 3u);

		if (READ_ONCE(dp->tx_encap_raw) != want_raw) {
			ret = ath11k_wmi_vdev_set_param_cmd(ar, dp->vdev_id,
							    WMI_VDEV_PARAM_TX_ENCAP_TYPE,
							    want_raw ? ATH11K_HW_TXRX_RAW : ATH11K_HW_TXRX_NATIVE_WIFI);
			if (!ret)
				WRITE_ONCE(dp->tx_encap_raw, want_raw);
		}
		if (!ret) {
			yudi_ath11k_awdl_dp_sync_en0_suspend_locked(ar, dp, want_susp);
			yudi_ath11k_awdl_dp_sync_en0_ps_locked(ar, dp, !!(rxcfg & 0x20000000) && dp->en0_susp_mode == 0);
		}
		if (!ret && !dp->is_ap) {
			want_bcn_tu = yudi_ath11k_awdl_dp_sta_bcn_tu_locked(ar, dp, rxcfg);
			if (dp->sta_bcn_tu != want_bcn_tu) {
				ret = ath11k_wmi_vdev_set_param_cmd(ar, dp->vdev_id,
								    WMI_VDEV_PARAM_BEACON_INTERVAL,
								    want_bcn_tu);
				if (!ret)
					dp->sta_bcn_tu = want_bcn_tu;
			}
		}
		if (!ret) {
			yudi_ath11k_awdl_dp_apply_wmm_locked(ar, dp, rxcfg);
			yudi_ath11k_awdl_dp_sync_wmi_burst_locked(ar, dp, want_burst);
		}
		mutex_unlock(&ar->conf_mutex);
		return ret;
	}

	if (dp->vdev_id >= 0 && !ether_addr_equal(dp->self_mac, self_mac))
		yudi_ath11k_awdl_dp_teardown_locked(ar);

	if (dp->vdev_id < 0) {
		ret = yudi_ath11k_awdl_dp_create_vdev_locked(ar, dp, self_mac);
		if (ret) {
			mutex_unlock(&ar->conf_mutex);
			return ret;
		}
	}

	arvif = ath11k_vif_to_arvif(dp->vif);

	if (READ_ONCE(dp->tx_encap_raw) != want_raw) {
		ret = ath11k_wmi_vdev_set_param_cmd(ar, dp->vdev_id,
						    WMI_VDEV_PARAM_TX_ENCAP_TYPE,
						    want_raw ? ATH11K_HW_TXRX_RAW : ATH11K_HW_TXRX_NATIVE_WIFI);
		if (ret) {
			mutex_unlock(&ar->conf_mutex);
			return ret;
		}
		WRITE_ONCE(dp->tx_encap_raw, want_raw);
	}

	want_bcn_tu = dp->is_ap ? 5000u : yudi_ath11k_awdl_dp_sta_bcn_tu_locked(ar, dp, rxcfg);
	sarg.vdev_id = dp->vdev_id;
	sarg.dtim_period = 1;
	sarg.bcn_intval = want_bcn_tu;
	sarg.hidden_ssid = dp->is_ap;
	sarg.channel.freq = def.chan->center_freq;
	sarg.channel.band_center_freq1 = def.center_freq1;
	sarg.channel.band_center_freq2 = def.center_freq2;
	sarg.channel.mode = ath11k_phymodes[def.chan->band][def.width];
	sarg.channel.chan_radar = !!(def.chan->flags & IEEE80211_CHAN_RADAR);
	sarg.channel.min_power = 0;
	sarg.channel.max_power = def.chan->max_power;
	sarg.channel.max_reg_power = def.chan->max_reg_power;
	sarg.channel.max_antenna_gain = def.chan->max_antenna_gain;
	sarg.channel.passive = !!(def.chan->flags & IEEE80211_CHAN_NO_IR);
	sarg.pref_tx_streams = ar->num_tx_chains ? : 1;
	sarg.pref_rx_streams = ar->num_rx_chains ? : 1;
	sarg.mbssid_flags = WMI_HOST_VDEV_FLAGS_NON_MBSSID_AP;

	if (dp->is_up) {
		yudi_ath11k_awdl_dp_sync_en0_suspend_locked(ar, dp, 0);
		yudi_ath11k_awdl_dp_sync_wmi_burst_locked(ar, dp, false);
		yudi_ath11k_awdl_dp_sync_en0_ps_locked(ar, dp, false);
		/* Recompute bcn_intval AFTER resuming en0 so WMI_VDEV_RESTART never uses 30000 while en0 is started. */
		want_bcn_tu = dp->is_ap ? 5000u : yudi_ath11k_awdl_dp_sta_bcn_tu_locked(ar, dp, rxcfg);
		sarg.bcn_intval = want_bcn_tu;
		WRITE_ONCE(dp->ready, false);
		synchronize_rcu();
		yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(ar, dp->vif);
		yudi_ath11k_awdl_dp_delete_unicast_peers_locked(ar, dp);
		if (!dp->is_ap && dp->anchor_authorized) {
			(void)ath11k_wmi_set_peer_param(ar, yudi_awdl_bss_mac, dp->vdev_id,
							WMI_PEER_AUTHORIZE, 0);
			dp->anchor_authorized = false;
		}
		ath11k_wmi_vdev_down(ar, dp->vdev_id);
		dp->is_up = false;
		arvif->is_up = false;
		reinit_completion(&ar->vdev_setup_done);
		ret = ath11k_wmi_vdev_start(ar, &sarg, true);
		if (!ret)
			ret = ath11k_mac_vdev_setup_sync(ar);
		if (ret) {
			yudi_ath11k_awdl_dp_teardown_locked(ar);
			mutex_unlock(&ar->conf_mutex);
			return ret;
		}
	} else {
		reinit_completion(&ar->vdev_setup_done);
		ret = ath11k_wmi_vdev_start(ar, &sarg, false);
		if (!ret)
			ret = ath11k_mac_vdev_setup_sync(ar);
		if (ret) {
			yudi_ath11k_awdl_dp_teardown_locked(ar);
			mutex_unlock(&ar->conf_mutex);
			return ret;
		}
		dp->is_started = true;
		arvif->is_started = true;
		ar->num_started_vdevs++;
	}

	{
		const u8 *up_bssid = (!dp->is_ap || dp->ap_awdl_bssid) ? yudi_awdl_bss_mac : dp->self_mac;
		u32 up_aid = dp->is_ap ? 0 : 1;

		if (dp->is_ap) {
			ret = yudi_ath11k_awdl_dp_install_ap_bcn_locked(ar, dp->vdev_id,
									dp->self_mac, up_bssid);
			if (ret) {
				yudi_ath11k_awdl_dp_teardown_locked(ar);
				mutex_unlock(&ar->conf_mutex);
				return ret;
			}
			ret = ath11k_wmi_vdev_up(ar, dp->vdev_id, up_aid, up_bssid, NULL, 0, 0);
			if (ret) {
				yudi_ath11k_awdl_dp_teardown_locked(ar);
				mutex_unlock(&ar->conf_mutex);
				return ret;
			}
		} else {
			/* Associate BSS anchor peer BEFORE ath11k_wmi_vdev_up() using explicit (freq_mhz, eff_bw). */
			ret = yudi_ath11k_awdl_dp_send_peer_assoc_locked(ar, arvif, freq_mhz, eff_bw,
									 yudi_awdl_bss_mac, 1,
									 !dp->anchor_assoc_done,
									 eff_bw >= 80, 2, false);
			if (ret) {
				yudi_ath11k_awdl_dp_teardown_locked(ar);
				mutex_unlock(&ar->conf_mutex);
				return ret;
			}
			dp->anchor_assoc_done = true;

			ret = ath11k_wmi_vdev_up(ar, dp->vdev_id, up_aid, up_bssid, NULL, 0, 0);
			if (ret) {
				yudi_ath11k_awdl_dp_teardown_locked(ar);
				mutex_unlock(&ar->conf_mutex);
				return ret;
			}
		}
		dp->is_up = true;
		arvif->is_up = true;
		yudi_ath11k_awdl_dp_apply_post_up_locked(ar, dp, rxcfg);
	}

	dp->freq_mhz = freq_mhz;
	dp->bw_mhz = eff_bw;
	WRITE_ONCE(dp->ready, true);
	ath11k_info(ab, "awdl_dp: vdev=%d up mode=%s freq=%u center1=%u width=%uMHz phymode=%u raw=%d bcn=%u v0ps=%d anchor=(pid=%u hw=%u hash=0x%x) tdls_svc=%d nan=%d/%d ndi=%d/%d srch=0x%x offld=%u/%u tdls_v=%u\n",
		    dp->vdev_id,
		    dp->is_ap ? (dp->ap_awdl_bssid ? "AP-BSS" : "AP") :
		    (dp->is_p2p_client ? "STA-P2P" : "STA"),
		    freq_mhz, def.center_freq1, dp->bw_mhz, sarg.channel.mode,
		    dp->tx_encap_raw ? 1 : 0,
		    dp->is_ap ? 5000u : dp->sta_bcn_tu,
		    dp->en0_ps_forced ? 1 : 0,
		    dp->anchor_peer_id, dp->anchor_hw_peer_id,
		    dp->anchor_ast_hash,
		    test_bit(WMI_TLV_SERVICE_TDLS, ab->wmi_ab.svc_map) ? 1 : 0,
		    test_bit(WMI_TLV_SERVICE_NAN, ab->wmi_ab.svc_map) ? 1 : 0,
		    test_bit(WMI_TLV_SERVICE_NAN_DATA, ab->wmi_ab.svc_map) ? 1 : 0,
		    test_bit(WMI_TLV_SERVICE_NDI_DBS_SUPPORT, ab->wmi_ab.svc_map) ? 1 : 0,
		    test_bit(WMI_TLV_SERVICE_NDI_SAP_SUPPORT, ab->wmi_ab.svc_map) ? 1 : 0,
		    arvif->hal_addr_search_flags,
		    ab->wmi_ab.wlan_resource_config.num_offload_peers,
		    ab->wmi_ab.wlan_resource_config.num_offload_reorder_buffs,
		    ab->wmi_ab.wlan_resource_config.num_tdls_vdevs);
	mutex_unlock(&ar->conf_mutex);
	return 0;
}

static int yudi_ath11k_awdl_dp_ensure_peer(void *hw_ctx, const u8 peer_mac[6],
					   int is_vht80, u8 max_nss)
{
	struct ath11k_base *ab = hw_ctx;
	struct ath11k *ar;
	struct yudi_ath11k_awdl_dp *dp;
	struct ath11k_vif *arvif;
	int i, free_idx = -1, ret;
	int rxcfg = yudi_awdl_hwdp_rxcfg();
	int tdls_st_rc = 0, tdls_up_rc = 0;
	u8 want_nss = max_nss >= 2 ? 2 : 1;
	bool want_vht, use_tdls_wmi;

	if (!ab || ab->num_radios < 1 || !ab->pdevs[0].ar || !peer_mac)
		return -ENODEV;
	if (test_bit(ATH11K_FLAG_RECOVERY, &ab->dev_flags) ||
	    test_bit(ATH11K_FLAG_CRASH_FLUSH, &ab->dev_flags))
		return -ESHUTDOWN;
	ar = ab->pdevs[0].ar;

	mutex_lock(&ar->conf_mutex);
	dp = g_yudi_awdl_dp;
	if (!dp || dp->vdev_id < 0 || !dp->is_up || !dp->vif) {
		mutex_unlock(&ar->conf_mutex);
		return -ENOLINK;
	}
	want_vht = is_vht80 && (dp->bw_mhz >= 80);

	for (i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
		if (READ_ONCE(dp->peers[i].used) && ether_addr_equal(dp->peers[i].mac, peer_mac)) {
			if (dp->peers[i].is_vht80 == want_vht && dp->peers[i].max_nss >= want_nss) {
				mutex_unlock(&ar->conf_mutex);
				return 0;
			}
			free_idx = i;
			break;
		}
		if (!READ_ONCE(dp->peers[i].used) && free_idx < 0)
			free_idx = i;
	}
	if (free_idx < 0) {
		mutex_unlock(&ar->conf_mutex);
		return -ENOSPC;
	}

	arvif = ath11k_vif_to_arvif(dp->vif);
	if (READ_ONCE(dp->peers[free_idx].used))
		(void)yudi_ath11k_awdl_dp_delete_one_unicast_peer_locked(ar, dp, free_idx);

	if (!READ_ONCE(dp->peers[free_idx].used)) {
		u32 peer_type = dp->is_ap ? WMI_PEER_TYPE_DEFAULT : WMI_PEER_TYPE_TDLS;
		struct ath11k_peer *peer;

		/* STA mode: strictly TDLS peer type (zero fallback); AP mode: standard STA client peer. */
		ret = yudi_ath11k_awdl_dp_create_peer_locked(ar, arvif, peer_mac, peer_type);
		if (ret) {
			mutex_unlock(&ar->conf_mutex);
			return ret;
		}
		if (!dp->is_ap) {
			/* Preserve BSS anchor ast_idx/ast_hash on STA arvif after creating unicast TDLS peer. */
			arvif->ast_idx = dp->anchor_hw_peer_id;
			arvif->ast_hash = dp->anchor_ast_hash;
		}

		memset(&dp->peers[free_idx], 0, sizeof(dp->peers[free_idx]));
		ether_addr_copy(dp->peers[free_idx].mac, peer_mac);
		dp->peers[free_idx].peer_type = peer_type;
		spin_lock_bh(&ab->base_lock);
		peer = ath11k_peer_find(ab, dp->vdev_id, peer_mac);
		if (peer) {
			dp->peers[free_idx].peer_id = (u16)peer->peer_id;
			dp->peers[free_idx].hw_peer_id = peer->hw_peer_id;
			dp->peers[free_idx].ast_hash = peer->ast_hash;
		}
		spin_unlock_bh(&ab->base_lock);
		smp_wmb();
		WRITE_ONCE(dp->peers[free_idx].used, true);
	}

	use_tdls_wmi = !dp->is_ap &&
		       (dp->peers[free_idx].peer_type == WMI_PEER_TYPE_TDLS) &&
		       !(rxcfg & 0x0004) &&
		       test_bit(WMI_TLV_SERVICE_TDLS, ab->wmi_ab.svc_map);
	{
		bool active_tdls = !!(rxcfg & 0x0008);
		u16 associd = (u16)(dp->is_ap ? (free_idx + 1) : (free_idx + 2));
		if (use_tdls_wmi) {
			if (!dp->tdls_vdev_enabled) {
				u32 tdls_state = active_tdls ? 3u /* ACTIVE_EXTERNAL_CONTROL */ : 1u /* PASSIVE */;
				tdls_st_rc = yudi_ath11k_wmi_tdls_set_state(ar, dp->vdev_id, tdls_state);
				if (!tdls_st_rc)
					dp->tdls_vdev_enabled = true;
			}
			tdls_up_rc = yudi_ath11k_wmi_tdls_peer_update(ar, dp->vdev_id, peer_mac,
								      0 /* PEERING */, active_tdls);
			if (!tdls_up_rc)
				dp->peers[free_idx].tdls_peering = true;
		}

		ret = yudi_ath11k_awdl_dp_send_peer_assoc_locked(ar, arvif, dp->freq_mhz, dp->bw_mhz,
								 peer_mac, associd, true,
								 want_vht, want_nss, true);
		if (!ret) {
			if (use_tdls_wmi) {
				tdls_up_rc = yudi_ath11k_wmi_tdls_peer_update(ar, dp->vdev_id, peer_mac,
									      1 /* CONNECTED */, active_tdls);
				if (!tdls_up_rc)
					dp->peers[free_idx].tdls_peering = true;
			}
			if (rxcfg & 0x0400) {
				(void)ath11k_wmi_addba_clear_resp(ar, dp->vdev_id, peer_mac);
				(void)ath11k_wmi_addba_send(ar, dp->vdev_id, peer_mac, 0, 64);
			}
			dp->peers[free_idx].is_vht80 = want_vht;
			dp->peers[free_idx].max_nss = want_nss;
			{
				u16 log_ht = 0; u8 log_dens = 0; u32 log_vht = 0;
				yudi_awdl_get_peer_phy_caps(peer_mac, &log_ht, &log_dens, &log_vht);
				if (dp->freq_mhz < 5000)
					log_ht &= (u16)~0x0842u;
				ath11k_info(ab, "awdl_dp: peer %02x:%02x:%02x:%02x:%02x:%02x assoc vdev=%d type=%u pid=%u hw=%u hash=0x%x vht80=%d nss=%u dens=%u ht=0x%x vht=0x%x tdls=%d/%d\n",
					    peer_mac[0], peer_mac[1], peer_mac[2], peer_mac[3], peer_mac[4], peer_mac[5],
					    dp->vdev_id, dp->peers[free_idx].peer_type, dp->peers[free_idx].peer_id,
					    dp->peers[free_idx].hw_peer_id, dp->peers[free_idx].ast_hash,
					    want_vht ? 1 : 0, want_nss, log_dens, log_ht, log_vht, tdls_st_rc, tdls_up_rc);
			}
		}
	}
	mutex_unlock(&ar->conf_mutex);
	return ret;
}

static int yudi_ath11k_awdl_dp_reset_peer(void *hw_ctx, const u8 peer_mac[6])
{
	struct ath11k_base *ab = hw_ctx;
	struct ath11k *ar;
	struct yudi_ath11k_awdl_dp *dp;
	int i, ret = 0;

	if (!ab || ab->num_radios < 1 || !ab->pdevs[0].ar || !peer_mac)
		return -ENODEV;
	if (test_bit(ATH11K_FLAG_RECOVERY, &ab->dev_flags) ||
	    test_bit(ATH11K_FLAG_CRASH_FLUSH, &ab->dev_flags))
		return -ESHUTDOWN;
	ar = ab->pdevs[0].ar;

	mutex_lock(&ar->conf_mutex);
	dp = g_yudi_awdl_dp;
	if (dp && dp->vdev_id >= 0 && dp->is_up) {
		for (i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
			if (dp->peers[i].used && ether_addr_equal(dp->peers[i].mac, peer_mac)) {
				ret = yudi_ath11k_awdl_dp_delete_one_unicast_peer_locked(ar, dp, i);
				break;
			}
		}
	}
	mutex_unlock(&ar->conf_mutex);
	return ret;
}

static int yudi_ath11k_awdl_dp_setup_rx_ba(void *hw_ctx, const u8 peer_mac[6],
					   u8 tid, u16 win_sz, u16 ssn)
{
	struct ath11k_base *ab = hw_ctx;
	struct ath11k *ar;
	struct yudi_ath11k_awdl_dp *dp;
	int ret = -ENOLINK;
	u32 clamped_win = (win_sz == 0) ? 64u : (win_sz > 64u ? 64u : (u32)win_sz);

	if (!ab || ab->num_radios < 1 || !ab->pdevs[0].ar || !peer_mac)
		return -ENODEV;
	if (test_bit(ATH11K_FLAG_RECOVERY, &ab->dev_flags) ||
	    test_bit(ATH11K_FLAG_CRASH_FLUSH, &ab->dev_flags))
		return -ESHUTDOWN;
	ar = ab->pdevs[0].ar;

	mutex_lock(&ar->conf_mutex);
	dp = g_yudi_awdl_dp;
	if (dp && dp->vdev_id >= 0 && dp->is_up) {
		ret = ath11k_peer_rx_tid_setup(ar, peer_mac, dp->vdev_id,
					       tid & 0xf, clamped_win, ssn, HAL_PN_TYPE_NONE);
	}
	mutex_unlock(&ar->conf_mutex);
	return ret;
}

/* Lock-free RCU fast-path: NEVER acquire ar->conf_mutex here! */
static int yudi_ath11k_awdl_dp_tx_data(void *hw_ctx, const u8 *dot11_qos_frame,
				       size_t frame_len, u8 tid, int raw_encap)
{
	struct ath11k_base *ab = hw_ctx;
	struct yudi_ath11k_awdl_dp *dp;
	struct ath11k *ar;
	struct ath11k_vif *arvif;
	struct sk_buff *skb;
	struct ieee80211_tx_info *info;
	struct ath11k_skb_cb *skb_cb;
	const struct ieee80211_hdr *hdr;
	int ret;

	if (!ab || !dot11_qos_frame || frame_len < 24)
		return -EINVAL;
	if (test_bit(ATH11K_FLAG_RECOVERY, &ab->dev_flags) ||
	    test_bit(ATH11K_FLAG_CRASH_FLUSH, &ab->dev_flags))
		return -ESHUTDOWN;

	rcu_read_lock();
	dp = READ_ONCE(g_yudi_awdl_dp);
	if (!dp || !READ_ONCE(dp->ready) || !dp->vif || !dp->ar) {
		rcu_read_unlock();
		return -ENOLINK;
	}
	ar = dp->ar;
	arvif = ath11k_vif_to_arvif(dp->vif);

	skb = dev_alloc_skb(frame_len + 64);
	if (!skb) {
		rcu_read_unlock();
		return -ENOMEM;
	}
	skb_reserve(skb, 32);
	skb_put_data(skb, dot11_qos_frame, frame_len);
	skb->priority = tid & 7;

	hdr = (const struct ieee80211_hdr *)skb->data;
	info = IEEE80211_SKB_CB(skb);
	memset(info, 0, sizeof(*info));
	info->control.vif = dp->vif;
	if (is_multicast_ether_addr(hdr->addr1))
		info->flags |= IEEE80211_TX_CTL_NO_ACK;

	skb_cb = ATH11K_SKB_CB(skb);
	memset(skb_cb, 0, sizeof(*skb_cb));
	skb_cb->vif = dp->vif;
	skb_cb->ar = ar;
	skb_cb->flags = ATH11K_SKB_AWDL_DP |
			((raw_encap && READ_ONCE(dp->tx_encap_raw)) ? ATH11K_SKB_AWDL_RAW : 0);

	ret = ath11k_dp_tx(ar, arvif, NULL, skb);
	if (ret)
		dev_kfree_skb_any(skb);
	rcu_read_unlock();
	return ret;
}

/* Lock-free RCU fast-path: NEVER acquire ar->conf_mutex here! */
static int yudi_ath11k_awdl_dp_tx_mgmt(void *hw_ctx, const u8 *dot11_mgmt_frame,
				       size_t frame_len, int no_ack)
{
	struct ath11k_base *ab = hw_ctx;
	struct yudi_ath11k_awdl_dp *dp;
	struct ath11k *ar;
	struct sk_buff *skb;
	struct ieee80211_tx_info *info;
	struct ath11k_skb_cb *skb_cb;
	int ret;

	if (!ab || !dot11_mgmt_frame || frame_len < 24)
		return -EINVAL;
	if (test_bit(ATH11K_FLAG_RECOVERY, &ab->dev_flags) ||
	    test_bit(ATH11K_FLAG_CRASH_FLUSH, &ab->dev_flags))
		return -ESHUTDOWN;

	rcu_read_lock();
	dp = READ_ONCE(g_yudi_awdl_dp);
	if (!dp || !READ_ONCE(dp->ready) || !dp->vif || !dp->ar) {
		rcu_read_unlock();
		return -ENOLINK;
	}
	ar = dp->ar;

	skb = dev_alloc_skb(frame_len + 64);
	if (!skb) {
		rcu_read_unlock();
		return -ENOMEM;
	}
	skb_reserve(skb, 32);
	skb_put_data(skb, dot11_mgmt_frame, frame_len);

	info = IEEE80211_SKB_CB(skb);
	memset(info, 0, sizeof(*info));
	info->control.vif = dp->vif;
	if (no_ack)
		info->flags |= IEEE80211_TX_CTL_NO_ACK;

	skb_cb = ATH11K_SKB_CB(skb);
	memset(skb_cb, 0, sizeof(*skb_cb));
	skb_cb->vif = dp->vif;
	skb_cb->ar = ar;
	skb_cb->flags = ATH11K_SKB_AWDL_DP;

	ret = ath11k_mac_mgmt_tx(ar, skb, false);
	if (ret)
		dev_kfree_skb_any(skb);
	rcu_read_unlock();
	return ret;
}

static void yudi_ath11k_awdl_dp_teardown(void *hw_ctx)
{
	struct ath11k_base *ab = hw_ctx;
	struct ath11k *ar;

	if (!ab || ab->num_radios < 1 || !ab->pdevs[0].ar)
		return;
	ar = ab->pdevs[0].ar;
	mutex_lock(&ar->conf_mutex);
	yudi_ath11k_awdl_dp_teardown_locked(ar);
	mutex_unlock(&ar->conf_mutex);
}

static int yudi_ath11k_awdl_dp_trigger_tx_addba(void *hw_ctx, const u8 peer_mac[6])
{
	struct ath11k_base *ab = hw_ctx;
	struct ath11k *ar;
	struct yudi_ath11k_awdl_dp *dp;
	int i, found = 0, ret = -ENOENT;

	if (!ab || ab->num_radios < 1 || !ab->pdevs[0].ar || !peer_mac)
		return -ENODEV;
	if (test_bit(ATH11K_FLAG_RECOVERY, &ab->dev_flags) ||
	    test_bit(ATH11K_FLAG_CRASH_FLUSH, &ab->dev_flags))
		return -ESHUTDOWN;

	ar = ab->pdevs[0].ar;
	mutex_lock(&ar->conf_mutex);
	dp = g_yudi_awdl_dp;
	if (!dp || dp->vdev_id < 0 || !dp->is_up || !dp->vif) {
		mutex_unlock(&ar->conf_mutex);
		return -ENOLINK;
	}
	for (i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
		if (READ_ONCE(dp->peers[i].used) &&
		    ether_addr_equal(dp->peers[i].mac, peer_mac)) {
			found = 1;
			break;
		}
	}
	if (found) {
		(void)ath11k_wmi_addba_clear_resp(ar, dp->vdev_id, peer_mac);
		ret = ath11k_wmi_addba_send(ar, dp->vdev_id, peer_mac, 0, 64);
	}
	mutex_unlock(&ar->conf_mutex);
	return ret;
}

static const struct yudi_awdl_hw_dp_ops yudi_ath11k_awdl_hw_dp_ops = {
	.sync_vdev = yudi_ath11k_awdl_dp_sync_vdev,
	.ensure_peer = yudi_ath11k_awdl_dp_ensure_peer,
	.reset_peer = yudi_ath11k_awdl_dp_reset_peer,
	.setup_rx_ba = yudi_ath11k_awdl_dp_setup_rx_ba,
	.tx_data = yudi_ath11k_awdl_dp_tx_data,
	.tx_mgmt = yudi_ath11k_awdl_dp_tx_mgmt,
	.teardown = yudi_ath11k_awdl_dp_teardown,
};

static void yudi_ath11k_awdl_dp_register(struct ath11k_base *ab)
{
	if (ab && ab->num_radios > 0 && ab->pdevs[0].ar) {
		yudi_awdl_register_hw_dp(&yudi_ath11k_awdl_hw_dp_ops, ab);
		yudi_awdl_register_hw_dp_addba(yudi_ath11k_awdl_dp_trigger_tx_addba);
	}
}

static void yudi_ath11k_awdl_dp_unregister(struct ath11k_base *ab)
{
	yudi_ath11k_awdl_dp_teardown(ab);
	yudi_awdl_register_hw_dp_addba(NULL);
	yudi_awdl_register_hw_dp(NULL, NULL);
	if (g_yudi_awdl_dp) {
		kfree(g_yudi_awdl_dp);
		g_yudi_awdl_dp = NULL;
	}
}
"""
    return mac_source


def patch_ath11k_dp(dp_source: str) -> str:
    """Apply fail-fast single-pdev RXDMA replenish fix and AWDL MPDU ring dispatch to ath11k dp.c."""
    dp_source = _replace_once(
        dp_source,
        '\t\t\tif (ab->hw_params.ring_mask->rxdma2host[grp_id] & BIT(id)) {\n'
        '\t\t\t\twork_done = ath11k_dp_process_rxdma_err(ab, id, budget);\n'
        '\t\t\t\tbudget -= work_done;\n'
        '\t\t\t\ttot_work_done += work_done;\n'
        '\t\t\t}',
        '\t\t\tif (ab->hw_params.ring_mask->rxdma2host[grp_id] & BIT(id)) {\n'
        '\t\t\t\textern int yudi_awdl_is_active(void);\n'
        '\t\t\t\textern int yudi_ath11k_process_rxdma(struct ath11k_base *ab, int mac_id,\n'
        '\t\t\t\t\t\t\t\t     struct napi_struct *napi, int budget);\n'
        '\t\t\t\twork_done = yudi_awdl_is_active() ?\n'
        '\t\t\t\t\tyudi_ath11k_process_rxdma(ab, id, napi, budget) :\n'
        '\t\t\t\t\tath11k_dp_process_rxdma_err(ab, id, budget);\n'
        '\t\t\t\tbudget -= work_done;\n'
        '\t\t\t\ttot_work_done += work_done;\n'
        '\t\t\t}',
        'dp.c rxdma2host AWDL dispatch',
    )
    dp_source = _replace_once(
        dp_source,
        '\t\t\t\tath11k_dp_rxbufs_replenish(ab, id, rx_ring, 0,\n'
        '\t\t\t\t\t\t\t   hal_params->rx_buf_rbm);',
        '\t\t\t\tath11k_dp_rxbufs_replenish(ab, dp->mac_id, rx_ring, 0,\n'
        '\t\t\t\t\t\t\t   hal_params->rx_buf_rbm);',
        'dp.c host2rxdma single-pdev dp->mac_id replenish',
    )
    dp_source = _replace_once(
        dp_source,
        'static void ath11k_dp_update_vdev_search(struct ath11k_vif *arvif)\n'
        '{\n'
        '\t /* When v2_map_support is true:for STA mode, enable address',
        'static void ath11k_dp_update_vdev_search(struct ath11k_vif *arvif)\n'
        '{\n'
        '\tif (arvif->awdl_dp) {\n'
        '\t\tarvif->hal_addr_search_flags = HAL_TX_ADDRX_EN;\n'
        '\t\tarvif->search_type = HAL_TX_ADDR_SEARCH_DEFAULT;\n'
        '\t\treturn;\n'
        '\t}\n'
        '\t /* When v2_map_support is true:for STA mode, enable address',
        'dp.c ath11k_dp_update_vdev_search awdl_dp ADDRX_EN',
    )
    return dp_source


def patch_ath11k_dp_rx(dp_rx_source: str) -> str:
    """Apply fail-fast Track A AWDL 3-mode HTT RX filter, WCN6855 MPDU processor, and STA reinject to ath11k dp_rx.c."""
    helpers = r"""
extern struct ath11k *yudi_ath11k_primary_ar(void);
extern const struct htt_rx_ring_tlv_filter ath11k_mac_mon_status_filter_default;
extern int yudi_awdl_is_active(void);
extern int yudi_awdl_is_hwdp_vdev(u32 vdev_id);
extern int yudi_awdl_is_p2p_vdev(u32 vdev_id);
extern int yudi_awdl_dp_rx_dot11_hook(const u8 *dot11, size_t len, s8 rssi, u32 freq_mhz, int path_tag);
extern void yudi_awdl_mon_status_hook(u8 rssi_comb, u32 num_mpdu_fcs_ok);
extern int yudi_awdl_reinject_allowed(void);
extern int yudi_awdl_sta_reinject_seen(u16 peer_id, u8 tid, u16 seq, u64 now_ns);
extern void yudi_awdl_note_sta_reinject(void);

static int ath11k_dp_rx_process_msdu(struct ath11k *ar, struct sk_buff *msdu,
				     struct sk_buff_head *msdu_list,
				     struct ieee80211_rx_status *rx_status);
static void ath11k_dp_rx_deliver_msdu(struct ath11k *ar, struct napi_struct *napi,
				      struct sk_buff *msdu,
				      struct ieee80211_rx_status *status);
static int ath11k_dp_rx_link_desc_return(struct ath11k_base *ab, u32 *link_desc,
					 enum hal_wbm_rel_bm_act action);
static void ath11k_hal_rx_msdu_list_get(struct ath11k *ar, void *msdu_link_desc,
					struct hal_rx_msdu_list *msdu_list, u16 *num_msdus);

#define YUDI_AWDL_MSDU_BUFFERS 8
#define YUDI_AWDL_MOST_BYTES 4096
#define YUDI_AWDL_DEFAULT_RSSI (-55)

enum yudi_awdl_verdict {
	YUDI_AWDL_TAKEN,
	YUDI_AWDL_OTHER,
	YUDI_AWDL_BROKEN,
};

/* 3-mode HTT RXDMA filter on rx_mac_buf_ring[0..1] + rx_mon_status_refill_ring[0..1].
 * Matches WCN6855 dp_rxdma_ring_sel_cfg_li baseline on mode 0, never sets
 * ATH11K_FLAG_MONITOR_STARTED, never creates WMI_VDEV_TYPE_MONITOR, and never
 * starts ab->mon_reap_timer. MUST be called outside srng->lock / data_lock. */
int yudi_ath11k_set_awdl_rx_filter(int mode, int rxcfg)
{
	static bool yudi_rxf_changed;
	struct ath11k *ar = yudi_ath11k_primary_ar();
	struct ath11k_base *ab;
	struct ath11k_pdev_dp *dp;
	const u32 action =
		HTT_RX_FP_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION |
		HTT_RX_FP_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION_NOACK |
		HTT_RX_MD_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION |
		HTT_RX_MD_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION_NOACK |
		HTT_RX_MO_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION |
		HTT_RX_MO_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION_NOACK;
	const u32 awdl_data =
		HTT_RX_MD_DATA_PKT_FILTER_TLV_FLASG3_MCAST |
		HTT_RX_MO_DATA_PKT_FILTER_TLV_FLASG3_MCAST |
		HTT_RX_MD_DATA_PKT_FILTER_TLV_FLASG3_UCAST |
		HTT_RX_MO_DATA_PKT_FILTER_TLV_FLASG3_UCAST;
	struct htt_rx_ring_tlv_filter buffers = {
		.rx_filter = HTT_RX_FILTER_TLV_FLAGS_MPDU_START |
			     HTT_RX_FILTER_TLV_FLAGS_MSDU_START |
			     HTT_RX_FILTER_TLV_FLAGS_RX_PACKET |
			     HTT_RX_FILTER_TLV_FLAGS_MSDU_END |
			     HTT_RX_FILTER_TLV_FLAGS_MPDU_END |
			     HTT_RX_FILTER_TLV_FLAGS_PACKET_HEADER |
			     HTT_RX_FILTER_TLV_FLAGS_ATTENTION,
		.pkt_filter_flags2 = HTT_RX_FP_CTRL_PKT_FILTER_TLV_FLAGS2_BAR,
		.pkt_filter_flags3 = HTT_RX_FP_DATA_PKT_FILTER_TLV_FLASG3_MCAST |
				     HTT_RX_FP_DATA_PKT_FILTER_TLV_FLASG3_UCAST,
	};
	struct htt_rx_ring_tlv_filter status = ath11k_mac_mon_status_filter_default;
	int i, ret = 0, eff_mode = mode;

	if (!ar || !ar->ab)
		return -ENODEV;
	ab = ar->ab;
	dp = &ar->dp;

	if (eff_mode > 0 && eff_mode < 3 && (rxcfg & 1))
		eff_mode = 2;
	if (eff_mode <= 0 && !yudi_rxf_changed)
		return 0;

	if (eff_mode == 4) {
		/* HWDP_ACTION_REO (concurrent sta_up=1): default to FP Action ONLY so MD/MO
		 * Action never stalls concurrent en0; 0x20000 opts into full Action, 0x10000 drops FP. */
		const u32 fp_act = HTT_RX_FP_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION |
				   HTT_RX_FP_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION_NOACK;
		const u32 hwdp_act = (rxcfg & 0x10000) ? (action & ~fp_act) :
				     ((rxcfg & 0x20000) ? action : fp_act);
		buffers.pkt_filter_flags1 = hwdp_act;
	} else if (eff_mode == 3) {
		/* HWDP_ACTION_MCAST_REO (standalone sta_up=0): Action + MD/MO MCAST Data on RXDMA,
		 * keeping MD/MO UCAST Data OFF so REO owns unicast A-MPDU, MON_STATUS at default. */
		const u32 fp_act = HTT_RX_FP_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION |
				   HTT_RX_FP_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION_NOACK;
		const u32 hwdp_act = (rxcfg & 0x20000) ? fp_act :
				     ((rxcfg & 0x10000) ? (action & ~fp_act) : action);
		buffers.pkt_filter_flags1 = hwdp_act;
		buffers.pkt_filter_flags3 |=
			HTT_RX_MD_DATA_PKT_FILTER_TLV_FLASG3_MCAST |
			HTT_RX_MO_DATA_PKT_FILTER_TLV_FLASG3_MCAST;
	} else if (eff_mode >= 1) {
		buffers.pkt_filter_flags1 = action;
		status.rx_filter = HTT_RX_MON_FILTER_TLV_FLAGS_MON_STATUS_RING;
		status.pkt_filter_flags1 = action;
		if (eff_mode >= 2 || (rxcfg & 2)) {
			buffers.pkt_filter_flags3 |= awdl_data;
			status.pkt_filter_flags3 = awdl_data;
		}
	}

	yudi_rxf_changed = true;
	for (i = 0; i < ab->hw_params.num_rxdma_per_pdev; i++) {
		u32 ring_id = dp->rx_mac_buf_ring[i].ring_id;
		int r = ath11k_dp_tx_htt_rx_filter_setup(ab, ring_id,
							 dp->mac_id + i,
							 HAL_RXDMA_BUF,
							 DP_RX_BUFFER_SIZE,
							 &buffers);
		if (!r) {
			ring_id = dp->rx_mon_status_refill_ring[i].refill_buf_ring.ring_id;
			r = ath11k_dp_tx_htt_rx_filter_setup(ab, ring_id,
							     dp->mac_id + i,
							     HAL_RXDMA_MONITOR_STATUS,
							     DP_RX_BUFFER_SIZE,
							     &status);
		}
		if (r)
			return r;
	}
	yudi_rxf_changed = (eff_mode > 0);
	return ret;
}

static u32 yudi_ath11k_rx_freq(struct ath11k *ar, struct hal_rx_desc *desc)
{
	u32 meta = ath11k_dp_rx_h_msdu_start_freq(ar->ab, desc);
	u32 freq = meta >> 16;

	if (freq < 2412u || freq > 5885u) {
		u8 ch = (u8)(meta & 0xffu);
		if (ch >= 1u && ch <= 13u)
			freq = 2407u + (u32)ch * 5u;
		else if (ch == 14u)
			freq = 2484u;
		else if (ch >= 36u && ch <= 177u)
			freq = 5000u + (u32)ch * 5u;
		else
			freq = READ_ONCE(ar->scan.roc_freq);
	}
	return freq;
}

static s8 yudi_ath11k_rx_rssi(struct ath11k_base *ab, struct hal_rx_desc *desc)
{
	s32 rssi = (s8)FIELD_GET(RX_MSDU_START_INFO3_USER_RSSI,
				 __le32_to_cpu(desc->u.wcn6855.msdu_start.info3));

	if (!test_bit(WMI_TLV_SERVICE_HW_DB2DBM_CONVERSION_SUPPORT, ab->wmi_ab.svc_map))
		rssi += ATH11K_DEFAULT_NOISE_FLOOR;
	return (rssi > ATH11K_DEFAULT_NOISE_FLOOR && rssi <= -10) ? (s8)rssi : (s8)YUDI_AWDL_DEFAULT_RSSI;
}

/* Reconstruct 802.11 3-addr header in front of WCN6855 ETHERNET2_DIX Apple-SNAP frame.
 * Caller MUST copy mpdu_start and extract freq/rssi BEFORE calling this because
 * writing frame - 10 overlaps the trailing 10 bytes of hal_rx_desc when offset == desc_sz. */
static u8 *yudi_ath11k_from_ethernet(u8 *eth, u32 len, u32 headroom,
				     const struct rx_mpdu_start_wcn6855 *mpdu,
				     bool first, bool mpdu_hdr_valid,
				     bool trust_peer, u16 seq_no)
{
	static const u8 snap[] = { 0xaa, 0xaa, 0x03, 0x00, 0x17, 0xf2, 0x08, 0x00 };
	static const u8 bssid[ETH_ALEN] = { 0x00, 0x25, 0x00, 0xff, 0x94, 0x73 };
	const u32 grow = (u32)(sizeof(struct ieee80211_hdr_3addr) - ETH_HLEN);
	struct ieee80211_hdr_3addr hdr = {};

	if (headroom < grow || len < ETH_HLEN + sizeof(snap) ||
	    memcmp(eth + ETH_HLEN, snap, sizeof(snap)) != 0 ||
	    (!trust_peer && !(mpdu_hdr_valid && ether_addr_equal(mpdu->addr3, bssid))))
		return NULL;
	hdr.frame_control = cpu_to_le16(IEEE80211_FTYPE_DATA);
	if (mpdu_hdr_valid) {
		if (first)
			hdr.frame_control |= mpdu->frame_ctrl & cpu_to_le16(IEEE80211_FCTL_RETRY);
		hdr.duration_id = mpdu->duration;
		hdr.seq_ctrl = mpdu->seq_ctrl;
	} else {
		hdr.duration_id = 0;
		hdr.seq_ctrl = cpu_to_le16((u16)((seq_no & 0x0fffu) << 4));
	}
	ether_addr_copy(hdr.addr1, eth);
	ether_addr_copy(hdr.addr2, eth + ETH_ALEN);
	ether_addr_copy(hdr.addr3, bssid);
	eth -= grow;
	memcpy(eth, &hdr, sizeof(hdr));
	return eth;
}

static inline bool yudi_ath11k_rx_ipv6_l4_csum_ok(struct ath11k_base *ab,
						  struct hal_rx_desc *first,
						  struct hal_rx_desc *last)
{
	struct rx_attention *attn;
	u32 info2, a1;
	const u32 req = RX_MSDU_START_INFO2_IPV6 |
			RX_MSDU_START_INFO2_IP_FIXED_HDR_VALID |
			RX_MSDU_START_INFO2_IP_TCP_UDP_HDR_VALID;

	if (!first || !last)
		return false;
	info2 = __le32_to_cpu(first->u.wcn6855.msdu_start.info2);
	if ((info2 & req) != req)
		return false;
	if (!(info2 & (RX_MSDU_START_INFO2_TCP | RX_MSDU_START_INFO2_UDP)))
		return false;
	if (info2 & RX_MSDU_START_INFO2_IP_FRAG)
		return false;
	attn = ath11k_dp_rx_get_attention(ab, last);
	if (!attn)
		return false;
	a1 = __le32_to_cpu(attn->info1);
	return !(a1 & (RX_ATTENTION_INFO1_IP_CKSUM_FAIL |
		       RX_ATTENTION_INFO1_TCP_UDP_CKSUM_FAIL));
}

static enum yudi_awdl_verdict yudi_ath11k_rx_msdu(struct ath11k *ar, struct sk_buff *const *bufs,
						  unsigned int count, struct hal_rx_desc *mpdu,
						  bool in_front, int path_tag)
{
	struct ath11k_base *ab = ar->ab;
	const u32 desc_sz = ab->hw_params.hal_desc_sz;
	const u32 grow = (u32)(sizeof(struct ieee80211_hdr_3addr) - ETH_HLEN);
	struct hal_rx_desc *first = (struct hal_rx_desc *)bufs[0]->data;
	struct hal_rx_desc *last = (struct hal_rx_desc *)bufs[count - 1]->data;
	struct rx_attention *attn = ath11k_dp_rx_get_attention(ab, last);
	const u32 err = attn ? ath11k_dp_rx_h_attn_mpdu_err(attn) : DP_RX_MPDU_ERR_FCS;
	const u8 decap = ath11k_dp_rx_h_msdu_start_decap_type(ab, first);
	u32 len = ath11k_dp_rx_h_msdu_start_msdu_len(ab, first);
	u32 offset = desc_sz + ath11k_dp_rx_h_msdu_end_l3pad(ab, last);
	u32 freq = yudi_ath11k_rx_freq(ar, first);
	s8 rssi = yudi_ath11k_rx_rssi(ab, first);
	const int eff_tag = (in_front ? path_tag : 4) |
			    (yudi_ath11k_rx_ipv6_l4_csum_ok(ab, first, last) ? 0x100 : 0);
	struct rx_mpdu_start_wcn6855 mpdu_copy = mpdu->u.wcn6855.mpdu_start;
	u8 *joined = NULL, *frame = bufs[0]->data + offset;
	u32 headroom = offset;
	bool taken = false;

	if (err & (DP_RX_MPDU_ERR_FCS | DP_RX_MPDU_ERR_MSDU_LEN |
		   DP_RX_MPDU_ERR_MPDU_LEN | DP_RX_MPDU_ERR_OVERFLOW))
		return YUDI_AWDL_BROKEN;
	if (count > 1) {
		u32 done = 0;
		unsigned int i;

		if (len > YUDI_AWDL_MOST_BYTES - grow)
			return YUDI_AWDL_OTHER;
		joined = kmalloc(YUDI_AWDL_MOST_BYTES, GFP_ATOMIC);
		if (!joined)
			return YUDI_AWDL_OTHER;
		frame = joined + grow;
		headroom = grow;
		for (i = 0; i < count && done < len; i++, offset = desc_sz) {
			u32 avail = DP_RX_BUFFER_SIZE > offset ? DP_RX_BUFFER_SIZE - offset : 0u;
			u32 part = min_t(u32, len - done, avail);

			memcpy(frame + done, bufs[i]->data + offset, part);
			done += part;
		}
		if (done < len)
			goto broken;
	} else if (offset + len > DP_RX_BUFFER_SIZE || offset + len > bufs[0]->len + skb_tailroom(bufs[0])) {
		goto broken;
	}

	switch (decap) {
	case DP_RX_DECAP_TYPE_RAW:
		if (len <= 24u + FCS_LEN)
			goto broken;
		len -= FCS_LEN;
		break;
	case DP_RX_DECAP_TYPE_NATIVE_WIFI:
		if (len < 24u)
			goto broken;
		break;
	default:
		if (len >= 28u && yudi_awdl_dp_rx_dot11_hook(frame, len, rssi, freq, eff_tag)) {
			taken = true;
			frame = NULL;
			break;
		}
		frame = yudi_ath11k_from_ethernet(frame, len, headroom, &mpdu_copy,
						  in_front, true, false, 0);
		if (frame)
			len += grow;
		break;
	}
	if (frame)
		taken = !!yudi_awdl_dp_rx_dot11_hook(frame, len, rssi, freq, eff_tag);
	kfree(joined);
	if (taken)
		return YUDI_AWDL_TAKEN;
	return (frame && decap != DP_RX_DECAP_TYPE_RAW && decap != DP_RX_DECAP_TYPE_NATIVE_WIFI)
		? YUDI_AWDL_BROKEN : YUDI_AWDL_OTHER;

broken:
	kfree(joined);
	return YUDI_AWDL_BROKEN;
}

static void yudi_ath11k_reinject_sta(struct ath11k *ar, struct napi_struct *napi,
				     struct sk_buff_head *mpdu)
{
	struct ath11k_base *ab = ar->ab;
	struct hal_rx_desc *desc = (struct hal_rx_desc *)skb_peek(mpdu)->data;
	const u16 peer_id = ath11k_dp_rx_h_mpdu_start_peer_id(ab, desc);
	const u16 seq = ath11k_dp_rx_h_mpdu_start_seq_no(ab, desc);
	const u8 tid = ath11k_dp_rx_h_mpdu_start_tid(ab, desc);
	const u8 decap = ath11k_dp_rx_h_msdu_start_decap_type(ab, desc);
	const struct rx_mpdu_start_wcn6855 *mpdu_start = &desc->u.wcn6855.mpdu_start;
	const u8 *to = is_multicast_ether_addr(mpdu_start->addr1) ? NULL : mpdu_start->addr1;
	struct sk_buff *msdu = skb_peek_tail(mpdu);
	struct rx_attention *tail_attn = msdu ? ath11k_dp_rx_get_attention(ab, (struct hal_rx_desc *)msdu->data) : NULL;

	if (!ieee80211_is_data(mpdu_start->frame_ctrl) ||
	    !ieee80211_find_sta_by_ifaddr(ar->hw, mpdu_start->addr2, to) ||
	    !tail_attn || ath11k_dp_rx_h_attn_mpdu_err(tail_attn))
		return;
	if (decap == DP_RX_DECAP_TYPE_RAW || !yudi_awdl_reinject_allowed())
		return;
	if (!ath11k_dp_rx_h_attn_is_mcbc(ab, desc) &&
	    yudi_awdl_sta_reinject_seen(peer_id, tid, seq, ktime_get_ns()))
		return;
	while ((msdu = __skb_dequeue(mpdu))) {
		struct ath11k_skb_rxcb *rxcb = ATH11K_SKB_RXCB(msdu);
		struct ieee80211_rx_status status = {};

		desc = (struct hal_rx_desc *)msdu->data;
		rxcb->is_first_msdu = ath11k_dp_rx_h_msdu_end_first_msdu(ab, desc);
		rxcb->is_last_msdu = ath11k_dp_rx_h_msdu_end_last_msdu(ab, desc);
		rxcb->is_frag = 0;
		rxcb->peer_id = peer_id;
		rxcb->seq_no = seq;
		rxcb->tid = tid;
		if (ath11k_dp_rx_process_msdu(ar, msdu, mpdu, &status)) {
			dev_kfree_skb_any(msdu);
			return;
		}
		yudi_awdl_note_sta_reinject();
		ath11k_dp_rx_deliver_msdu(ar, napi, msdu, &status);
	}
}

static void yudi_ath11k_rx_mpdu(struct ath11k *ar, struct napi_struct *napi,
				struct sk_buff_head *mpdu, bool sound)
{
	struct hal_rx_desc *desc = (struct hal_rx_desc *)skb_peek(mpdu)->data;
	struct sk_buff *bufs[YUDI_AWDL_MSDU_BUFFERS], *skb;
	enum yudi_awdl_verdict verdict = YUDI_AWDL_BROKEN;
	unsigned int count = 0;
	bool first = true;

	skb_queue_walk(mpdu, skb) {
		enum yudi_awdl_verdict found;

		if (count == ARRAY_SIZE(bufs))
			break;
		bufs[count++] = skb;
		if (ATH11K_SKB_RXCB(skb)->is_continuation)
			continue;
		found = yudi_ath11k_rx_msdu(ar, bufs, count, desc, first, 1);
		if (first)
			verdict = found;
		if (verdict != YUDI_AWDL_TAKEN)
			break;
		first = false;
		count = 0;
	}
	if (verdict == YUDI_AWDL_OTHER && sound)
		yudi_ath11k_reinject_sta(ar, napi, mpdu);
	__skb_queue_purge(mpdu);
}

static int yudi_ath11k_pop_mpdu(struct ath11k *ar, struct dp_rxdma_ring *rx_ring,
				void *entry, struct sk_buff_head *mpdu)
{
	struct ath11k_base *ab = ar->ab;
	struct dp_link_desc_bank *banks = ab->dp.link_desc_banks;
	struct ath11k_buffer_addr link = ((struct hal_reo_entrance_ring *)entry)->buf_addr_info;
	int msdus = FIELD_GET(RX_MPDU_DESC_INFO0_MSDU_COUNT,
			      ((struct hal_reo_entrance_ring *)entry)->rx_mpdu_info.info0);
	int taken = 0, links = 0;

	do {
		struct hal_rx_msdu_list list = {};
		struct ath11k_buffer_addr next;
		struct hal_rx_msdu_link *desc;
		dma_addr_t paddr;
		u32 bank;
		u16 num, i;

		ath11k_hal_rx_reo_ent_paddr_get(ab, &link, &paddr, &bank);
		if (!paddr || bank >= DP_LINK_DESC_BANKS_MAX || !banks[bank].vaddr)
			break;
		desc = banks[bank].vaddr + (paddr - banks[bank].paddr);
		next = desc->buf_addr_info;
		if (FIELD_GET(BUFFER_ADDR_INFO0_ADDR, desc->msdu_link[0].buf_addr_info.info0))
			ath11k_hal_rx_msdu_list_get(ar, desc, &list, &num);
		else
			num = 0;
		for (i = 0; i < num; i++) {
			const int buf_id = FIELD_GET(DP_RXDMA_BUF_COOKIE_BUF_ID, list.sw_cookie[i]);
			struct ath11k_skb_rxcb *rxcb;
			struct sk_buff *skb;

			spin_lock_bh(&rx_ring->idr_lock);
			skb = idr_find(&rx_ring->bufs_idr, buf_id);
			if (skb)
				idr_remove(&rx_ring->bufs_idr, buf_id);
			spin_unlock_bh(&rx_ring->idr_lock);
			if (!skb)
				continue;
			rxcb = ATH11K_SKB_RXCB(skb);
			dma_unmap_single(ab->dev, rxcb->paddr, skb->len + skb_tailroom(skb), DMA_FROM_DEVICE);
			memset(rxcb, 0, sizeof(*rxcb));
			rxcb->is_continuation = !!(list.msdu_info[i].msdu_flags & RX_MSDU_DESC_INFO0_MSDU_CONTINUATION);
			msdus -= !rxcb->is_continuation;
			__skb_queue_tail(mpdu, skb);
			taken++;
		}
		ath11k_dp_rx_link_desc_return(ab, (u32 *)&link, HAL_WBM_REL_BM_ACT_PUT_IN_IDLE);
		link = next;
	} while (msdus > 0 && ++links < 16);
	return taken;
}

int yudi_ath11k_process_rxdma(struct ath11k_base *ab, int mac_id, struct napi_struct *napi, int budget)
{
	struct ath11k *ar = ab->pdevs[ath11k_hw_mac_id_to_pdev_id(&ab->hw_params, mac_id)].ar;
	struct dp_srng *ring = &ar->dp.rxdma_err_dst_ring[ath11k_hw_mac_id_to_srng_id(&ab->hw_params, mac_id)];
	struct hal_srng *srng = &ab->hal.srng_list[ring->ring_id];
	struct dp_rxdma_ring *rx_ring = &ar->dp.rx_refill_buf_ring;
	int done, taken = 0;

	for (done = 0; done < budget; done++) {
		struct hal_reo_entrance_ring *entry;
		struct sk_buff_head mpdu;
		bool sound = false, whole = true;

		__skb_queue_head_init(&mpdu);
		spin_lock_bh(&srng->lock);
		ath11k_hal_srng_access_begin(ab, srng);
		entry = (struct hal_reo_entrance_ring *)ath11k_hal_srng_dst_get_next_entry(ab, srng);
		if (entry) {
			const u32 reason = FIELD_GET(HAL_REO_ENTR_RING_INFO1_RXDMA_PUSH_REASON, entry->info1);
			const u32 code = FIELD_GET(HAL_REO_ENTR_RING_INFO1_RXDMA_ERROR_CODE, entry->info1);

			sound = (reason == HAL_REO_DEST_RING_PUSH_REASON_ROUTING_INSTRUCTION);
			if (!sound) {
				ab->soc_stats.rxdma_error[min_t(u32, code, HAL_REO_ENTR_RING_RXDMA_ECODE_MAX - 1)]++;
				whole = code != HAL_REO_ENTR_RING_RXDMA_ECODE_FLUSH_REQUEST_ERR &&
					code != HAL_REO_ENTR_RING_RXDMA_ECODE_MPDU_LEN_ERR &&
					code != HAL_REO_ENTR_RING_RXDMA_ECODE_OVERFLOW_ERR &&
					code != HAL_REO_ENTR_RING_RXDMA_ECODE_FCS_ERR;
			}
			taken += yudi_ath11k_pop_mpdu(ar, rx_ring, entry, &mpdu);
		}
		ath11k_hal_srng_access_end(ab, srng);
		spin_unlock_bh(&srng->lock);
		if (!entry)
			break;
		if (!whole || skb_queue_empty(&mpdu)) {
			__skb_queue_purge(&mpdu);
			continue;
		}
		rcu_read_lock();
		yudi_ath11k_rx_mpdu(ar, napi, &mpdu, sound);
		rcu_read_unlock();
	}
	if (taken)
		ath11k_dp_rxbufs_replenish(ab, ar->dp.mac_id, rx_ring, taken,
					   ab->hw_params.hal_params->rx_buf_rbm);
	return done;
}
"""
    dp_rx_source = _replace_once(
        dp_rx_source,
        'static void ath11k_dp_rx_deliver_msdu(struct ath11k *ar, struct napi_struct *napi,',
        helpers + '\nstatic void ath11k_dp_rx_deliver_msdu(struct ath11k *ar, struct napi_struct *napi,',
        'dp_rx.c helper insertion before ath11k_dp_rx_deliver_msdu',
    )

    # 2a. ath11k_dp_rx_deliver_msdu: classify peer_id strictly under base_lock so 2nd+ A-MSDU
    #     subframes of en0/infra STA (where mpdu_start is stale/unpopulated) are NEVER hijacked!
    dp_rx_source = _replace_once(
        dp_rx_source,
        '\tspin_lock_bh(&ar->ab->base_lock);\n'
        '\tpeer = ath11k_dp_rx_h_find_peer(ar->ab, msdu);\n'
        '\tif (peer && peer->sta)\n'
        '\t\tpubsta = peer->sta;\n'
        '\tspin_unlock_bh(&ar->ab->base_lock);',
        '\tbool y_is_awdl_peer = false;\n'
        '\tbool y_forbid_awdl = false;\n'
        '\tspin_lock_bh(&ar->ab->base_lock);\n'
        '\tpeer = ath11k_dp_rx_h_find_peer(ar->ab, msdu);\n'
        '\tif (peer && peer->sta)\n'
        '\t\tpubsta = peer->sta;\n'
        '\tif (!(status->flag & RX_FLAG_ONLY_MONITOR)) {\n'
        '\t\tstruct ath11k_peer *y_id_peer = (!is_mcbc && rxcb->peer_id) ?\n'
        '\t\t\tath11k_peer_find_by_id(ar->ab, rxcb->peer_id) : NULL;\n'
        '\t\tif (y_id_peer) {\n'
        '\t\t\tif (y_id_peer->sta ||\n'
        '\t\t\t    (!yudi_awdl_is_hwdp_vdev((u32)y_id_peer->vdev_id) &&\n'
        '\t\t\t     !yudi_awdl_is_p2p_vdev((u32)y_id_peer->vdev_id)))\n'
        '\t\t\t\ty_forbid_awdl = true;\n'
        '\t\t\telse if (yudi_awdl_is_hwdp_vdev((u32)y_id_peer->vdev_id))\n'
        '\t\t\t\ty_is_awdl_peer = true;\n'
        '\t\t} else if (rxcb->is_first_msdu && peer) {\n'
        '\t\t\tif (peer->sta ||\n'
        '\t\t\t    (!yudi_awdl_is_hwdp_vdev((u32)peer->vdev_id) &&\n'
        '\t\t\t     !yudi_awdl_is_p2p_vdev((u32)peer->vdev_id)))\n'
        '\t\t\t\ty_forbid_awdl = true;\n'
        '\t\t\telse if (yudi_awdl_is_hwdp_vdev((u32)peer->vdev_id))\n'
        '\t\t\t\ty_is_awdl_peer = true;\n'
        '\t\t}\n'
        '\t}\n'
        '\tspin_unlock_bh(&ar->ab->base_lock);',
        'dp_rx.c ath11k_dp_rx_deliver_msdu peer_id vdev isolation',
    )

    # 2b. ath11k_dp_rx_deliver_msdu: save rxcb->rx_desc/is_first_msdu/seq_no BEFORE *rx_status = *status overwrites msdu->cb,
    #     then intercept AWDL frames (strictly Apple-SNAP dot11 reconstruction; zero raw-eth fallback!)
    dp_rx_source = _replace_once(
        dp_rx_source,
        '\trx_status = IEEE80211_SKB_RXCB(msdu);\n'
        '\t*rx_status = *status;\n'
        '\n'
        '\t/* TODO: trace rx packet */\n'
        '\n'
        '\t/* PN for multicast packets are not validate in HW,\n'
        '\t * so skip 802.3 rx path\n'
        '\t * Also, fast_rx expects the STA to be authorized, hence\n'
        '\t * eapol packets are sent in slow path.\n'
        '\t */\n'
        '\tif (decap == DP_RX_DECAP_TYPE_ETHERNET2_DIX && !is_eapol &&\n'
        '\t    !(is_mcbc && rx_status->flag & RX_FLAG_DECRYPTED))\n'
        '\t\trx_status->flag |= RX_FLAG_8023;\n'
        '\n'
        '\tieee80211_rx_napi(ar->hw, pubsta, msdu, napi);',
        '\tstruct hal_rx_desc *y_rx_desc = (!(status->flag & RX_FLAG_ONLY_MONITOR)) ? rxcb->rx_desc : NULL;\n'
        '\tbool y_first_msdu = (!(status->flag & RX_FLAG_ONLY_MONITOR)) ? rxcb->is_first_msdu : true;\n'
        '\tu16 y_seq_no = (!(status->flag & RX_FLAG_ONLY_MONITOR)) ? rxcb->seq_no : 0;\n'
        '\ts8 y_rssi = y_rx_desc ? yudi_ath11k_rx_rssi(ar->ab, y_rx_desc) : (s8)YUDI_AWDL_DEFAULT_RSSI;\n'
        '\trx_status = IEEE80211_SKB_RXCB(msdu);\n'
        '\t*rx_status = *status;\n'
        '\n'
        '\t/* TODO: trace rx packet */\n'
        '\n'
        '\t/* PN for multicast packets are not validate in HW,\n'
        '\t * so skip 802.3 rx path\n'
        '\t * Also, fast_rx expects the STA to be authorized, hence\n'
        '\t * eapol packets are sent in slow path.\n'
        '\t */\n'
        '\tif (decap == DP_RX_DECAP_TYPE_ETHERNET2_DIX && !is_eapol &&\n'
        '\t    !(is_mcbc && rx_status->flag & RX_FLAG_DECRYPTED))\n'
        '\t\trx_status->flag |= RX_FLAG_8023;\n'
        '\n'
        '\tif (yudi_awdl_is_active() && !y_forbid_awdl && !pubsta && !(rx_status->flag & RX_FLAG_FAILED_FCS_CRC)) {\n'
        '\t\tstatic const u8 y_awdl_bssid[6] = { 0x00, 0x25, 0x00, 0xff, 0x94, 0x73 };\n'
        '\t\tu32 y_freq = rx_status->freq ? (u32)rx_status->freq : READ_ONCE(ar->scan.roc_freq);\n'
        '\t\tint y_path_tag = (y_first_msdu ? 3 : 4) |\n'
        '\t\t\t((y_rx_desc && yudi_ath11k_rx_ipv6_l4_csum_ok(ar->ab, y_rx_desc, y_rx_desc)) ? 0x100 : 0);\n'
        '\t\tif ((rx_status->flag & RX_FLAG_8023) && y_rx_desc) {\n'
        '\t\t\tif (msdu->len >= ETH_HLEN + 8u && msdu->len <= 1536u &&\n'
        '\t\t\t    (y_is_awdl_peer ||\n'
        '\t\t\t     (y_first_msdu && ether_addr_equal(y_rx_desc->u.wcn6855.mpdu_start.addr3, y_awdl_bssid)))) {\n'
        '\t\t\t\tu8 awdl_buf[1552];\n'
        '\t\t\t\tconst u32 grow = (u32)(sizeof(struct ieee80211_hdr_3addr) - ETH_HLEN);\n'
        '\t\t\t\tu8 *dot11;\n'
        '\t\t\t\tmemcpy(awdl_buf + grow, msdu->data, msdu->len);\n'
        '\t\t\t\tdot11 = yudi_ath11k_from_ethernet(awdl_buf + grow, msdu->len, grow,\n'
        '\t\t\t\t\t\t\t\t  &y_rx_desc->u.wcn6855.mpdu_start,\n'
        '\t\t\t\t\t\t\t\t  y_first_msdu, y_first_msdu, y_is_awdl_peer, y_seq_no);\n'
        '\t\t\t\tif (dot11 && yudi_awdl_dp_rx_dot11_hook(dot11, msdu->len + grow, y_rssi, y_freq, y_path_tag)) {\n'
        '\t\t\t\t\tdev_kfree_skb_any(msdu);\n'
        '\t\t\t\t\treturn;\n'
        '\t\t\t\t}\n'
        '\t\t\t}\n'
        '\t\t} else if (!(rx_status->flag & RX_FLAG_8023) && msdu->len >= 24u &&\n'
        '\t\t\t   yudi_awdl_dp_rx_dot11_hook(msdu->data, msdu->len, y_rssi, y_freq, y_path_tag)) {\n'
        '\t\t\tdev_kfree_skb_any(msdu);\n'
        '\t\t\treturn;\n'
        '\t\t}\n'
        '\t}\n'
        '\n'
        '\tieee80211_rx_napi(ar->hw, pubsta, msdu, napi);',
        'dp_rx.c ath11k_dp_rx_deliver_msdu AWDL hook',
    )

    # 3. ath11k_dp_rx_wbm_err: inspect dropped first-MSDU frames with valid rx_desc before freeing (outside srng->lock)
    dp_rx_source = _replace_once(
        dp_rx_source,
        '\tif (drop) {\n'
        '\t\tdev_kfree_skb_any(msdu);\n'
        '\t\treturn;\n'
        '\t}\n'
        '\n'
        '\tath11k_dp_rx_deliver_msdu(ar, napi, msdu, &rxs);',
        '\tif (drop) {\n'
        '\t\tif (yudi_awdl_is_active() &&\n'
        '\t\t    msdu->data == (u8 *)rxcb->rx_desc &&\n'
        '\t\t    ath11k_dp_rx_h_msdu_end_first_msdu(ar->ab, (struct hal_rx_desc *)msdu->data))\n'
        '\t\t\t(void)yudi_ath11k_rx_msdu(ar, &msdu, 1, (struct hal_rx_desc *)msdu->data, true, 2);\n'
        '\t\tdev_kfree_skb_any(msdu);\n'
        '\t\treturn;\n'
        '\t}\n'
        '\n'
        '\tath11k_dp_rx_deliver_msdu(ar, napi, msdu, &rxs);',
        'dp_rx.c ath11k_dp_rx_wbm_err AWDL hook',
    )

    # 4. ath11k_dp_process_rxdma_err: fix single-pdev replenish mac_id -> ar->dp.mac_id (Bug 1!)
    dp_rx_source = _replace_once(
        dp_rx_source,
        '\tif (num_buf_freed)\n'
        '\t\tath11k_dp_rxbufs_replenish(ab, mac_id, rx_ring, num_buf_freed,\n'
        '\t\t\t\t\t   ab->hw_params.hal_params->rx_buf_rbm);\n'
        '\n'
        '\treturn budget - quota;',
        '\tif (num_buf_freed)\n'
        '\t\tath11k_dp_rxbufs_replenish(ab, ar->dp.mac_id, rx_ring, num_buf_freed,\n'
        '\t\t\t\t\t   ab->hw_params.hal_params->rx_buf_rbm);\n'
        '\n'
        '\treturn budget - quota;',
        'dp_rx.c ath11k_dp_process_rxdma_err single-pdev ar->dp.mac_id replenish',
    )

    # 5. ath11k_dp_rx_process_mon_status: record PPDU telemetry when AWDL active
    dp_rx_source = _replace_once(
        dp_rx_source,
        '\t\thal_status = ath11k_hal_rx_parse_mon_status(ab, ppdu_info, skb);',
        '\t\thal_status = ath11k_hal_rx_parse_mon_status(ab, ppdu_info, skb);\n'
        '\t\tif (hal_status == HAL_RX_MON_STATUS_PPDU_DONE && yudi_awdl_is_active())\n'
        '\t\t\tyudi_awdl_mon_status_hook(ppdu_info->rssi_comb, ppdu_info->num_mpdu_fcs_ok);',
        'dp_rx.c ath11k_dp_rx_process_mon_status AWDL telemetry hook',
    )

    # 6. Export safe RX BA teardown helper for HWDP LIFO unicast peer deletion (releases base_lock before WMI!)
    dp_rx_source = _replace_once(
        dp_rx_source,
        'int ath11k_dp_peer_rx_pn_replay_config(struct ath11k_vif *arvif,',
        'void yudi_ath11k_awdl_dp_stop_peer_rx_ba_locked(struct ath11k *ar, int vdev_id, const u8 *mac)\n'
        '{\n'
        '\tstruct ath11k_base *ab = ar->ab;\n'
        '\tint tid;\n'
        '\n'
        '\tfor (tid = 0; tid <= IEEE80211_NUM_TIDS; tid++) {\n'
        '\t\tstruct ath11k_peer *peer;\n'
        '\t\tstruct dp_rx_tid *rx_tid;\n'
        '\t\tdma_addr_t paddr = 0;\n'
        '\t\tbool need_wmi = false;\n'
        '\n'
        '\t\tspin_lock_bh(&ab->base_lock);\n'
        '\t\tpeer = ath11k_peer_find(ab, vdev_id, mac);\n'
        '\t\tif (peer) {\n'
        '\t\t\trx_tid = &peer->rx_tid[tid];\n'
        '\t\t\tif (rx_tid->active && rx_tid->ba_win_sz > 1) {\n'
        '\t\t\t\tpaddr = rx_tid->paddr;\n'
        '\t\t\t\tif (!ath11k_peer_rx_tid_reo_update(ar, peer, rx_tid, 1, 0, false))\n'
        '\t\t\t\t\tneed_wmi = true;\n'
        '\t\t\t}\n'
        '\t\t}\n'
        '\t\tspin_unlock_bh(&ab->base_lock);\n'
        '\t\tif (need_wmi)\n'
        '\t\t\t(void)ath11k_wmi_peer_rx_reorder_queue_setup(ar, vdev_id, mac, paddr, tid, 1, 1);\n'
        '\t}\n'
        '}\n\n'
        'int ath11k_dp_peer_rx_pn_replay_config(struct ath11k_vif *arvif,',
        'dp_rx.c yudi_ath11k_awdl_dp_stop_peer_rx_ba_locked helper',
    )

    # 7. Bug 2 Anchor A: ath11k_update_per_peer_tx_stats — silently clamp 1024-QAM VHT (10..11) & 4096-QAM HE (12..13)
    dp_rx_source = _replace_once(
        dp_rx_source,
        '\tif (flags == WMI_RATE_PREAMBLE_HE && mcs > ATH11K_HE_MCS_MAX) {\n'
        '\t\tath11k_warn(ab, "Invalid HE mcs %d peer stats",  mcs);\n'
        '\t\treturn;\n'
        '\t}\n'
        '\n'
        '\tif (flags == WMI_RATE_PREAMBLE_VHT && mcs > ATH11K_VHT_MCS_MAX) {\n'
        '\t\tath11k_warn(ab, "Invalid VHT mcs %d peer stats",  mcs);\n'
        '\t\treturn;\n'
        '\t}',
        '\tif (flags == WMI_RATE_PREAMBLE_HE) {\n'
        '\t\tif (mcs > 13) {\n'
        '\t\t\tath11k_warn(ab, "Invalid HE mcs %d peer stats", mcs);\n'
        '\t\t\treturn;\n'
        '\t\t}\n'
        '\t\tif (mcs > ATH11K_HE_MCS_MAX)\n'
        '\t\t\tmcs = ATH11K_HE_MCS_MAX;\n'
        '\t}\n'
        '\n'
        '\tif (flags == WMI_RATE_PREAMBLE_VHT) {\n'
        '\t\tif (mcs > 11) {\n'
        '\t\t\tath11k_warn(ab, "Invalid VHT mcs %d peer stats", mcs);\n'
        '\t\t\treturn;\n'
        '\t\t}\n'
        '\t\tif (mcs > ATH11K_VHT_MCS_MAX)\n'
        '\t\t\tmcs = ATH11K_VHT_MCS_MAX;\n'
        '\t}',
        'dp_rx.c ath11k_update_per_peer_tx_stats 1024QAM/4096QAM clamp',
    )

    # 8. Bug 2 Anchor B: ath11k_dp_rx_h_rate — clamp HT/VHT/HE MCS & NSS cleanly without early break
    dp_rx_source = _replace_once(
        dp_rx_source,
        '\tcase RX_MSDU_START_PKT_TYPE_11N:\n'
        '\t\trx_status->encoding = RX_ENC_HT;\n'
        '\t\tif (rate_mcs > ATH11K_HT_MCS_MAX) {\n'
        '\t\t\tath11k_warn(ar->ab,\n'
        '\t\t\t\t    "Received with invalid mcs in HT mode %d\\n",\n'
        '\t\t\t\t     rate_mcs);\n'
        '\t\t\tbreak;\n'
        '\t\t}\n'
        '\t\trx_status->rate_idx = rate_mcs + (8 * (nss - 1));\n'
        '\t\tif (sgi)\n'
        '\t\t\trx_status->enc_flags |= RX_ENC_FLAG_SHORT_GI;\n'
        '\t\trx_status->bw = ath11k_mac_bw_to_mac80211_bw(bw);\n'
        '\t\tbreak;\n'
        '\tcase RX_MSDU_START_PKT_TYPE_11AC:\n'
        '\t\trx_status->encoding = RX_ENC_VHT;\n'
        '\t\trx_status->rate_idx = rate_mcs;\n'
        '\t\tif (rate_mcs > ATH11K_VHT_MCS_MAX) {\n'
        '\t\t\tath11k_warn(ar->ab,\n'
        '\t\t\t\t    "Received with invalid mcs in VHT mode %d\\n",\n'
        '\t\t\t\t     rate_mcs);\n'
        '\t\t\tbreak;\n'
        '\t\t}\n'
        '\t\trx_status->nss = nss;\n'
        '\t\tif (sgi)\n'
        '\t\t\trx_status->enc_flags |= RX_ENC_FLAG_SHORT_GI;\n'
        '\t\trx_status->bw = ath11k_mac_bw_to_mac80211_bw(bw);\n'
        '\t\tis_ldpc = ath11k_dp_rx_h_msdu_start_ldpc_support(ar->ab, rx_desc);\n'
        '\t\tif (is_ldpc)\n'
        '\t\t\trx_status->enc_flags |= RX_ENC_FLAG_LDPC;\n'
        '\t\tbreak;\n'
        '\tcase RX_MSDU_START_PKT_TYPE_11AX:\n'
        '\t\trx_status->rate_idx = rate_mcs;\n'
        '\t\tif (rate_mcs > ATH11K_HE_MCS_MAX) {\n'
        '\t\t\tath11k_warn(ar->ab,\n'
        '\t\t\t\t    "Received with invalid mcs in HE mode %d\\n",\n'
        '\t\t\t\t    rate_mcs);\n'
        '\t\t\tbreak;\n'
        '\t\t}\n'
        '\t\trx_status->encoding = RX_ENC_HE;\n'
        '\t\trx_status->nss = nss;\n'
        '\t\trx_status->he_gi = ath11k_mac_he_gi_to_nl80211_he_gi(sgi);\n'
        '\t\trx_status->bw = ath11k_mac_bw_to_mac80211_bw(bw);\n'
        '\t\tbreak;',
        '\tcase RX_MSDU_START_PKT_TYPE_11N:\n'
        '\t\trx_status->encoding = RX_ENC_HT;\n'
        '\t\tif (!nss || nss > 4)\n'
        '\t\t\tnss = 1;\n'
        '\t\tif (rate_mcs > ATH11K_HT_MCS_MAX) {\n'
        '\t\t\tath11k_warn(ar->ab,\n'
        '\t\t\t\t    "Received with invalid mcs in HT mode %d\\n",\n'
        '\t\t\t\t     rate_mcs);\n'
        '\t\t\trate_mcs = ATH11K_HT_MCS_MAX;\n'
        '\t\t}\n'
        '\t\trx_status->rate_idx = rate_mcs + (8 * (nss - 1));\n'
        '\t\tif (sgi)\n'
        '\t\t\trx_status->enc_flags |= RX_ENC_FLAG_SHORT_GI;\n'
        '\t\trx_status->bw = ath11k_mac_bw_to_mac80211_bw(bw);\n'
        '\t\tbreak;\n'
        '\tcase RX_MSDU_START_PKT_TYPE_11AC:\n'
        '\t\trx_status->encoding = RX_ENC_VHT;\n'
        '\t\tif (!nss || nss > 8)\n'
        '\t\t\tnss = 1;\n'
        '\t\tif (rate_mcs > 11)\n'
        '\t\t\tath11k_warn(ar->ab,\n'
        '\t\t\t\t    "Received with invalid mcs in VHT mode %d\\n",\n'
        '\t\t\t\t     rate_mcs);\n'
        '\t\tif (rate_mcs > ATH11K_VHT_MCS_MAX)\n'
        '\t\t\trate_mcs = ATH11K_VHT_MCS_MAX;\n'
        '\t\trx_status->rate_idx = rate_mcs;\n'
        '\t\trx_status->nss = nss;\n'
        '\t\tif (sgi)\n'
        '\t\t\trx_status->enc_flags |= RX_ENC_FLAG_SHORT_GI;\n'
        '\t\trx_status->bw = ath11k_mac_bw_to_mac80211_bw(bw);\n'
        '\t\tis_ldpc = ath11k_dp_rx_h_msdu_start_ldpc_support(ar->ab, rx_desc);\n'
        '\t\tif (is_ldpc)\n'
        '\t\t\trx_status->enc_flags |= RX_ENC_FLAG_LDPC;\n'
        '\t\tbreak;\n'
        '\tcase RX_MSDU_START_PKT_TYPE_11AX:\n'
        '\t\tif (!nss || nss > 8)\n'
        '\t\t\tnss = 1;\n'
        '\t\tif (rate_mcs > 13)\n'
        '\t\t\tath11k_warn(ar->ab,\n'
        '\t\t\t\t    "Received with invalid mcs in HE mode %d\\n",\n'
        '\t\t\t\t    rate_mcs);\n'
        '\t\tif (rate_mcs > ATH11K_HE_MCS_MAX)\n'
        '\t\t\trate_mcs = ATH11K_HE_MCS_MAX;\n'
        '\t\trx_status->rate_idx = rate_mcs;\n'
        '\t\trx_status->encoding = RX_ENC_HE;\n'
        '\t\trx_status->nss = nss;\n'
        '\t\trx_status->he_gi = ath11k_mac_he_gi_to_nl80211_he_gi(sgi);\n'
        '\t\trx_status->bw = ath11k_mac_bw_to_mac80211_bw(bw);\n'
        '\t\tbreak;',
        'dp_rx.c ath11k_dp_rx_h_rate 1024QAM/4096QAM clamp without break',
    )
    return dp_rx_source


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
        if name == 'core.h':
            content = patch_ath11k_core_h(content)
        elif name == 'dp_rx.c':
            content = patch_ath11k_dp_rx(content)
        (gen / name).unlink()
        (gen / name).write_text(content)

    peer_ath = patch_ath11k_peer((source / 'peer.c').read_text())
    (gen / 'peer.c').unlink()
    (gen / 'peer.c').write_text(peer_ath)

    dp_ath = patch_ath11k_dp((source / 'dp.c').read_text())
    (gen / 'dp.c').unlink()
    (gen / 'dp.c').write_text(dp_ath)

    dp_tx_ath = patch_ath11k_dp_tx((source / 'dp_tx.c').read_text())
    (gen / 'dp_tx.c').unlink()
    (gen / 'dp_tx.c').write_text(dp_tx_ath)

    mac_ath = patch_ath11k_mac((source / 'mac.c').read_text())
    (gen / 'mac.c').unlink()
    (gen / 'mac.c').write_text(mac_ath)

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
    wmi_source = patch_ath11k_wmi(wmi_source)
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
    note_bss_len_old = '  const u8 *ie = skb->data + hdr; unsigned len = skb->len - hdr; if (len > IE_MAX) len = IE_MAX;'
    note_bss_len_new = '  const u8 *ie = skb->data + hdr; unsigned len = skb->len - hdr; if (len > 2048u) len = 2048u;'
    assert note_bss_len_old in sta, 'nw_sta.c missing note_bss ie len clamp'
    sta = sta.replace(note_bss_len_old, note_bss_len_new, 1)
    note_bss_old = '  b.seen = lx_now_ms(); b.ie_len = len; memcpy(b.ie, ie, len);\n  lock();'
    note_bss_new = (
        '  b.seen = lx_now_ms(); yudi_copy_bss_ies(b.ie, IE_MAX, ie, (u16)len, &b.ie_len);\n'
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
        'extern int yudi_awdl_is_active(void);\n'
        'extern int yudi_awdl_hwdp_busy(void);\n'
        'extern int yudi_awdl_hwdp_scan_defer(void);\n'
        'extern int yudi_ath11k_en0_is_suspended(void);\n'
        'extern void yudi_ath11k_awdl_dp_force_resume_en0(void);\n'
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
        '}\n'
        'static inline int yudi_sta_can_defer_bg_scan(int directed) {\n'
        '  if (directed || g_connect_waits || g_req.kind == REQ_CONNECT || g_nbss <= 0) return 0;\n'
        '  return (C.state == NW_STA_UP) ? yudi_awdl_hwdp_scan_defer() : yudi_awdl_hwdp_busy();\n'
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
        '  if (yudi_ath11k_en0_is_suspended()) yudi_ath11k_awdl_dp_force_resume_en0();\n'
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
        '        /* Fast boot scan (#1) and connected/AWDL-active background wildcard scans skip passive/DFS channels to avoid 2.9s off-channel stalls. */\n'
        '        if ((nw_wifi_stats.scans == 0u || (C.state == NW_STA_UP && len == 0u) || (yudi_awdl_is_active() && len == 0u)) && (fl & (IEEE80211_CHAN_NO_IR | IEEE80211_CHAN_RADAR))) continue;\n'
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

    scan_done_cached = 'nw_events.scan_done()' if 'nw_events.scan_done()' in sta else 'nw_events.scan_done(1)'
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
        '      } else if (yudi_sta_can_defer_bg_scan(g_scan_directed)) {\n'
        '        g_scan_pending = 0;\n'
        '        lx_log(6, "wifi: deferring bg scan during active AWDL HWDP transfer (cached %d networks)", g_nbss);\n'
        f'        if (nw_events.scan_done) {scan_done_cached};\n'
        '      } else {\n'
        '        do_scan(g_scan_directed ? g_scan_ssid : 0, g_scan_directed ? g_scan_ssid_len : 0);\n'
        '      }\n'
        '    }\n'
        '    else if (kind == REQ_CONNECT && g_scan_running) {   /* the radio leaves the channel while it scans: the join waits for the scan\'s end */\n'
        '      g_scan_pending = 0;\n'
        '      if (!g_connect_waits) { g_connect_waits = 1; lx_log(6, "wifi: join waits for the running scan, which is cancelled"); g_ops->cancel_hw_scan(g_hw, g_vif); } }\n'
        '    else if (kind == REQ_CONNECT) { g_scan_pending = 0; if (yudi_ath11k_en0_is_suspended()) yudi_ath11k_awdl_dp_force_resume_en0(); start_connect(); }\n'
        '    if (g_connect_waits && !g_scan_running) { g_connect_waits = 0; if (yudi_ath11k_en0_is_suspended()) yudi_ath11k_awdl_dp_force_resume_en0(); start_connect(); }\n'
        '    else if (g_scan_pending && !g_scan_running && !g_connect_waits) {\n'
        '      lock();\n'
        '      g_scan_pending = 0;\n'
        '      g_scan_directed = g_scan_pend_directed;\n'
        '      g_scan_ssid_len = g_scan_pend_ssid_len;\n'
        '      if (g_scan_ssid_len) memcpy(g_scan_ssid, g_scan_pend_ssid, g_scan_ssid_len);\n'
        '      g_scan_nfreqs = g_scan_pend_nfreqs;\n'
        '      if (g_scan_nfreqs) memcpy(g_scan_freqs, g_scan_pend_freqs, g_scan_nfreqs * sizeof(uint32_t));\n'
        '      unlock();\n'
        '      if (yudi_sta_can_defer_bg_scan(g_scan_directed)) {\n'
        '        lx_log(6, "wifi: deferring pending bg scan during active AWDL HWDP transfer (cached %d networks)", g_nbss);\n'
        f'        if (nw_events.scan_done) {scan_done_cached};\n'
        '      } else {\n'
        '        do_scan(g_scan_directed ? g_scan_ssid : 0, g_scan_directed ? g_scan_ssid_len : 0);\n'
        '      }\n'
        '    }'
    )
    assert scan_run_old in sta, 'nw_sta.c missing nw_sta_run scan/connect anchor'
    sta = sta.replace(scan_run_old, scan_run_new, 1)

    hb_old = '  if (f || bc) { if (C.hb_quiet) lx_log(6, "wifi: frames arrive again after %u quiet seconds", C.hb_quiet); C.hb_quiet = 0; if (n % 10) return; nw_wifi_htt_stats(37); }'
    hb_new = '  if (f || bc) { if (C.hb_quiet) lx_log(6, "wifi: frames arrive again after %u quiet seconds", C.hb_quiet); C.hb_quiet = 0; return; }'
    assert hb_old in sta, 'nw_sta.c missing heartbeat anchor'
    sta = sta.replace(hb_old, hb_new, 1)

    # Cycle 11: en0 burst-suspend coex guards in nw_sta.c (teardown, REQ_DISCONNECT, send_queued, bmiss).
    td_en0_old = 'static void teardown(int notify_lost, int reason) {\n  if (C.sta) {'
    td_en0_new = 'static void teardown(int notify_lost, int reason) {\n  if (yudi_ath11k_en0_is_suspended()) yudi_ath11k_awdl_dp_force_resume_en0();\n  if (C.sta) {'
    assert td_en0_old in sta, 'nw_sta.c missing teardown entry anchor'
    sta = sta.replace(td_en0_old, td_en0_new, 1)

    disc_sq_old = (
        '    else if (kind == REQ_DISCONNECT && C.state >= NW_STA_AUTH) { teardown(0, 0); C.state = NW_STA_IDLE; }\n'
        '    if (C.state == NW_STA_UP || C.state >= NW_STA_AUTH) send_queued(); } }'
    )
    disc_sq_new = (
        '    else if (kind == REQ_DISCONNECT && C.state >= NW_STA_AUTH) { if (yudi_ath11k_en0_is_suspended()) yudi_ath11k_awdl_dp_force_resume_en0(); teardown(0, 0); C.state = NW_STA_IDLE; }\n'
        '    if ((C.state == NW_STA_UP || C.state >= NW_STA_AUTH) && !yudi_ath11k_en0_is_suspended()) send_queued(); } }'
    )
    assert disc_sq_old in sta, 'nw_sta.c missing REQ_DISCONNECT / send_queued anchor'
    sta = sta.replace(disc_sq_old, disc_sq_new, 1)

    bmiss_old = (
        'void nw_sta_link_lost(void) {\n'
        '  if (C.state == NW_STA_UP) { if (!C.bmiss_at) { C.bmiss_at = lx_now_ms(); C.bmiss_frames = nw_wifi_stats.frames; lx_log(6, "wifi: beacon miss reported, waiting 5 s for frames"); } return; }\n'
        '  if (C.state >= NW_STA_AUTH) teardown(1, 0); }\n'
        'static void beacon_miss_check(u64 now) {\n'
        '  if (!C.bmiss_at) return;'
    )
    bmiss_new = (
        'void nw_sta_link_lost(void) {\n'
        '  if (yudi_ath11k_en0_is_suspended()) { C.bmiss_at = 0; return; }\n'
        '  if (C.state == NW_STA_UP) { if (!C.bmiss_at) { C.bmiss_at = lx_now_ms(); C.bmiss_frames = nw_wifi_stats.frames; lx_log(6, "wifi: beacon miss reported, waiting 5 s for frames"); } return; }\n'
        '  if (C.state >= NW_STA_AUTH) teardown(1, 0); }\n'
        'static void beacon_miss_check(u64 now) {\n'
        '  if (yudi_ath11k_en0_is_suspended()) { C.bmiss_at = 0; return; }\n'
        '  if (!C.bmiss_at) return;'
    )
    assert bmiss_old in sta, 'nw_sta.c missing link_lost / beacon_miss_check anchor'
    sta = sta.replace(bmiss_old, bmiss_new, 1)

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
        '    /* Pass 1: preserve critical standard IEs (SSID/Rates/TIM/Country/RSN/HT/VHT) + WPA/WMM (00:50:f2). */\n'
        '    for (u16 o = 0; o + 2u <= slen; ) {\n'
        '        u16 tlen = (u16)(2u + src[o + 1u]);\n'
        '        if (o + tlen > slen) break;\n'
        '        int keep = (src[o] != 221u && src[o] != 255u) ||\n'
        '                   (src[o] == 221u && tlen >= 6u && src[o + 2u] == 0x00u && src[o + 3u] == 0x50u && src[o + 4u] == 0xf2u);\n'
        '        if (keep && d + tlen <= cap) { memcpy(dst + d, src + o, tlen); d += tlen; }\n'
        '        o += tlen;\n'
        '    }\n'
        '    /* Pass 2: Extension IEs (255, e.g. HE Cap/Op) if space remains. */\n'
        '    for (u16 o = 0; o + 2u <= slen; ) {\n'
        '        u16 tlen = (u16)(2u + src[o + 1u]);\n'
        '        if (o + tlen > slen) break;\n'
        '        if (src[o] == 255u && d + tlen <= cap) { memcpy(dst + d, src + o, tlen); d += tlen; }\n'
        '        o += tlen;\n'
        '    }\n'
        '    /* Pass 3: other vendor IEs (221). */\n'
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
    note_bss_fn = 'static void note_bss(struct sk_buff *skb) {'
    assert note_bss_fn in sta, 'nw_sta.c missing note_bss definition anchor'
    sta = sta.replace(note_bss_fn, ie_packer + note_bss_fn, 1)
    old_bss_copy = 'o->ie_len = b->ie_len; memcpy(o->ie, b->ie, b->ie_len);'
    new_bss_copy = 'yudi_copy_bss_ies(o->ie, (u16)sizeof(o->ie), b->ie, b->ie_len, &o->ie_len);'
    assert old_bss_copy in sta, 'nw_sta.c missing nw_wifi_bss_get ie copy'
    sta = sta.replace(old_bss_copy, new_bss_copy, 1)
    # 5 GHz width safety: avoid invalid 80P80 chanctx (center_freq2 is always 0) and rebuild
    # AssocReq HT/VHT capability IEs whenever add_chanctx falls back from 40/80/160 MHz to 20 MHz.
    vht_80p80_old = 'if (width == 3 && vht[4] < 200) return NL80211_CHAN_WIDTH_80P80; } }'
    vht_80p80_new = 'if (width == 3 && vht[4] < 200) return NL80211_CHAN_WIDTH_80; } }'
    assert vht_80p80_old in sta, 'nw_sta.c missing ap_width 80P80 anchor'
    sta = sta.replace(vht_80p80_old, vht_80p80_new, 1)
    fb_width_old = 'g_width = NL80211_CHAN_WIDTH_20; g_center_freq1 = C.ap.freq; continue; }'
    fb_width_new = 'g_width = NL80211_CHAN_WIDTH_20; g_center_freq1 = C.ap.freq; build_cap_ies(g_cap_band); continue; }'
    assert fb_width_old in sta, 'nw_sta.c missing bring_up_channel fallback anchor'
    sta = sta.replace(fb_width_old, fb_width_new, 1)
    # Log the exact reason if rsn_check() rejects a 5 GHz AP (missing RSN, cipher/AKM, or PMF required).
    rsn_miss_old = '  if (!e) return -1;'
    rsn_miss_new = '  if (!e) { lx_log(4, "wifi: rsn_check missing RSN IE"); return -1; }'
    rsn_akm_old = '  if (!ccmp || !psk) return -2;\n  if (caps & 0x0040) return -2;'
    rsn_akm_new = (
        '  if (!ccmp || !psk) { lx_log(4, "wifi: rsn_check unsupported ccmp=%d psk=%d caps=0x%04x", ccmp, psk, caps); return -2; }\n'
        '  if (caps & 0x0040) { lx_log(4, "wifi: rsn_check PMF required caps=0x%04x", caps); return -2; }'
    )
    assert rsn_miss_old in sta and rsn_akm_old in sta, 'nw_sta.c missing rsn_check anchors'
    sta = sta.replace(rsn_miss_old, rsn_miss_new, 1).replace(rsn_akm_old, rsn_akm_new, 1)

    # --- WPA3-SAE (Group 19 NIST P-256, H&P + H2E) + PMF (802.11w) + EAPOL Key Desc v3 ---
    sta = '#include "YudiWpa3Sae.h"\n' + sta
    c_fields_old = '  u8 gtk[32]; int gtk_len, gtk_idx; int m4_done; u64 m4_at;'
    c_fields_new = (
        '  u8 gtk[32]; int gtk_len, gtk_idx; int m4_done; u64 m4_at;\n'
        '  /* WPA3-SAE / PMF state (C.sae heap-allocated only during AUTH to keep .bss tiny) */\n'
        '  struct yudi_sae_ctx *sae; u8 use_sae, use_h2e, use_mfp, use_sha256, sae_step, key_ver, akm, grp_cipher, rsn_ie_len;\n'
        '  u8 sae_pass[65]; u8 sae_pass_len; u8 rsn_ie[40]; u8 pmkid[16]; u8 has_pmkid;'
    )
    assert c_fields_old in sta, 'nw_sta.c missing C struct fields anchor'
    sta = sta.replace(c_fields_old, c_fields_new, 1)

    # Parse RSN IE for PSK(2), PSK-SHA256(6), SAE(8), MFPR(0x0040), MFPC(0x0080)
    rsn_helper = (
        'struct yudi_rsn_info { int ccmp, psk, psk_sha256, sae, h2e; u8 grp_cipher; u16 caps; };\n'
        'static int yudi_parse_rsn(const u8 *e, const u8 *rsnxe, struct yudi_rsn_info *ri) {\n'
        '  memset(ri, 0, sizeof *ri);\n'
        '  ri->grp_cipher = 4;\n'
        '  if (!e) { lx_log(4, "wifi: rsn_check missing RSN IE"); return -1; }\n'
        '  const u8 *p = e + 2, *end = e + 2 + e[1];\n'
        '  if (end - p < 2) return -1; p += 2;\n'
        '  if (end - p < 4) return -1;\n'
        '  if (!memcmp(p, OUI_RSN, 3)) ri->grp_cipher = p[3];\n'
        '  p += 4;\n'
        '  if (end - p < 2) return -1; unsigned n = p[0] | (p[1] << 8); p += 2;\n'
        '  for (unsigned i = 0; i < n; i++) {\n'
        '    if (end - p < 4) return -1;\n'
        '    if (!memcmp(p, OUI_RSN, 3) && p[3] == 4) ri->ccmp = 1;\n'
        '    p += 4;\n'
        '  }\n'
        '  if (end - p < 2) return -1; n = p[0] | (p[1] << 8); p += 2;\n'
        '  for (unsigned i = 0; i < n; i++) {\n'
        '    if (end - p < 4) return -1;\n'
        '    if (!memcmp(p, OUI_RSN, 3)) {\n'
        '      if (p[3] == 2) ri->psk = 1;\n'
        '      else if (p[3] == 6) ri->psk_sha256 = 1;\n'
        '      else if (p[3] == 8) ri->sae = 1;\n'
        '    }\n'
        '    p += 4;\n'
        '  }\n'
        '  ri->caps = (end - p >= 2) ? (u16)(p[0] | (p[1] << 8)) : 0;\n'
        '  if (rsnxe && rsnxe[1] >= 1 && (rsnxe[2] & 0x20u)) ri->h2e = 1;\n'
        '  if (!ri->ccmp || (!ri->psk && !ri->psk_sha256 && !ri->sae)) {\n'
        '    lx_log(4, "wifi: rsn_check unsupported ccmp=%d psk=%d psk256=%d sae=%d caps=0x%04x",\n'
        '           ri->ccmp, ri->psk, ri->psk_sha256, ri->sae, ri->caps);\n'
        '    return -2;\n'
        '  }\n'
        '  return 0;\n'
        '}\n'
        'static void yudi_build_rsn_ie(void) {\n'
        '  u8 *r = C.rsn_ie; unsigned o = 0;\n'
        '  r[o++] = WLAN_EID_RSN; r[o++] = 0;\n'
        '  r[o++] = 1; r[o++] = 0;\n'
        '  r[o++] = 0x00; r[o++] = 0x0f; r[o++] = 0xac; r[o++] = C.grp_cipher ? C.grp_cipher : 4;\n'
        '  r[o++] = 1; r[o++] = 0;\n'
        '  r[o++] = 0x00; r[o++] = 0x0f; r[o++] = 0xac; r[o++] = 4;\n'
        '  r[o++] = 1; r[o++] = 0;\n'
        '  r[o++] = 0x00; r[o++] = 0x0f; r[o++] = 0xac; r[o++] = C.akm ? C.akm : 2;\n'
        '  u16 caps = C.use_mfp ? 0x00c0u : 0x0000u;\n'
        '  r[o++] = (u8)(caps & 0xffu); r[o++] = (u8)(caps >> 8);\n'
        '  if (C.use_mfp) {\n'
        '    /* PMKID count = 0, Group Management Cipher Suite = BIP-CMAC-128 (00:0f:ac:06) */\n'
        '    r[o++] = 0; r[o++] = 0;\n'
        '    r[o++] = 0x00; r[o++] = 0x0f; r[o++] = 0xac; r[o++] = 6;\n'
        '  }\n'
        '  r[1] = (u8)(o - 2u);\n'
        '  C.rsn_ie_len = (u8)o;\n'
        '}\n'
        'static void yudi_sae_free(void) {\n'
        '  if (C.sae) { yudi_memzero(C.sae, sizeof(*C.sae)); lx_free(C.sae); C.sae = 0; }\n'
        '  yudi_memzero(C.sae_pass, sizeof(C.sae_pass)); C.sae_pass_len = 0;\n'
        '}\n'
    )
    sta = sta.replace('static int rsn_check(const u8 *e) {', rsn_helper + 'static int rsn_check(const u8 *e) {', 1)

    # Update send_auth() to emit SAE Commit/Confirm when C.use_sae is active
    send_auth_old = (
        'static void send_auth(void) {\n'
        '  struct sk_buff *skb = new_frame(8); if (!skb) return;\n'
        '  mgmt_header(skb, IEEE80211_FTYPE_MGMT | IEEE80211_STYPE_AUTH);\n'
        '  u8 *b = skb_put_zero(skb, 6); b[0] = 0; b[1] = 0; b[2] = 1; b[3] = 0; b[4] = 0; b[5] = 0;      /* open system, sequence 1, status 0 */\n'
        '  tx_frame(skb); }'
    )
    send_auth_new = (
        'static void send_auth(void) {\n'
        '  if (C.use_sae && C.sae) {\n'
        '    u8 body[YUDI_SAE_COMMIT_MAX]; size_t blen = 0; u16 st = 0; u16 seq = 1;\n'
        '    if (C.sae_step == 0) {\n'
        '      if (yudi_sae_write_commit(C.sae, body, sizeof body, &blen, &st)) return;\n'
        '      seq = 1;\n'
        '    } else {\n'
        '      if (yudi_sae_write_confirm(C.sae, body, sizeof body, &blen)) return;\n'
        '      seq = 2; st = 0;\n'
        '    }\n'
        '    struct sk_buff *skb = new_frame(6 + blen); if (!skb) return;\n'
        '    mgmt_header(skb, IEEE80211_FTYPE_MGMT | IEEE80211_STYPE_AUTH);\n'
        '    u8 *b = skb_put(skb, 6);\n'
        '    b[0] = 3; b[1] = 0; b[2] = (u8)seq; b[3] = 0; b[4] = (u8)(st & 0xffu); b[5] = (u8)(st >> 8);\n'
        '    skb_put_data(skb, body, blen);\n'
        '    tx_frame(skb);\n'
        '    lx_log(6, "wifi: sae auth seq=%u status=%u h2e=%u len=%u", seq, st, C.use_h2e, (unsigned)blen);\n'
        '    return;\n'
        '  }\n'
        '  struct sk_buff *skb = new_frame(8); if (!skb) return;\n'
        '  mgmt_header(skb, IEEE80211_FTYPE_MGMT | IEEE80211_STYPE_AUTH);\n'
        '  u8 *b = skb_put_zero(skb, 6); b[0] = 0; b[1] = 0; b[2] = 1; b[3] = 0; b[4] = 0; b[5] = 0;      /* open system, sequence 1, status 0 */\n'
        '  tx_frame(skb); }'
    )
    assert send_auth_old in sta, 'nw_sta.c missing send_auth anchor'
    sta = sta.replace(send_auth_old, send_auth_new, 1)

    # Update send_assoc() to use dynamic RSN IE + optional RSNXE (H2E)
    assoc_rsn_old = (
        '  if (C.secure) {   /* RSN: version 1, group CCMP, pairwise CCMP, key management PSK, no capabilities */\n'
        '    static const u8 rsn[] = { WLAN_EID_RSN, 20, 1, 0, 0x00, 0x0f, 0xac, 4, 1, 0, 0x00, 0x0f, 0xac, 4, 1, 0, 0x00, 0x0f, 0xac, 2, 0, 0 };\n'
        '    skb_put_data(skb, rsn, sizeof rsn); }'
    )
    assoc_rsn_new = (
        '  if (C.secure) {\n'
        '    if (!C.rsn_ie_len) yudi_build_rsn_ie();\n'
        '    skb_put_data(skb, C.rsn_ie, C.rsn_ie_len);\n'
        '    if (C.use_sae && C.use_h2e) {\n'
        '      static const u8 rsnxe[] = { 244, 1, 0x20 };\n'
        '      skb_put_data(skb, rsnxe, sizeof rsnxe);\n'
        '    }\n'
        '  }'
    )
    assert assoc_rsn_old in sta, 'nw_sta.c missing send_assoc RSN anchor'
    sta = sta.replace(assoc_rsn_old, assoc_rsn_new, 1)

    # Support KDF-SHA256-384 PTK + AES-CMAC-128 MIC (EAPOL key desc v0 for SAE, v3 for PSK-SHA256)
    derive_ptk_old = '  nw_prf(C.pmk, 32, "Pairwise key expansion", data, 76, C.ptk, 384); C.ptk_ready = 1; }'
    derive_ptk_new = (
        '  if (C.use_sha256) yudi_kdf_sha256(C.pmk, 32, "Pairwise key expansion", data, 76, C.ptk, 384);\n'
        '  else nw_prf(C.pmk, 32, "Pairwise key expansion", data, 76, C.ptk, 384);\n'
        '  C.ptk_ready = 1; }'
    )
    assert derive_ptk_old in sta, 'nw_sta.c missing derive_ptk anchor'
    sta = sta.replace(derive_ptk_old, derive_ptk_new, 1)

    sign_old = '  u8 h[20]; memset(k->mic, 0, 16); nw_hmac_sha1(C.ptk, 16, (const u8 *)k, total, h); memcpy(k->mic, h, 16); }'
    sign_new = (
        '  memset(k->mic, 0, 16);\n'
        '  if (C.use_sha256) { yudi_aes_cmac_128(C.ptk, (const u8 *)k, total, k->mic); }\n'
        '  else { u8 h[20]; nw_hmac_sha1(C.ptk, 16, (const u8 *)k, total, h); memcpy(k->mic, h, 16); } }'
    )
    assert sign_old in sta, 'nw_sta.c missing sign anchor'
    sta = sta.replace(sign_old, sign_new, 1)

    eapol_ver_old = '  if ((info & 7) != 2) { lx_log(4, "wifi: key descriptor version %u not handled", info & 7); return; }'
    eapol_ver_new = (
        '  unsigned kver = info & 7;\n'
        '  if (kver != 2 && kver != 3 && !(kver == 0 && C.use_sae)) { lx_log(4, "wifi: key descriptor version %u not handled", kver); return; }\n'
        '  C.key_ver = (u8)kver;\n'
        '  if (kver == 0 || kver == 3) C.use_sha256 = 1;'
    )
    assert eapol_ver_old in sta, 'nw_sta.c missing handle_eapol version check anchor'
    sta = sta.replace(eapol_ver_old, eapol_ver_new, 1)

    eapol_m2_old = (
        '    static const u8 rsn[] = { WLAN_EID_RSN, 20, 1, 0, 0x00, 0x0f, 0xac, 4, 1, 0, 0x00, 0x0f, 0xac, 4, 1, 0, 0x00, 0x0f, 0xac, 2, 0, 0 };\n'
        '    unsigned body = sizeof *o - 4 + sizeof rsn; o->len[0] = body >> 8; o->len[1] = body; o->info[0] = 0x01; o->info[1] = 0x0a; o->keylen[0] = 0;\n'
        '    memcpy(o->replay, k->replay, 8); memcpy(o->nonce, C.snonce, 32); o->datalen[0] = 0; o->datalen[1] = sizeof rsn; memcpy(o->data, rsn, sizeof rsn);\n'
        '    sign(o, sizeof *o + sizeof rsn); send_eapol(o, sizeof *o + sizeof rsn);'
    )
    eapol_m2_new = (
        '    if (!C.rsn_ie_len) yudi_build_rsn_ie();\n'
        '    u8 kdata[48]; unsigned rlen = C.rsn_ie_len;\n'
        '    memcpy(kdata, C.rsn_ie, rlen);\n'
        '    if (C.use_sae && C.use_h2e) { kdata[rlen++] = 244; kdata[rlen++] = 1; kdata[rlen++] = 0x20; }\n'
        '    unsigned body = sizeof *o - 4 + rlen; o->len[0] = body >> 8; o->len[1] = body;\n'
        '    o->info[0] = 0x01; o->info[1] = (u8)(0x08u | (C.key_ver & 7u)); o->keylen[0] = 0;\n'
        '    memcpy(o->replay, k->replay, 8); memcpy(o->nonce, C.snonce, 32); o->datalen[0] = 0; o->datalen[1] = (u8)rlen; memcpy(o->data, kdata, rlen);\n'
        '    sign(o, sizeof *o + rlen); send_eapol(o, sizeof *o + rlen);'
    )
    assert eapol_m2_old in sta, 'nw_sta.c missing handle_eapol M2 anchor'
    sta = sta.replace(eapol_m2_old, eapol_m2_new, 1)

    eapol_mic_old = '  memcpy(buf, p, total); struct eapol_key *c = (void *)buf; u8 want[16], h[20]; memset(c->mic, 0, 16); nw_hmac_sha1(C.ptk, 16, buf, total, h); memcpy(want, h, 16);'
    eapol_mic_new = (
        '  memcpy(buf, p, total); struct eapol_key *c = (void *)buf; u8 want[16]; memset(c->mic, 0, 16);\n'
        '  if (C.use_sha256) { yudi_aes_cmac_128(C.ptk, buf, total, want); }\n'
        '  else { u8 h[20]; nw_hmac_sha1(C.ptk, 16, buf, total, h); memcpy(want, h, 16); }'
    )
    assert eapol_mic_old in sta, 'nw_sta.c missing handle_eapol MIC verify anchor'
    sta = sta.replace(eapol_mic_old, eapol_mic_new, 1)

    eapol_m4_old = '    o->info[0] = 0x03; o->info[1] = 0x0a; memcpy(o->replay, k->replay, 8); sign(o, sizeof *o);'
    eapol_m4_new = '    o->info[0] = 0x03; o->info[1] = (u8)(0x08u | (C.key_ver & 7u)); memcpy(o->replay, k->replay, 8); sign(o, sizeof *o);'
    assert eapol_m4_old in sta, 'nw_sta.c missing handle_eapol M4 info anchor'
    sta = sta.replace(eapol_m4_old, eapol_m4_new, 1)

    eapol_gtk_old = '    o->info[0] = 0x03; o->info[1] = 0x02; memcpy(o->replay, k->replay, 8); sign(o, sizeof *o);'
    eapol_gtk_new = '    o->info[0] = 0x03; o->info[1] = (u8)(C.key_ver & 7u); memcpy(o->replay, k->replay, 8); sign(o, sizeof *o);'
    assert eapol_gtk_old in sta, 'nw_sta.c missing handle_eapol GTK info anchor'
    sta = sta.replace(eapol_gtk_old, eapol_gtk_new, 1)

    # Handle SAE auth_alg=3 Commit/Confirm in on_mgmt()
    on_mgmt_auth_old = (
        '  if (C.state == NW_STA_AUTH && ieee80211_is_auth(m->frame_control) && skb->len >= 30) {\n'
        '    u16 status = le16_to_cpu(m->u.auth.status_code), seq = le16_to_cpu(m->u.auth.auth_transaction);\n'
        '    if (seq != 2) return;\n'
        '    if (status) { lx_log(4, "wifi: authentication refused: %u", status); connect_done(NW_RES_REJECTED); return; }\n'
        '    if (set_sta_state(IEEE80211_STA_AUTH)) { connect_done(NW_RES_FAILED); return; }\n'
        '    C.state = NW_STA_ASSOC; C.tries = 0; C.started = lx_now_ms(); send_assoc(); return; }'
    )
    on_mgmt_auth_new = (
        '  if (C.state == NW_STA_AUTH && ieee80211_is_auth(m->frame_control) && skb->len >= 30) {\n'
        '    u16 alg = le16_to_cpu(m->u.auth.auth_alg);\n'
        '    u16 status = le16_to_cpu(m->u.auth.status_code), seq = le16_to_cpu(m->u.auth.auth_transaction);\n'
        '    if (C.use_sae && C.sae) {\n'
        '      if (alg != 3) { lx_log(4, "wifi: sae expected alg 3 got %u", alg); return; }\n'
        '      const u8 *body = skb->data + 30; size_t blen = skb->len - 30;\n'
        '      if (seq == 1) {\n'
        '        if (C.sae_step >= 1) { send_auth(); return; }\n'
        '        int rc = yudi_sae_process_commit(C.sae, status, body, blen);\n'
        '        if (rc == 1) {\n'
        '          lx_log(6, "wifi: sae anti-clogging token received (%u B), resending commit", C.sae->token_len);\n'
        '          C.sae_step = 0; C.tries = 0; send_auth(); return;\n'
        '        }\n'
        '        if (rc == 2) {\n'
        '          lx_log(6, "wifi: sae AP requested H2E (status 126), retrying with H2E");\n'
        '          C.use_h2e = 1; C.sae_step = 0; C.tries = 0;\n'
        '          if (yudi_sae_prepare(C.sae, g_vif->addr, C.ap.bssid, C.ssid, C.ssid_len, C.sae_pass, C.sae_pass_len, 1, PongWifiRandom)) {\n'
        '            lx_log(4, "wifi: sae H2E prepare failed"); connect_done(NW_RES_FAILED); return;\n'
        '          }\n'
        '          send_auth(); return;\n'
        '        }\n'
        '        if (rc < 0) {\n'
        '          lx_log(4, "wifi: sae commit rejected (status=%u len=%u)", status, (unsigned)blen);\n'
        '          connect_done(NW_RES_REJECTED); return;\n'
        '        }\n'
        '        memcpy(C.pmk, C.sae->pmk, 32); memcpy(C.pmkid, C.sae->pmkid, 16); C.has_pmkid = 1;\n'
        '        C.sae_step = 1; C.tries = 0; C.last_tx = lx_now_ms(); send_auth(); return;\n'
        '      }\n'
        '      if (seq == 2) {\n'
        '        if (C.sae_step != 1) return;\n'
        '        if (yudi_sae_process_confirm(C.sae, status, body, blen)) {\n'
        '          lx_log(4, "wifi: sae confirm failed (status=%u, wrong password?)", status);\n'
        '          connect_done(NW_RES_BAD_KEY); return;\n'
        '        }\n'
        '        lx_log(6, "wifi: sae accepted (h2e=%u, mfp=%u)", C.use_h2e, C.use_mfp);\n'
        '        yudi_sae_free();\n'
        '        if (C.sta) C.sta->mfp = C.use_mfp ? true : false;\n'
        '        if (set_sta_state(IEEE80211_STA_AUTH)) { connect_done(NW_RES_FAILED); return; }\n'
        '        C.state = NW_STA_ASSOC; C.tries = 0; C.started = lx_now_ms(); send_assoc(); return;\n'
        '      }\n'
        '      return;\n'
        '    }\n'
        '    if (seq != 2) return;\n'
        '    if (status) { lx_log(4, "wifi: authentication refused: %u", status); connect_done(NW_RES_REJECTED); return; }\n'
        '    if (set_sta_state(IEEE80211_STA_AUTH)) { connect_done(NW_RES_FAILED); return; }\n'
        '    C.state = NW_STA_ASSOC; C.tries = 0; C.started = lx_now_ms(); send_assoc(); return; }'
    )
    assert on_mgmt_auth_old in sta, 'nw_sta.c missing on_mgmt auth anchor'
    sta = sta.replace(on_mgmt_auth_old, on_mgmt_auth_new, 1)

    # Select WPA2-PSK vs PSK-SHA256 vs WPA3-SAE in start_connect()
    start_sec_old = (
        '  const u8 *rsn = find_rsn(C.ap.ie, C.ap.ie_len); C.secure = g_req.has_pass;\n'
        '  if (C.secure) {\n'
        '    if (rsn_check(rsn)) { lx_log(4, "wifi: network security not supported"); connect_done(NW_RES_UNSUPPORTED); return; }\n'
        '    if (g_req.pass_len == 64) { for (int i = 0; i < 32; i++) { unsigned v; const char *s = g_req.pass + 2 * i; int hi = (s[0] <= \'9\' ? s[0] - \'0\' : (s[0] | 32) - \'a\' + 10), lo = (s[1] <= \'9\' ? s[1] - \'0\' : (s[1] | 32) - \'a\' + 10); v = hi << 4 | lo; C.pmk[i] = v; } }\n'
        '    else nw_pbkdf2_sha1(g_req.pass, g_req.pass_len, C.ssid, C.ssid_len, 4096, C.pmk, 32);\n'
        '  } else if (rsn) { lx_log(4, "wifi: network needs a passphrase"); connect_done(NW_RES_BAD_KEY); return; }'
    )
    start_sec_new = (
        '  const u8 *rsn = find_rsn(C.ap.ie, C.ap.ie_len); const u8 *rsnxe = find_ie(C.ap.ie, C.ap.ie_len, 244);\n'
        '  C.secure = g_req.has_pass;\n'
        '  yudi_sae_free(); C.use_sae = 0; C.use_h2e = 0; C.use_mfp = 0; C.use_sha256 = 0; C.sae_step = 0; C.key_ver = 2; C.akm = 2; C.grp_cipher = 4; C.rsn_ie_len = 0; C.has_pmkid = 0;\n'
        '  if (C.secure) {\n'
        '    struct yudi_rsn_info ri;\n'
        '    if (yudi_parse_rsn(rsn, rsnxe, &ri)) { lx_log(4, "wifi: network security not supported"); connect_done(NW_RES_UNSUPPORTED); return; }\n'
        '    C.grp_cipher = ri.grp_cipher ? ri.grp_cipher : 4;\n'
        '    int mfpr = !!(ri.caps & 0x0040u);\n'
        '    if (ri.sae && g_req.pass_len != 64 && (!ri.psk || mfpr)) {\n'
        '      C.use_sae = 1; C.use_mfp = 1; C.use_sha256 = 1; C.key_ver = 0; C.akm = 8; C.use_h2e = (u8)ri.h2e;\n'
        '      C.sae = lx_plat->alloc(sizeof(*C.sae));\n'
        '      if (!C.sae) { connect_done(NW_RES_FAILED); return; }\n'
        '      memset(C.sae, 0, sizeof(*C.sae));\n'
        '      C.sae_pass_len = (u8)g_req.pass_len;\n'
        '      memcpy(C.sae_pass, g_req.pass, g_req.pass_len);\n'
        '      if (yudi_sae_prepare(C.sae, g_vif->addr, C.ap.bssid, C.ssid, C.ssid_len, C.sae_pass, C.sae_pass_len, C.use_h2e, PongWifiRandom)) {\n'
        '        lx_log(4, "wifi: sae prepare failed"); yudi_sae_free(); connect_done(NW_RES_FAILED); return;\n'
        '      }\n'
        '    } else if (ri.psk && !mfpr) {\n'
        '      C.use_sae = 0; C.use_mfp = 0; C.use_sha256 = 0; C.key_ver = 2; C.akm = 2;\n'
        '    } else if (ri.psk_sha256) {\n'
        '      C.use_sae = 0; C.use_mfp = 1; C.use_sha256 = 1; C.key_ver = 3; C.akm = 6;\n'
        '    } else if (ri.psk) {\n'
        '      C.use_sae = 0; C.use_mfp = 1; C.use_sha256 = 0; C.key_ver = 2; C.akm = 2;\n'
        '    } else {\n'
        '      lx_log(4, "wifi: sae requires passphrase (got len=%d) caps=0x%04x", g_req.pass_len, ri.caps);\n'
        '      connect_done(NW_RES_UNSUPPORTED); return;\n'
        '    }\n'
        '    yudi_build_rsn_ie();\n'
        '    lx_log(6, "wifi: rsn_select akm=%u sae=%u h2e=%u mfp=%u kver=%u ap_caps=0x%04x",\n'
        '           C.akm, C.use_sae, C.use_h2e, C.use_mfp, C.key_ver, ri.caps);\n'
        '    if (!C.use_sae) {\n'
        '      if (g_req.pass_len == 64) { for (int i = 0; i < 32; i++) { unsigned v; const char *s = g_req.pass + 2 * i; int hi = (s[0] <= \'9\' ? s[0] - \'0\' : (s[0] | 32) - \'a\' + 10), lo = (s[1] <= \'9\' ? s[1] - \'0\' : (s[1] | 32) - \'a\' + 10); v = hi << 4 | lo; C.pmk[i] = v; } }\n'
        '      else nw_pbkdf2_sha1(g_req.pass, g_req.pass_len, C.ssid, C.ssid_len, 4096, C.pmk, 32);\n'
        '    }\n'
        '  } else if (rsn) { lx_log(4, "wifi: network needs a passphrase"); connect_done(NW_RES_BAD_KEY); return; }'
    )
    assert start_sec_old in sta, 'nw_sta.c missing start_connect security anchor'
    sta = sta.replace(start_sec_old, start_sec_new, 1)

    # Clear SAE state & basic_rates on teardown()
    teardown_old = '  g_vif->bss_conf.bssid = g_no_bssid; C.ptk_ready = 0; C.hs_stage = 0; C.have_replay = 0; C.chanctx_up = 0;'
    teardown_new = (
        '  yudi_sae_free(); C.use_sae = 0; C.use_h2e = 0; C.use_mfp = 0; C.use_sha256 = 0; C.sae_step = 0; C.key_ver = 2; C.akm = 2; C.grp_cipher = 4; C.rsn_ie_len = 0; C.has_pmkid = 0;\n'
        '  g_vif->bss_conf.basic_rates = 0;\n'
        '  g_vif->bss_conf.bssid = g_no_bssid; C.ptk_ready = 0; C.hs_stage = 0; C.have_replay = 0; C.chanctx_up = 0;'
    )
    assert teardown_old in sta, 'nw_sta.c missing teardown reset anchor'
    sta = sta.replace(teardown_old, teardown_new, 1)

    # Set sta->mfp in add_station() too when PMF is active
    add_sta_old = '  sta->wme = true;'
    add_sta_new = '  sta->wme = true; sta->mfp = C.use_mfp ? true : false;'
    assert add_sta_old in sta, 'nw_sta.c missing add_station wme anchor'
    sta = sta.replace(add_sta_old, add_sta_new, 1)

    # Reset timer base after SAE send_auth so slow H&P doesn't trigger premature retry
    sae_timer_old = '  send_auth(); lx_queue_delayed(&g_timer, 100); }'
    sae_timer_new = '  send_auth(); C.last_tx = lx_now_ms(); lx_queue_delayed(&g_timer, 100); }'
    assert sae_timer_old in sta, 'nw_sta.c missing start_connect send_auth anchor'
    sta = sta.replace(sae_timer_old, sae_timer_new, 1)

    # Give SAE auth slightly longer per-step retry timeout (1000 ms vs 300 ms) so AP ECC doesn't race retries
    auth_retry_old = 'case NW_STA_AUTH: if (now - C.last_tx >= STEP_TIMEOUT_MS) {'
    auth_retry_new = 'case NW_STA_AUTH: if (now - C.last_tx >= (C.use_sae ? 1000u : STEP_TIMEOUT_MS)) {'
    assert auth_retry_old in sta, 'nw_sta.c missing NW_STA_AUTH retry timeout anchor'
    sta = sta.replace(auth_retry_old, auth_retry_new, 1)
    sta_helper = (
        'static inline void yudi_link_info_changed(struct ieee80211_hw *hw, struct ieee80211_vif *vif, '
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
        'int nw_sta_coex_busy(void) {\n'
        '  int scan_busy = (g_req.kind == REQ_SCAN) && !yudi_sta_can_defer_bg_scan(g_scan_directed);\n'
        '  return g_scan_running || g_connect_waits || scan_busy || '
        'g_req.kind == REQ_CONNECT || (C.state >= NW_STA_AUTH && C.state != NW_STA_UP);\n'
        '}\n'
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
            ['-I', str(ROOT / 'drivers/YudiAth11k')] if n == 'src/nw_sta.c' else [],
        )
        for n in common_sources
    ]
    jobs += [(linux / f'drivers/soc/qcom/{n}.c', out / f'{n}.o', []) for n in ('qmi_interface', 'qmi_encdec')]
    jobs += [(linux / 'lib/rbtree.c', out / 'rbtree.o', [])]
    jobs += [(ROOT / 'drivers/YudiAth11k/PongAth11k.c', out / 'PongAth11k.o', ['-I', str(ROOT / 'package'), '-I', str(ROOT / 'drivers/YudiAth11k')])]
    jobs += [(ROOT / 'drivers/YudiAth11k/YudiWifiAbi.c', out / 'YudiWifiAbi.o', [])]
    jobs += [(ROOT / 'drivers/YudiAth11k/YudiWpa3Sae.c', out / 'YudiWpa3Sae.o',
              ['-I', str(ROOT / 'drivers/YudiAth11k')])]
    jobs += [(ROOT / 'drivers/YudiAth11k/nw_p2p_awdl.c', out / 'nw_p2p_awdl.o',
              ['-I', str(ROOT / 'drivers/YudiAth11k')])]
    jobs += [(ROOT / 'drivers/YudiAth11k/nw_awdl_proto.c', out / 'nw_awdl_proto.o',
              ['-I', str(ROOT / 'drivers/YudiAth11k')])]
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
