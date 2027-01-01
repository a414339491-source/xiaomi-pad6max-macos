"""Replay the generated retirement scan with the pinned observeFence implementation."""
from pathlib import Path
import os
import runpy
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCH = runpy.run_path(str(ROOT / "scripts/patch_unixnu_sm8475.py"))
MODEL = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <vector>
#include <algorithm>
#include <random>
enum NativeAdrenoRingFence {NativeAdrenoRingFenceComplete,NativeAdrenoRingFenceTimeout,
                            NativeAdrenoRingFencePoisoned,NativeAdrenoRingFenceArgument};
struct NativeAdrenoRingClock {uint64_t (*now_us)(void*); void *cookie;bool (*idle)(void*);};
struct NativeAdrenoRing {
    bool attached_=true,poisoned_=false;
    uint32_t seqno_=UINT32_MAX,fence_[2]={},fence_bytes_=8;
    void poison(){poisoned_=true;}
    struct Cache {
        unsigned calls=0,fail=0,change=0,next=0;
        void *cookie=nullptr;
        bool acquire(void*,uint32_t *p,unsigned){
            ++calls;
            if(calls==change)p[1]=next;
            return calls==fail;
        }
    } cache_;
    OBSERVE
};
struct Job {bool active,retiring;uint32_t fence;unsigned ring;};
struct Fixture {
    std::vector<Job> jobs_;
    NativeAdrenoRing a,b;
    NativeAdrenoRing *rings_[2]={&a,&b};
    unsigned ring_count_=2;
    bool on=true;
    bool preemption() const{return on && ring_count_>1;}
    unsigned scan(bool fast){
        Job *oldest=nullptr;
        bool any_poisoned=false,visited_blocked=false;
        if(fast){FAST_SCAN}else{BASE_SCAN}
        return any_poisoned?UINT32_MAX:(oldest?unsigned(oldest-jobs_.data()+1):0)+(visited_blocked?1000:0);
    }
};
"""
CASES = r"""
int main(){
    std::mt19937 gen(2027);
    for(unsigned t=0;t<20000;t++){
        Fixture x;
        x.on=t%3!=0;x.ring_count_=1+t%2;
        unsigned n=1+gen()%64,base=(t/2)%2?UINT32_MAX-n:0;
        x.a.fence_[1]=base+gen()%(n+1);x.b.fence_[1]=base+gen()%(n+1);
        x.a.poisoned_=t%31==0;x.b.poisoned_=t%23==0;
        for(unsigned i=1;i<=n;i++)
            x.jobs_.push_back({gen()%4!=0,gen()%16==0,base+i,unsigned(gen()%x.ring_count_)});
        std::shuffle(x.jobs_.begin(),x.jobs_.end(),gen);
        auto old=x.scan(false);
        auto reads=x.a.cache_.calls+x.b.cache_.calls;
        x.a.cache_.calls=x.b.cache_.calls=0;
        assert(x.scan(true)==old);
        assert(x.a.cache_.calls+x.b.cache_.calls<=reads);
    }
    {
        Fixture x;
        x.a.fence_[1]=x.b.fence_[1]=3;
        x.jobs_={{true,false,1,0},{true,false,2,1},{true,true,3,0}};
        assert(x.scan(true)==1002); // A later retiring slot blocks ring zero.
        x.jobs_[1].retiring=true;
        assert(x.scan(true)==1000);
        x.a.fence_[1]=0;
        assert(x.scan(true)==0);
    }
    for(unsigned mode=0;mode<5;mode++){
        Fixture x;
        x.jobs_={{true,false,1,0},{true,false,2,0},{true,false,3,0}};
        x.a.seqno_=3;x.a.fence_[1]=3;
        if(mode==0)x.a.cache_.fail=2;
        if(mode==1){x.a.cache_.change=2;x.a.cache_.next=4;}
        if(mode==2){x.a.cache_.change=2;x.a.cache_.next=0;}
        if(mode==3){x.a.fence_[1]=0;x.a.cache_.change=2;x.a.cache_.next=2;}
        auto selected=x.scan(true);
        if(mode<3)assert(selected==UINT32_MAX);
        if(mode==3)assert(selected==2 && x.a.cache_.calls==3);
        if(mode==4){
            assert(selected==1 && x.a.cache_.calls==2);
            x.a.fence_[1]=0;assert(x.scan(true)==0);
        }
    }
    puts("20000 equivalent scans and five progress cases PASS");
}
"""


def model(before, after, ring):
    def scan(text):
        start = text.index("    if(!attached_ || poisoned_)", text.index("::beginRetireCompleted("))
        start = text.index("\n", start) + 1
        init = text[start:text.index("    bool visited_blocked", start)]
        i = text.index("        bool any_poisoned=false;", start)
        return init + text[i:text.index("        if(any_poisoned)", i)].replace("bool any_poisoned=false;", "any_poisoned=false;")
    i = ring.index("NativeAdrenoRingFence NativeAdrenoRing::observeFence(")
    observe = ring[i:ring.index("\n}", i)+2].replace("NativeAdrenoRing::", "")
    return MODEL.replace("OBSERVE", observe).replace("BASE_SCAN", scan(before)).replace("FAST_SCAN", scan(after))


class Progress(unittest.TestCase):
    def test_progress(self):
        root = os.getenv("ADRENO740_DIR")
        if not root:
            self.skipTest("set ADRENO740_DIR to the pinned driver")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "NativeAdrenoSubmit.cpp"
            p.write_bytes((Path(root) / p.name).read_bytes())
            PATCH["patch_display_watch"](p)
            PATCH["patch_retire_ring"](p)
            before = p.read_text()
            PATCH["patch_retire_progress"](p)
            progress = p.read_text()
            PATCH["patch_retire_blocked"](p)
            after = p.read_text()
            self.assertNotEqual(progress, after)
            self.assertNotEqual(before, after)
            PATCH["patch_retire_progress"](p)
            PATCH["patch_retire_blocked"](p)
            self.assertEqual(p.read_text(), after)
            ring = (Path(root) / "NativeAdrenoRing.cpp").read_text()
            exe = Path(tmp) / "scan"
            subprocess.run(["clang++", "-std=c++17", "-O2", "-Wall", "-Werror", "-x", "c++",
                            "-", "-o", exe], input=model(before, after, ring)+CASES, text=True, check=True)
            subprocess.run([exe], check=True)


if __name__ == "__main__":
    unittest.main()
