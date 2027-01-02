// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan+UBSan test for VtHost.cpp low-latency encoder properties and #820 dinv/einv async retirement.
#include <cassert>
#include <chrono>
#include <mutex>
#include <thread>
#include <vector>
#include "VtHost.cpp"

namespace {

struct RecordedMsg {
    uint32_t type = 0;
    uint32_t flags = 0;
    uint64_t request = 0;
    int32_t err = 0;
    uint32_t inf = 0;
    int64_t frm = -1;
    bool hasErr = false;
    bool hasInf = false;
    bool hasFrm = false;
};

struct TestGuest {
    std::mutex mu;
    std::vector<RecordedMsg> msgs;
    void *host = nullptr;
    bool autoAckDemt = true;
    bool autoAckEemt = false;
    uint8_t uuid[16] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16};

    static bool send(void *ctx, const uint8_t *bytes, uint32_t size) {
        TestGuest &g = *static_cast<TestGuest *>(ctx);
        Header h;
        assert(header(bytes, size, h));
        RecordedMsg m;
        m.type = h.type;
        m.flags = h.flags;
        m.request = h.request;
        m.hasErr = paramS32(bytes, size, cc(",err"), m.err);
        int32_t inf = 0;
        if (paramS32(bytes, size, cc(",inf"), inf)) { m.hasInf = true; m.inf = uint32_t(inf); }
        int64_t frm = 0;
        if (paramS64(bytes, size, cc(",frm"), frm)) { m.hasFrm = true; m.frm = frm; }
        bool shouldAck = false;
        uint32_t ackType = h.type;
        {
            std::lock_guard<std::mutex> lk(g.mu);
            g.msgs.push_back(m);
            shouldAck = ((g.autoAckDemt && h.type == cc("Demt")) || (g.autoAckEemt && h.type == cc("Eemt"))) &&
                        (h.flags & FlagHostRequest) && g.host != nullptr;
        }
        if (shouldAck) {
            uint64_t req = h.request;
            void *hostPtr = g.host;
            uint8_t u[16];
            memcpy(u, h.uuid, 16);
            std::thread([hostPtr, req, u, ackType]() {
                uint8_t ack[128];
                Writer w(ack, sizeof ack);
                w.header(ackType, FlagGuestReply, u, req);
                w.s32(cc(",err"), 0);
                vt_host_message(hostPtr, ack, w.size(), nullptr, 0);
            }).detach();
        }
        return true;
    }

    unsigned countType(uint32_t type, uint32_t flagMask = 0) {
        std::lock_guard<std::mutex> lk(mu);
        unsigned c = 0;
        for (const auto &m : msgs)
            if (m.type == type && (!flagMask || (m.flags & flagMask))) ++c;
        return c;
    }

    bool waitForType(uint32_t type, uint32_t flagMask, unsigned target, int timeoutMs) {
        auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeoutMs);
        while (std::chrono::steady_clock::now() < deadline) {
            if (countType(type, flagMask) >= target) return true;
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        }
        return countType(type, flagMask) >= target;
    }
};

void sendEsetInt(void *host, const uint8_t uuid[16], uint64_t req, const char *key, int64_t val, bool isBool = false) {
    Plist p;
    int kNode = p.string(key);
    int vNode = isBool ? p.boolean(val != 0) : p.integer(val);
    uint8_t buf[512];
    Writer w(buf, sizeof buf);
    w.header(cc("eset"), FlagRequest, uuid, req);
    w.plist(cc(",key"), p, kNode);
    w.plist(cc(",val"), p, vNode);
    assert(vt_host_message(host, buf, w.size(), nullptr, 0) == 0);
}

void sendSimple(void *host, uint32_t type, const uint8_t uuid[16], uint64_t req, int32_t codec = 0) {
    uint8_t buf[128];
    Writer w(buf, sizeof buf);
    w.header(type, FlagRequest, uuid, req);
    if (codec) w.s32(cc(",cod"), codec);
    assert(vt_host_message(host, buf, w.size(), nullptr, 0) == 0);
}

