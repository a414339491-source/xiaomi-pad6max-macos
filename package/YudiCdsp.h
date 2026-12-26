/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* SM8475 (Xiaomi Pad 6 Max 14 / yudi) Hexagon v69 CDSP NPU subsystem bring-up + FastRPC engine.
 *
 * Verified 1:1 against stock yudi-capep-0x213.dtb & mainline Linux (sm8450.dtsi / qcom_q6v5_pas.c):
 *   - Carveout     : cdsp_region@0x89900000, size 0x02000000 (32 MiB, inside UEFI PIL Reserved)
 *   - TZ PAS ID    : 18 (single PAS image "modem:cdsp" -> image/cdsp.mdt + image/cdsp.bXX)
 *   - SMEM Host    : 5 (APPS=0 <-> CDSP=5 private partition)
 *   - SMP2P items  : IN = 94 (0x5e), OUT = 432 (0x1b0), crash reason global SMEM = 601
 *   - IPCC Client  : 6 (QCOM_IPCC_CLIENT_CDSP, signals SMP2P=2, GLINK_QMP=0, polled at 0x0ed18000)
 *   - RPMh Rails   : cx.lvl (0x180) + mxc.lvl (0x180) (+ optional nsp.lvl 0x180) via Active TCS 4
 *   - Apps SMMU    : 0x15000000 (SM8475 EL1-safe context banks 21..23 < 24, SMRs < 120)
 *       * compute_cb1 (sid_idx=1): SIDs {0x1001,0x1021,0x1401,0x1421,0x2161,0x2561} -> shared EL1
 *         VA64 bypass bank 22 (<24) covering <4 GiB low-DRAM 0xFB200000..0xFB250000
 *       * compute_cb2 (sid_idx=2): SIDs {0x1002,0x1022,0x1402,0x1422,0x2162,0x2562} -> shared EL1
 *         VA64 bypass bank 22 (<24) mapping 16 MiB zero-copy <4 GiB DXE Heap tensor pool
 *         [0xFA000000..0xFB000000) directly into userspace via IODeviceMemory::withRange.
 */
#ifndef YUDI_CDSP_H
#define YUDI_CDSP_H

#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IOPlatformExpert.h>
#include <mach/vm_param.h>
#include "YudiCdspAbi.h"
#include "YudiFastrpcProto.h"
#include "YudiFastrpcListener.h"

extern "C" {
void yudi_cdsp_service_start(void);

volatile int32_t native_cdsp_stats[16];
/* [0] stage (0 idle, 1 part, 2 fw, 3 smp2p, 4 rails, 5 loaded, 6 started, 7 ready, 8 glink, 9 frpc_ready, <0 err)
 * [1] last err, [2] ipcc doorbells, [3] slave bits, [4] fw_kb, [5] ready_ms,
 * [6] glink rx, [7] glink tx, [8] cb1 bypass bank, [9] cb2 stage1 bank,
 * [10] rpc calls, [11] last rpc us, [12] mapped tensors, [13] mapped pages (4K),
 * [14] last ping handle, [15] service published */
volatile int32_t native_cdsp_frpc[8];
/* [0] frpc stage, [1] last rv, [2] flis calls, [3] vfs hits, [4] vfs misses,
 * [5] vfs writes, [6] tx_count, [7] rx_count */
char native_cdsp_text[128];
}

