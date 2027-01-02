#!/usr/bin/env python3
"""Native macOS ARM64 (Apple Silicon) builder for TurnipMetal.bundle (Adreno 730v3 / A7XX, 16K-signed).

Replaces TurnipMetal's Linux x86_64 Docker cross-build (`tools/build`) so our rented M1 Pro
self-hosted runner compiles pinned Mesa (410402205e4a), LLVM 21.1.8 (12 bitcode/opt libs),
libAdrenoCompiler.dylib, TurnipMetal.bundle, and metal-{conformance,bench,rays} natively with
Xcode's Apple clang/ld/codesign, signing every Mach-O for 16 KiB pages and exporting trust.json.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import patch_turnipmetal_a730 as tm_patch  # noqa: E402

MESA_OPTIONS = (
    "gallium-drivers= vulkan-drivers=freedreno platforms= glx=disabled egl=disabled gbm=disabled "
    "opengl=false gles1=disabled gles2=disabled llvm=disabled shared-glapi=disabled xmlconfig=disabled "
    "shader-cache=disabled tools= build-tests=false video-codecs= vulkan-layers= libunwind=disabled "
    "lmsensors=disabled valgrind=disabled expat=disabled zstd=disabled display-info=disabled "
    "xlib-lease=disabled default_library=static"
).split()
MESA_LIBRARY = "src/freedreno/vulkan/libvulkan_freedreno.a"
MESA_TABLES = (
    "tu_entrypoints.cc",
    "vk_common_entrypoints.c",
    "vk_cmd_enqueue_entrypoints.c",
    "wsi_common_entrypoints.c",
)
GENERATION = "<A7XX>"
LLVM_LIBRARIES = (
    "BitReader", "ScalarOpts", "TransformUtils", "Analysis", "ProfileData", "Core",
    "Remarks", "BitstreamReader", "BinaryFormat", "TargetParser", "Support", "Demangle",
)
IOGPU_TBD = """--- !tapi-tbd
tbd-version:     4
targets:         [ arm64e-macos ]
install-name:    '/System/Library/PrivateFrameworks/IOGPU.framework/Versions/A/IOGPU'
exports:
  - targets:         [ arm64e-macos ]
    objc-classes:    [ IOGPUMetalDevice ]