void testLowLatencyEset() {
    TestGuest g;
    void *host = vt_host_client_open(&g, TestGuest::send, current_task(), 1);
    assert(host);
    g.host = host;
    sendSimple(host, cc("+enc"), g.uuid, 1, int32_t(cc("avc1")));

    sendEsetInt(host, g.uuid, 2, "RealTime", 1, true);
    sendEsetInt(host, g.uuid, 3, "ConstantBitRate", 4000000, false);
    sendEsetInt(host, g.uuid, 4, "ExpectedFrameRate", 60, false);
    sendEsetInt(host, g.uuid, 5, "MaxKeyFrameIntervalDuration", 2, false);
    sendEsetInt(host, g.uuid, 6, "PrioritizeEncodingSpeedOverQuality", 1, true);
    sendEsetInt(host, g.uuid, 7, "MaximizePowerEfficiency", 0, true);
    sendEsetInt(host, g.uuid, 8, "AllowTemporalCompression", 1, true);

    Client *c = static_cast<Client *>(host);
    Session *s = findSession(c, g.uuid);
    assert(s && s->encoder);
    assert(encSet(s, PropRealTime) && s->encValue[PropRealTime] != 0);
    assert(encSet(s, PropConstantBitRate) && (s->encValue[PropConstantBitRate] >> 16) == 4000000);
    assert(encSet(s, PropExpectedFrameRate) && (s->encValue[PropExpectedFrameRate] >> 16) == 60);
    assert(encSet(s, PropMaxKeyFrameIntervalDuration) && (s->encValue[PropMaxKeyFrameIntervalDuration] >> 16) == 2);
    assert(encSet(s, PropSpeedOverQuality) && s->encValue[PropSpeedOverQuality] != 0);
    assert(encoderGop(s) == 119u);  // 2s * 60fps = period 120 -> HFI_PROP_MAX_GOP_FRAMES = 119

    // AllowTemporalCompression=false -> all-intra GOP=0
    sendEsetInt(host, g.uuid, 100, "AllowTemporalCompression", 0, true);
    assert(encoderGop(s) == 0u);
    sendEsetInt(host, g.uuid, 101, "AllowTemporalCompression", 1, true);
    assert(encoderGop(s) == 119u);

    // emul with 4-byte float (0x22) for ExpectedFrameRate = 30.0f (0x41f00000) + ProfileLevel H264_High_4_1
    {
        Plist d;
        const int keys[2] = {d.string("ExpectedFrameRate"), d.string("ProfileLevel")};
        const int vals[2] = {d.data(reinterpret_cast<const uint8_t *>("\x41\xf0\x00\x00"), 4), d.string("H264_High_4_1")};
        uint8_t pb[384];
        const uint32_t pn = d.write(d.dict(keys, vals, 2), pb, sizeof pb);
        assert(pn > 0);
        for (uint32_t i = 0; i + 5 <= pn; ++i)
            if (pb[i] == 0x44 && !memcmp(pb + i + 1, "\x41\xf0\x00\x00", 4)) { pb[i] = 0x22; break; }
        std::vector<uint8_t> msg(HeaderBytes, 0);
        put32(msg.data(), HeaderBytes); put32(msg.data() + 4, cc("vtpv"));
        put32(msg.data() + 8, cc("emul")); put32(msg.data() + 12, FlagRequest);
        memcpy(msg.data() + 16, g.uuid, 16); put64(msg.data() + 32, 102);
        const size_t at = msg.size();
        msg.resize(at + 16 + pn);
        put32(msg.data() + at, 16 + pn); put32(msg.data() + at + 4, cc("para"));
        put32(msg.data() + at + 8, cc(",pro")); put32(msg.data() + at + 12, cc("=pls"));
        memcpy(msg.data() + at + 16, pb, pn);
        assert(vt_host_message(host, msg.data(), uint32_t(msg.size()), nullptr, 0) == 0);
        assert((s->encValue[PropExpectedFrameRate] >> 16) == 30);
        assert(s->encProfile == 4 && s->encLevel == 12);
        assert(encoderGop(s) == 59u);
    }

    // esup advertises full EncoderProperties & ecop reads back ProfileLevel
    {
        sendSimple(host, cc("esup"), g.uuid, 103);
        assert(g.countType(cc("esup"), FlagReply) == 1);
        Plist pk;
        const int nk = pk.string("ProfileLevel");
        uint8_t buf[256];
        Writer w(buf, sizeof buf);
        w.header(cc("ecop"), FlagRequest, g.uuid, 104);
        w.plist(cc(",key"), pk, nk);
        assert(vt_host_message(host, buf, w.size(), nullptr, 0) == 0);
        assert(g.countType(cc("ecop"), FlagReply) == 1);
    }

    // P0-1 regression: extreme ExpectedFrameRate + MaxKeyFrameIntervalDuration must NOT trigger UBSan overflow or wrap to 0
    sendEsetInt(host, g.uuid, 105, "ExpectedFrameRate", 1000000, false);
    sendEsetInt(host, g.uuid, 106, "MaxKeyFrameIntervalDuration", 3600, false);
    assert(encoderGop(s) == 240u * 3600u - 1u);
    sendEsetInt(host, g.uuid, 107, "ExpectedFrameRate", 0, false);
    sendEsetInt(host, g.uuid, 108, "MaxKeyFrameIntervalDuration", 2, false);
    assert(encoderGop(s) == 59u);  // falls back to 30 fps, NOT 0 all-intra
    sendEsetInt(host, g.uuid, 109, "ExpectedFrameRate", 1LL << 32, false);
    assert(encoderGop(s) == 240u * 2u - 1u);

    // Verify einv retires queued frames + pending ecfr cleanly when worker is not running,
    // and waits for guest Eemt ACKs with zero vt_host_errors!
    g.autoAckDemt = false;
    s->frames[0] = {};
    s->frames[0].frame = 101;
    s->frames[1] = {};
    s->frames[1].frame = 102;
    s->frameTail = 0;
    s->frameHead = 2;
    s->finishWanted = true;
    s->finishRequest = 42;
    s->encFinishType = cc("ecfr");

    sendSimple(host, cc("einv"), g.uuid, 9);
    assert(g.countType(cc("Eemt"), FlagHostRequest) == 2);
    assert(g.countType(cc("ecfr"), FlagReply) == 1);
    assert(g.countType(cc("einv"), FlagReply) == 0);  // must wait for guest Eemt ACKs!
    assert(s->frameTail == s->frameHead);
    assert(!s->finishWanted);
    assert(vt_host_errors == 0);

    // ACK both Eemts -> einv FlagReply must fire strictly after the second ACK!
    std::vector<uint64_t> eemtReqs;
    {
        std::lock_guard<std::mutex> lk(g.mu);
        for (const auto &m : g.msgs)
            if (m.type == cc("Eemt") && (m.flags & FlagHostRequest)) eemtReqs.push_back(m.request);
    }
    assert(eemtReqs.size() == 2);
    for (size_t i = 0; i < eemtReqs.size(); ++i) {
        uint8_t ack[128];
        Writer w(ack, sizeof ack);
        w.header(cc("Eemt"), FlagGuestReply, g.uuid, eemtReqs[i]);
        w.s32(cc(",err"), 0);
        assert(vt_host_message(host, ack, w.size(), nullptr, 0) == 0);
        assert(g.countType(cc("einv"), FlagReply) == (i == 0 ? 0u : 1u));
    }
    assert(vt_host_errors == 0);

    sendSimple(host, cc("-enc"), g.uuid, 10);
    vt_host_client_close(host);
}

