// SPDX-License-Identifier: GPL-2.0-only
// Compile against the staged VtHost.cpp and QcomIris tests/vt-stub. Use
// tools/check.sh's vt_* objects, replacing vt_host.o with this translation
// unit and compiling vthost_host.cpp with -Dmain=upstream_host_main for its
// fake platform. No actual firmware, hardware or guest process is needed.
#include <cassert>
#include "VtHost.cpp"

namespace {
struct Guest {
    Session *session;
    uint8_t pixels[6] = {};
    bool failMap = true, refuse = false;
    unsigned requests = 0, returned = 0, delivered = 0, errors = 0;

    static bool send(void *context, const uint8_t *message, uint32_t size) {
        Guest &g = *static_cast<Guest *>(context);
        Session &s = *g.session;
        Header h;
        Param id;
        assert(header(message, size, h));
        if (h.type == cc("Dbuf")) {
            ++g.requests;
            // In tests/vt-stub the mapping's virtual address is the supplied
            // base. Zero simulates a mapping without a usable address.
            s.replySurface.base = g.failMap ? 0 : uintptr_t(g.pixels);
            s.replySurface.size = sizeof g.pixels;
            s.replySurface.format = cc("420v");
            s.replySurface.planes = 2;
            s.replySurface.plane[0] = {2, 2, 0, 2};
            s.replySurface.plane[1] = {1, 1, 4, 2};
            s.replyUuid[0] = 7;
            s.replyHasUuid = s.replyHasSurface = s.replied = true;
        } else if (h.type == cc("Dfub")) {
            assert(param(message, size, cc(",uu+"), id) && id.size == 16 && id.value[0] == 7);
            ++g.returned;
        } else {
            assert(h.type == cc("Demt"));
            int32_t error = 0, flags = 0;
            assert(paramS32(message, size, cc(",err"), error));
            assert(paramS32(message, size, cc(",inf"), flags));
            if (error) {
                assert(error == -12911 && (flags & 2));
                assert(!param(message, size, cc(",uui"), id));
                ++g.errors;
            } else {
                assert(!(flags & 2) && param(message, size, cc(",uui"), id));
                assert(id.size == 16 && id.value[0] == (s.direct ? 9 : 7));
                if (g.refuse) return false;
                ++g.delivered;
            }
        }
        return true;
    }
};
}

int main() {
    Session s{};
    Guest g{&s};
    Client client{&g, Guest::send, current_task(), 1, nullptr, nullptr, &s};
    s.client = &client;
    s.lock = IOLockAlloc();
    assert(s.lock);
    s.captureWidth = s.captureHeight = s.captureStride = 2;
    uint8_t frame[] = {1, 2, 3, 4, 5, 6};
    Mapped &slot = s.capture[0];
    slot.bytes = frame;
    slot.length = sizeof frame;
    assert(!emitFrame(&s, 0, 1, sizeof frame));
    assert(g.requests == 1 && g.returned == 1 && g.errors == 1 && !g.delivered);
    assert(vt_host_error_stage == 61 && vt_host_frames_dropped == 1);
    assert(!vt_host_frames_out && !s.statOut && !s.lastOutAt);

    // The same VPU slot can deliver the next picture after a failed map.
    g.failMap = false;
    assert(!emitFrame(&s, 0, 2, sizeof frame));
    assert(g.requests == 2 && g.returned == 1 && g.delivered == 1);
    assert(!memcmp(g.pixels, frame, sizeof frame));
    assert(vt_host_frames_out == 1 && s.statOut == 1 && s.lastOutAt);

    // Direct delivery consumes the existing slot without requesting a copy.
    s.direct = true;
    slot.uuid[0] = 9;
    assert(emitFrame(&s, 0, 3, sizeof frame));
    assert(g.requests == 2 && g.returned == 1 && g.delivered == 2);
    const uint64_t last = s.lastOutAt;
    g.refuse = true;
    assert(emitFrame(&s, 0, 4, sizeof frame));
    assert(vt_host_frames_out == 2 && s.statOut == 2 && s.lastOutAt == last);
    IOLockFree(s.lock);
}
