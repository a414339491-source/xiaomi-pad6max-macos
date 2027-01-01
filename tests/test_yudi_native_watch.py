"""Exercise pinned NativeAdreno's real one-shot watch with synthetic ring state."""
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCH = runpy.run_path(str(ROOT / "scripts/patch_unixnu_sm8475.py"))["patch_display_watch"]
HEADER = """
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <thread>
#ifdef FAST
#define KERNEL 1
#endif
extern "C" bool native_adreno_ring_done_lockfree(uint32_t[2],uint32_t*);
struct NativeAdrenoSubmit {
    unsigned ring_count_=2;
    bool hwRingDoneLockFree(uint32_t*,uint32_t*) const;
    void checkDisplayWatchLockFree();
};
"""
MODEL = """
static std::atomic<unsigned> calls{0},reads{0},r0{0},r1{0};
static bool valid=true;
static NativeAdrenoSubmit device;
bool NativeAdrenoSubmit::hwRingDoneLockFree(uint32_t *d,uint32_t*) const {
    d[0]=r0.load();d[1]=r1.load();return valid;
}
#ifndef NO_READER
extern "C" bool native_adreno_ring_done_lockfree(uint32_t *d,uint32_t *epoch) {
    ++reads;
    return device.hwRingDoneLockFree(d,epoch);
}
#endif
static void wake(void*){++calls;}
int main(){
    native_adreno_register_display_wake(wake,nullptr);
    uint32_t stale[2]={1,1};
    publishDisplayProgress(stale,1);
    r0=2;
    device.checkDisplayWatchLockFree(); // IRQ before arm, retirement still delayed
    native_adreno_arm_display_watch(2,0,2,true);
    printf("before retirement callbacks=%u probes=%u\\n",calls.load(),reads.load());
#if defined(BASE) || defined(NO_READER)
    assert(!calls && !reads);
    device.checkDisplayWatchLockFree();
    assert(calls==1);
#else
    assert(calls==1 && reads==1);
    device.checkDisplayWatchLockFree();
    assert(calls==1);
    native_adreno_arm_display_watch(1,0,1,true);
    assert(calls==2 && reads==1);
    native_adreno_arm_display_watch(0,0,2,false);
    assert(calls==2 && reads==1);
    native_adreno_disarm_display_watch();
    native_adreno_arm_display_watch(2,2,2,true);
    assert(calls==2 && reads==2);
    r1=2;device.checkDisplayWatchLockFree();
    assert(calls==3);
    valid=false;
    native_adreno_arm_display_watch(2,2,2,true);
    assert(calls==3 && reads==3);
    native_adreno_disarm_display_watch();
    valid=true;device.checkDisplayWatchLockFree();
    assert(calls==3);
    resetDisplayProgress();
    r0=1;
    native_adreno_arm_display_watch(UINT32_MAX,0,2,true);
    assert(calls==4);
    for(unsigned n=0;n<1000;++n){
        r0=1;
        std::thread irq([]{r0=2;device.checkDisplayWatchLockFree();});
        native_adreno_arm_display_watch(2,0,2,true);
        irq.join();
        assert(calls==n+5);
    }
    printf("1000 concurrent arms, one callback each\\n");
#endif
    native_adreno_register_display_wake(nullptr,nullptr);
}
"""


def model(text):
    watch = text[text.index("namespace {", text.index("M4.8 Component C")):
                 text.index("void NativeAdrenoSubmit::checkDisplayWatch(bool")]
    irq = text[text.index("void NativeAdrenoSubmit::checkDisplayWatchLockFree()"):
               text.index("IOReturn NativeAdrenoSubmit::poison()")]
    return HEADER + watch + irq + MODEL


class NativeWatch(unittest.TestCase):
    def test_arm(self):
        root = os.environ.get("ADRENO740_DIR")
        if not root:
            self.skipTest("set ADRENO740_DIR to the pinned Adreno740 source")
        src = (Path(root) / "NativeAdrenoSubmit.cpp").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "submit.cpp"
            file.write_text(src)
            PATCH(file)
            after = file.read_text()
            self.assertNotEqual(src, after)
            PATCH(file)
            self.assertEqual(after, file.read_text())
            file.write_text(src + src)
            with self.assertRaises(RuntimeError):
                PATCH(file)
            for name, text in (("BASE", src), ("NO_READER", after), ("FAST", after)):
                exe = Path(tmp) / name
                subprocess.run(["clang++", "-std=c++17", "-O2", "-D" + name,
                                "-x", "c++", "-", "-o", exe],
                               input=model(text), text=True, check=True)
                subprocess.run([exe], check=True, timeout=60)


if __name__ == "__main__":
    unittest.main()