void testDinvWithAck() {
    TestGuest g;
    g.autoAckDemt = true;
    void *host = vt_host_client_open(&g, TestGuest::send, current_task(), 1);
    assert(host);
    g.host = host;
    sendSimple(host, cc("+dec"), g.uuid, 1, int32_t(cc("avc1")));

    Client *c = static_cast<Client *>(host);
    Session *s = findSession(c, g.uuid);
    assert(s);
    s->decodeOrder = true;
    s->workerRunning = true;
    s->stopping = false;
    // Populate 1 sync dfrm, 1 held async dfrm, and 1 already-answered outstanding async frame.
    s->syncReplies[0] = {10, 1001, 0, false};
    s->syncReplies[1] = {11, 1002, 0, true};
    s->syncReplyCount = 2;
    s->outstanding[0] = 10;
    s->outstanding[1] = 11;
    s->outstanding[2] = 12;
    s->outstandingCount = 3;
    s->pendingFrames = 3;
    s->finishWanted = true;
    s->finishRequest = 1003;

    thread_t worker = nullptr;
    assert(kernel_thread_start(workerMain, s, &worker) == KERN_SUCCESS);
    thread_deallocate(worker);

    auto t0 = std::chrono::steady_clock::now();
    sendSimple(host, cc("dinv"), g.uuid, 1004);
    auto dinvReturnMs = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - t0).count();
    // dinv must NEVER block vt_host_message / c->lock!
    assert(dinvReturnMs < 200);

    assert(g.waitForType(cc("dinv"), FlagReply, 1, 2000));
    // Verify exact retirement semantics:
    // - dfin answered
    // - sync dfrm (req 1001) -> err=-12903, inf=0
    // - async dfrm (req 1002) -> err=0, inf=1
    // - exactly 2 dropped Demts (frames 11 and 12; NO Demt for failed sync frame 10!)
    // - exactly 1 dinv FlagReply
    assert(g.countType(cc("dfin"), FlagReply) == 1);
    assert(g.countType(cc("dinv"), FlagReply) == 1);
    assert(g.countType(cc("Demt"), FlagHostRequest) == 2);
    {
        std::lock_guard<std::mutex> lk(g.mu);
        bool sawSync = false, sawAsync = false;
        unsigned demt11 = 0, demt12 = 0;
        for (const auto &m : g.msgs) {
            if (m.type == cc("dfrm") && (m.flags & FlagReply) && m.request == 1001) {
                assert(m.hasErr && m.err == -12903 && m.hasInf && m.inf == 0);
                sawSync = true;
            }
            if (m.type == cc("dfrm") && (m.flags & FlagReply) && m.request == 1002) {
                assert(m.hasErr && m.err == 0 && m.hasInf && m.inf == 1);
                sawAsync = true;
            }
            if (m.type == cc("Demt") && (m.flags & FlagHostRequest)) {
                assert(m.hasErr && m.err == 0 && m.hasInf && m.inf == 3);
                if (m.frm == 11) ++demt11;
                if (m.frm == 12) ++demt12;
                assert(m.frm != 10);
            }
        }
        assert(sawSync && sawAsync && demt11 == 1 && demt12 == 1);
    }

    sendSimple(host, cc("-dec"), g.uuid, 1005);
    vt_host_client_close(host);
}

