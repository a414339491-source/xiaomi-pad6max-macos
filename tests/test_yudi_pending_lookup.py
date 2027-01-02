"""Differential check of the locked pending query against the pinned driver."""
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

PATCH = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/patch_unixnu_sm8475.py"))
MODEL = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <random>
#include <vector>
struct NativeAdrenoRing {
    uint32_t last=128,done=0,reads=0;
    bool bad=false,fail=false;
    bool poisoned() const{return bad;}
    uint32_t lastSubmitted() const{return last;}
    bool fenceValue(uint32_t *p){++reads;*p=done;return fail;}
};
struct Fixture {
    struct Job {bool active,retiring;uint32_t fence,ring;};
    std::vector<Job> jobs_;
    bool attached_=true,poisoned_=false;
    uint32_t fence_issued_=128,ring_count_=2;
    NativeAdrenoRing a,b;
    NativeAdrenoRing *rings_[2]={&a,&b};
    NativeAdrenoRing *ring(unsigned i){return rings_[i];}
    bool preemption() const{return ring_count_>1;}
    NativeAdrenoRing *ringOfFence(uint32_t f) const{return rings_[preemption()?(f&1):0];}
    mutable unsigned visits=0;
    BODY
};
"""
CASES = r"""
int main(){
    std::mt19937 g(42);
    for(unsigned i=0;i<50000;i++){
        Fixture x;
        x.ring_count_=1+i%2;x.attached_=i%23!=0;x.poisoned_=i%29==0;
        x.a.bad=i%11==0;x.b.fail=i%7==0;
        x.a.done=g()%130;x.b.done=g()%130;
        for(unsigned j=0,n=g()%129;j<n;j++)
            x.jobs_.push_back({g()%5!=0,g()%19==0,unsigned(g()%129),unsigned(g()%x.ring_count_)});
        uint32_t f=i%31?g()%150:UINT32_MAX;
        bool old=x.oldPending(f);
        auto a=x.a.reads,b=x.b.reads,v=x.visits;
        x.a.reads=x.b.reads=x.visits=0;
        assert(x.fencePending(f)==old && x.a.reads==a && x.b.reads==b && x.visits<=v);
        assert(x.oldRetiring(f)==x.hasRetiringFenceAtOrBefore(f));
    }
    puts("50000 pending queries PASS");
    for(unsigned n:{4,16,64,128})for(unsigned f:{1u,n,n+1}){
        Fixture x;
        for(unsigned j=1;j<=n;j++)x.jobs_.push_back({true,false,j,j%2});
        bool old=x.oldPending(f);unsigned visits=x.visits;x.visits=0;
        assert(x.fencePending(f)==old);
        assert(visits-x.visits==(f>n?n:f));
        printf("slots=%u fence=%u visits=%u -> %u\n",n,f,visits,x.visits);
    }
}
"""


def model(before, after):
    def function(text, name):
        start = text.rindex("\n", 0, text.index("NativeAdrenoSubmit::"+name+"("))+1
        return text[start:text.index("\n}", start)+2].replace("NativeAdrenoSubmit::", "")
    old = function(before, "hasRetiringFenceAtOrBefore")+function(before, "fencePending")
    body = function(before, "find")+old.replace("hasRetiringFenceAtOrBefore", "oldRetiring").replace("fencePending", "oldPending")
    for name in ("retiringWithTarget", "hasRetiringFenceAtOrBefore", "fencePending"):
        body += function(after, name)
    body = body.replace("jobs_) {", "jobs_) {++visits;").replace("jobs_)if(job.active", "jobs_)if((++visits,job.active)")
    return MODEL.replace("BODY", body)


class Pending(unittest.TestCase):
    def test_pending(self):
        root = os.getenv("ADRENO740_DIR")
        if not root:
            self.skipTest("set ADRENO740_DIR")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "NativeAdrenoSubmit.cpp"
            for f in (p, p.with_suffix(".h")):
                f.write_bytes((Path(root) / f.name).read_bytes())
            before = p.read_text()
            PATCH["patch_pending_lookup"](p)
            after = p.read_text()
            PATCH["patch_pending_lookup"](p)
            self.assertEqual(after, p.read_text())
            exe = Path(tmp) / "pending"
            subprocess.run(["clang++","-std=c++17","-Wall","-Werror","-O2","-x","c++","-","-o",str(exe)],
                           input=model(before, after)+CASES, text=True, check=True)
            subprocess.run([exe], check=True)


if __name__ == "__main__":
    unittest.main()
