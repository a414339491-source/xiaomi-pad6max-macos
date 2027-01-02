"""Exercise the generated waiter list under a host mutex."""
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

patch = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/patch_unixnu_sm8475.py"))["patch_waiter_registration"]
MODEL = r"""
#include <cassert>
#include <cstdint>
#include <mutex>
#include <thread>
#include <vector>
#include <atomic>
WAITER
thread_local int locks=0,now=0,delay=0;
std::mutex mu;
std::atomic<bool> ready{false};
struct Submit {bool fencePending(uint32_t){return !ready.load();}} submit;
struct {std::mutex *wake_lock;FenceWaiter *waiters;Submit *submit;} g{&mu,nullptr,&submit};
void IOLockLock(std::mutex *m){m->lock();if(++locks==1)now+=delay;}
void IOLockUnlock(std::mutex *m){m->unlock();}
void IOLockWakeup(std::mutex *,FenceWaiter *w,bool){assert(!w->armed);}
WAKER
void validate(){
    FenceWaiter *prev=nullptr;
    unsigned count=0;
    for(auto *w=g.waiters;w;w=w->next){
        ++count;assert(w->prev==prev && count<=8);
        prev=w;
    }
}
"""
QUERY = r"""
void NAME(bool wake,int rounds,int mode){
    locks=now=0;delay=mode==3?150:0;
    int waited=0;
    FenceWaiter self{1,false,nullptr,nullptr};
    int iteration=0;
    REGISTER
        if(mode==3){assert(waited>=100);break;}
        if(mode==4){assert(!self.armed);break;}
        if(wake){
            if(mode==1){auto first=wakeReadyWaitersLocked();auto second=wakeReadyWaitersLocked();assert(first==1 && second==0);}
            std::lock_guard<std::mutex> hold(mu);
            validate();
            if(mode==1)assert(!self.armed);
            if(mode==0)assert(self.armed);
        }
        if(++iteration==rounds)break;
    }
    if(wake){
        IOLockLock(g.wake_lock);
        REMOVE
        validate();
        IOLockUnlock(g.wake_lock);
    }
    if(mode==0)assert(locks==(wake?rounds+EXTRA:0));
}
"""
MAIN = r"""
int main(){
    for(auto query:{baseline,candidate}){
        ready=false;
        for(int rounds:{1,2,8}){
            query(false,rounds,0);
            query(true,rounds,0);
            printf("rounds=%d locks=%d\n",rounds,locks);
        }
        ready=true;
        query(true,8,1);
        query(true,1,3);
        if(query==candidate)query(true,1,4);
        assert(!g.waiters);
        std::atomic<bool> stop{false};
        std::thread waker([&]{while(!stop){ready=!ready;wakeReadyWaitersLocked();std::this_thread::yield();}});
        std::vector<std::thread> threads;
        for(int i=0;i<8;i++)threads.emplace_back([&]{for(int j=0;j<1000;j++)query(true,1+j%4,2);});
        for(auto &t:threads)t.join();
        stop=true;waker.join();
        assert(!g.waiters);
    }
    puts("WAITER_PASS 8000 waits per version");
}
"""


def model(before, after):
    def query(text, name, extra):
        start = text.index("        bool slept=false;", text.index("FenceWaiter self")) + len("        bool slept=false;")
        register = text[start:text.index("            if(waited>=timeout_us", start)]
        register = register.replace("waited=g.clock.now_us(g.clock.cookie)-began;", "waited=now;if(mode==4){auto n=wakeReadyWaitersLocked();assert(n==1);}").replace("bool polled=false;", "")
        remove = text[text.index("            if(self.prev)", start):text.index("            if(slept)", start)]
        return QUERY.replace("NAME", name).replace("EXTRA", str(extra)).replace("REGISTER", register).replace("REMOVE", remove)
    waiter = next(line for line in before.splitlines() if line.startswith("struct FenceWaiter {"))
    start = before.index("static uint32_t wakeReadyWaitersLocked()")
    waker = before[start:before.index("\n}", start)+2]
    return MODEL.replace("WAITER", waiter).replace("WAKER", waker)+query(before,"baseline",2)+query(after,"candidate",1)+MAIN


class Waiter(unittest.TestCase):
    def test_waiter(self):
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
            exe = Path(tmp)/"waiter"
            subprocess.run(["clang++","-std=c++17","-O1","-pthread","-fsanitize=thread","-x","c++","-","-o",str(exe)],
                           input=model(before,after), text=True, check=True)
            subprocess.run([exe],check=True)


if __name__ == "__main__":
    unittest.main()
