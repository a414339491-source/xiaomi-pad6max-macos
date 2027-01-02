"""Compare actual waiter walks using the pending lookup fixture."""
from pathlib import Path
import os
import runpy
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCH = runpy.run_path(str(ROOT/"scripts/patch_unixnu_sm8475.py"))
MAIN = r"""
struct FenceWaiter {uint32_t fence;bool armed;FenceWaiter *next,*prev;};
struct {Fixture *submit;int wake_lock;FenceWaiter *waiters;} g;
bool locked;
void IOLockLock(int){assert(!locked);locked=true;}
void IOLockUnlock(int){assert(locked);locked=false;}
void IOLockWakeup(int,FenceWaiter *w,bool){assert(locked && !w->armed);}
WALKS
int main(){
    std::mt19937 rng(42);
    for(unsigned j=0;j<20000;j++){
        Fixture x;
        x.ring_count_=1+j%2;
        x.a.done=rng()%9;x.b.done=rng()%9;
        x.a.fail=j%19==0;x.b.bad=j%23==0;x.poisoned_=j%31==0;
        for(unsigned i=1;i<=8;i++)x.jobs_.push_back({rng()%3!=0,rng()%9==0,i,i%x.ring_count_});
        FenceWaiter a[16]{},b[16]{};
        for(int i=0;i<16;i++){
            a[i].armed=b[i].armed=rng()%4!=0;
            a[i].fence=b[i].fence=rng()%11;
            if(i){a[i-1].next=&a[i];b[i-1].next=&b[i];}
        }
        g.submit=&x;g.waiters=a;auto old=baseline();
        auto ar=x.a.reads,br=x.b.reads;
        x.a.reads=x.b.reads=0;g.waiters=b;auto current=candidate();
        assert(old==current && x.a.reads<=ar && x.b.reads<=br);
        for(int i=0;i<16;i++)assert(a[i].armed==b[i].armed);
    }
    for(unsigned n:{1u,2u,4u,8u,16u})for(unsigned mode=0;mode<5;mode++){
        Fixture x;x.jobs_={{true,false,1,0}};
        FenceWaiter a[16]{};
        auto reset=[&]{
            x.a.reads=0;x.a.done=mode==0?1:0;x.a.fail=mode==2;
            x.a.advance=mode==3;x.a.transient=mode==4;
            for(unsigned i=0;i<n;i++)a[i]={1,true,i+1<n?&a[i+1]:nullptr,nullptr};
        };
        g.submit=&x;g.waiters=a;reset();auto old=baseline(),reads=x.a.reads;
        reset();auto current=candidate();
        assert(old==current && reads==n);
        assert(x.a.reads==(mode==0?1:mode==3 && n>1?2:n));
        if(mode==0){
            printf("waiters=%u reads=%u -> %u\n",n,reads,x.a.reads);
            x.a.done=0;a[0].armed=true;
            auto next=candidate();assert(next==0 && a[0].armed);
        }
    }
    {
        Fixture x;x.jobs_={{true,false,1,0}};
        x.a.last=1;x.a.invalid=true;x.a.done=0;g.submit=&x;
        for(auto walk:{baseline,candidate}){
            FenceWaiter second{1,true,nullptr,nullptr},first{1,true,&second,nullptr};
            g.waiters=&first;x.a.reads=0;
            auto n=walk();
            assert(n==1 && !first.armed && second.armed && x.a.reads==2);
        }
    }
    puts("WAKE_COMPLETION_PASS 20000 walks");
}
"""


def model(before, after, pub, updated, fixture):
    def extract(s, name):
        a = s.index("NativeAdrenoSubmit::"+name+"(")
        return s[s.rindex("\n",0,a)+1:s.index("\n}",a)+2].replace("NativeAdrenoSubmit::","")
    def walk(s,name):
        a = s.index("static uint32_t wakeReadyWaitersLocked()")
        return s[a:s.index("\n}",a)+2].replace("wakeReadyWaitersLocked",name)
    body = "\n".join(extract(after,n) for n in ("find","hasAnyRetiring","pendingOnJob","pendingWithoutRetire","mappedRing","ringOfFence","retiringWithTarget","pendingForWake","fencePending"))
    body += extract(before,"fencePending").replace("fencePending","prior")
    fixture = fixture.replace("BODY",body).replace("bool bad=false","bool invalid=false,advance=false,transient=false;bool bad=false")
    fixture = fixture.replace("*p=done;return fail;", "*p=invalid && reads==1?last+1:(advance && reads>1?1:done);return fail || (transient && reads==1);")
    walks = walk(pub,"baseline").replace("fencePending","prior")+walk(updated,"candidate")
    return fixture+MAIN.replace("WALKS",walks)


class Wake(unittest.TestCase):
    def test_wake(self):
        if not os.getenv("ADRENO740_DIR"):
            self.skipTest("set ADRENO740_DIR")
        with tempfile.TemporaryDirectory() as tmp:
            s = Path(tmp)/"NativeAdrenoSubmit.cpp"
            p = Path(tmp)/"NativeAdrenoPublish.cpp"
            for f in (s,s.with_suffix(".h"),p):
                f.write_bytes((Path(os.environ["ADRENO740_DIR"])/f.name).read_bytes())
            PATCH["patch_pending_lookup"](s)
            PATCH["patch_missing_ring"](s)
            before,pub = s.read_text(),p.read_text()
            PATCH["patch_wake_completion"](s,p)
            after,updated = s.read_text(),p.read_text()
            PATCH["patch_wake_completion"](s,p)
            self.assertEqual((after,updated),(s.read_text(),p.read_text()))
            fixture = runpy.run_path(str(ROOT/"tests/test_yudi_pending_lookup.py"))["MODEL"]
            exe = Path(tmp)/"walk"
            subprocess.run(["clang++","-std=c++17","-O2","-x","c++","-","-o",str(exe)],
                           input=model(before,after,pub,updated,fixture),text=True,check=True)
            subprocess.run([exe],check=True)


if __name__ == "__main__":
    unittest.main()