namespace {

constexpr uint64_t kCdspBase       = 0x89900000ULL;
constexpr uint64_t kCdspSize       = 0x02000000ULL;
constexpr uint32_t kPasCdsp        = 18u;
constexpr uint32_t kCdspRemotePid  = 5u;
constexpr uint16_t kCdspItemIn     = 94u;   /* 0x5e smp2p-cdsp IN */
constexpr uint16_t kCdspItemOut    = 432u;  /* 0x1b0 smp2p-cdsp OUT */
constexpr uint16_t kCdspItemCrash  = 601u;  /* sm8450_cdsp_resource crash_reason_smem */
constexpr uint32_t kCdspIpccClient = 6u;    /* IPCC client 6 (cdsp) */

constexpr uint64_t kCdspSmmuBase   = 0x15000000ULL;
constexpr size_t   kCdspSmmuSize   = 0x000d0000u;
constexpr uint64_t kCdspSidCb1     = 1ull;
constexpr uint64_t kCdspSidCb2     = 2ull;
constexpr uint16_t kCdspCb1Sids[6] = { 0x1001u, 0x1021u, 0x1401u, 0x1421u, 0x2161u, 0x2561u };
constexpr uint16_t kCdspCb2Sids[6] = { 0x1002u, 0x1022u, 0x1402u, 0x1422u, 0x2162u, 0x2562u };

/* Dedicated <4 GiB low-DRAM window inside UEFI DXE Heap (0xF8000000..0xFFC00000):
 *   0xF8000000..0xF9F38000 = QcomCamera ping-pong DMA (2 x 11.22 MiB)
 *   0xFA000000..0xFB000000 = YudiCdsp zero-copy userspace/NPU tensor pool (16 MiB = 4096 x 4K pages)
 *   0xFB000000 = YudiAudioProbe (64 KiB)
 *   0xFB100000 = YudiSlpiFastrpc (320 KiB)
 *   0xFB200000 = YudiCdsp control/sync-RPC DMA (64 KiB: page0=init, page1=sync user RPC)
 *   0xFB210000 = YudiCdsp reverse-RPC listener heap (256 KiB) */
constexpr uint64_t kCdspTensorPoolPa = 0xfa000000ULL;
constexpr uint32_t kCdspTensorPoolSz = 0x01000000u; /* 16 MiB */
constexpr uint32_t kCdspTensorPages  = kCdspTensorPoolSz / 4096u; /* 4096 x 4 KiB */
constexpr uint64_t kCdspLowDmaPa     = 0xfb200000ULL;
constexpr size_t   kCdspLowDmaSz     = 0x00010000u;
constexpr uint64_t kCdspLowHeapPa    = 0xfb210000ULL;
constexpr size_t   kCdspLowHeapSz    = 0x00040000u;

struct CdspDmaWindow {
    IOMemoryMap *map = nullptr;
    uint8_t     *va  = nullptr;
    uint64_t     pa  = 0;
    size_t       bytes = 0;
};

struct CdspTensorSlot {
    bool                 used = false;
    uint32_t             firstPage = 0;
    uint32_t             pageCount = 0;
    uint32_t             bytes = 0;
    uint64_t             pa = 0;
    uint64_t             fullIova = 0;
    IOMemoryDescriptor  *desc = nullptr;
    IOMemoryMap         *kmap = nullptr;
    uint8_t             *kva  = nullptr;
};

static volatile uint32_t   gCdspStartReq = 0;
static bool                gCdspBooted = false;
static bool                gCdspGlinkStarted = false;
static bool                gCdspAutoChecked = false;
static unsigned            gCdspAutoMode = 0;
static uint64_t            gCdspAutoBaseNs = 0;
static bool                gCdspServiceStarted = false;

static QcomSmemPartition   gCdspPart = {};
static QcomSmp2p           gCdspP2p = {};
static int                 gCdspStopEntry = -1;
static int                 gCdspSleepEntry = -1;
static uint32_t            gCdspSlave = 0;
static QcomGlink           gCdspGlink = {};
static uint8_t            *gCdspGlinkRxBuf = nullptr;
static Image               gCdspImage = {};

static IOLock             *gCdspRpcLock = nullptr;
static IOLock             *gCdspSmmuLock = nullptr;
static CdspDmaWindow       gCdspDma = {};
static CdspDmaWindow       gCdspHeap = {};
static QcomGlinkChannel   *gCdspFrpcCh = nullptr;
static QcomFastrpcListener gCdspFlis = {};
static QcomFastrpcMsg      gCdspBgMsg = {};
static uint8_t             gCdspFrpcRxBuf[256u * 4u];
static uint8_t             gCdspFrpcStage = 0;
static uint8_t             gCdspBgTxPending = 0;
static bool                gCdspChUp = false;
static bool                gCdspDmaReady = false;
static uint32_t            gCdspOut0Off = 0;
static uint32_t            gCdspDefHandle = 0;
static uint32_t            gCdspLogCount = 0;

/* Synchronous user/Port0 RPC slot (uses page 1 of gCdspDma: +0x1000, ctx tag bit 0x2 = 2u) */
static volatile uint32_t   gCdspSyncState = 0; /* 0=idle, 1=tx_queued, 2=waiting_rsp, 3=done */
static QcomFastrpcMsg      gCdspSyncMsg = {};
static uint64_t            gCdspSyncExpectedCtx = 0;
static volatile int32_t    gCdspSyncRv = -1;
static uint32_t            gCdspSyncSeq = 0x100u;

/* Shared EL1 VA64 bypass bank (bank 22) + 16 MiB <4 GiB zero-copy tensor pool state */
static int32_t             gCdspCb1Bank = -1;
static int32_t             gCdspCb2Bank = -1;
static uint8_t             gCdspPageBitmap[kCdspTensorPages / 8u];
static CdspTensorSlot      gCdspTensors[YUDI_CDSP_MAX_TENSORS];

static void cdspNote(const char *prefix, const char *txt) {
    size_t at = 0;
    for (; prefix && prefix[at] && at < sizeof(native_cdsp_text) - 1; ++at) native_cdsp_text[at] = prefix[at];
    for (size_t i = 0; txt && txt[i] && at < sizeof(native_cdsp_text) - 1; ++i) native_cdsp_text[at++] = txt[i];
    native_cdsp_text[at] = 0;
}

static void cdspFail(int st, int err) {
    native_cdsp_stats[1] = err;
    native_cdsp_stats[0] = -st;
}

static volatile uint8_t *cdspItem(uint16_t id, uint32_t *size) {
    uint32_t at = 0, bytes = 0;
    if (!qcom_smem_find(&gSmem, &gCdspPart, id, &at, &bytes)) {
        if (size) *size = bytes;
        return gSmemW.va + at;
    }
    QcomSmemPartition global = {};
    if (!qcom_smem_partition(&gSmem, QCOM_SMEM_HOST_GLOBAL, QCOM_SMEM_HOST_GLOBAL, &global) &&
        !qcom_smem_find(&gSmem, &global, id, &at, &bytes)) {
        if (size) *size = bytes;
        return gSmemW.va + at;
    }
    /* Legacy fixed/dynamic SMEM header table fallback (offsetof(struct smem_header, toc) == 0xd0, e.g. smp2p-cdsp IN = 94 < 128) */
    if (id < 512u && gSmemW.va) {
        const uint32_t e = 0xd0u + 16u * static_cast<uint32_t>(id);
        const volatile uint32_t *hdr = reinterpret_cast<const volatile uint32_t *>(gSmemW.va + e);
        const uint32_t alloc = hdr[0], off = hdr[1], sz = hdr[2];
        if (alloc != 0u && sz > 0u && off >= (0xd0u + 512u * 16u) &&
            off <= gSmem.size && sz <= gSmem.size - off) {
            if (size) *size = sz;
            return gSmemW.va + off;
        }
    }
    return nullptr;
}

static int cdspAllocItem(uint16_t id, uint32_t size) {
    if (!lockSmem()) return -16;
    const int rc = qcom_smem_alloc(&gSmem, &gCdspPart, id, size);
    unlockSmem();
    return rc == QcomSmemExists ? 0 : rc;
}

static void cdspReadCrashReason() {
    QcomSmemPartition global;
    uint32_t at = 0, size = 0;
    if (qcom_smem_partition(&gSmem, QCOM_SMEM_HOST_GLOBAL, QCOM_SMEM_HOST_GLOBAL, &global) ||
        qcom_smem_find(&gSmem, &global, kCdspItemCrash, &at, &size) || !size)
        return;
    char txt[96];
    size_t n = 0;
    for (; n < sizeof(txt) - 1 && n < size; ++n) {
        const char c = (char)gSmemW.va[at + n];
        if (!c) break;
        txt[n] = (c >= 32 && c < 127) ? c : '.';
    }
    txt[n] = 0;
    if (n) {
        cdspNote("crash: ", txt);
        IOLog("[YUDI-CDSP] crash reason: %s\n", txt);
    }
}

static void cdspKickGlink(void *) { ring(kCdspIpccClient, QCOM_IPCC_SIGNAL_GLINK_QMP); }
static void cdspKickSmp2p() { ring(kCdspIpccClient, QCOM_IPCC_SIGNAL_SMP2P); }

static void cdspServiceSmp2p() {
    if (!gCdspP2p.in) {
        volatile uint8_t *in = cdspItem(kCdspItemIn, nullptr);
        if (in && !qcom_smp2p_check_in(reinterpret_cast<volatile uint32_t *>(in), 0, kCdspRemotePid)) {
            gCdspP2p.in = reinterpret_cast<volatile uint32_t *>(in);
        }
    }
    if (!gCdspP2p.in) return;
    uint32_t value = 0, changed = 0;
    if (qcom_smp2p_service(&gCdspP2p, "slave-kernel", &value, &changed)) cdspKickSmp2p();
    gCdspSlave = value;
    native_cdsp_stats[3] = (int32_t)gCdspSlave;
    if (changed & value & kFatal) cdspReadCrashReason();
}

static bool cdspMapLowRam(CdspDmaWindow &d, uint64_t pa, size_t bytes) {
    if (!pa || !bytes || (pa & 0xfffu) != 0u || pa > 0x100000000ULL || bytes > 0x100000000ULL - pa) return false;
    const uint64_t mask = static_cast<uint64_t>(PAGE_SIZE) - 1ull;
    const uint64_t off = pa & mask;
    const uint64_t span = (static_cast<uint64_t>(bytes) + off + mask) & ~mask;
    IODeviceMemory *mem = IODeviceMemory::withRange(pa - off, span);
    if (!mem) return false;
    d.map = mem->map(kIOMapAnywhere | kIOMapCopybackCache);
    mem->release();
    if (!d.map) return false;
    d.va = reinterpret_cast<uint8_t *>(d.map->getVirtualAddress() + off);
    d.pa = pa;
    d.bytes = bytes;
    bzero(d.va, bytes);
    cleanToPoc(d.va, bytes);
    return true;
}

static inline uint32_t cdspSmmuRd(Window &w, uint32_t off) {
    const uint32_t v = rd(w, off);
    __asm__ volatile("dsb ld" ::: "memory");
    return v;
}

static inline void cdspSmmuWr(Window &w, uint32_t off, uint32_t val) {
    __asm__ volatile("dsb st" ::: "memory");
    wr(w, off, val);
    __asm__ volatile("dsb sy" ::: "memory");
}

static bool cdspProgramStreamsToBank(Window &smmuW, unsigned count, uint32_t bank,
                                     const uint16_t *sids, unsigned nSids) {
    for (unsigned k = 0; k < nSids; ++k) {
        const uint16_t sid = sids[k];
        unsigned freeSlot = 0xffffffffu;
        bool already = false;
        /* Scan top-down so newly allocated SMRs stay in high slots (119..96), leaving low firmware SMRs untouched. */
        for (unsigned n = count; n > 0u; --n) {
            const unsigned i = n - 1u;
            const uint32_t smr = cdspSmmuRd(smmuW, 0x800u + 4u * i);
            if (!(smr & 0x80000000u)) {
                if (freeSlot == 0xffffffffu) freeSlot = i;
                continue;
            }
            const uint32_t mask = (smr >> 16) & 0x7fffu;
            if (((smr ^ sid) & 0x7fffu & ~mask) == 0u) {
                const uint32_t s2cr = cdspSmmuRd(smmuW, 0xc00u + 4u * i);
                const uint32_t s2type = (s2cr >> 16) & 3u;
                if (s2type == 0u && (s2cr & 0xffu) == bank) {
                    already = true;
                    break;
                }
                /* Re-point firmware bypassed/fault SMR to our EL1 bypass bank if unmasked or matching compute-cb mask */
                if (s2type != 0u && (mask == 0u || (mask & ~0x0420u) == 0u)) {
                    cdspSmmuWr(smmuW, 0xc00u + 4u * i, bank);
                    if (cdspSmmuRd(smmuW, 0xc00u + 4u * i) == bank) {
                        already = true;
                        break;
                    }
                }
                return false;
            }
        }
        if (already) continue;
        if (freeSlot == 0xffffffffu) return false;
        cdspSmmuWr(smmuW, 0xc00u + 4u * freeSlot, bank);
        cdspSmmuWr(smmuW, 0x800u + 4u * freeSlot, 0x80000000u | sid);
        if (cdspSmmuRd(smmuW, 0xc00u + 4u * freeSlot) != bank ||
            cdspSmmuRd(smmuW, 0x800u + 4u * freeSlot) != (0x80000000u | sid)) {
            return false;
        }
    }
    return true;
}

/* Configure SM8475 apps-smmu@15000000 strictly within EL1-safe banks 21..23 (< 24):
 *   Maps BOTH compute_cb1 (sid_idx=1) and compute_cb2 (sid_idx=2) to the shared VA64 bypass
 *   bank (bank 22), covering 0xFA000000..0xFB000000 (16 MiB zero-copy tensor pool) and
 *   0xFB200000..0xFB250000 (FastRPC control + listener DMA) with zero TZ XPU traps. */
static bool cdspSetupSmmu() {
    if (gCdspCb1Bank >= 21 && gCdspCb1Bank < 24 && gCdspCb2Bank >= 21 && gCdspCb2Bank < 24) {
        return true;
    }

    Window smmuW = {};
    if (!mapWindow(smmuW, kCdspSmmuBase, kCdspSmmuSize, kIOMapInhibitCache)) return false;

    bool locked = false;
    for (unsigned w = 0; w < 200 && !locked; ++w) {
        if (!sm8550_apps_smmu_lock || !sm8550_apps_smmu_unlock) { locked = true; break; }
        if (sm8550_apps_smmu_lock()) { locked = true; break; }
        IOSleep(1);
    }
    if (!locked) { unmap(smmuW); return false; }

    const uint32_t idr0 = cdspSmmuRd(smmuW, 0x20u);
    const uint32_t idr1 = cdspSmmuRd(smmuW, 0x24u);
    unsigned count = idr0 & 255u;
    if (count > 120u) count = 120u; /* SM8475 EL1 SMR cap */
    const unsigned banks = idr1 & 255u;
    const unsigned pages = 1u << (((idr1 >> 28) & 7u) + 1u);
    bool ok = !((idr1 >> 31) || !count || banks < 24u || pages > 128u || (pages + 24u) * 4096u > kCdspSmmuSize);

    uint64_t usedBanks = 0;
    if (ok) {
        for (unsigned i = 0; i < count; ++i) {
            const uint32_t smr = cdspSmmuRd(smmuW, 0x800u + 4u * i);
            if (!(smr & 0x80000000u)) continue;
            const uint32_t s2cr = cdspSmmuRd(smmuW, 0xc00u + 4u * i);
            if (((s2cr >> 16) & 3u) == 0u) {
                const unsigned b = s2cr & 127u;
                if (b < 64u) usedBanks |= (1ULL << b);
            }
        }
    }

    /* Pick or initialize shared VA64 bypass bank strictly in 21..23 (< 24) */
    uint32_t bypassBank = 0xffffffffu;
    if (ok) {
        const unsigned maxB = banks < 24u ? banks : 24u;
        for (unsigned b = 21u; b < maxB; ++b) {
            const uint32_t s0 = cdspSmmuRd(smmuW, (pages + b) * 4096u);
            const uint32_t c0 = cdspSmmuRd(smmuW, 0x1000u + 4u * b);
            const uint32_t a0 = cdspSmmuRd(smmuW, 0x1800u + 4u * b);
            if (s0 == 0u && c0 == 0x10000u && (a0 & ~1u) == 0u && (a0 & 1u)) {
                bypassBank = b;
                break;
            }
        }
        if (bypassBank == 0xffffffffu) {
            for (unsigned b = 21u; b < maxB; ++b) {
                if ((usedBanks >> b) & 1ULL) continue;
                if (cdspSmmuRd(smmuW, (pages + b) * 4096u) & 1u) continue;
                const uint32_t cbOff = (pages + b) * 4096u;
                cdspSmmuWr(smmuW, cbOff, 0u);
                cdspSmmuWr(smmuW, 0x1800u + 4u * b, 1u);
                cdspSmmuWr(smmuW, 0x1000u + 4u * b, 0x10000u);
                if (cdspSmmuRd(smmuW, cbOff) == 0u &&
                    cdspSmmuRd(smmuW, 0x1800u + 4u * b) == 1u &&
                    cdspSmmuRd(smmuW, 0x1000u + 4u * b) == 0x10000u) {
                    bypassBank = b;
                    break;
                }
            }
        }
        ok = (bypassBank != 0xffffffffu) &&
             cdspProgramStreamsToBank(smmuW, count, bypassBank, kCdspCb1Sids, 6u) &&
             cdspProgramStreamsToBank(smmuW, count, bypassBank, kCdspCb2Sids, 6u);
    }

    if (ok) {
        cdspSmmuWr(smmuW, 0x070u, 0u); /* Global TLBIALLNSNH */
        for (unsigned i = 0; i < 200u && (cdspSmmuRd(smmuW, 0x074u) & 1u); ++i) IODelay(5);
        gCdspCb1Bank = (int32_t)bypassBank;
        gCdspCb2Bank = (int32_t)bypassBank;
        native_cdsp_stats[8] = gCdspCb1Bank;
        native_cdsp_stats[9] = gCdspCb2Bank;
        IOLog("[YUDI-CDSP] SMMU ready cb1_bypass=%d cb2_bypass=%d\n", gCdspCb1Bank, gCdspCb2Bank);
    }

    if (sm8550_apps_smmu_unlock) sm8550_apps_smmu_unlock();
    unmap(smmuW);
    return ok;
}

/* Reverse-RPC VFS reader for CDSP (/Users/yudi/.yudi-cdsp/{name} and /Users/yudi/.yudi-cdsp/cdsp/{name}).
 * Supports up to 16 MiB skel / shell binaries (e.g. fastrpc_shell_unsigned_3 = 1.2 MiB, libbenchmark_skel.so = 2.5 MiB). */
constexpr uint32_t kCdspMaxVfsFileSz = 16u * 1024u * 1024u;

static void cdspVfsFreeCb(void *, uint8_t *buf) {
    if (!buf) return;
    uint32_t *hdr = reinterpret_cast<uint32_t *>(buf - 16);
    if (hdr[0] == 0x59434453u && hdr[1] >= 16u && hdr[1] <= kCdspMaxVfsFileSz + 32u) {
        const size_t total = hdr[1];
        hdr[0] = 0;
        IOFreeData(hdr, total);
    }
}

static uint8_t *cdspVfsAlloc(uint32_t len) {
    const size_t total = 16u + (len ? len : 1u);
    uint8_t *raw = static_cast<uint8_t *>(IOMallocData(total));
    if (!raw) return nullptr;
    uint32_t *hdr = reinterpret_cast<uint32_t *>(raw);
    hdr[0] = 0x59434453u; /* 'YCDS' */
    hdr[1] = (uint32_t)total;
    hdr[2] = 0; hdr[3] = 0;
    return raw + 16;
}

static int cdspReadOneVfs(const char *path, uint8_t **out_buf, uint32_t *out_len) {
    void *h = nullptr;
    uint64_t fsz = 0;
    if (sheng_fw_open(path, &h, &fsz) != 0 || !h) return -1;
    if (fsz > kCdspMaxVfsFileSz) { sheng_fw_close(h); return -1; }
    uint8_t *buf = cdspVfsAlloc((uint32_t)fsz);
    if (!buf) { sheng_fw_close(h); return -1; }
    const int rc = (fsz > 0) ? sheng_fw_read(h, 0, buf, (size_t)fsz) : 0;
    sheng_fw_close(h);
    if (rc != 0) { cdspVfsFreeCb(nullptr, buf); return -1; }
    *out_buf = buf;
    *out_len = (uint32_t)fsz;
    return 0;
}

static int cdspFlisReadCb(void *, const char *req_path, uint8_t **out_buf, uint32_t *out_len) {
    if (!req_path || !req_path[0]) return -1;
    for (const char *q = req_path; q[0] && q[1]; ++q) {
        if (q[0] == '.' && q[1] == '.') return -1;
    }
    const char *base = req_path;
    for (const char *q = req_path; *q; ++q) if (*q == '/' || *q == '\\') base = q + 1;
    if (!base[0]) return -1;

    static const struct { const char *name; const char *val; } kSoc0[] = {
        {"hw_platform", "MTP\n"},
        {"soc_id", "531\n"},
        {"revision", "2.0\n"},
    };
    for (size_t i = 0; i < sizeof(kSoc0) / sizeof(kSoc0[0]); ++i) {
        if (!strcmp(base, kSoc0[i].name)) {
            const uint32_t n = (uint32_t)strlen(kSoc0[i].val);
            uint8_t *buf = cdspVfsAlloc(n);
            if (!buf) return -1;
            memcpy(buf, kSoc0[i].val, n);
            *out_buf = buf; *out_len = n;
            native_cdsp_frpc[3] = native_cdsp_frpc[3] + 1;
            return 0;
        }
    }

    char full[256];
    snprintf(full, sizeof(full), "/Users/yudi/.yudi-cdsp/%s", base);
    if (cdspReadOneVfs(full, out_buf, out_len) == 0) {
        native_cdsp_frpc[3] = native_cdsp_frpc[3] + 1;
        return 0;
    }
    snprintf(full, sizeof(full), "/Users/yudi/.yudi-cdsp/cdsp/%s", base);
    if (cdspReadOneVfs(full, out_buf, out_len) == 0) {
        native_cdsp_frpc[3] = native_cdsp_frpc[3] + 1;
        return 0;
    }
    native_cdsp_frpc[4] = native_cdsp_frpc[4] + 1;
    return -1;
}

static int cdspFlisStatCb(void *, const char *path, int *outIsDir, uint64_t *outSize) {
    if (!path || !path[0]) return -1;
    const size_t pl = strlen(path);
    if ((pl >= 4 && !strcmp(path + pl - 4, "cdsp")) || (pl >= 5 && !strcmp(path + pl - 5, "cdsp/"))) {
        if (outIsDir) *outIsDir = 1;
        if (outSize) *outSize = 0;
        return 0;
    }
    void *h = nullptr;
    uint64_t fsz = 0;
    const char *base = path;
    for (const char *q = path; *q; ++q) if (*q == '/' || *q == '\\') base = q + 1;
    if (!base[0]) return -1;
    char full[256];
    snprintf(full, sizeof(full), "/Users/yudi/.yudi-cdsp/%s", base);
    if (sheng_fw_open(full, &h, &fsz) == 0 && h) {
        sheng_fw_close(h);
        if (outIsDir) *outIsDir = 0;
        if (outSize) *outSize = fsz;
        return 0;
    }
    snprintf(full, sizeof(full), "/Users/yudi/.yudi-cdsp/cdsp/%s", base);
    if (sheng_fw_open(full, &h, &fsz) == 0 && h) {
        sheng_fw_close(h);
        if (outIsDir) *outIsDir = 0;
        if (outSize) *outSize = fsz;
        return 0;
    }
    return -1;
}

static void cdspFlisLogCb(void *, const char *op, const char *s, uint32_t a, uint32_t b) {
    if (gCdspLogCount < 32u) {
        ++gCdspLogCount;
        IOLog("[YUDI-CDSP-FRPC] %s '%s' (0x%x,0x%x)\n", op ? op : "?", s ? s : "", a, b);
    }
}

static void cdspFrpcPumpTx() {
    if (!gCdspFrpcCh || !gCdspFrpcCh->up) return;
    if (gCdspBgTxPending) {
        if (qcom_glink_send(&gCdspGlink, gCdspFrpcCh,
                            reinterpret_cast<const uint8_t *>(&gCdspBgMsg),
                            (uint32_t)sizeof(gCdspBgMsg)) == QcomGlinkOk) {
            gCdspBgTxPending = 0u;
            native_cdsp_frpc[6] = native_cdsp_frpc[6] + 1;
        }
    }
    if (__atomic_load_n(&gCdspSyncState, __ATOMIC_ACQUIRE) == 1u) {
        if (qcom_glink_send(&gCdspGlink, gCdspFrpcCh,
                            reinterpret_cast<const uint8_t *>(&gCdspSyncMsg),
                            (uint32_t)sizeof(gCdspSyncMsg)) == QcomGlinkOk) {
            __atomic_store_n(&gCdspSyncState, 2u, __ATOMIC_RELEASE);
            native_cdsp_frpc[6] = native_cdsp_frpc[6] + 1;
        }
    }
}

static void cdspFrpcQueueStage(uint8_t st) {
    int rc = -1;
    const int32_t cid = 100;
    const uint32_t pd = QCOM_FASTRPC_PD_ROOT;
    if (st == 1u) {
        rc = qcom_fastrpc_build_attach_pd_sid(gCdspDma.va, gCdspDma.pa, kCdspSidCb1,
                                              1u, cid, pd, &gCdspBgMsg);
    } else if (st == 6u) {
        rc = qcom_fastrpc_build_invoke0_sid(gCdspDma.va, gCdspDma.pa, kCdspSidCb1,
                                            6u, cid, pd, 3u, 3u /* adsp_listener_init2 */, &gCdspBgMsg);
    } else if (st == 7u) {
        rc = qcom_fastrpc_build_remotectl_open_sid(gCdspDma.va, gCdspDma.pa, kCdspSidCb1,
                                                   7u, cid, pd, "adsp_default_listener",
                                                   &gCdspOut0Off, &gCdspBgMsg);
    } else if (st == 8u) {
        rc = qcom_fastrpc_build_invoke0_sid(gCdspDma.va, gCdspDma.pa, kCdspSidCb1,
                                            8u, cid, pd, gCdspDefHandle, 0u, &gCdspBgMsg);
    } else if (st == 9u) {
        rc = qcom_flis_build_next2(&gCdspFlis, gCdspHeap.va, gCdspHeap.pa,
                                   cid, pd, 0u, 0, 0u, &gCdspBgMsg);
        if (rc == 0) {
            cleanToPoc(gCdspHeap.va + FLIS_META_OFF, QCOM_FASTRPC_PAGE_SIZE);
            gCdspFrpcStage = st;
            gCdspBgTxPending = 1u;
            native_cdsp_frpc[0] = st;
            if (native_cdsp_stats[0] < 9) native_cdsp_stats[0] = 9;
            cdspNote("ok: ", "Hexagon v69 CDSP FastRPC ready");
            cdspFrpcPumpTx();
        }
        return;
    }
    if (rc == 0) {
        cleanToPoc(gCdspDma.va, QCOM_FASTRPC_PAGE_SIZE);
        gCdspFrpcStage = st;
        gCdspBgTxPending = 1u;
        native_cdsp_frpc[0] = st;
        cdspFrpcPumpTx();
    }
}

static void cdspFrpcState(void *, QcomGlinkChannel *, int up) {
    gCdspChUp = (up != 0);
    IOLog("[YUDI-CDSP] fastrpcglink-apps-dsp up=%d dmaReady=%d\n", up, gCdspDmaReady ? 1 : 0);
    if (up && gCdspDmaReady && gCdspFrpcStage == 0u) {
        cdspFrpcQueueStage(1u);
    }
}

static void cdspFrpcRx(void *, QcomGlinkChannel *, const uint8_t *rx, uint32_t len) {
    uint64_t rctx = 0;
    int32_t rv = -1;
    if (qcom_fastrpc_parse_rsp(rx, len, &rctx, &rv) != 0) return;
    native_cdsp_frpc[7] = native_cdsp_frpc[7] + 1;

    /* Check if this response belongs to a synchronous user/Port0 RPC */
    if (__atomic_load_n(&gCdspSyncState, __ATOMIC_ACQUIRE) == 2u &&
        (rctx & ~0xffULL) == (gCdspSyncExpectedCtx & ~0xffULL)) {
        gCdspSyncRv = rv;
        __atomic_store_n(&gCdspSyncState, 3u, __ATOMIC_RELEASE);
        thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gCdspSyncState)));
        return;
    }

    native_cdsp_frpc[1] = rv;
    if (gCdspFrpcStage == 1u) {
        if (rv == 0) {
            if (native_cdsp_stats[0] < 9) native_cdsp_stats[0] = 9;
            cdspFrpcQueueStage(6u);
        } else {
            native_cdsp_frpc[0] = -1;
        }
    } else if (gCdspFrpcStage == 6u) {
        if (rv == 0) cdspFrpcQueueStage(7u);
        else {
            /* Root PD attached cleanly; even if listener_init2 is skipped on root PD, RPC is live */
            gCdspFrpcStage = 9u;
            native_cdsp_frpc[0] = 9;
            cdspNote("ok: ", "Hexagon v69 CDSP root-PD ready");
        }
    } else if (gCdspFrpcStage == 7u) {
        if (rv == 0 && gCdspOut0Off + 8u <= QCOM_FASTRPC_PAGE_SIZE) {
            cleanToPoc(gCdspDma.va, QCOM_FASTRPC_PAGE_SIZE);
            const uint32_t *out0 = reinterpret_cast<const uint32_t *>(gCdspDma.va + gCdspOut0Off);
            gCdspDefHandle = out0[0];
            if (out0[1] == 0u && gCdspDefHandle != 0u) {
                cdspFrpcQueueStage(8u);
                return;
            }
        }
        cdspFrpcQueueStage(9u);
    } else if (gCdspFrpcStage == 8u) {
        cdspFrpcQueueStage(9u);
    } else if (gCdspFrpcStage == 9u && rv == 0) {
        cleanToPoc(gCdspHeap.va + FLIS_META_OFF, QCOM_FASTRPC_PAGE_SIZE);
        cleanToPoc(gCdspHeap.va + FLIS_IN_OFF, FLIS_IN_CAP);
        const uint8_t *out0 = gCdspHeap.va + FLIS_META_OFF + gCdspFlis.out0_off;
        const uint32_t lctx   = qcom_flis_r32(out0 + 0u);
        const uint32_t handle = qcom_flis_r32(out0 + 4u);
        const uint32_t sc     = qcom_flis_r32(out0 + 8u);
        const uint32_t in_sz  = qcom_flis_r32(out0 + 12u);
        uint32_t prev_len = 0u;
        const int32_t res = qcom_flis_dispatch(&gCdspFlis, gCdspHeap.va, handle, sc, in_sz, &prev_len);
        native_cdsp_frpc[2] = (int32_t)gCdspFlis.calls;
        if (prev_len > 0u) cleanToPoc(gCdspHeap.va + FLIS_PREV_OFF, prev_len);
        if (qcom_flis_build_next2(&gCdspFlis, gCdspHeap.va, gCdspHeap.pa,
                                  100, QCOM_FASTRPC_PD_ROOT, lctx, res, prev_len, &gCdspBgMsg) == 0) {
            cleanToPoc(gCdspHeap.va + FLIS_META_OFF, QCOM_FASTRPC_PAGE_SIZE);
            gCdspBgTxPending = 1u;
            cdspFrpcPumpTx();
        }
    }
}