void testDinvUnresponsiveGuestDeadline() {
    TestGuest g;
    g.autoAckDemt = false;  // Guest never ACKs Demt -> 500ms safety deadline must fire!
    void *host = vt_host_client_open(&g, TestGuest::send, current_task(), 1);
    assert(host);
    g.host = host;
    sendSimple(host, cc("+dec"), g.uuid, 1, int32_t(cc("avc1")));

    Client *c = static_cast<Client *>(host);
    Session *s = findSession(c, g.uuid);
    assert(s);
    s->decodeOrder = true;
    s->workerRunning = true;
    s->stopping = false;
    s->outstanding[0] = 20;
    s->outstandingCount = 1;
    s->pendingFrames = 1;

    thread_t worker = nullptr;
    assert(kernel_thread_start(workerMain, s, &worker) == KERN_SUCCESS);
    thread_deallocate(worker);

    auto t0 = std::chrono::steady_clock::now();
    sendSimple(host, cc("dinv"), g.uuid, 2001);
    assert(g.waitForType(cc("dinv"), FlagReply, 1, 2000));
    auto elapsedMs = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - t0).count();
    assert(elapsedMs >= 400 && elapsedMs < 1500);
    assert(g.countType(cc("dinv"), FlagReply) == 1);

    sendSimple(host, cc("-dec"), g.uuid, 2002);
    assert(g.countType(cc("dinv"), FlagReply) == 1);  // zero double-reply
    vt_host_client_close(host);
}

void testDinvRaceWithDestroy() {
    TestGuest g;
    g.autoAckDemt = false;  // Guest never ACKs Demt, then -dec immediately races with dinv!
    void *host = vt_host_client_open(&g, TestGuest::send, current_task(), 1);
    assert(host);
    g.host = host;
    sendSimple(host, cc("+dec"), g.uuid, 1, int32_t(cc("avc1")));

    Client *c = static_cast<Client *>(host);
    Session *s = findSession(c, g.uuid);
    assert(s);
    s->decodeOrder = true;
    s->workerRunning = true;
    s->stopping = false;
    s->outstanding[0] = 30;
    s->outstandingCount = 1;
    s->pendingFrames = 1;

    thread_t worker = nullptr;
    assert(kernel_thread_start(workerMain, s, &worker) == KERN_SUCCESS);
    thread_deallocate(worker);

    auto t0 = std::chrono::steady_clock::now();
    sendSimple(host, cc("dinv"), g.uuid, 3001);
    sendSimple(host, cc("-dec"), g.uuid, 3002);
    auto elapsedMs = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - t0).count();
    // -dec sets destroying=true and wakes the 500ms wait immediately!
    assert(elapsedMs < 300);
    assert(g.countType(cc("dinv"), FlagReply) == 1);
    vt_host_client_close(host);
}

