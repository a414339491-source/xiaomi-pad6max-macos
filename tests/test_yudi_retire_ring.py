"""Replay the generated oldest-job scan against the pinned fence lookup."""
from pathlib import Path
import os
import runpy
import subprocess
import tempfile
import unittest

PATCH = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/patch_unixnu_sm8475.py"))
MODEL = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <vector>
#include <algorithm>
#include <random>
enum NativeAdrenoRingFence {NativeAdrenoRingFenceComplete, NativeAdrenoRingFencePoisoned,
                            NativeAdrenoRingFenceArgument, Pending};
struct NativeAdrenoRing {
    unsigned id, done;
    bool bad=false;
    uint32_t lastSubmitted(){return UINT32_MAX;}
    NativeAdrenoRingFence observeFence(unsigned f,void*,int,void*) {
        trace=trace*31+id+f;
        return bad?NativeAdrenoRingFencePoisoned:f<=done?NativeAdrenoRingFenceComplete:Pending;
    }
    uint64_t trace=0;
};
struct Job {bool active,retiring;uint32_t fence;unsigned ring;};
struct Fixture {
    std::vector<Job> jobs_;
    NativeAdrenoRing a{0,0},b{1,0};
    NativeAdrenoRing *rings_[2]={&a,&b};
    unsigned ring_count_=2;
    bool on=true;
    bool preemption() const{return on && ring_count_>1;}
    static constexpr unsigned FenceMap=1;
    unsigned *fence_tag_=nullptr,fence_ring_[1]={};
    LOOKUP
    unsigned scan(bool fast){
        Job *oldest=nullptr;
        bool any_poisoned=false,visited_blocked=false,ring_blocked[2]={};
        for(auto &j:jobs_)if(j.active && j.retiring)ring_blocked[j.ring<2?j.ring:0]=true;
        if(fast){FAST_SCAN}else{BASE_SCAN}
        return any_poisoned?UINT32_MAX:(oldest?unsigned(oldest-jobs_.data()+1):0)+(visited_blocked?1000:0);
    }
};
"""
CASES = r"""
int main(){
    Fixture x;
    std::mt19937 gen(2027);
    for(unsigned t=0;t<10000;t++){
        x.jobs_.clear();x.on=t%3!=0;x.ring_count_=1+t%2;
        unsigned n=1+gen()%64,base=(t/2)%2?UINT32_MAX-n:0;
        x.a.done=base+gen()%(n+1);x.b.done=base+gen()%(n+1);
        x.a.bad=t%31==0;x.b.bad=t%23==0;
        for(unsigned i=1;i<=n;i++)
            x.jobs_.push_back({gen()%4!=0,gen()%16==0,base+i,unsigned(gen()%x.ring_count_)});
        std::shuffle(x.jobs_.begin(),x.jobs_.end(),gen);
        for(int replay=0;replay<2;replay++){
            if(replay)for(auto &j:x.jobs_)j.ring=0;
            x.a.trace=x.b.trace=0;
            auto expected=x.scan(false);
            auto a=x.a.trace,b=x.b.trace;
            x.a.trace=x.b.trace=0;
            assert(x.scan(true)==expected && x.a.trace==a && x.b.trace==b);
        }
    }
    x.on=true;x.ring_count_=2;x.jobs_={{true,false,1,2}};
    assert(x.scan(true)==UINT32_MAX);
    puts("20000 equivalent scans and invalid-index guard PASS");
}
"""


def model(before, after):
    def scan(text):
        i = text.index("        for(auto &job:jobs_) {", text.index("::beginRetireCompleted("))
        return text[i:text.index("        if(any_poisoned)", i)]
    i = before.index("NativeAdrenoRing *NativeAdrenoSubmit::ringOfFence")
    lookup = before[i:before.index("\n}", i)+2].replace("NativeAdrenoSubmit::", "")
    return MODEL.replace("LOOKUP", lookup).replace("BASE_SCAN", scan(before)).replace("FAST_SCAN", scan(after))


class RetireRing(unittest.TestCase):
    def test_selection(self):
        root = os.getenv("ADRENO740_DIR")
        if not root:
            self.skipTest("set ADRENO740_DIR to pinned driver")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "NativeAdrenoSubmit.cpp"
            p.write_bytes((Path(root) / p.name).read_bytes())
            PATCH["patch_display_watch"](p)
            before = p.read_text()
            PATCH["patch_retire_ring"](p)
            after = p.read_text()
            self.assertNotEqual(after, before)
            PATCH["patch_retire_ring"](p)
            self.assertEqual(p.read_text(), after)
            with self.assertRaises(RuntimeError):
                p.write_text(before + before)
                PATCH["patch_retire_ring"](p)
            exe = Path(tmp) / "scan"
            subprocess.run(["clang++", "-std=c++17", "-O2", "-Wall", "-Werror", "-x", "c++",
                            "-", "-o", exe], input=model(before, after)+CASES, text=True, check=True)
            subprocess.run([exe], check=True)


if __name__ == "__main__":
    unittest.main()