static void cdspServiceGlink() {
    if (!gCdspGlinkStarted) return;
    if (!gCdspGlink.rx.data) {
        uint32_t sz = 0;
        if (volatile uint8_t *rx = cdspItem(kItemGlinkRx, &sz)) qcom_glink_set_rx(&gCdspGlink, rx, sz);
    }
    qcom_glink_poll(&gCdspGlink);
    native_cdsp_stats[6] = (int32_t)gCdspGlink.rx_messages;
    native_cdsp_stats[7] = (int32_t)gCdspGlink.tx_messages;
    if (gCdspGlink.version_agreed && native_cdsp_stats[0] < 8) native_cdsp_stats[0] = 8;
    cdspFrpcPumpTx();
}

static void cdspCopyToDevice(volatile uint8_t *dst, const uint8_t *src, size_t n) {
    size_t k = 0;
    while (k < n && (((uintptr_t)(dst + k)) & 7u)) { dst[k] = src[k]; ++k; }
    while (k + 8u <= n) {
        uint64_t v = 0;
        memcpy(&v, src + k, 8);
        *reinterpret_cast<volatile uint64_t *>(dst + k) = v;
        k += 8u;
    }
    while (k < n) { dst[k] = src[k]; ++k; }
}

static int cdspSetLoadState(bool on) {
    if (!gAoss.va || !gIpcc.va) return -19;
    wr(gIpcc, QCOM_IPCC_RECV_ENABLE, qcom_ipcc_id(QCOM_IPCC_CLIENT_AOP, QCOM_IPCC_SIGNAL_GLINK_QMP));
    if (gQmp.state != QcomQmpOpen) {
        qcom_qmp_init(&gQmp, reinterpret_cast<volatile uint32_t *>(gAoss.va), 0x400u, kickAop, nullptr);
        for (int phase = 0; phase < 4 && qcom_qmp_step(&gQmp) > 0 && gQmp.state != QcomQmpOpen; ++phase) {
            for (unsigned w = 0; w < 250; ++w) {
                (void)pollIpccRegs();
                if (qcom_qmp_step(&gQmp) == QcomQmpOpen || gQmp.state < 0) break;
                IOSleep(2);
            }
        }
    }
    if (gQmp.state != QcomQmpOpen) {
        IOLog("[YUDI-CDSP] qmp open state=%d\n", gQmp.state);
        return gQmp.state ? gQmp.state : -5;
    }
    const char *msg = on ? "{class: image, res: load_state, name: cdsp, val: on}"
                         : "{class: image, res: load_state, name: cdsp, val: off}";
    const int sr = qcom_qmp_send(&gQmp, msg);
    if (sr != QcomQmpSending) {
        IOLog("[YUDI-CDSP] qmp send(%s) err=%d st=%d\n", on ? "on" : "off", sr, gQmp.state);
        return sr ? sr : -5;
    }
    bool ok = false;
    for (unsigned w = 0; w < 500; ++w) {
        (void)pollIpccRegs();
        if (qcom_qmp_step(&gQmp) == QcomQmpOpen) { ok = true; break; }
        IOSleep(2);
    }
    if (!ok) {
        qcom_qmp_abandon(&gQmp);
        IOLog("[YUDI-CDSP] qmp send(%s) timeout\n", on ? "on" : "off");
        return -60;
    }
    IOLog("[YUDI-CDSP] qmp load_state(cdsp=%s) OK\n", on ? "on" : "off");
    return 0;
}

