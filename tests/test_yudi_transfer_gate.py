"""Compile the emitted transfer gate and compare the original enable predicate."""
from pathlib import Path
import subprocess
import tempfile
import unittest


def gate():
    path = Path(__file__).resolve().parents[1] / "scripts/build-yudi-legacy-display-27.py"
    text = path.read_text()
    return text[text.index("transfer_old = "):text.index("turnip_decl_old = ")]


class TransferGate(unittest.TestCase):
    def test_gate(self):
        def require(condition, label):
            self.assertTrue(condition, label)

        env = dict(require=require)
        code = gate()
        exec(code.split("if transfer_new not")[0], env)
        env["nld_txt"] = env["transfer_old"]
        for _ in range(2):
            exec(code, env)
            self.assertEqual(env["nld_txt"], env["transfer_new"])
        for text in ("", env["transfer_old"] * 2):
            env["nld_txt"] = text
            with self.assertRaises(AssertionError):
                exec(code, env)
        source = """
#include <cassert>
#include <cstdlib>
#include <cstring>
static int calls, value;
static bool PE_parse_boot_argn(const char *name,unsigned *p,unsigned bytes) {
    assert(!strcmp(name,"offline-legacy-transfer") && bytes==sizeof(*p));
    ++calls;
    if(value<0)return false;
    *p=value;
    return true;
}
static bool check(){
""" + env["transfer_new"] + """
    return enabled==1;
}
int main(int,char **argv){
    value=atoi(argv[1]);
    for(int i=0;i<10000;i++)assert(check()==(value<0 || value==1));
    assert(calls==1);
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "gate"
            subprocess.run(["clang++", "-std=c++17", "-O2", "-x", "c++", "-", "-o", exe],
                           input=source, text=True, check=True)
            for value in ("-1", "0", "1", "2", "42"):
                subprocess.run([exe, value], check=True)


if __name__ == "__main__":
    unittest.main()