void testDinvNotRunningMultiFrameFastAck() {
    // Regression for P1-1: !workerRunning with 2 frames (held async + outstanding).
    // Guest fast-ACKs the FIRST Demt synchronously on a reply thread (c->listLock) before
    // dropOutstanding sends the second Demt. dinv FlagReply MUST NOT fire until BOTH Demts
    // and full session cleanup (idleClosed/resync/decodeOrder reset) have completed!
    struct FastAckGuest {
        std::mutex mu;
        std::vector<uint32_t> order;
        void *host = nullptr;
        unsigned demtSeen = 0;
        uint64_t secondDemtReq = 0;
        uint8_t uuid[16] = {9,8,7,6,5,4,3,2,1,0,1,2,3,4,5,6};

        static bool send(void *ctx, const uint8_t *bytes, uint32_t size) {
            FastAckGuest &g = *static_cast<FastAckGuest *>(ctx);
            Header h;
            assert(header(bytes, size, h));
            bool ackFirstSync = false;
            uint64_t req = h.request;
            {
                std::lock_guard<std::mutex> lk(g.mu);
                g.order.push_back(h.type);
                if (h.type == cc("Demt") && (h.flags & FlagHostRequest)) {
                    ++g.demtSeen;
                    if (g.demtSeen == 1) ackFirstSync = true;
                    else if (g.demtSeen == 2) g.secondDemtReq = req;
                }
            }
            if (ackFirstSync) {
                // Deliver FlagGuestReply for Demt #1 on a separate thread and join BEFORE returning,
                // guaranteeing sentDemtCount drops 1 -> 0 before dropOutstanding sends Demt #2!
                uint8_t u[16];
                memcpy(u, h.uuid, 16);
                void *hostPtr = g.host;
                std::thread t([hostPtr, req, u]() {
                    uint8_t ack[128];
                    Writer w(ack, sizeof ack);
                    w.header(cc("Demt"), FlagGuestReply, u, req);
                    w.s32(cc(",err"), 0);
                    vt_host_message(hostPtr, ack, w.size(), nullptr, 0);
                });
                t.join();
            }
            return true;
        }
    };

    FastAckGuest g;
    void *host = vt_host_client_open(&g, FastAckGuest::send, current_task(), 1);
    assert(host);
    g.host = host;
    sendSimple(host, cc("+dec"), g.uuid, 1, int32_t(cc("avc1")));

    Client *c = static_cast<Client *>(host);
    Session *s = findSession(c, g.uuid);
    assert(s);
    s->workerRunning = false;
    s->decodeOrder = true;
    s->idleClosed = true;
    s->resync = true;
    s->syncReplies[0] = {41, 4001, 0, true};
    s->syncReplyCount = 1;
    s->outstanding[0] = 41;
    s->outstanding[1] = 42;
    s->outstandingCount = 2;
    s->pendingFrames = 2;

    sendSimple(host, cc("dinv"), g.uuid, 4002);

    // After dinv returns: both Demts were sent, Demt #2 is still unACKed, so dinv MUST NOT have replied yet,
    // AND full session reset already cleared idleClosed / resync / decodeOrder!
    assert(g.demtSeen == 2);
    assert(g.secondDemtReq != 0);
    assert(!s->idleClosed && !s->resync && !s->decodeOrder);
    {
        std::lock_guard<std::mutex> lk(g.mu);
        for (uint32_t t : g.order) assert(t != cc("dinv"));
    }

    // Now ACK Demt #2 -> dinv FlagReply MUST fire cleanly after both Demts!
    uint8_t ack[128];
    Writer w(ack, sizeof ack);
    w.header(cc("Demt"), FlagGuestReply, g.uuid, g.secondDemtReq);
    w.s32(cc(",err"), 0);
    assert(vt_host_message(host, ack, w.size(), nullptr, 0) == 0);

    {
        std::lock_guard<std::mutex> lk(g.mu);
        unsigned dinvReplies = 0, demtsBeforeDinv = 0;
        for (uint32_t t : g.order) {
            if (t == cc("Demt") && dinvReplies == 0) ++demtsBeforeDinv;
            if (t == cc("dinv")) ++dinvReplies;
        }
        assert(dinvReplies == 1);
        assert(demtsBeforeDinv == 2);
    }

    sendSimple(host, cc("-dec"), g.uuid, 4003);
    vt_host_client_close(host);
}