static int cdspVoteRails() {
    uint8_t *db = static_cast<uint8_t *>(IOMallocData(kCmdDbSize));
    if (!db) return -12;
    int rc = -2;
    if (readCmdDb(db)) {
        QcomRpmhResource xo = {}, cx = {}, mxc = {}, nsp = {};
        const bool hasXo  = !qcom_cmd_db_find(db, kCmdDbSize, "xo.lvl", &xo);
        const bool hasCx  = !qcom_cmd_db_find(db, kCmdDbSize, "cx.lvl", &cx);
        const bool hasMxc = !qcom_cmd_db_find(db, kCmdDbSize, "mxc.lvl", &mxc) ||
                            !qcom_cmd_db_find(db, kCmdDbSize, "mx.lvl", &mxc);
        const bool hasNsp = !qcom_cmd_db_find(db, kCmdDbSize, "nsp.lvl", &nsp);
        uint32_t lxo = 0, lcx = 0, lmxc = 0, lnsp = 0;
        if (hasCx && hasMxc &&
            !qcom_rpmh_level_index(&cx, 0x180u, &lcx) &&
            !qcom_rpmh_level_index(&mxc, 0x180u, &lmxc)) {
            /* Vote xo + cx + mxc (+ optional nsp) on Active TCS 4 under sm8550_apps_smmu_lock */
            auto sendTcs4 = [](uint32_t addr, uint32_t val) -> int {
                bool locked = false;
                for (unsigned w = 0; w < 200 && !locked; ++w) {
                    if (!sm8550_apps_smmu_lock || !sm8550_apps_smmu_unlock) { locked = true; break; }
                    if (sm8550_apps_smmu_lock()) { locked = true; break; }
                    IOSleep(1);
                }
                if (!locked) return -16;
                const uint32_t b = kRscTcs + 4u * 0x2a0u;
                int r = 0;
                if (!rd(gRsc, b + 0x18u)) {
                    r = -19;
                } else {
                    wr(gRsc, kRscTcs + 0u, rd(gRsc, kRscTcs + 0u) & ~(1u << 4));
                    wr(gRsc, b + 0x14u, rd(gRsc, b + 0x14u) & ~((1u << 24) | (1u << 16)));
                    wr(gRsc, b + 0x1cu, 0u);
                    wr(gRsc, kRscTcs + 8u, 1u << 4);
                    for (unsigned w = 0; w < 20 && (rd(gRsc, kRscTcs + 4u) & (1u << 4)); ++w) IOSleep(1);
                    wr(gRsc, b + 0x30u, 0x10108u);
                    wr(gRsc, b + 0x34u, addr);
                    wr(gRsc, b + 0x38u, val);
                    wr(gRsc, b + 0x10u, 1u);
                    wr(gRsc, b + 0x1cu, 1u);
                    wr(gRsc, b + 0x14u, 1u << 16);
                    wr(gRsc, b + 0x14u, (1u << 16) | (1u << 24));
                    bool progressed = false, done = false;
                    for (unsigned w = 0; w < 10000; ++w) {
                        const uint32_t st = rd(gRsc, b + 0x3cu), idle = rd(gRsc, b + 0x18u);
                        if ((st & 0x10100u) != 0x10100u || !idle) progressed = true;
                        if ((st & 0x10100u) == 0x10100u && idle && (progressed || (rd(gRsc, kRscTcs + 4u) & (1u << 4)))) {
                            done = true;
                            break;
                        }
                        IODelay(10);
                    }
                    wr(gRsc, b + 0x1cu, 0u);
                    wr(gRsc, kRscTcs + 8u, 1u << 4);
                    wr(gRsc, b + 0x14u, rd(gRsc, b + 0x14u) & ~(1u << 24));
                    if (!done) r = -60;
                }
                if (sm8550_apps_smmu_unlock) sm8550_apps_smmu_unlock();
                return r;
            };
            if (hasXo && !qcom_rpmh_level_index(&xo, 0x3u, &lxo)) {
                (void)sendTcs4(xo.address, lxo);
            }
            rc = sendTcs4(cx.address, lcx);
            if (!rc) rc = sendTcs4(mxc.address, lmxc);
            if (!rc && hasNsp && !qcom_rpmh_level_index(&nsp, 0x180u, &lnsp)) {
                (void)sendTcs4(nsp.address, lnsp);
            }
            /* Vote waipio-nsp_noc ("CO0", rproc_ddr) + aggre2_noc ("CE0", crypto_ddr) BCMs
             * per capep.dts remoteproc-cdsp interconnects = "rproc_ddr", "crypto_ddr" so
             * NSP -> GEMNOC -> DDR & SMEM clocks are ungated before PAS_AUTH_AND_RESET(18)! */
            auto voteBcm = [&](const char *bcmName, uint32_t xy) -> int {
                auto u16 = [](const uint8_t *v) { return unsigned(v[0]) | (unsigned(v[1]) << 8); };
                auto u32 = [](const uint8_t *v) {
                    return unsigned(v[0]) | (unsigned(v[1]) << 8) | (unsigned(v[2]) << 16) | (unsigned(v[3]) << 24);
                };
                for (unsigned s = 0; s < 8; ++s) {
                    const uint8_t *h = db + 8u + s * 16u;
                    if (!u16(h)) break;
                    const size_t heads = 144u + u16(h + 2), cnt = u16(h + 6);
                    if (heads > kCmdDbSize || cnt > (kCmdDbSize - heads) / 24u) break;
                    for (size_t i = 0; i < cnt; ++i) {
                        const uint8_t *e = db + heads + 24u * i;
                        if (strncmp(reinterpret_cast<const char *>(e), bcmName, 8) != 0) continue;
                        const uint32_t addr = u32(e + 16);
                        if (!addr) return -2;
                        const uint32_t word = (1u << 30) | (1u << 29) | ((xy & 0x3fffu) << 14) | (xy & 0x3fffu);
                        const int br = sendTcs4(addr, word);
                        IOLog("[YUDI-CDSP] bcm %s addr=0x%x word=0x%x rc=%d\n", bcmName, addr, word, br);
                        return br;
                    }
                }
                return -2;
            };
            (void)voteBcm("CO0", 0x2000u);
            (void)voteBcm("CE0", 0x1000u);
            IOLog("[YUDI-CDSP] rails rc=%d cx=0x%x(%u) mxc=0x%x(%u)\n", rc, cx.address, lcx, mxc.address, lmxc);
        }
    }
    IOFreeData(db, kCmdDbSize);
    return rc;
}

