"""Exercise the generated TurnipMetal branch with a deterministic completion race."""
import ast
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def hook(name="turnip_wrote_new"):
    builder = ROOT / "scripts/build-yudi-legacy-display-27.py"
    for node in ast.parse(builder.read_text()).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError("TurnipMetal display hook not found")


MODEL = r"""
#include <cassert>
#include <cstdint>
#include <cstring>
#include <cstdio>
using OSObject = int;
struct Slot { OSObject *surface; };
struct Snapshot { uint32_t fenceWaitUs; };
struct Timer {
    unsigned us=0;
    void cancelTimeout(){us=0;}
    void setTimeoutUS(unsigned n){us=n;}
};
struct Model {
    bool active=true, complete=false, armed=false, callback=false, race=false;
    bool gopFenceIrq=true, fenceWakeSource=true, fenceWatchArmed=false, traceGpuComplete=false;
    unsigned probes=0, arms=0, lastFenceWaitUs=0;
    uint64_t fenceSince=0, native_legacy_last_display_wait=0, native_legacy_direct[14]={};
    Timer timer, *fenceTimer=&timer;
    const void *fenceFor=nullptr;
    static constexpr unsigned kRequestSurfaces=0;
    uint64_t mach_absolute_time(){return 10000;}
    void absolutetime_to_nanoseconds(uint64_t t,uint64_t *out){*out=t;}
    void stat(int){}
    void note(int,int,const void *){}
    void disarmFenceWatch(){if(fenceWatchArmed)fenceWatchArmed=armed=false;}
    void irq(){complete=true; if(armed){armed=false;callback=true;}}
    void tick(bool fromIrq) {
        unsigned native_legacy_e1_stats[14]={};
        /*TIMEOUT*/
        }
    }
    bool check(const Slot *slot,const void *request, Snapshot *outE1) {
        auto yudi_turnip_active=[&]{return active;};
        auto yudi_turnip_arm_display_wake=[&]{++arms;armed=true;};
        auto yudi_turnip_surface_ready=[&](const void *surface){
            assert(surface);
            bool result=complete;
            if(++probes==1 && race)irq(); // after sampling false, before arming
            return result;
        };
        /*GENERATED*/
        return false;
    }
};
int main(){
    OSObject surface=1;
    Slot slot{&surface};
    OSObject *request=&surface;
    Snapshot out{};
    Model fast;
    fast.complete=true;
    assert(fast.check(&slot,nullptr,&out) && fast.probes==1 && !fast.arms);
    Model empty;
    assert(empty.check(nullptr,nullptr,&out) && !empty.probes);
    Model poll;
    poll.gopFenceIrq=false;
    assert(!poll.check(&slot,nullptr,&out) && poll.probes==1 && !poll.arms && poll.timer.us==200);
    Model pending;
    assert(!pending.check(&slot,nullptr,&out) && pending.armed && pending.timer.us==8000);
    pending.irq();
    assert(pending.callback && pending.check(&slot,nullptr,&out) && !pending.timer.us);
    Model timeout;
    assert(!timeout.check(&slot,nullptr,&out) && timeout.armed);
    timeout.complete=true;
    timeout.tick(false);
    assert(timeout.check(&slot,nullptr,&out));
    timeout.irq();
    assert(!timeout.callback && !timeout.armed);
    for(int done=0;done<=1;++done){
        Model next;
        assert(!next.check(&slot,nullptr,&out) && next.armed);
        next.complete=done;
        next.tick(true); // queued callback from a previous frame
        assert(!next.armed && !next.timer.us);
        assert(next.check(&slot,nullptr,&out)==bool(done));
        next.irq();
        assert(next.callback==!done);
    }
    Model gap;
    gap.race=true;
    const bool ready=gap.check(nullptr,&request,&out);
    printf("race ready=%d probes=%u callback=%d timeout_us=%u armed=%d\n",
           ready,gap.probes,gap.callback,gap.timer.us,gap.armed);
    return !(ready && gap.probes==2 && !gap.armed && !gap.timer.us && gap.traceGpuComplete);
}
"""


class DisplayWakeTest(unittest.TestCase):
    def test_irq_between_probe_and_arm(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "display.cpp"
            source.write_text(MODEL.replace("/*GENERATED*/", hook()).replace(
                "/*TIMEOUT*/", hook("turnip_timeout_new")))
            exe = source.with_suffix("")
            subprocess.run([os.environ.get("CXX", "clang++"), "-std=c++17",
                            "-Wno-pointer-bool-conversion", str(source), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    unittest.main()