void testEinvWorkerNonBlockingAndSurfaceRelease() {
    // Regression for P1-S5-1: active encoderWorkerMain + queued unfed frame (releaseAfterFeed=true)
    // + concurrent decode session on same Client *c. einv MUST NOT block c->lock, MUST NOT increment
    // vt_host_errors, and MUST fire einv FlagReply strictly after guest ACKs Eemt!
    TestGuest g;
    g.autoAckDemt = false;
    void *host = vt_host_client_open(&g, TestGuest::send, current_task(), 1);
    assert(host);
    g.host = host;
    sendSimple(host, cc("+enc"), g.uuid, 1, int32_t(cc("avc1")));

    Client *c = static_cast<Client *>(host);
    Session *s = findSession(c, g.uuid);
    assert(s && s->encoder);
    s->workerRunning = true;
    s->stopping = false;
    s->frames[0] = {};
    s->frames[0].frame = 501;
    s->frames[0].fed = false;
    s->frames[0].releaseAfterFeed = true;
    s->frames[0].view.id = 77;
    s->frameTail = 0;
    s->frameHead = 1;
    s->finishWanted = true;
    s->finishRequest = 5001;
    s->encFinishType = cc("efin");

    thread_t worker = nullptr;
    assert(kernel_thread_start(encoderWorkerMain, s, &worker) == KERN_SUCCESS);
    thread_deallocate(worker);

    auto t0 = std::chrono::steady_clock::now();
    sendSimple(host, cc("einv"), g.uuid, 5002);
    auto einvReturnMs = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - t0).count();
    assert(einvReturnMs < 200);

    // Concurrent session on same Client *c must NOT be blocked by einv waiting for Eemt ACK!
    const uint8_t decUuid[16] = {7,7,7,7,7,7,7,7,7,7,7,7,7,7,7,7};
    sendSimple(host, cc("+dec"), decUuid, 5003, int32_t(cc("avc1")));
    assert(g.countType(cc("+dec"), FlagReply) == 1);

    assert(g.waitForType(cc("Eemt"), FlagHostRequest, 1, 2000));
    assert(g.countType(cc("efin"), FlagReply) == 1);
    assert(g.countType(cc("einv"), FlagReply) == 0);  // still waiting for Eemt ACK!

    uint64_t eemtReq = 0;
    {
        std::lock_guard<std::mutex> lk(g.mu);
        for (const auto &m : g.msgs)
            if (m.type == cc("Eemt") && (m.flags & FlagHostRequest)) { eemtReq = m.request; break; }
    }
    assert(eemtReq != 0);
    uint8_t ack[128];
    Writer w(ack, sizeof ack);
    w.header(cc("Eemt"), FlagGuestReply, g.uuid, eemtReq);
    w.s32(cc(",err"), 0);
    assert(vt_host_message(host, ack, w.size(), nullptr, 0) == 0);

    assert(g.waitForType(cc("einv"), FlagReply, 1, 2000));
    assert(g.countType(cc("einv"), FlagReply) == 1);
    assert(vt_host_errors == 0);

    sendSimple(host, cc("-enc"), g.uuid, 5004);
    sendSimple(host, cc("-dec"), decUuid, 5005);
    vt_host_client_close(host);
}