static void cdspBringUp() {
    if (!gCdspRpcLock) gCdspRpcLock = IOLockAlloc();
    if (!gCdspSmmuLock) gCdspSmmuLock = IOLockAlloc();

    IOLog("[YUDI-CDSP] 1:smem_part(0,5)\n");
    if (qcom_smem_partition(&gSmem, QCOM_SMEM_HOST_APPS, kCdspRemotePid, &gCdspPart)) {
        cdspFail(1, -2);
        cdspNote("err: ", "no SMEM (0,5) partition");
        return;
    }
    native_cdsp_stats[0] = 1;

    IOLog("[YUDI-CDSP] 2:open modem:cdsp\n");
    gCdspImage = {};
    int rc = openImage(gCdspImage, "modem:cdsp");
    if (rc) {
        cdspFail(2, rc);
        cdspNote("err: ", "open modem:cdsp failed");
        return;
    }
    native_cdsp_stats[4] = (int32_t)(gCdspImage.size >> 10);
    native_cdsp_stats[0] = 2;
    IOLog("[YUDI-CDSP] mdt fw_kb=%d reloc=%d segs=%u min=0x%llx max=0x%llx span=0x%llx\n",
          native_cdsp_stats[4], gCdspImage.mdt.relocatable, gCdspImage.mdt.count,
          (unsigned long long)gCdspImage.mdt.min_address,
          (unsigned long long)gCdspImage.mdt.max_address,
          (unsigned long long)qcom_mdt_span(&gCdspImage.mdt));

    cdspServiceSmp2p();
    if (gCdspSlave != 0u) {
        (void)scm(QCOM_SCM_PAS_SHUTDOWN, qcom_scm_args(1, 0, 0, 0), kPasCdsp, 0, 0);
        gCdspSlave = 0;
    }

    rc = cdspAllocItem(kCdspItemOut, QCOM_SMP2P_ITEM_BYTES);
    volatile uint8_t *outItem = !rc ? cdspItem(kCdspItemOut, nullptr) : nullptr;
    if (rc || !outItem) {
        release(gCdspImage);
        cdspFail(3, rc ? rc : -2);
        cdspNote("err: ", "alloc smp2p-cdsp out 432 failed");
        return;
    }
    qcom_smp2p_init_out(&gCdspP2p, reinterpret_cast<volatile uint32_t *>(outItem), 0, kCdspRemotePid);
    gCdspStopEntry = qcom_smp2p_add_entry(&gCdspP2p, "master-kernel");
    gCdspSleepEntry = qcom_smp2p_add_entry(&gCdspP2p, "sleepstate");
    if (gCdspSleepEntry >= 0) (void)qcom_smp2p_update(&gCdspP2p, gCdspSleepEntry, 1u, 0u);
    wr(gIpcc, QCOM_IPCC_RECV_ENABLE, qcom_ipcc_id(kCdspIpccClient, QCOM_IPCC_SIGNAL_SMP2P));
    wr(gIpcc, QCOM_IPCC_RECV_ENABLE, qcom_ipcc_id(kCdspIpccClient, QCOM_IPCC_SIGNAL_GLINK_QMP));
    cdspKickSmp2p();
    native_cdsp_stats[0] = 3;

    /* sm8350_cdsp_resource (.load_state = "cdsp"): AOSS QMP load_state MUST be turned ON
     * before PAS_INIT_IMAGE / PAS_AUTH_AND_RESET so AOP powers & clocks the NSP island! */
    const int qmpRc = cdspSetLoadState(true);
    rc = cdspVoteRails();
    if (rc) {
        IOLog("[YUDI-CDSP] rail vote warn rc=%d (continuing with ADSP shared cx/mx)\n", rc);
    }
    native_cdsp_stats[0] = 4;

    auto abortBoot = [&](int st, int err, const char *msg, bool pasShutdown) {
        if (pasShutdown) (void)scm(QCOM_SCM_PAS_SHUTDOWN, qcom_scm_args(1, 0, 0, 0), kPasCdsp, 0, 0);
        if (qmpRc == 0) (void)cdspSetLoadState(false);
        release(gCdspImage);
        cdspFail(st, err);
        if (msg) cdspNote("err: ", msg);
        gCdspBooted = false;
        __atomic_store_n(&gCdspStartReq, 0u, __ATOMIC_RELEASE);
    };

    const uint64_t metaBytes = qcom_mdt_metadata_size(&gCdspImage.mdt);
    gCdspImage.meta = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
        kernel_task, (IOOptionBits)kIODirectionInOut | (IOOptionBits)kIOMemoryPhysicallyContiguous,
        metaBytes, 0xfffffffffffff000ull);
    if (!gCdspImage.meta || gCdspImage.meta->prepare() != kIOReturnSuccess) {
        abortBoot(5, -12, "cdsp meta alloc failed", false);
        return;
    }
    uint8_t *metaVa = static_cast<uint8_t *>(gCdspImage.meta->getBytesNoCopy());
    if ((rc = qcom_mdt_metadata(&gCdspImage.mdt, fileRead, gCdspImage.file, metaVa, metaBytes))) {
        abortBoot(5, -5, "cdsp mdt metadata failed", false);
        return;
    }
    cleanToPoc(metaVa, metaBytes);
    const uint64_t metaPhys = gCdspImage.meta->getPhysicalSegment(0, nullptr, kIOMemoryMapperNone);
    const ScmResult srInit = scm(QCOM_SCM_PAS_INIT_IMAGE, qcom_scm_args(2, QCOM_SCM_VAL, QCOM_SCM_RW, 0),
                                 kPasCdsp, metaPhys, 0);
    if (!scmOk(srInit)) {
        IOLog("[YUDI-CDSP] PAS_INIT_IMAGE(18) failed x0=%lld x1=0x%llx\n",
              (long long)srInit.x0, (unsigned long long)srInit.x1);
        abortBoot(5, (int)(srInit.x0 ? srInit.x0 : (int64_t)srInit.x1), "PAS_INIT_IMAGE(18) failed", false);
        return;
    }
    const uint64_t cdspSpan = qcom_mdt_span(&gCdspImage.mdt);
    if (gCdspImage.mdt.relocatable) {
        const ScmResult srMem = scm(QCOM_SCM_PAS_MEM_SETUP, qcom_scm_args(3, 0, 0, 0),
                                    kPasCdsp, kCdspBase, cdspSpan);
        if (!scmOk(srMem)) {
            IOLog("[YUDI-CDSP] PAS_MEM_SETUP(18) failed x0=%lld x1=0x%llx\n",
                  (long long)srMem.x0, (unsigned long long)srMem.x1);
            abortBoot(5, (int)(srMem.x0 ? srMem.x0 : (int64_t)srMem.x1), "PAS_MEM_SETUP(18) failed", true);
            return;
        }
    }

    {
        constexpr size_t kBounceSize = 16384u;
        uint8_t *gCdspBounce = static_cast<uint8_t *>(IOMallocData(kBounceSize));
        if (!gCdspBounce) {
            abortBoot(5, -12, "alloc cdsp bounce failed", true);
            return;
        }
        const uint64_t pmask = static_cast<uint64_t>(PAGE_SIZE) - 1ull;
        rc = 0;
        for (unsigned i = 0; !rc && i < gCdspImage.mdt.count; ++i) {
            const QcomMdtSegment &s = gCdspImage.mdt.segment[i];
            uint64_t at = 0;
            if (!s.load) continue;
            if (qcom_mdt_place(&gCdspImage.mdt, i, kCdspBase, kCdspSize, &at)) { rc = -7; break; }
            for (uint64_t done = 0; !rc && done < s.memory_size;) {
                const size_t n = (s.memory_size - done < kBounceSize)
                    ? (size_t)(s.memory_size - done) : kBounceSize;
                const size_t file = (done < s.file_size)
                    ? ((s.file_size - done < n) ? (size_t)(s.file_size - done) : n) : 0u;
                const uint64_t phys = kCdspBase + at + done;
                const uint64_t page = phys & ~pmask;
                const size_t off = (size_t)(phys - page);
                const size_t span = (off + n + (size_t)pmask) & ~(size_t)pmask;
                if (file && sheng_fw_read(gCdspImage.file, s.file_offset + done, gCdspBounce, file)) { rc = -5; break; }
                if (file < n) bzero(gCdspBounce + file, n - file);
                Window slice = {};
                if (phys < kCdspBase || phys - kCdspBase > kCdspSize || n > kCdspSize - (phys - kCdspBase) ||
                    !mapWindow(slice, page, span, kIOMapWriteCombineCache)) { rc = -12; break; }
                cdspCopyToDevice(slice.va + off, gCdspBounce, n);
                __asm__ volatile("dsb sy" ::: "memory");
                unmap(slice);
                done += n;
            }
        }
        IOFreeData(gCdspBounce, kBounceSize);
    }
    if (rc) {
        abortBoot(5, rc, "loadSegments cdsp failed", true);
        return;
    }
    native_cdsp_stats[0] = 5;

    const uint64_t began = mach_absolute_time();
    const ScmResult sr = scm(QCOM_SCM_PAS_AUTH_AND_RESET, qcom_scm_args(1, 0, 0, 0), kPasCdsp, 0, 0);
    if (!scmOk(sr)) {
        IOLog("[YUDI-CDSP] PAS_AUTH_AND_RESET(18) failed x0=%lld x1=0x%llx\n",
              (long long)sr.x0, (unsigned long long)sr.x1);
        abortBoot(6, (int)(sr.x0 ? sr.x0 : (int64_t)sr.x1), "PAS_AUTH_AND_RESET(18) failed", false);
        return;
    }
    release(gCdspImage);
    native_cdsp_stats[0] = 6;
    IOLog("[YUDI-CDSP] PAS_AUTH_AND_RESET(18) OK! Waiting for slave-kernel SMP2P(94)...\n");

    uint64_t deadline = 0;
    clock_interval_to_deadline(5000, kMillisecondScale, &deadline);
    while (!(gCdspSlave & (kReady | kFatal)) && mach_absolute_time() < deadline) {
        (void)pollIpccRegs();
        cdspServiceSmp2p();
        IOSleep(5);
    }
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_absolute_time() - began, &ns);
    native_cdsp_stats[5] = (int32_t)(ns / 1000000ULL);
    if (!(gCdspSlave & kReady) || (gCdspSlave & kFatal)) {
        uint32_t t94a = 0, t94o = 0, t94s = 0;
        if (gSmemW.va) {
            const volatile uint32_t *h94 = reinterpret_cast<const volatile uint32_t *>(gSmemW.va + 0xd0u + 16u * 94u);
            t94a = h94[0]; t94o = h94[1]; t94s = h94[2];
        }
        IOLog("[YUDI-CDSP] slave-kernel wait failed: slave=0x%x in=%p db=%d ms=%d toc94=(%u,0x%x,0x%x)\n",
              gCdspSlave, gCdspP2p.in, native_cdsp_stats[2], native_cdsp_stats[5], t94a, t94o, t94s);
        cdspReadCrashReason();
        abortBoot(7, (gCdspSlave & kFatal) ? -5 : -60,
                  (gCdspSlave & kFatal) ? "cdsp fatal crash" : "cdsp smp2p ready timeout", true);
        return;
    }
    native_cdsp_stats[0] = 7;

    rc = cdspAllocItem(kItemGlinkDesc, 32);
    if (!rc) rc = cdspAllocItem(kItemGlinkTx, kGlinkFifo);
    uint32_t txSz = 0;
    volatile uint8_t *desc = cdspItem(kItemGlinkDesc, nullptr);
    volatile uint8_t *txf  = cdspItem(kItemGlinkTx, &txSz);
    if (rc || !desc || !txf) {
        cdspFail(8, rc ? rc : -2);
        cdspNote("err: ", "alloc cdsp glink items failed");
        return;
    }
    volatile uint32_t *d = reinterpret_cast<volatile uint32_t *>(desc);
    const QcomGlinkFifo tx = {&d[1], &d[0], txf, txSz};
    const QcomGlinkFifo rx = {&d[3], &d[2], nullptr, 0};
    qcom_glink_init(&gCdspGlink, tx, rx, cdspKickGlink, nullptr);

    if (cdspMapLowRam(gCdspDma, kCdspLowDmaPa, kCdspLowDmaSz) &&
        cdspMapLowRam(gCdspHeap, kCdspLowHeapPa, kCdspLowHeapSz) &&
        cdspSetupSmmu()) {
        qcom_flis_init(&gCdspFlis, cdspFlisReadCb, cdspVfsFreeCb, cdspFlisStatCb, nullptr, cdspFlisLogCb, nullptr);
        qcom_flis_set_sid_index(&gCdspFlis, kCdspSidCb1);
        gCdspDmaReady = true;
    } else {
        IOLog("[YUDI-CDSP] low-RAM or SMMU setup failed\n");
    }

    static const QcomGlinkClient kFrpcGlue = {cdspFrpcState, cdspFrpcRx};
    gCdspFrpcCh = qcom_glink_channel(&gCdspGlink, "fastrpcglink-apps-dsp", 256u, 4u,
                                     gCdspFrpcRxBuf, &kFrpcGlue, nullptr, 1);
    gCdspGlinkStarted = true;
    cdspServiceGlink();
    cdspNote("booted: ", "Hexagon v69 CDSP GLink up");
    IOLog("[YUDI-CDSP] Hexagon v69 CDSP READY in %d ms! slave=0x%x cb1=%d cb2=%d\n",
          native_cdsp_stats[5], gCdspSlave, gCdspCb1Bank, gCdspCb2Bank);
}

