"""Replay the actual emitted timer code. All clock values are synthetic ticks."""
import ast
from pathlib import Path
import subprocess
import tempfile
import unittest


def fragment(path):
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "VSYNC_NEW":
            return ast.literal_eval(node.value)
    raise AssertionError("missing timer code")


MODEL = r"""
#include <cassert>
#include <cstdint>
struct Timer {
    uint64_t vsyncNext=1000,vsyncInterval=1000,measuredPeriod=1000;
    uint64_t vsyncPllAnchor=1000,vsyncPllMaxSlew=60;
    unsigned vsyncHz=120,div=1,calls=0,misses=0;
    bool gopVsyncPll=true,gopHwVblank=false;
    unsigned computeIdleDiv(uint64_t){return div;}
    uint64_t mach_continuous_time(){return 0;}
    void native_legacy_vsync_notify(Timer*,uint64_t,uint64_t,uint64_t){++calls;}
    void native_legacy_vsync_observed(int event,unsigned){misses+=event==3;}
    void tick(uint64_t now){
        /* TIMER */
    }
};
"""
CASES = r"""
int main(){
    for(unsigned lag=0;lag<=500;++lag){
        Timer t;
        t.tick(2000+lag);
        assert(t.calls==1 && t.misses==1);
        assert(t.vsyncNext==3000+(lag>60?lag-60:0));
    }
    Timer regular;
    regular.vsyncNext=1050;
    regular.tick(1100);
    assert(regular.vsyncNext==2025 && !regular.misses);
    Timer hw;
    hw.gopHwVblank=true;hw.tick(2050);
    assert(hw.vsyncNext==3025);
    Timer nominal;
    nominal.measuredPeriod=0;nominal.tick(2050);
    assert(nominal.vsyncNext==3025);
    Timer stale;
    stale.tick(18050);
    assert(stale.vsyncNext==19050);
    Timer idle;
    idle.div=4;idle.tick(5050);
    assert(idle.vsyncNext==9050);
}
"""


class Recovery(unittest.TestCase):
    def test_recovery(self):
        builder = Path(__file__).resolve().parents[1] / "scripts/build-yudi-legacy-display-27.py"
        source = MODEL.replace("/* TIMER */", fragment(builder)) + CASES
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "timer"
            subprocess.run(["clang++", "-std=c++17", "-Wall", "-Werror", "-x", "c++", "-", "-o", out],
                           input=source, text=True, check=True)
            subprocess.run([out], check=True)


if __name__ == "__main__":
    unittest.main()
