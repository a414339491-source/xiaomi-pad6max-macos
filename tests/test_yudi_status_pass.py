"""Replay the pinned fence pass, including both waiter probes."""
from pathlib import Path
import os
import runpy
import subprocess
import tempfile
import unittest

patch = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/patch_unixnu_sm8475.py"))["patch_final_status"]

MODEL = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstddef>
using IOReturn=int;
struct NativeAdrenoPreemptStats {unsigned triggers=0,completed=0;};
unsigned native_adreno_retire_unlocked[4],native_adreno_fence_wake[8];
bool locked;
struct State {
    int left,exit,ready,version=0,snapshot=0,probes=0,pubs=0,wakes=0,acquires=0;
    bool enabled,irqFlag=false;int irqAt=0;
};
State x;
struct Memory {
    int acquireDeviceWrites(int,int,int){assert(!locked);++x.acquires;return x.exit==3;}
} memory;
enum {NativeAdrenoPhaseComplete};
struct NativeAdrenoSubmit {
    struct Item {Memory *memory;int status,offset,bytes;};
    struct RetireBatch {unsigned acquire_count,inline_retired;bool more;Item acquires[1];};
    void checkDisplayWatchLockFree(){}
    void setDeferSubmitAcquire(bool){}
    NativeAdrenoPreemptStats preemptStats(){return {};}
    int beginRetireCompleted(RetireBatch *b){
        assert(locked);
        if(!x.left){++x.version;b->inline_retired=1;return x.exit==2;}
        b->acquire_count=1;b->acquires[0].memory=&memory;
        b->more=--x.left || x.exit==1 || x.exit==2;
        return 0;
    }
    int finishRetireCompleted(RetireBatch &b){
        assert(locked);++x.version;return b.acquires[0].status;
    }
} submit;
struct {
    bool published=true;
    NativeAdrenoSubmit *submit;
    bool wake_lock=true,lock=true,interrupts=true,wake_by_interrupt=true,retire_in_flight=false;
} g{true,&submit};
void IOLockLock(bool){assert(!locked);locked=true;}
void IOLockUnlock(bool){assert(locked);locked=false;}
void waitRetireIdleLocked(){assert(!g.retire_in_flight);}
void publishSharedStatus(){assert(locked);if(x.enabled){++x.pubs;x.snapshot=x.version;x.irqFlag=g.interrupts;}}
void IOLockWakeup(bool,bool*,bool){assert(locked && !g.retire_in_flight && (!x.enabled || x.snapshot==x.version));}
unsigned wakeReadyWaitersLocked(){
    assert(locked && (!x.enabled || x.snapshot==x.version));
    ++x.probes;if(x.probes==x.irqAt)g.interrupts=true;
    if(x.probes==x.ready){++x.wakes;return 1;}
    return 0;
}
"""
MAIN = r"""
int main(){
    unsigned cases=0;
    for(int n=0;n<=8;n++)for(int mode=0;mode<4;mode++)for(int ready=1;ready<=10;ready++)
    for(bool enabled:{false,true})for(bool periodic:{false,true})for(int irq=-1;irq<=n;irq++){
        State initial{n,mode,ready};initial.enabled=enabled;
        initial.irqAt=irq;g.interrupts=irq==-1;x=initial;baseline(periodic);auto old=x;
        g.interrupts=irq==-1;x=initial;candidate(periodic);
        assert(!locked && !g.retire_in_flight);
        assert(x.irqFlag==old.irqFlag && x.snapshot==old.snapshot && x.version==old.version);
        assert(x.acquires==n && old.acquires==n && x.probes==n+1 && old.probes==x.probes);
        assert(x.wakes==old.wakes && x.wakes==(ready<=n+1));
        assert(old.pubs==(enabled?n+1:0));
        assert(old.pubs-x.pubs==(enabled && n && (irq==-1 || (irq>0 && irq<n)) && (mode==0 || mode==3)));
        ++cases;
    }
    printf("STATUS_PASS %u traces\n",cases);
}
"""


def model(before, after):
    def extract(s, name):
        a = s.index("void fencePass(bool periodic)")
        return s[a:s.index("\n}", a)+2].replace("void fencePass(", "void "+name+"(")
    return "#include <initializer_list>\n"+MODEL+extract(before,"baseline")+extract(after,"candidate")+MAIN


class Status(unittest.TestCase):
    def test_final(self):
        if not os.getenv("ADRENO740_DIR"):
            self.skipTest("set ADRENO740_DIR")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"NativeAdrenoPublish.cpp"
            before = (Path(os.environ["ADRENO740_DIR"])/p.name).read_text()
            p.write_text(before)
            patch(p)
            after = p.read_text()
            self.assertNotEqual(before, after)
            patch(p)
            self.assertEqual(after, p.read_text())
            exe = Path(tmp)/"status"
            subprocess.run(["clang++","-std=c++17","-O2","-x","c++","-","-o",str(exe)],
                           input=model(before,after),text=True,check=True)
            subprocess.run([exe],check=True)


if __name__ == "__main__":
    unittest.main()