static void yudi_cdsp_tick() {
    if (!gCdspServiceStarted && native_adsp_stats[0] >= 12) {
        gCdspServiceStarted = true;
        if (!gCdspRpcLock) gCdspRpcLock = IOLockAlloc();
        if (!gCdspSmmuLock) gCdspSmmuLock = IOLockAlloc();
        yudi_cdsp_service_start();
        native_cdsp_stats[15] = 1;
    }
    if (!gCdspAutoChecked && native_adsp_stats[0] >= 12) {
        gCdspAutoChecked = true;
        PE_parse_boot_argn("cdsp", &gCdspAutoMode, sizeof(gCdspAutoMode));
        absolutetime_to_nanoseconds(mach_absolute_time(), &gCdspAutoBaseNs);
    }
    if (gCdspAutoMode >= 1u && !gCdspBooted && native_cdsp_stats[0] >= 0 &&
        !__atomic_load_n(&gCdspStartReq, __ATOMIC_ACQUIRE)) {
        uint64_t nowNs = 0;
        absolutetime_to_nanoseconds(mach_absolute_time(), &nowNs);
        if ((nowNs - gCdspAutoBaseNs) >= 35000000000ULL) {
            IOLog("[YUDI-CDSP] auto-start (cdsp=%u): launching Hexagon v69 CDSP NPU\n", gCdspAutoMode);
            __atomic_store_n(&gCdspStartReq, 1u, __ATOMIC_RELEASE);
        }
    }
    if (__atomic_load_n(&gCdspStartReq, __ATOMIC_ACQUIRE) && !gCdspBooted) {
        gCdspBooted = true;
        cdspBringUp();
    }
    if (gCdspBooted && native_cdsp_stats[0] >= 7) {
        cdspServiceSmp2p();
        cdspServiceGlink();
    }
}

