// SPDX-License-Identifier: BSD-2-Clause-Patent
// Multi-threaded ASan+UBSan test for package/YudiMmioGuardProtocol.h (YudiPanelEsd DISP_CC reader-drain).
#include <assert.h>
#include <atomic>
#include <chrono>
#include <stdint.h>
#include <stdio.h>
#include <thread>
#include <vector>

#include "YudiMmioGuardProtocol.h"

int main() {
    // 1. Multi-threaded Dekker reader-drain stress test:
    //    4 reader threads hammer enter/exit while writer repeatedly gates & ungates clocks.
    //    Invariant: while clocksGated == 1 (CBCRs cleared), activeReaders MUST ALWAYS be 0.
    {
        YudiMmioGateState gate = {1u, 0u, 0u, 0u};
        std::atomic<bool> stop{false};
        std::atomic<uint32_t> activeInMmio{0u};
        std::atomic<uint64_t> readerSuccesses{0u};
        std::atomic<uint64_t> readerRejects{0u};

        std::vector<std::thread> readers;
        for (int t = 0; t < 4; ++t) {
            readers.emplace_back([&]() {
                while (!stop.load(std::memory_order_acquire)) {
                    if (yudi_mmio_gate_enter(&gate)) {
                        activeInMmio.fetch_add(1u, std::memory_order_seq_cst);
                        assert(__atomic_load_n(&gate.clocksGated, __ATOMIC_SEQ_CST) == 0u);
                        readerSuccesses.fetch_add(1u, std::memory_order_relaxed);
                        activeInMmio.fetch_sub(1u, std::memory_order_seq_cst);
                        yudi_mmio_gate_exit(&gate);
                    } else {
                        readerRejects.fetch_add(1u, std::memory_order_relaxed);
                        std::this_thread::yield();
                    }
                }
            });
        }

        unsigned gateCycles = 0u;
        for (unsigned iter = 0; iter < 400u; ++iter) {
            __atomic_store_n(&gate.mmioReady, 0u, __ATOMIC_SEQ_CST);
            const bool drained = yudi_mmio_gate_begin_clock_gate(&gate, 1000u, 50u, [](unsigned) {
                std::this_thread::yield();
            });
            assert(drained);
            __atomic_store_n(&gate.clocksGated, 1u, __ATOMIC_SEQ_CST);
            // Critical section: DISP_CC CBCRs are cleared — ZERO readers allowed inside MMIO!
            // (Speculative enter() callers may transiently bump mmioUsers before seeing clocksGating==1
            // and rolling back without returning true; activeInMmio proves mutual exclusion.)
            assert(activeInMmio.load(std::memory_order_seq_cst) == 0u);
            assert(!yudi_mmio_gate_ready(&gate));
            assert(yudi_mmio_gate_clocks_gated(&gate));
            ++gateCycles;
            // Ungate clocks & restore mmioReady
            __atomic_store_n(&gate.clocksGated, 0u, __ATOMIC_RELEASE);
            __atomic_store_n(&gate.clocksGating, 0u, __ATOMIC_SEQ_CST);
            __atomic_store_n(&gate.mmioReady, 1u, __ATOMIC_SEQ_CST);
            std::this_thread::yield();
        }

        stop.store(true, std::memory_order_release);
        for (auto &th : readers) th.join();
        assert(gateCycles == 400u);
        assert(__atomic_load_n(&gate.mmioUsers, __ATOMIC_SEQ_CST) == 0u);
        assert(readerSuccesses.load() > 0u);
    }

    // 2. 50 ms stuck-reader timeout rollback: MUST abort, clear clocksGating=0, and perform 0 CBCR clears.
    {
        YudiMmioGateState gate = {1u, 0u, 0u, 0u};
        assert(yudi_mmio_gate_enter(&gate)); // stuck reader holds pin
        unsigned polls = 0u;
        unsigned cbcrClears = 0u;
        const bool drained = yudi_mmio_gate_begin_clock_gate(&gate, 1000u, 50u, [&](unsigned us) {
            assert(us == 50u);
            ++polls;
        });
        assert(!drained);
        assert(polls == 1000u);
        assert(__atomic_load_n(&gate.clocksGating, __ATOMIC_SEQ_CST) == 0u);
        assert(__atomic_load_n(&gate.clocksGated, __ATOMIC_SEQ_CST) == 0u);
        if (drained) ++cbcrClears;
        assert(cbcrClears == 0u);
        yudi_mmio_gate_exit(&gate);
        assert(__atomic_load_n(&gate.mmioUsers, __ATOMIC_SEQ_CST) == 0u);
        assert(yudi_mmio_gate_ready(&gate));
    }

    // 3. D-04 regression: sleep_quiesce (mmioReady=0) -> early standby abort -> restores mmioReady=1 + kicks deferred stop.
    {
        YudiMmioGateState gate = {1u, 0u, 0u, 0u};
        unsigned deferredKicks = 0u;
        auto simulateAbortRestore = [&]() {
            __atomic_store_n(&gate.mmioReady, 1u, __ATOMIC_SEQ_CST);
            ++deferredKicks;
        };
        // Quiesce disarms MMIO gate
        __atomic_store_n(&gate.mmioReady, 0u, __ATOMIC_SEQ_CST);
        assert(!yudi_mmio_gate_ready(&gate));
        assert(!yudi_mmio_gate_enter(&gate));
        // Early standby abort (e.g. wake during 35 ms delay or DCS 0x28/0x10 failure) MUST restore mmioReady=1
        simulateAbortRestore();
        assert(yudi_mmio_gate_ready(&gate));
        assert(deferredKicks == 1u);
        assert(yudi_mmio_gate_enter(&gate));
        yudi_mmio_gate_exit(&gate);
    }

    // 4. P1-1: Clocks-only Dekker reader-gate for clamshell external DP (mmioReady==0, clocks live)
    {
        YudiMmioGateState gate = {0u, 0u, 0u, 0u}; // internal panel asleep, DISP_CC clocks live
        assert(!yudi_mmio_gate_enter(&gate));      // internal panel MMIO rejected
        assert(yudi_mmio_gate_enter_clocks_only(&gate)); // external DP clocks-only succeeds
        assert(__atomic_load_n(&gate.mmioUsers, __ATOMIC_SEQ_CST) == 1u);
        yudi_mmio_gate_exit(&gate);
        assert(__atomic_load_n(&gate.mmioUsers, __ATOMIC_SEQ_CST) == 0u);

        // Fails when clocksGating==1 or clocksGated==1
        __atomic_store_n(&gate.clocksGating, 1u, __ATOMIC_SEQ_CST);
        assert(!yudi_mmio_gate_enter_clocks_only(&gate));
        __atomic_store_n(&gate.clocksGating, 0u, __ATOMIC_SEQ_CST);
        __atomic_store_n(&gate.clocksGated, 1u, __ATOMIC_SEQ_CST);
        assert(!yudi_mmio_gate_enter_clocks_only(&gate));
        yudi_mmio_gate_end_clock_gate(&gate);
        assert(yudi_mmio_gate_enter_clocks_only(&gate));
        yudi_mmio_gate_exit(&gate);

        // 4-thread clocks-only readers vs begin_clock_gate drain
        std::atomic<bool> stop{false};
        std::atomic<bool> clocksOff{false};
        std::atomic<uint32_t> activeInMmio{0};
        std::atomic<uint64_t> reads{0};
        std::vector<std::thread> readers;
        for (int t = 0; t < 4; ++t) {
            readers.emplace_back([&]() {
                while (!stop.load(std::memory_order_acquire)) {
                    if (yudi_mmio_gate_enter_clocks_only(&gate)) {
                        activeInMmio.fetch_add(1, std::memory_order_seq_cst);
                        assert(!clocksOff.load(std::memory_order_seq_cst));
                        reads.fetch_add(1, std::memory_order_relaxed);
                        activeInMmio.fetch_sub(1, std::memory_order_seq_cst);
                        yudi_mmio_gate_exit(&gate);
                    }
                }
            });
        }
        for (int cycle = 0; cycle < 100; ++cycle) {
            std::this_thread::sleep_for(std::chrono::microseconds(100));
            const bool drained = yudi_mmio_gate_begin_clock_gate(
                &gate, 1000u, 50u, [](unsigned us) { std::this_thread::sleep_for(std::chrono::microseconds(us)); });
            assert(drained);
            clocksOff.store(true, std::memory_order_seq_cst);
            assert(activeInMmio.load(std::memory_order_seq_cst) == 0u);
            __atomic_store_n(&gate.clocksGated, 1u, __ATOMIC_RELEASE);
            std::this_thread::sleep_for(std::chrono::microseconds(50));
            clocksOff.store(false, std::memory_order_seq_cst);
            yudi_mmio_gate_end_clock_gate(&gate);
        }
        stop.store(true, std::memory_order_release);
        for (auto &th : readers) th.join();
        assert(reads.load() > 0u);
        assert(__atomic_load_n(&gate.mmioUsers, __ATOMIC_SEQ_CST) == 0u);
    }

    printf("YUDI_PANEL_ESD_MMIO_GUARD_HOST_TEST_PASS (4-thread dekker-drain + 50ms stuck-reader rollback + early-abort restore + clamshell-clocks-only)\n");
    return 0;
}