...
"""
PRINCIPAL = "_OBJC_CLASS_$_TurnipMetalDevice"
DEPLOYMENT = "26.0"


def run(*args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def output_of(*args, **kwargs) -> str:
    return run(*args, stdout=subprocess.PIPE, text=True, **kwargs).stdout


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def mirror(sources: dict[Path, Path], target: Path) -> None:
    wanted = {target / name for name in sources}
    if target.exists():
        for stale in {p for p in target.rglob("*") if p.is_file() or p.is_symlink()} - wanted:
            stale.unlink()
    for name, src in sources.items():
        dst = target / name
        if not dst.is_file() or dst.read_bytes() != src.read_bytes():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            os.utime(dst)


def download_with_mirrors(url: str, expected_sha: str, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / url.rsplit("/", 1)[1]
    if out.is_file() and sha256_file(out) == expected_sha:
        return out
    out.unlink(missing_ok=True)
    candidates: list[str] = []
    gh_mirror = os.environ.get("GH_MIRROR", "").strip()
    if url.startswith("https://github.com/"):
        if gh_mirror:
            candidates.append(gh_mirror + url)
        candidates.extend([
            "https://gh-proxy.org/" + url,
            "https://ghfast.top/" + url,
            "https://hk.gh-proxy.com/" + url,
        ])
    candidates.append(url)
    last_err = None
    partial = out.with_name(out.name + ".partial")
    for cand in candidates:
        print(f"  GET {cand}", flush=True)
        try:
            partial.unlink(missing_ok=True)
            run("curl", "-fL", "--connect-timeout", "15", "--speed-time", "30", "--speed-limit", "30000", cand, "-o", partial)
            got = sha256_file(partial)
            if got != expected_sha:
                raise RuntimeError(f"SHA256 mismatch for {cand}: got {got}, expected {expected_sha}")
            partial.rename(out)
            return out
        except Exception as exc:
            last_err = exc
            partial.unlink(missing_ok=True)
    raise RuntimeError(f"All mirrors failed for {url}: {last_err}")


def fetch_mesa(turnip_dir: Path, store: Path, tree: Path) -> dict:
    pin = tomllib.loads((turnip_dir / "pins/mesa.lock.toml").read_text(encoding="utf-8"))["source"]
    commit = pin["commit"]
    series = turnip_dir / "mesa/series"
    patches = [series.parent / ln for ln in series.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
    stamp = tree.with_name(tree.name + ".series")
    wanted = commit + "".join(p.read_text(encoding="utf-8") for p in patches)
    if not stamp.is_file() or stamp.read_text(encoding="utf-8") != wanted:
        archive_tar = store.parent / f"mesa-{commit}.tar.gz"
        if not archive_tar.is_file():
            # Try shallow git fetch first, fall back to gitlab archive tarball.
            git_ok = False
            if (store / "HEAD").is_file() and subprocess.run(
                ["git", "-C", str(store), "cat-file", "-e", commit + "^{commit}"],
                stderr=subprocess.DEVNULL,
            ).returncode == 0:
                git_ok = True
            else:
                for attempt in range(3):
                    try:
                        if not store.is_dir():
                            run("git", "init", "-q", store)
                        run("git", "-C", store, "fetch", "--depth=1", pin["url"], commit)
                        git_ok = True
                        break
                    except Exception as exc:
                        print(f"WARN: Mesa git fetch attempt {attempt + 1} failed: {exc}", flush=True)
                        time.sleep(3)
            if not git_ok:
                tar_url = f"https://gitlab.freedesktop.org/mesa/mesa/-/archive/{commit}/mesa-{commit}.tar.gz"
                print(f"Falling back to Mesa tarball: {tar_url}", flush=True)
                partial = archive_tar.with_suffix(".partial")
                partial.unlink(missing_ok=True)
                run("curl", "-fL", "--connect-timeout", "20", "--speed-time", "30", "--speed-limit", "30000", tar_url, "-o", partial)
                partial.rename(archive_tar)

        with tempfile.TemporaryDirectory(dir=tree.parent) as td:
            fresh = Path(td)
            if archive_tar.is_file():
                run("tar", "-xzf", archive_tar, "--strip-components=1", "-C", fresh)
            else:
                with subprocess.Popen(["git", "-C", str(store), "archive", commit], stdout=subprocess.PIPE) as proc:
                    run("tar", "-x", "-C", fresh, stdin=proc.stdout)
                    if proc.wait() != 0:
                        raise RuntimeError(f"git archive failed for Mesa {commit}")
            for p in patches:
                run("patch", "--batch", "--forward", "--fuzz=0", "-s", "-p1", "-d", fresh, "-i", p)
            mirror({f.relative_to(fresh): f for f in fresh.rglob("*") if f.is_file()}, tree)
        stamp.write_text(wanted, encoding="utf-8")

    # Always sync TurnipMetal's A730-patched backend headers/sources into Mesa tree
    mirror(
        {
            Path("shader_abi.h"): turnip_dir / "shader_abi.h",
            Path("nir_commands.h"): turnip_dir / "nir_commands.h",
            Path("backend/gpu_abi.h"): turnip_dir / "gpu_abi.h",
            **{Path("backend", f.name): f for f in (turnip_dir / "backend").iterdir() if f.is_file()},
        },
        tree / "src/freedreno/vulkan/darwin",
    )
    return pin


class Symbols:
    def __init__(self, names: set[str]):
        self.by_function: dict[str, set[str]] = {}
        for name in names:
            m = re.match(r"_Z(\d+)(.*)", name)
            fn = m[2][: int(m[1])] if m else name
            self.by_function.setdefault(fn, set()).add(name)

    def has(self, function: str, variant: str | None) -> bool:
        start = f"_Z{len(function)}{function}"
        inst = f"{start}IL4chip{variant[2]}E" if variant else None
        return any(
            name.startswith(inst) if inst else name == function or not name.startswith(start + "I")
            for name in self.by_function.get(function, ())
        )


class MesaBuild:
    def __init__(
        self,
        tree: Path,
        directory: Path,
        options: list[str],
        nm_bin: str,
        ar_bin: str,
        meson_bin: str,
        toolchain_sig: str,
        cross: Path | None = None,
        native: Path | None = None,
        jobs: int = 8,
    ):
        self.tree = tree
        self.directory = directory
        self.nm = nm_bin
        self.ar = ar_bin
        self.prefix = "_"  # macOS Mach-O always prefixes C/C++ symbols with '_'
        stamp = directory / ".options"
        wanted = "\n".join([
            toolchain_sig,
            *MESA_OPTIONS,
            *options,
            cross.read_text(encoding="utf-8") if cross else "",
            native.read_text(encoding="utf-8") if native else "",
        ])
        if not stamp.is_file() or stamp.read_text(encoding="utf-8") != wanted:
            shutil.rmtree(directory, ignore_errors=True)
            cmd = [meson_bin, "setup", "--wrap-mode=nodownload", str(directory), str(tree)]
            if cross:
                cmd += ["--cross-file", str(cross)]
            if native:
                cmd += ["--native-file", str(native)]
            cmd += ["-D" + opt for opt in [*MESA_OPTIONS, *options]]
            run(*cmd)
            stamp.write_text(wanted, encoding="utf-8")
        run("ninja", "-C", directory, f"-j{jobs}", MESA_LIBRARY)
        self.commands = {}
        for entry in json.loads((directory / "compile_commands.json").read_text(encoding="utf-8")):
            self.commands.setdefault(Path(entry["file"]).name, entry)

    def symbols(self, *files: Path) -> set[str]:
        # Prefer llvm-nm (--defined-only --format=posix); Apple nm uses -U -P.
        if "llvm-nm" in Path(self.nm).name:
            cmd = [self.nm, "--defined-only", "--format=posix", *(str(f) for f in files)]
        else:
            cmd = [self.nm, "-U", "-P", *(str(f) for f in files)]
        text = output_of(*cmd, cwd=self.directory, stderr=subprocess.DEVNULL)
        out: set[str] = set()
        for line in text.splitlines():
            if not line or line.endswith(":"):
                continue
            tok = line.split()[0]
            if tok.startswith(self.prefix):
                tok = tok[len(self.prefix):]
            out.add(tok)
        return out

    def compile(self, source: Path, like: str, output: Path, *options: str) -> Path:
        cmd = shlex.split(self.commands[like]["command"])
        for opt, val in (("-o", str(output)), ("-MF", str(output.with_suffix(".d"))), ("-MQ", str(output)), ("-c", str(source))):
            if opt in cmd:
                cmd[cmd.index(opt) + 1] = val
        run(*cmd, *options, cwd=self.directory)
        return output

    def flags(self) -> str:
        cmd = shlex.split(self.commands["tu_shader.cc"]["command"])
        lines = []
        for a in cmd:
            if a.startswith("-I"):
                lines.append(f"-isystem{(self.directory / a[2:]).resolve()}\n")
            elif a.startswith("-D"):
                lines.append(f"{a}\n")
        return "".join(lines)

    def archive(self, target: Path, vulkan: bool) -> Path:
        shutil.rmtree(target.parent, ignore_errors=True)
        generated = target.parent / "generated"
        generated.mkdir(parents=True)
        objects = [
            Path(line.strip())
            for line in output_of("ninja", "-C", self.directory, "-t", "query", MESA_LIBRARY).splitlines()
            if line.strip().endswith(".o")
        ]
        tables = [o for o in objects if o.name.removesuffix(".o").endswith(MESA_TABLES)]
        rest = [self.directory / o for o in objects if o not in tables]
        defined = Symbols(self.symbols(*rest))
        made = []
        for table in MESA_TABLES:
            txt = (self.directory / self.commands[table]["file"]).read_text(encoding="utf-8")
            txt = re.sub(
                r"\.(\w+) = (\w+)(<A\dXX>)?,",
                lambda m: m[0] if defined.has(m[2], m[3]) else f".{m[1]} = NULL,",
                txt,
            )
            (generated / table).write_text(txt, encoding="utf-8")
            made.append(self.compile(generated / table, table, generated / (table + ".o")))
        if vulkan:
            made.append(self._vulkan(defined, generated / "vulkan.cc"))
        run(self.ar, "rcs", target, *rest, *made)
        return target

    def _vulkan(self, defined: Symbols, source: Path) -> Path:
        util_dir = str(self.tree / "src/vulkan/util")
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        from vk_entrypoints import get_entrypoints_from_xml  # type: ignore

        lines = ['#include "tu_common.h"', '#include "vk_common_entrypoints.h"', 'extern "C" {']
        for entry in get_entrypoints_from_xml([str(self.tree / "src/vulkan/registry/vk.xml")], False):
            if entry.alias or entry.guard or not (entry.is_device_entrypoint() or entry.is_physical_device_entrypoint()):
                continue
            names = [entry.name, *(alias.name for alias in entry.aliases)]
            for fn, variant in [
                (f"{prefix}_{name}", var)
                for prefix, var in (("tu", GENERATION), ("tu", ""), ("vk_common", ""))
                for name in names
            ]:
                if defined.has(fn, variant):
                    lines.append(
                        f"VKAPI_ATTR {entry.return_type} VKAPI_CALL vk{entry.name}({entry.decl_params()}) "
                        f"{{ return {fn}{variant}({entry.call_params()}); }}"
                    )
                    break
        source.write_text("\n".join([*lines, "}", ""]), encoding="utf-8")
        return self.compile(source, "tu_entrypoints.cc", source.with_suffix(".o"))


def write_meson_ini(path: Path, clang: str, clangxx: str, ar: str, sdk: str, arch_target: str, is_cross: bool) -> Path:
    flags = ["-target", arch_target, "-isysroot", sdk, "-fstack-protector-strong"]
    body = [
        "[binaries]",
        f"c = '{clang}'",
        f"cpp = '{clangxx}'",
        f"objc = '{clang}'",
        f"ar = '{ar}'",
        "pkg-config = '/usr/bin/false'",
    ]
    if is_cross:
        body += [
            "[host_machine]",
            "system = 'darwin'",
            "cpu_family = 'aarch64'",
            "cpu = 'arm64'",
            "endian = 'little'",
            "[properties]",
            "needs_exe_wrapper = true",
        ]
    body.append("[built-in options]")
    for k in ("c", "cpp", "objc"):
        body.append(f"{k}_args = {flags!r}")
        body.append(f"{k}_link_args = {flags!r}")
    path.write_text("\n".join(body) + "\n", encoding="utf-8")
    return path


def build_builtin_shaders(host: MesaBuild, host_lib: Path, out_dir: Path, clangxx: str, sdk: str) -> Path:
    prog = out_dir / "builtin-shaders"
    header = out_dir / "builtin_shaders.h"
    src = host.tree / "src/freedreno/vulkan/darwin/backend/builtin_shaders.cc"
    obj = host.compile(src, "tu_shader.cc", out_dir / "builtin-shaders.o", "-std=c++20")
    run(clangxx, "-isysroot", sdk, obj, host_lib, "-lz", "-lm", "-lpthread", "-o", prog)
    text = output_of(prog)
    if not header.is_file() or header.read_text(encoding="utf-8") != text:
        header.write_text(text, encoding="utf-8")
    return header


def unpack_llvm(turnip_dir: Path, inputs: Path, llvm_root: Path) -> tuple[dict, list[str]]:
    cfg = tomllib.loads((turnip_dir / "pins/metal-compiler.lock.toml").read_text(encoding="utf-8"))["llvm"]
    digests = []
    for name, expected_sha in cfg["sha256"].items():
        arc = download_with_mirrors(cfg["url"].format(name=name), expected_sha, inputs)
        tree = llvm_root / name
        stamp = llvm_root / (name + ".sha256")
        if not stamp.is_file() or stamp.read_text(encoding="utf-8") != expected_sha:
            shutil.rmtree(tree, ignore_errors=True)
            tree.mkdir(parents=True, exist_ok=True)
            run("tar", "-xJf", arc, "-C", tree, "--strip-components=1")
            stamp.write_text(expected_sha, encoding="utf-8")
        digests.append(expected_sha)
    return cfg, digests


def build_llvm_libs(
    llvm_root: Path,
    build_root: Path,
    digests: list[str],
    clang: str,
    clangxx: str,
    ar: str,
    ranlib: str,
    sdk: str,
    toolchain_sig: str,
    jobs: int,
) -> list[Path]:
    # 1. Build host arm64 llvm-tblgen from the exact same LLVM 21.1.8 source tree (~12s on M1 Pro)
    host_dir = build_root / "llvm-host-tblgen"
    tblgen = host_dir / "bin/llvm-tblgen"
    host_opts = dict(
        CMAKE_BUILD_TYPE="Release",
        CMAKE_OSX_SYSROOT=sdk,
        CMAKE_C_COMPILER=clang,
        CMAKE_CXX_COMPILER=clangxx,
        CMAKE_AR=ar,
        CMAKE_RANLIB=ranlib,
        LLVM_TARGETS_TO_BUILD="",
        LLVM_INCLUDE_TESTS="OFF",
        LLVM_INCLUDE_UTILS="OFF",
        LLVM_INCLUDE_EXAMPLES="OFF",
        LLVM_INCLUDE_BENCHMARKS="OFF",
        LLVM_INCLUDE_DOCS="OFF",
        LLVM_ENABLE_ZLIB="OFF",
        LLVM_ENABLE_ZSTD="OFF",
        LLVM_ENABLE_LIBXML2="OFF",
        LLVM_ENABLE_LIBEDIT="OFF",
        LLVM_ENABLE_LIBPFM="OFF",
        LLVM_ENABLE_ASSERTIONS="OFF",
        LLVM_ENABLE_CRASH_OVERRIDES="OFF",
        LLVM_ENABLE_BACKTRACES="OFF",
    )
    h_stamp = host_dir / ".options"
    h_wanted = "\n".join([toolchain_sig, *digests, *(f"{k}={v}" for k, v in host_opts.items())])
    if not h_stamp.is_file() or h_stamp.read_text(encoding="utf-8") != h_wanted or not tblgen.is_file():
        shutil.rmtree(host_dir, ignore_errors=True)
        host_dir.mkdir(parents=True, exist_ok=True)
        run("cmake", "-G", "Ninja", "-S", llvm_root / "llvm", "-B", host_dir, *(f"-D{k}={v}" for k, v in host_opts.items()))
        h_stamp.write_text(h_wanted, encoding="utf-8")
    run("ninja", "-C", host_dir, f"-j{jobs}", "llvm-tblgen")

    # 2. Build target arm64e static LLVM libraries (12 libs needed by libAdrenoCompiler.dylib)
    tgt_dir = build_root / "llvm-arm64e"
    target_flags = shlex.join(["-target", f"arm64e-apple-macos{DEPLOYMENT}", "-isysroot", sdk, "-fstack-protector-strong"])
    tgt_opts = dict(
        CMAKE_SYSTEM_NAME="Darwin",
        CMAKE_SYSTEM_PROCESSOR="arm64",
        CMAKE_OSX_ARCHITECTURES="arm64e",
        CMAKE_OSX_SYSROOT=sdk,
        CMAKE_BUILD_TYPE="MinSizeRel",
        CMAKE_C_COMPILER=clang,
        CMAKE_CXX_COMPILER=clangxx,
        CMAKE_ASM_COMPILER=clang,
        CMAKE_AR=ar,
        CMAKE_RANLIB=ranlib,
        CMAKE_C_FLAGS=target_flags,
        CMAKE_CXX_FLAGS=target_flags,
        CMAKE_TRY_COMPILE_TARGET_TYPE="STATIC_LIBRARY",
        LLVM_TABLEGEN=str(tblgen),
        LLVM_HOST_TRIPLE="arm64e-apple-darwin25",
        LLVM_TARGETS_TO_BUILD="",
        LLVM_BUILD_TOOLS="OFF",
        LLVM_INCLUDE_TESTS="OFF",
        LLVM_INCLUDE_UTILS="OFF",
        LLVM_INCLUDE_EXAMPLES="OFF",
        LLVM_INCLUDE_BENCHMARKS="OFF",
        LLVM_INCLUDE_DOCS="OFF",
        LLVM_ENABLE_ZLIB="OFF",
        LLVM_ENABLE_ZSTD="OFF",
        LLVM_ENABLE_LIBXML2="OFF",
        LLVM_ENABLE_LIBEDIT="OFF",
        LLVM_ENABLE_LIBPFM="OFF",
        LLVM_ENABLE_ASSERTIONS="OFF",
        LLVM_ENABLE_CRASH_OVERRIDES="OFF",
        LLVM_ENABLE_BACKTRACES="OFF",
    )
    t_stamp = tgt_dir / ".options"
    t_wanted = "\n".join([toolchain_sig, *digests, *(f"{k}={v}" for k, v in tgt_opts.items())])
    if not t_stamp.is_file() or t_stamp.read_text(encoding="utf-8") != t_wanted:
        shutil.rmtree(tgt_dir, ignore_errors=True)
        tgt_dir.mkdir(parents=True, exist_ok=True)
        run("cmake", "-G", "Ninja", "-S", llvm_root / "llvm", "-B", tgt_dir, *(f"-D{k}={v}" for k, v in tgt_opts.items()))
        t_stamp.write_text(t_wanted, encoding="utf-8")
    run("ninja", "-C", tgt_dir, f"-j{jobs}", *("LLVM" + n for n in LLVM_LIBRARIES))
    return [tgt_dir / f"lib/libLLVM{n}.a" for n in LLVM_LIBRARIES]


def codesign_and_cdhash(path: Path, pagesize: int, verify_target: Path | None = None) -> str:
    run("codesign", "--force", "--sign", "-", "--pagesize", str(pagesize), path)
    run("codesign", "--verify", "--strict", verify_target or path)
    out = subprocess.check_output(["codesign", "--display", "--verbose=4", str(verify_target or path)],
                                  stderr=subprocess.STDOUT, text=True)
    m = re.search(r"^CDHash=([0-9a-fA-F]+)$", out, re.M)
    if not m:
        raise RuntimeError(f"Failed to read CDHash from codesign for {path}:\n{out}")
    return m.group(1).lower()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--turnip-dir", type=Path, required=True)
    ap.add_argument("--cache-dir", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--pagesize", type=int, default=16384, choices=(4096, 16384))
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 8)
    ap.add_argument("--skip-programs", action="store_true")
    args = ap.parse_args()

    turnip_dir = args.turnip_dir.resolve()
    cache_dir = args.cache_dir.resolve()
    out_dir = args.output.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    # Always enforce A730 (<A7XX>, 0x07030002) patches before compiling!
    tm_patch.patch_turnipmetal(turnip_dir, "all")

    sdk = output_of("xcrun", "--sdk", "macosx", "--show-sdk-path").strip()
    sdk_ver = output_of("xcrun", "--sdk", "macosx", "--show-sdk-version").strip()
    clang = output_of("xcrun", "--sdk", "macosx", "--find", "clang").strip()
    clangxx = output_of("xcrun", "--sdk", "macosx", "--find", "clang++").strip()
    ld = output_of("xcrun", "--sdk", "macosx", "--find", "ld").strip()
    ar = output_of("xcrun", "--sdk", "macosx", "--find", "ar").strip()
    ranlib = output_of("xcrun", "--sdk", "macosx", "--find", "ranlib").strip()
    nm = shutil.which("llvm-nm") or output_of("xcrun", "--sdk", "macosx", "--find", "nm").strip()
    meson_bin = shutil.which("meson")
    if not meson_bin:
        raise SystemExit("meson not found in PATH")

    sdk_settings = Path(sdk) / "SDKSettings.json"
    sdk_digest = sha256_file(sdk_settings) if sdk_settings.is_file() else sdk_ver
    clang_ver = output_of(clang, "--version").splitlines()[0]
    clang_rt_path = Path(output_of(clang, "-print-resource-dir").strip()) / "lib/darwin/libclang_rt.osx.a"
    clang_rt_args = [str(clang_rt_path)] if clang_rt_path.is_file() else []
    toolchain_sig = f"macos-native-a730|{clang_ver}|{sdk_ver}|{sdk_digest}"
    print(f"Toolchain: {toolchain_sig}", flush=True)

    # ---- Stage 1: Mesa A730 (<A7XX>) host-compiler + arm64e compiler + arm64e driver ----
    backend_root = cache_dir / "backend"
    backend_root.mkdir(parents=True, exist_ok=True)
    mesa_tree = backend_root / "mesa"
    mesa_pin = fetch_mesa(turnip_dir, backend_root / "store", mesa_tree)

    native_ini = write_meson_ini(backend_root / "darwin-host.ini", clang, clangxx, ar, sdk, "arm64-apple-macos14.0", is_cross=False)
    cross_ini = write_meson_ini(backend_root / "darwin-arm64e.cross", clang, clangxx, ar, sdk, "arm64e-apple-macos14.0", is_cross=True)

    print("=== [1/4] Building host arm64 Mesa compiler + A730 builtin_shaders.h ===", flush=True)
    host_mesa = MesaBuild(
        mesa_tree, backend_root / "build-host-compiler",
        ["freedreno-kmds=wsl", "buildtype=debugoptimized"],
        nm, ar, meson_bin, toolchain_sig, native=native_ini, jobs=args.jobs,
    )
    host_lib = host_mesa.archive(backend_root / "host-compiler/libturnip.a", vulkan=False)
    builtin_h = build_builtin_shaders(host_mesa, host_lib, backend_root, clangxx, sdk)
    print(f"Generated A730 builtin_shaders.h ({builtin_h.stat().st_size} bytes)", flush=True)

    release_opts = ["buildtype=release", "b_ndebug=true"]
    print("=== [1b/4] Building arm64e Mesa compiler & driver (GENERATION=<A7XX>) ===", flush=True)
    comp_mesa = MesaBuild(
        mesa_tree, backend_root / "build-compiler",
        ["freedreno-kmds=wsl", *release_opts],
        nm, ar, meson_bin, toolchain_sig, cross=cross_ini, jobs=args.jobs,
    )
    comp_lib = comp_mesa.archive(backend_root / "compiler/libturnip.a", vulkan=False)
    comp_flags = comp_mesa.flags()
    (backend_root / "compiler/flags").write_text(comp_flags, encoding="utf-8")

    drv_mesa = MesaBuild(
        mesa_tree, backend_root / "build-driver",
        ["freedreno-kmds=darwin", f"turnip-builtin-shaders={builtin_h}", *release_opts],
        nm, ar, meson_bin, toolchain_sig, cross=cross_ini, jobs=args.jobs,
    )
    drv_lib = drv_mesa.archive(backend_root / "driver/libadreno.a", vulkan=True)
    print(f"Built libturnip.a ({comp_lib.stat().st_size} B) + libadreno.a ({drv_lib.stat().st_size} B)", flush=True)

    # ---- Stage 2: LLVM 21.1.8 + libMetalCompiler.dylib ----
    print("=== [2/4] Building LLVM 21.1.8 (12 libs) + libMetalCompiler.dylib ===", flush=True)
    comp_root = cache_dir / "compiler"
    comp_root.mkdir(parents=True, exist_ok=True)
    llvm_cfg, llvm_digests = unpack_llvm(turnip_dir, cache_dir / "inputs", comp_root / "llvm")
    llvm_libs = build_llvm_libs(
        comp_root / "llvm", comp_root, llvm_digests,
        clang, clangxx, ar, ranlib, sdk, toolchain_sig, args.jobs,
    )

    comp_objs_dir = comp_root / "objects"
    comp_objs_dir.mkdir(parents=True, exist_ok=True)
    c_target = ["-target", f"arm64e-apple-macos{DEPLOYMENT}", "-isysroot", sdk, "-fstack-protector-strong"]
    c_includes = [f"-isystem{comp_root / d}" for d in ("llvm/llvm/include", "llvm-arm64e/include")]
    c_flags = [
        *c_target, "-std=c++20", "-O2", "-fno-rtti", "-fvisibility=hidden", "-Wall",
        *[ln for ln in comp_flags.splitlines() if ln], *c_includes,
    ]
    c_sources = sorted((turnip_dir / "compiler").glob("*.cpp"))
    c_pairs = [(s, comp_objs_dir / (s.stem + ".o")) for s in c_sources]
    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(lambda p: run(clangxx, *c_flags, "-c", p[0], "-o", p[1]), c_pairs))
    compiler_dylib = comp_root / "libMetalCompiler.dylib"
    run(
        ld, "-dylib", "-arch", "arm64e", "-platform_version", "macos", DEPLOYMENT, sdk_ver,
        "-syslibroot", sdk, "-dead_strip", "-S", "-x",
        "-install_name", "@rpath/" + compiler_dylib.name,
        "-exported_symbol", "_MTLCompiler*",
        "-o", compiler_dylib,
        *[o for _, o in c_pairs], comp_lib, *llvm_libs, "-lc++", "-lz", "-lSystem",
    )
    print(f"Built {compiler_dylib} ({compiler_dylib.stat().st_size} bytes)", flush=True)

    # ---- Stage 3: TurnipMetal.bundle (driver/*.mm + libadreno.a + libAdrenoCompiler.dylib) ----
    print("=== [3/4] Building TurnipMetal.bundle (Adreno 730, 16K-signed) ===", flush=True)
    drv_root = cache_dir / "driver"
    drv_objs_dir = drv_root / "objects"
    drv_units = sorted((turnip_dir / "driver").rglob("*.mm"))
    drv_flags = [
        *c_target, "-std=c++20", "-O2", "-fobjc-arc", "-fno-exceptions", "-fvisibility=hidden",
        "-Wall", "-I", str(mesa_tree / "include"),
    ]
    identity = hashlib.sha256(compiler_dylib.read_bytes() + (turnip_dir / "shader_abi.h").read_bytes()).digest()
    drv_hasher = hashlib.sha256()
    drv_hasher.update("\0".join(drv_flags).encode("utf-8"))
    drv_hasher.update(identity)
    drv_inputs = sorted(p for p in (turnip_dir / "driver").rglob("*") if p.is_file())
    for extra_hdr in (turnip_dir / "SurfacePixels.h", turnip_dir / "gpu_abi.h"):
        if extra_hdr.is_file():
            drv_inputs.append(extra_hdr)
    for inp in drv_inputs:
        drv_hasher.update(inp.relative_to(turnip_dir).as_posix().encode("utf-8"))
        drv_hasher.update(b"\0")
        drv_hasher.update(inp.read_bytes())
    drv_digest = drv_hasher.hexdigest()
    drv_stamp = drv_root / ".driver-stamp"
    if not drv_stamp.is_file() or drv_stamp.read_text(encoding="utf-8").strip() != drv_digest:
        shutil.rmtree(drv_objs_dir, ignore_errors=True)
    drv_objs_dir.mkdir(parents=True, exist_ok=True)
    wanted_objs = {u.stem + ".o" for u in drv_units}
    for stale in drv_objs_dir.glob("*.o"):
        if stale.name not in wanted_objs:
            stale.unlink()
    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(lambda u: run(clangxx, *drv_flags, "-c", u, "-o", drv_objs_dir / (u.stem + ".o")), drv_units))
    drv_stamp.write_text(drv_digest + "\n", encoding="utf-8")
    drv_objs = [drv_objs_dir / (u.stem + ".o") for u in drv_units]

    fw_dir = drv_root / "frameworks"
    iogpu_dir = fw_dir / "IOGPU.framework"
    iogpu_dir.mkdir(parents=True, exist_ok=True)
    (iogpu_dir / "IOGPU.tbd").write_text(IOGPU_TBD, encoding="utf-8")
    drv_exec = drv_root / "TurnipMetal"
    fw_names = ("Foundation", "CoreFoundation", "Metal", "IOSurface", "IOKit", "IOGPU")
    run(
        ld, "-arch", "arm64e", "-platform_version", "macos", DEPLOYMENT, sdk_ver,
        "-syslibroot", sdk, "-bundle", "-dead_strip", "-S",
        "-exported_symbol", PRINCIPAL, "-F", fw_dir,
        "-o", drv_exec, *drv_objs, drv_lib, *clang_rt_args,
        *(a for n in fw_names for a in ("-framework", n)), "-lobjc", "-lc++", "-lz", "-lSystem",
    )

    bundle = out_dir / "TurnipMetal.bundle"
    shutil.rmtree(bundle, ignore_errors=True)
    contents = bundle / "Contents"
    macos_dir = contents / "MacOS"
    res_dir = contents / "Resources"
    macos_dir.mkdir(parents=True)
    res_dir.mkdir(parents=True)
    shutil.copyfile(turnip_dir / "driver/Info.plist", contents / "Info.plist")
    shutil.copyfile(drv_exec, macos_dir / "TurnipMetal")
    (macos_dir / "TurnipMetal").chmod(0o755)
    shutil.copyfile(compiler_dylib, res_dir / "libAdrenoCompiler.dylib")
    (res_dir / "libAdrenoCompiler.dylib").chmod(0o755)
    (res_dir / "compiler.identity").write_bytes(identity)

    # Sign inner dylib first, then outer bundle, with exact target pagesize (16384 for 16K XNU)
    trust_entries = []
    comp_cdhash = codesign_and_cdhash(res_dir / "libAdrenoCompiler.dylib", args.pagesize)
    trust_entries.append({
        "name": "libAdrenoCompiler.dylib",
        "path": "TurnipMetal.bundle/Contents/Resources/libAdrenoCompiler.dylib",
        "cdhash": comp_cdhash,
        "pagesize": args.pagesize,
    })
    bundle_cdhash = codesign_and_cdhash(bundle, args.pagesize, verify_target=macos_dir / "TurnipMetal")
    trust_entries.append({
        "name": "TurnipMetal",
        "path": "TurnipMetal.bundle/Contents/MacOS/TurnipMetal",
        "cdhash": bundle_cdhash,
        "pagesize": args.pagesize,
    })
    print(f"Signed TurnipMetal.bundle ({args.pagesize}B): TurnipMetal={bundle_cdhash} Compiler={comp_cdhash}", flush=True)

    # ---- Stage 4: Test & Benchmark Programs (metal-conformance, metal-bench, metal-rays) ----
    if not args.skip_programs:
        print("=== [4/4] Building metal-conformance, metal-bench, metal-rays ===", flush=True)
        prog_dir = out_dir / "programs"
        prog_obj_dir = cache_dir / "programs-obj"
        prog_dir.mkdir(parents=True, exist_ok=True)
        prog_obj_dir.mkdir(parents=True, exist_ok=True)
        conformance = turnip_dir / "tests/conformance"
        bench = turnip_dir / "bench"
        programs = {
            "metal-conformance": sorted(
                f for d in (conformance, conformance / "cases") for f in d.iterdir() if f.suffix in (".mm", ".cpp")
            ),
            "metal-bench": [bench / "Benchmark.mm"],
            "metal-rays": [bench / "Rays.mm"],
        }
        all_srcs = [s for lst in programs.values() for s in lst]

        def compile_prog(src: Path) -> tuple[Path, Path]:
            obj = prog_obj_dir / (src.stem + ".o")
            run(
                clangxx, *c_target, "-std=c++20", "-O2", "-Wall",
                *(["-fobjc-arc"] if src.suffix == ".mm" else []),
                "-c", src, "-o", obj,
            )
            return src, obj

        with ThreadPoolExecutor(args.jobs) as pool:
            obj_map = dict(pool.map(compile_prog, all_srcs))
        p_fws = ("CoreGraphics", "CoreVideo", "Foundation", "ImageIO", "IOKit", "IOSurface", "Metal", "QuartzCore")
        for pname, srcs in programs.items():
            bin_path = prog_dir / pname
            run(
                ld, "-arch", "arm64e", "-platform_version", "macos", DEPLOYMENT, sdk_ver,
                "-syslibroot", sdk, "-o", bin_path,
                *(obj_map[s] for s in srcs), *clang_rt_args,
                *(a for f in p_fws for a in ("-framework", f)), "-lobjc", "-lc++", "-lSystem",
            )
            cdh = codesign_and_cdhash(bin_path, args.pagesize)
            trust_entries.append({
                "name": pname,
                "path": f"programs/{pname}",
                "cdhash": cdh,
                "pagesize": args.pagesize,
            })
            print(f"  Built & signed {pname} ({args.pagesize}B): CDHash={cdh}", flush=True)

    (out_dir / "trust.json").write_text(json.dumps({"pagesize": args.pagesize, "entries": trust_entries}, indent=2) + "\n", encoding="utf-8")
    manifest = {
        "chip_id": "0x07030002",
        "generation": GENERATION,
        "mesa": mesa_pin["commit"],
        "llvm": llvm_cfg["version"],
        "gpu_abi": int(re.search(r"GpuAbiVersion = (\d+)", (turnip_dir / "gpu_abi.h").read_text(encoding="utf-8"))[1]),
        "pagesize": args.pagesize,
        "sdk": sdk_ver,
        "files": {str(f.relative_to(bundle)): sha256_file(f) for f in sorted(bundle.rglob("*")) if f.is_file()},
    }
    (out_dir / "TurnipMetal.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"ALL DONE: {bundle}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