static int cdspWaitSyncRpcLocked(uint32_t timeoutMs, int32_t *out_rv, uint32_t *out_us) {
    const uint64_t t0 = mach_absolute_time();
    __atomic_store_n(&gCdspSyncState, 1u, __ATOMIC_RELEASE);
    wake(kEvGlink);
    uint64_t deadline = 0;
    clock_interval_to_deadline(timeoutMs, kMillisecondScale, &deadline);
    while (__atomic_load_n(&gCdspSyncState, __ATOMIC_ACQUIRE) != 3u && mach_absolute_time() < deadline) {
        event_t ev = reinterpret_cast<event_t>(const_cast<uint32_t *>(&gCdspSyncState));
        assert_wait_timeout(ev, THREAD_UNINT, 5u, kMillisecondScale);
        if (__atomic_load_n(&gCdspSyncState, __ATOMIC_ACQUIRE) == 3u) {
            clear_wait(current_thread(), THREAD_AWAKENED);
            break;
        }
        thread_block(THREAD_CONTINUE_NULL);
    }
    const bool done = (__atomic_load_n(&gCdspSyncState, __ATOMIC_ACQUIRE) == 3u);
    const int32_t rv = gCdspSyncRv;
    __atomic_store_n(&gCdspSyncState, 0u, __ATOMIC_RELEASE);
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_absolute_time() - t0, &ns);
    const uint32_t us = (uint32_t)(ns / 1000ULL);
    if (out_us) *out_us = us;
    native_cdsp_stats[10] = native_cdsp_stats[10] + 1;
    native_cdsp_stats[11] = (int32_t)us;
    if (!done) return -60;
    if (out_rv) *out_rv = rv;
    return 0;
}

} // namespace