void testAT1FailEncoderReleasesUnfedSurfacesAndBlocksNext() {
    // AT-1: failEncoder() must release unfed releaseAfterFeed surfaces under s->surfaceLock,
    // emit -12912 for queued frames, reject subsequent queueEncodeFrame with -12912,
    // and resetSessionState must clear encFailed.
    struct TrackingSurfaceClient : public IOUserClient {
        unsigned trapReleases = 0;
        IOReturn callExternalMethod(uint32_t selector, IOExternalMethodArguments *args) override {
            if (selector == SurfaceRelease && args->scalarInputCount == 1) ++trapReleases;
            return kIOReturnSuccess;
        }
    };

    TestGuest g;
    g.autoAckDemt = false;
    g.autoAckEemt = true;
    void *host = vt_host_client_open(&g, TestGuest::send, current_task(), 1);
    assert(host);
    g.host = host;
    sendSimple(host, cc("+enc"), g.uuid, 1, int32_t(cc("avc1")));

    Client *c = static_cast<Client *>(host);
    Session *s = findSession(c, g.uuid);
    assert(s && s->encoder);
    auto *surfClient = new TrackingSurfaceClient();
    s->surfaces = surfClient;
    s->workerRunning = true;
    s->frames[0] = {};
    s->frames[0].frame = 701;
    s->frames[0].fed = false;
    s->frames[0].releaseAfterFeed = true;
    s->frames[0].view.id = 91;
    s->frames[1] = {};
    s->frames[1].frame = 702;
    s->frames[1].fed = true;
    s->frames[1].releaseAfterFeed = true;
    s->frames[1].view.id = 92;
    s->frameTail = 0;
    s->frameHead = 2;

    IOLockLock(s->lock);
    failEncoder(s);
    IOLockUnlock(s->lock);

    assert(s->encFailed == true);
    assert(s->frameTail == s->frameHead);
    // Only the UNFED frame (701) must have had releaseSurface called (702 was already fed)
    assert(surfClient->trapReleases == 1);
    assert(g.countType(cc("Eemt"), FlagHostRequest) == 2);
    {
        std::lock_guard<std::mutex> lk(g.mu);
        unsigned err12912 = 0;
        for (const auto &m : g.msgs)
            if (m.type == cc("Eemt") && m.hasErr && m.err == -12912) ++err12912;
        assert(err12912 == 2);
    }

    // Subsequent queueEncodeFrame while encFailed must return -12912 immediately
    std::vector<uint8_t> msg(HeaderBytes, 0);
    put32(msg.data(), HeaderBytes); put32(msg.data() + 4, cc("vtpv"));
    put32(msg.data() + 8, cc("efrm")); put32(msg.data() + 12, FlagRequest);
    memcpy(msg.data() + 16, g.uuid, 16); put64(msg.data() + 32, 703);
    auto addPara = [&](uint32_t key, uint32_t type, const uint8_t *val, uint32_t n) {
        const size_t at = msg.size();
        msg.resize(at + 16 + n);
        put32(msg.data() + at, 16 + n); put32(msg.data() + at + 4, cc("para"));
        put32(msg.data() + at + 8, key); put32(msg.data() + at + 12, type);
        memcpy(msg.data() + at + 16, val, n);
    };
    uint8_t fb[8]; put64(fb, 703);
    uint8_t pts[24] = {}, fu[16] = {};
    addPara(cc(",frm"), cc("=s64"), fb, 8);
    addPara(cc(",pts"), cc("=dat"), pts, 24);
    addPara(cc(",uui"), cc("=uui"), fu, 16);
    uint32_t sid = 99;
    assert(queueEncodeFrame(s, msg.data(), uint32_t(msg.size()), &sid, 1) == -12912);

    // P1-1(b): feedFrame() must return false when encFailed even if outputStreaming == true
    s->outputStreaming = true;
    s->frames[0] = {};
    s->frames[0].frame = 704;
    s->frames[0].fed = false;
    s->frameTail = 0;
    s->frameHead = 1;
    IOLockLock(s->lock);
    assert(!feedFrame(s));
    IOLockUnlock(s->lock);
    s->outputStreaming = false;
    s->frameTail = s->frameHead = 0;

    // P1-1(a): queueEncodeFrame() under s->lock must reject with -12903 when stopping || invalidating (no orphaned frame)
    s->encFailed = false;
    s->invalidating = true;
    s->known[0] = {99, {0x1000, 4096, 99, cc("420v"), 2, {{64, 64, 0, 64}, {32, 32, 4096, 64}}}};
    s->knownCount = 1;
    assert(queueEncodeFrame(s, msg.data(), uint32_t(msg.size()), &sid, 1) == -12903);
    assert(s->frameTail == s->frameHead);
    s->invalidating = false;

    // P1-1(c): failEncoder() must break on s->stopping so encoderWorkerMain retires remaining frames via sendDroppedEncoded
    const unsigned eemtBeforeStop = g.countType(cc("Eemt"), FlagHostRequest);
    s->stopping = true;
    s->frames[0] = {};
    s->frames[0].frame = 705;
    s->frames[0].fed = false;
    s->frameTail = 0;
    s->frameHead = 1;
    IOLockLock(s->lock);
    failEncoder(s);
    IOLockUnlock(s->lock);
    assert(s->frameTail == 0 && s->frameHead == 1);
    assert(g.countType(cc("Eemt"), FlagHostRequest) == eemtBeforeStop);
    s->stopping = false;
    s->frameTail = s->frameHead = 0;

    // P1-2: answerEncodeFinish() timeout must release unfed releaseAfterFeed surfaces under s->surfaceLock
    const unsigned relBeforeFin = surfClient->trapReleases;
    s->encFailed = false;
    s->finishWanted = true;
    s->finishRequest = 706;
    s->encFinishType = cc("ecfr");
    s->finishDeadline = 0;  // already expired
    s->frames[0] = {};
    s->frames[0].frame = 707;
    s->frames[0].fed = false;
    s->frames[0].releaseAfterFeed = true;
    s->frames[0].view.id = 95;
    s->frameTail = 0;
    s->frameHead = 1;
    IOLockLock(s->lock);
    answerEncodeFinish(s);
    IOLockUnlock(s->lock);
    assert(surfClient->trapReleases == relBeforeFin + 1);
    assert(s->frameTail == s->frameHead);
    assert(!s->finishWanted);
    assert(g.countType(cc("ecfr"), FlagReply) == 1);

    // resetSessionState must clear encFailed
    s->encFailed = true;
    s->workerRunning = false;
    resetSessionState(s, true);
    assert(s->encFailed == false);

    sendSimple(host, cc("-enc"), g.uuid, 704);
    vt_host_client_close(host);
}

