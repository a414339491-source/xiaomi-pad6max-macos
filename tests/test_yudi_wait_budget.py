"""Inject deterministic re-arm and probe delays into the generated sleep path."""
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

patch = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/patch_unixnu_sm8475.py"))["patch_wait_budget"]
MODEL = r"""
#include <algorithm>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <initializer_list>
uint64_t now,requested;
unsigned samples;
bool locked;
uint64_t readNow(void*){++samples;return now;}
struct {struct {uint64_t (*now_us)(void*);void *cookie;} clock;int wake_lock;} g{{readNow,nullptr},0};
unsigned native_adreno_fence_wake[8];
enum {NSEC_PER_USEC=1000,THREAD_UNINT=0,THREAD_TIMED_OUT=1};
void clock_interval_to_deadline(uint32_t n,int,uint64_t *d){*d=now+n;}
void IOLockLock(int){assert(!locked);locked=true;}
void IOLockUnlock(int){assert(locked);locked=false;}
int IOLockSleepDeadline(int,void*,uint64_t d,int){assert(locked);requested=d;return THREAD_TIMED_OUT;}
"""
QUERY = r"""
uint64_t NAME(uint64_t timeout_us,uint64_t delay,bool polled,bool armed,bool wake){
    now=delay;requested=0;samples=0;
    struct {bool armed;} self{armed};
    bool slept=false;
    uint64_t began=0,waited=polled?now:0;
    if(waited>=timeout_us)return 0;
    do {
        BODY
    }while(false);
    assert(!locked && slept==(requested!=0));
    return requested;
}
"""
MAIN = r"""
int main(){
    unsigned count=0;
    for(uint64_t budget:{0ULL,1ULL,100ULL,4294967295ULL,4294967395ULL})
    for(uint64_t delay:{0ULL,1ULL,50ULL,99ULL,100ULL,150ULL,4294967296ULL})
    for(bool polled:{true,false})for(bool armed:{true,false})for(bool wake:{true,false}){
        auto b=baseline(budget,delay,polled,armed,wake);
        auto c=candidate(budget,delay,polled,armed,wake);
        uint64_t expected=wake && armed && delay<budget?delay+std::min<uint64_t>(budget-delay,UINT32_MAX):0;
        assert(c==expected && c<=b);
        assert(samples==unsigned(wake && !polled && budget>0));
        if(polled || !wake || !armed || !delay)assert(c==b);
        ++count;
    }
    printf("BUDGET_PASS %u cases\n",count);
    for(uint64_t d:{0ULL,50ULL,99ULL,100ULL,150ULL}){
        auto b=baseline(100,d,false,true,true);
        auto c=candidate(100,d,false,true,true);
        printf("delay=%llu old=%llu new=%llu\n",(unsigned long long)d,(unsigned long long)b,(unsigned long long)c);
    }
}
"""


def model(before, after):
    def query(s,name):
        start = s.index("            if(wake) {",s.index("native_adreno_wait_outer[2]="))
        end = s.index("            if(!g.clock.idle",start)
        return QUERY.replace("NAME",name).replace("BODY",s[start:end])
    return MODEL+query(before,"baseline")+query(after,"candidate")+MAIN


class Budget(unittest.TestCase):
    def test_budget(self):
        if not os.getenv("ADRENO740_DIR"):
            self.skipTest("set ADRENO740_DIR")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"NativeAdrenoPublish.cpp"
            before = (Path(os.environ["ADRENO740_DIR"])/p.name).read_text()
            p.write_text(before)
            patch(p)
            after = p.read_text()
            self.assertNotEqual(before,after)
            patch(p)
            self.assertEqual(after,p.read_text())
            exe = Path(tmp)/"budget"
            subprocess.run(["clang++","-std=c++17","-O2","-x","c++","-","-o",str(exe)],
                           input=model(before,after),text=True,check=True)
            subprocess.run([exe],check=True)


if __name__ == "__main__":
    unittest.main()