extern "C" int yudi_cdsp_launch(void) {
    if (native_adsp_stats[0] < 12) return -19;
    if (gCdspBooted) return 0;
    uint32_t expected = 0;
    if (!__atomic_compare_exchange_n(&gCdspStartReq, &expected, 1u, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return 0;
    wake(kEvGlink);
    return 0;
}

extern "C" int yudi_cdsp_rpc_open(const char *uri, uint32_t *out_handle, int32_t *out_dlerr, uint32_t *out_us) {
    if (!uri || !uri[0]) return -22;
    if (native_cdsp_stats[0] < 8 || !gCdspDmaReady || !gCdspFrpcCh || !gCdspFrpcCh->up || !gCdspRpcLock) return -19;

    IOLockLock(gCdspRpcLock);
    uint8_t *pageVa = gCdspDma.va + 0x1000u;
    const uint64_t pagePa = gCdspDma.pa + 0x1000ULL;
    const uint32_t seq = ++gCdspSyncSeq;
    uint32_t outOff = 0;
    int rc = qcom_fastrpc_build_remotectl_open_sid(pageVa, pagePa, kCdspSidCb1,
                                                   seq, 100, QCOM_FASTRPC_PD_ROOT,
                                                   uri, &outOff, &gCdspSyncMsg);
    if (rc != 0) {
        IOLockUnlock(gCdspRpcLock);
        return -22;
    }
    /* Keep user RPC worker tid (101..108) distinct from background reverse-RPC listener tid=100! */
    gCdspSyncMsg.tid = 101 + (int32_t)(seq & 7u);
    gCdspSyncExpectedCtx = gCdspSyncMsg.ctx;
    cleanToPoc(pageVa, QCOM_FASTRPC_PAGE_SIZE);

    int32_t rv = -1;
    rc = cdspWaitSyncRpcLocked(1500u, &rv, out_us);
    if (rc == 0) {
        cleanToPoc(pageVa, QCOM_FASTRPC_PAGE_SIZE);
        const uint32_t *o = reinterpret_cast<const uint32_t *>(pageVa + outOff);
        if (out_handle) *out_handle = o[0];
        if (out_dlerr) *out_dlerr = (int32_t)o[1];
        if (rv != 0) rc = rv;
    }
    IOLockUnlock(gCdspRpcLock);
    return rc;
}

static void cdspSyncTensorCache(uint64_t extIova) {
    if (!extIova || !gCdspSmmuLock) return;
    IOLockLock(gCdspSmmuLock);
    for (unsigned s = 0; s < YUDI_CDSP_MAX_TENSORS; ++s) {
        if (!gCdspTensors[s].used || !gCdspTensors[s].kva) continue;
        const uint64_t base = gCdspTensors[s].fullIova;
        const uint64_t end  = base + gCdspTensors[s].bytes;
        if (extIova >= base && extIova < end) {
            cleanToPoc(gCdspTensors[s].kva, gCdspTensors[s].bytes);
            break;
        }
    }
    IOLockUnlock(gCdspSmmuLock);
}

extern "C" int yudi_cdsp_rpc_invoke(uint32_t handle, uint32_t mid,
                                    const void *in_buf, uint32_t in_len, uint64_t ext_in_iova,
                                    void *out_buf, uint32_t out_len, uint64_t ext_out_iova,
                                    int32_t *out_rv, uint32_t *out_us) {
    if (native_cdsp_stats[0] < 8 || !gCdspDmaReady || !gCdspFrpcCh || !gCdspFrpcCh->up || !gCdspRpcLock) return -19;
    if ((!ext_in_iova && in_len > YUDI_CDSP_INLINE_MAX) || (!ext_out_iova && out_len > YUDI_CDSP_INLINE_MAX)) return -22;

    if (ext_in_iova) cdspSyncTensorCache(ext_in_iova);
    if (ext_out_iova && ext_out_iova != ext_in_iova) cdspSyncTensorCache(ext_out_iova);

    IOLockLock(gCdspRpcLock);
    uint8_t *pageVa = gCdspDma.va + 0x1000u;
    const uint64_t pagePa = gCdspDma.pa + 0x1000ULL;
    const uint32_t seq = ++gCdspSyncSeq;
    uint32_t inlineOutOff = 0;
    int rc = qcom_fastrpc_build_invoke_1in_1out_sid(
        pageVa, pagePa, kCdspSidCb1, seq, 100, QCOM_FASTRPC_PD_ROOT,
        handle, mid, in_buf, in_len, ext_in_iova, out_len, ext_out_iova, &inlineOutOff, &gCdspSyncMsg);
    if (rc != 0) {
        IOLockUnlock(gCdspRpcLock);
        return -22;
    }
    /* Keep user RPC worker tid (101..108) distinct from background reverse-RPC listener tid=100! */
    gCdspSyncMsg.tid = 101 + (int32_t)(seq & 7u);
    gCdspSyncExpectedCtx = gCdspSyncMsg.ctx;
    cleanToPoc(pageVa, QCOM_FASTRPC_PAGE_SIZE);

    int32_t rv = -1;
    rc = cdspWaitSyncRpcLocked(3000u, &rv, out_us);
    if (rc == 0) {
        if (out_rv) *out_rv = rv;
        if (out_buf && out_len > 0 && !ext_out_iova && inlineOutOff + out_len <= QCOM_FASTRPC_PAGE_SIZE) {
            cleanToPoc(pageVa, QCOM_FASTRPC_PAGE_SIZE);
            memcpy(out_buf, pageVa + inlineOutOff, out_len);
        }
    }
    IOLockUnlock(gCdspRpcLock);
    if (rc == 0 && ext_out_iova) cdspSyncTensorCache(ext_out_iova);
    return rc;
}

extern "C" int yudi_cdsp_ping(uint32_t *out_us, uint32_t *out_handle, int32_t *out_rv) {
    if (!gCdspBooted) {
        (void)yudi_cdsp_launch();
        for (unsigned w = 0; w < 200 && native_cdsp_stats[0] < 8; ++w) IOSleep(20);
    }
    uint32_t h = 0, us = 0;
    int32_t dlerr = 0;
    const int rc = yudi_cdsp_rpc_open("adsp_default_listener", &h, &dlerr, &us);
    if (out_us) *out_us = us;
    if (out_handle) *out_handle = h;
    if (out_rv) *out_rv = (rc == 0) ? dlerr : rc;
    native_cdsp_stats[14] = (int32_t)h;
    return rc;
}

extern "C" int yudi_cdsp_alloc_tensor(uint32_t reqBytes, uint32_t *outSlot,
                                      uint64_t *outFullIova, uint32_t *outAlignedBytes) {
    if (!reqBytes || reqBytes > kCdspTensorPoolSz || !outSlot || !outFullIova || !outAlignedBytes)
        return -22;
    if (!gCdspSmmuLock) return -19;

    const uint32_t sysMask = (uint32_t)PAGE_SIZE - 1u;
    const uint32_t alignedBytes = (reqBytes + sysMask) & ~sysMask;
    const uint32_t need4k = alignedBytes / 4096u;
    const uint32_t pgAlign = (uint32_t)(PAGE_SIZE / 4096u);

    IOLockLock(gCdspSmmuLock);
    if (gCdspCb2Bank < 21 && !cdspSetupSmmu()) {
        IOLockUnlock(gCdspSmmuLock);
        return -19;
    }

    int slot = -1;
    for (unsigned s = 0; s < YUDI_CDSP_MAX_TENSORS; ++s) {
        if (!gCdspTensors[s].used) { slot = (int)s; break; }
    }
    uint32_t startPg = 0xffffffffu;
    if (slot >= 0) {
        uint32_t run = 0;
        for (uint32_t p = 0; p < kCdspTensorPages; ++p) {
            const bool busy = (gCdspPageBitmap[p >> 3] & (1u << (p & 7u))) != 0u;
            if (!busy) {
                if (run == 0u && pgAlign > 1u && (p % pgAlign) != 0u) continue;
                if (++run == need4k) {
                    startPg = p + 1u - need4k;
                    break;
                }
            } else {
                run = 0;
            }
        }
    }
    if (slot < 0 || startPg == 0xffffffffu) {
        IOLockUnlock(gCdspSmmuLock);
        return -28;
    }

    const uint64_t pa = kCdspTensorPoolPa + (uint64_t)startPg * 4096ULL;
    IODeviceMemory *desc = IODeviceMemory::withRange(pa, alignedBytes);
    if (!desc) {
        IOLockUnlock(gCdspSmmuLock);
        return -12;
    }
    IOMemoryMap *kmap = desc->map(kIOMapAnywhere | kIOMapCopybackCache);
    if (!kmap || !kmap->getVirtualAddress()) {
        if (kmap) kmap->release();
        desc->release();
        IOLockUnlock(gCdspSmmuLock);
        return -12;
    }
    uint8_t *kva = reinterpret_cast<uint8_t *>(kmap->getVirtualAddress());
    bzero(kva, alignedBytes);
    cleanToPoc(kva, alignedBytes);

    for (uint32_t k = 0; k < need4k; ++k) {
        const uint32_t idx = startPg + k;
        gCdspPageBitmap[idx >> 3] |= (uint8_t)(1u << (idx & 7u));
    }

    const uint64_t fullIova = qcom_fastrpc_iova_sid((uint32_t)pa, kCdspSidCb2);
    gCdspTensors[slot].used      = true;
    gCdspTensors[slot].firstPage = startPg;
    gCdspTensors[slot].pageCount = need4k;
    gCdspTensors[slot].bytes     = alignedBytes;
    gCdspTensors[slot].pa        = pa;
    gCdspTensors[slot].fullIova  = fullIova;
    gCdspTensors[slot].desc      = desc;
    gCdspTensors[slot].kmap      = kmap;
    gCdspTensors[slot].kva       = kva;

    native_cdsp_stats[12] = native_cdsp_stats[12] + 1;
    native_cdsp_stats[13] = native_cdsp_stats[13] + (int32_t)need4k;
    IOLockUnlock(gCdspSmmuLock);

    *outSlot = (uint32_t)slot;
    *outFullIova = fullIova;
    *outAlignedBytes = alignedBytes;
    return 0;
}

extern "C" int yudi_cdsp_free_tensor(uint32_t slot) {
    if (slot >= YUDI_CDSP_MAX_TENSORS || !gCdspSmmuLock) return -22;
    IOLockLock(gCdspSmmuLock);
    if (!gCdspTensors[slot].used) {
        IOLockUnlock(gCdspSmmuLock);
        return -2;
    }
    const uint32_t startPg = gCdspTensors[slot].firstPage;
    const uint32_t cnt = gCdspTensors[slot].pageCount;
    IOMemoryDescriptor *desc = gCdspTensors[slot].desc;
    IOMemoryMap *kmap = gCdspTensors[slot].kmap;
    for (uint32_t k = 0; k < cnt; ++k) {
        const uint32_t idx = startPg + k;
        gCdspPageBitmap[idx >> 3] &= (uint8_t)~(1u << (idx & 7u));
    }
    gCdspTensors[slot] = {};
    native_cdsp_stats[12] = native_cdsp_stats[12] - 1;
    native_cdsp_stats[13] = native_cdsp_stats[13] - (int32_t)cnt;
    IOLockUnlock(gCdspSmmuLock);

    if (kmap) kmap->release();
    if (desc) desc->release();
    return 0;
}

extern "C" IOMemoryDescriptor *yudi_cdsp_tensor_memory(uint32_t slot) {
    if (slot >= YUDI_CDSP_MAX_TENSORS || !gCdspSmmuLock) return nullptr;
    IOLockLock(gCdspSmmuLock);
    IOMemoryDescriptor *d = gCdspTensors[slot].used ? gCdspTensors[slot].desc : nullptr;
    if (d) d->retain();
    IOLockUnlock(gCdspSmmuLock);
    return d;
}

extern "C" void yudi_cdsp_fill_info(YudiCdspInfo *info) {
    if (!info) return;
    bzero(info, sizeof(*info));
    info->abi_version     = YUDI_CDSP_ABI_VERSION;
    info->arch_version    = YUDI_CDSP_ARCH_HEXAGON;
    info->dsp_stage       = native_cdsp_stats[0];
    info->last_error      = native_cdsp_stats[1];
    info->slave_bits      = (uint32_t)native_cdsp_stats[3];
    info->fw_kb           = (uint32_t)native_cdsp_stats[4];
    info->ready_ms        = (uint32_t)native_cdsp_stats[5];
    info->glink_rx        = (uint32_t)native_cdsp_stats[6];
    info->glink_tx        = (uint32_t)native_cdsp_stats[7];
    info->frpc_stage      = native_cdsp_frpc[0];
    info->cb1_bypass_bank = native_cdsp_stats[8];
    info->cb2_stage1_bank = native_cdsp_stats[9];
    info->rpc_calls       = (uint32_t)native_cdsp_stats[10];
    info->listener_calls  = (uint32_t)native_cdsp_frpc[2];
    info->mapped_tensors  = (uint32_t)native_cdsp_stats[12];
    info->mapped_bytes    = (uint32_t)native_cdsp_stats[13] * 4096u;
    info->hvx_threads     = YUDI_CDSP_HVX_THREADS;
    info->hvx_vec_bytes   = YUDI_CDSP_HVX_VEC_BYTES;
    snprintf(info->status_text, sizeof(info->status_text), "%s", native_cdsp_text);
}

#endif /* YUDI_CDSP_H */