void testAT2LookupRefusedBaseSentinelAndPrepareFailure() {
    // AT-2:
    // 1) lookupRefused accepts both kIOReturnNotPermitted and kIOReturnBadArgument
    assert(lookupRefused(kIOReturnNotPermitted));
    assert(lookupRefused(kIOReturnBadArgument));
    assert(!lookupRefused(kIOReturnSuccess));
    assert(!lookupRefused(kIOReturnNoMemory));

    // 1b) processSurfaceClient excludes `exclude` (self-match) and skips `isInactive()` clients
    {
        IOUserClient *h1 = processSurfaceClient(4242, nullptr);
        assert(h1 != nullptr);
        assert(processSurfaceClient(4242, h1) == nullptr);
        h1->inactive = true;
        assert(processSurfaceClient(4242, nullptr) == nullptr);
        h1->inactive = false;
        IOUserClient *h2 = processSurfaceClient(4242, nullptr);
        assert(h2 == h1);
        h2->release();
        h1->release();
    }

    // 2) lookupSurface rejects view.base == ~0ULL and releases surface
    struct SentinelClient : public IOUserClient {
        unsigned releases = 0;
        IOReturn callExternalMethod(uint32_t selector, IOExternalMethodArguments *args) override {
            if (selector == SurfaceLookup && args->structureOutput && args->structureOutputSize >= LockResultBytes) {
                uint8_t *out = static_cast<uint8_t *>(args->structureOutput);
                memset(out, 0, LockResultBytes);
                uint64_t badBase = ~0ULL;
                uint32_t id = 55, fmt = cc("420v"), planes = 2;
                uint64_t sz = 4096;
                memcpy(out + 0x00, &badBase, 8);
                memcpy(out + 0x18, &id, 4);
                memcpy(out + 0x20, &sz, 8);
                memcpy(out + 0x48, &fmt, 4);
                memcpy(out + 0x58, &planes, 4);
                return kIOReturnSuccess;
            }
            if (selector == SurfaceRelease) ++releases;
            return kIOReturnSuccess;
        }
    };
    {
        auto *sc = new SentinelClient();
        SurfaceView v = {};
        IOReturn st = kIOReturnSuccess;
        const uint32_t errBefore = vt_host_errors;
        assert(!lookupSurface(sc, 55, v, nullptr, &st));
        assert(st == kIOReturnSuccess);
        assert(sc->releases == 1);
        assert(vt_host_errors == errBefore + 1);
        vt_host_errors = errBefore;
        sc->release();
    }

    // 3) IOMemoryDescriptor::prepare() failure in feedFrame() MUST NOT call complete()
    {
        TestGuest g;
        g.autoAckEemt = true;
        void *host = vt_host_client_open(&g, TestGuest::send, current_task(), 1);
        assert(host);
        g.host = host;
        sendSimple(host, cc("+enc"), g.uuid, 1, int32_t(cc("avc1")));
        Client *c = static_cast<Client *>(host);
        Session *s = findSession(c, g.uuid);
        assert(s && s->encoder);
        s->width = 64; s->height = 64;
        s->encStride = 64; s->encScanline = 64; s->encFullRange = 0;
        s->outputStreaming = true;
        uint8_t outBuf[64 * 64 * 3 / 2] = {};
        s->output[0].bytes = outBuf;
        s->output[0].length = sizeof outBuf;
        s->output[0].queued = false;
        uint8_t fakeSurf[64 * 64 * 3 / 2] = {};
        s->frames[0] = {};
        s->frames[0].frame = 801;
        s->frames[0].fed = false;
        s->frames[0].view.id = 88;
        s->frames[0].view.base = reinterpret_cast<uint64_t>(fakeSurf);
        s->frames[0].view.size = sizeof fakeSurf;
        s->frames[0].view.format = cc("420v");
        s->frames[0].view.planes = 2;
        s->frames[0].view.plane[0] = {64, 64, 0, 64};
        s->frames[0].view.plane[1] = {32, 32, 64 * 64, 64};
        s->frameTail = 0;
        s->frameHead = 1;

        const uint32_t errBefore = vt_host_errors;
        gFailNextPrepare = true;
        IOLockLock(s->lock);
        const bool didFeed = feedFrame(s);
        IOLockUnlock(s->lock);
        assert(didFeed);
        assert(!gFailNextPrepare);
        assert(!s->output[0].queued);
        assert(s->frameTail == s->frameHead);
        // Shadow IOMemoryDescriptor::complete() asserts prepareCount > 0 — reaching here proves complete() was NOT called!
        assert(g.countType(cc("Eemt"), FlagHostRequest) == 1);
        assert(vt_host_errors >= errBefore + 1);
        vt_host_errors = errBefore;

        s->outputStreaming = false;
        s->output[0].bytes = nullptr;
        s->output[0].length = 0;
        sendSimple(host, cc("-enc"), g.uuid, 2);
        vt_host_client_close(host);
    }
}

}  // namespace

int main() {
    vt_host_errors = 0;
    testLowLatencyEset();
    testDinvWithAck();
    testDinvUnresponsiveGuestDeadline();
    testDinvRaceWithDestroy();
    testDinvNotRunningMultiFrameFastAck();
    testEinvWorkerNonBlockingAndSurfaceRelease();
    testAT1FailEncoderReleasesUnfedSurfacesAndBlocksNext();
    testAT2LookupRefusedBaseSentinelAndPrepareFailure();
    assert(vt_host_errors == 0);
    return 0;
}
