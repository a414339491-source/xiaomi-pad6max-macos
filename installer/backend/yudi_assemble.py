#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Zero-compile on-tablet macOS 27.3 (26C5035r) assembler for Xiaomi Pad 6 Max 14 (yudi).

Downloads ONLY official Apple macOS 27.3 slices directly from updates.cdn-apple.com
(decrypted on-device via pure-Python apple_aea.py) and open-source prebuilts from
a414339491-source/xiaomi-pad6max-macos Releases, reads legal device-specific DTB &
WCN6855/NT36532/a730_zap firmware from the tablet's own untouched partitions,
assembles SHNGROOT v2 + prelinked 16K boot.img, and flashes userdata & boot_<slot>.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

sys.path.insert(0, "/opt/yudi")
sys.path.insert(0, "/opt/yudi/scripts")
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT / "scripts") not in sys.path:
    sys.path.append(str(_REPO_ROOT / "scripts"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))
import boot_slot  # noqa: E402
import yudi_disk  # noqa: E402
import yudi_ota_common  # noqa: E402
import yudi_start_image  # noqa: E402
from build_yudi_v15_addon import (  # noqa: E402
    STRIPPED_LEGACY_PLISTS,
    build_hidpi_override_xml,
    build_prewarm_daemon_plist,
    read_addon,
    write_addon,
)

RELEASE_BASE = "https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/download/v1.1.0"
RELEASE_FALLBACK = "https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/download/v1.0.2"
GITHUB_MIRRORS = yudi_ota_common.CN_MIRRORS
IPSW_URL = "https://updates.cdn-apple.com/2026FallSeed/53df7654-4865-4259-8dae-30177b76f104/UniversalMac_27.3_26C5035r_Restore.ipsw"
WORK = Path("/tmp/yudi-work")
PART_DIR = Path("/dev/disk/by-partlabel")
FW_DIR = Path("/lib/firmware/qcom/sm8475/Xiaomi/yudi")
UNIXNU_DIR = Path("/opt/yudi/UniXNU")
LOCAL_PREBUILTS = Path("/opt/yudi/prebuilts")
START_STAGE_BIN = Path("/opt/yudi/start.bin")
SETUP_PONGFAT_PATH = Path("/opt/yudi/setup.pongfat1")
BUNDLED_SETUP_IMG = Path("/opt/yudi/yudi-installer.img")
BUNDLED_OTA_CLI = Path("/opt/yudi/yudi-ota.sh")
BUNDLED_PREWARM_SH = Path("/opt/yudi/yudi-prewarm.sh")
BUNDLED_VERSION = "1.2.0"

# Exact verified 26C5035r IPSW member paths & SHA-256 digests
IPSW_SMALL = {
    "kernelcache": ("kernelcache.release.mac17j", "66bbe2fa3edfae6fe7b479ce78a7e3935ea29ae2f155e0f4ef45cd5b03594720"),
    "devicetree": ("Firmware/all_flash/DeviceTree.k114cap.im4p", "7810505c5da4894725aed79b21ba673d651fc9fddaf04aafce58ab6f8cd65797"),
    "tc_os": ("Firmware/141-22233-021.dmg.aea.trustcache", "6bc49e0dffade1c61401fd3e087636627f1ae7eca26df9b8890b1cb78ffb2963"),
    "tc_sys": ("Firmware/141-22145-021.dmg.aea.trustcache", "613d7972025f35c9b22993032fb4643fc7d9df9253778d6cd0734af9a19dff99"),
    "tc_app": ("Firmware/141-22106-021.dmg.trustcache", "ec5028bf90a6341a267f37356573a007fdbb9b5a2574eb9eae019715b589523c"),
}
# Exact verified SHNGROOT v2 volume layout matching userdata-root.json
SHNG_VOLUMES = [
    ("OS", "141-22233-021.dmg.aea", True, "84581E99-85BE-4957-AC53-2947E887B3E4",
     14493417472, 1048576, 17466130432, 113229824,
     "40d8282eb8650da9b4d7437a981764c48d47ee4bdc5b8b362248f25ecbce0e70"),
    ("SystemOS", "141-22145-021.dmg.aea", True, "6678E466-2F88-4C56-9408-DC7361BAA0BA",
     2917138432, 14494466048, 17579376640, 22790144,
     "14330ed990fe7022114b10718f4defe3049d49b6e5d52fd3ac71a487541cd1f3"),
    ("App", "141-22106-021.dmg", False, "F2AEA010-C8EB-4AF8-92A9-4B90781CD668",
     54525952, 17411604480, 17602445312, 425984,
     "797bb1e07e354e80e75d3be2658d8f586b343dbdc05cb93cb880e772ab0d23d1"),
]
V110_KERNEL_ARGS = (
    "kt_fixed_zones=120 use_contiguous_hint=0 native-source-storage=1 native-ufs-root=1 "
    "offline-mobile-graphics-load=1 offline-mobile-graphics-client=1 offline-legacy-register=1 "
    "offline-legacy-gop=1 offline-legacy-unit-scale=2 offline-legacy-pm=1 offline-legacy-validate=1 "
    "offline-legacy-transfer=1 offline-legacy-phase=4 aks=1 uefi-watchdog=0 cdsp=0 cam=0 offline-hid-input=1 "
    "offline-hid-home=1 touch=4 touch-hid=1 touch-poll=1 keyboard=1 keyboard-rails=1 keyboard-hall=1 "
    "backlight=1 panel-esd=1 wifi=1 wifi-smmu=1 dpu=2 dpu-scanout=2 cpufreq=4 "
    "vsync=120 vsync-fixed=1 gpu-dcvs=1 gpu-import-rw-coherent=1 "
    "ir3-debug=noaliastex yudi-cdc=1 yudi-cdc-smmu=1 smp=1 "
    "data-persist=2 apfs-boot-shim=1 ethernet=1 no-lc=1 gpu-power=9 gpu-turnip=1 "
    "gpu-metal=1 fb-gpu=1 fb-bgra=1 fb-half=2 gpu-addon=1 ci-mps=0 ca-triple-buffer=1 buttons=1 "
    "platform-sleep=0 bluetooth=1 slpi=1 awdl=1 fingerprint=1"
)
# Backwards-compatible alias for unit tests and callers
STAGE153_KERNEL_ARGS = V110_KERNEL_ARGS
SHNGROOT_TOTAL_BYTES = 17603493888
SHNGDATA_RESERVE_MIB = 1024
SHNGDATA_GUARD_BLOCKS = 1024
BOOT_PARTITION_MAX_BYTES = 201_326_592  # 192 MiB on Xiaomi Pad 6 Max 14 (yudi) boot_a/boot_b


class MonotonicReporter:
    """Wraps a UI progress callback so percent never regresses backward."""

    def __init__(self, report_fn) -> None:
        self._report = report_fn
        self._lock = threading.Lock()
        self.max_pct = 0

    def __call__(
        self,
        step_id: str,
        percent: int,
        done_b: int = 0,
        total_b: int = 0,
        rate_bps: int | None = None,
        eta_s: int | None = None,
    ) -> None:
        if self._report is None:
            return
        with self._lock:
            clamped = max(0, min(100, int(percent)))
            if clamped < self.max_pct:
                clamped = self.max_pct
            else:
                self.max_pct = clamped
            self._report(step_id, clamped, done_b, total_b, rate_bps, eta_s)


def write_all(f, data: bytes | bytearray | memoryview) -> None:
    """Loop unbuffered RawIOBase.write() until every byte is written (prevents silent short writes)."""
    view = memoryview(data)
    while view:
        n = f.write(view)
        if n is None or n <= 0:
            raise OSError(f"Short write on {getattr(f, 'name', '<stream>')} ({len(view)} bytes remaining)")
        view = view[n:]


def official_apple_url(url: str) -> str:
    """Enforce that Apple IPSW requests and any HTTP redirects stay strictly on official Apple HTTPS hosts."""
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or not (
            host in ("apple.com", "cdn-apple.com")
            or host.endswith(".apple.com")
            or host.endswith(".cdn-apple.com")
        )
    ):
        raise ValueError(f"not an official Apple HTTPS URL: {url}")
    return url


class AppleRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        official_apple_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class HttpRangeFile:
    """Buffered seekable HTTP Range reader with Apple-only redirect guard, partial resume & stalled-edge recovery."""

    READAHEAD_BYTES = 8 << 20      # 8 MiB read-ahead collapses 8,000+ ZIP_DEFLATED 4 KB reads into ~7 requests
    READ_CHUNK_BYTES = 256 << 10   # 256 KiB inner read for responsive stall detection & progress updates
    STALL_CHECK_S = 15.0           # Abort truly throttled CDN edges (e.g. 19 KB/s) after 15 s
    MIN_RATE_BPS = 32 * 1024       # 32 KiB/s per worker (= 128 KiB/s aggregate across 4 workers; safe on 500 KiB/s Wi-Fi)
    MAX_RETRIES = 8

    def __init__(
        self,
        url: str,
        *,
        size: int | None = None,
        opener=None,
        readahead_bytes: int | None = None,
        stall_check_s: float | None = None,
        min_rate_bps: int | None = None,
        max_retries: int | None = None,
        retry_sleep_s: float | None = None,
        cancel_evt=None,
    ) -> None:
        official_apple_url(url)
        self.url = url
        self._opener = opener or urllib.request.build_opener(AppleRedirect()).open
        self.readahead_bytes = self.READAHEAD_BYTES if readahead_bytes is None else int(readahead_bytes)
        self.stall_check_s = self.STALL_CHECK_S if stall_check_s is None else float(stall_check_s)
        self.min_rate_bps = self.MIN_RATE_BPS if min_rate_bps is None else int(min_rate_bps)
        self.max_retries = self.MAX_RETRIES if max_retries is None else int(max_retries)
        self._retry_sleep_s = retry_sleep_s
        self.cancel_evt = cancel_evt
        if size is None:
            self.size = self._probe_size()
        else:
            self.size = int(size)
        self.pos = 0
        self._buf = b""
        self._buf_start = 0
        self._buf_end = 0

    def _probe_size(self) -> int:
        """Resolve exact remote byte length via retried HEAD with Range: bytes=0-0 fallback."""
        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            if self.cancel_evt and self.cancel_evt.is_set():
                raise RuntimeError("用户取消了下载")
            try:
                req = urllib.request.Request(
                    self.url, method="HEAD", headers={"User-Agent": "yudi-installer/1.1", "Accept-Encoding": "identity"}
                )
                with self._opener(req, timeout=30) as r:
                    cl = r.headers.get("Content-Length")
                    if cl and int(cl) > 0:
                        return int(cl)
                # HEAD omitted Content-Length: fall back to 1-byte Range probe
                req2 = urllib.request.Request(
                    self.url,
                    headers={"Range": "bytes=0-0", "User-Agent": "yudi-installer/1.1", "Accept-Encoding": "identity"},
                )
                with self._opener(req2, timeout=30) as r2:
                    st2 = getattr(r2, "status", None)
                    if st2 is None and hasattr(r2, "getcode"):
                        st2 = r2.getcode()
                    cr = r2.headers.get("Content-Range") or ""
                    m = re.match(r"^bytes\s+0-0/(\d+)$", cr.strip())
                    if st2 == 206 and m:
                        return int(m.group(1))
                    raise OSError(f"Apple CDN probe returned status={st2}, Content-Range={cr!r}")
            except urllib.error.HTTPError as e:
                last_err = e
                if 400 <= e.code < 500 and e.code != 429:
                    raise
            except Exception as e:
                last_err = e
                if self.cancel_evt and self.cancel_evt.is_set():
                    raise
            if attempt + 1 < self.max_retries:
                delay = self._retry_sleep_s if self._retry_sleep_s is not None else min(8.0, 1.5 * (attempt + 1))
                if delay > 0:
                    time.sleep(delay)
        raise RuntimeError(f"Apple CDN HEAD/Range size probe failed: {last_err}") from last_err

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence == os.SEEK_SET:
            self.pos = offset
        elif whence == os.SEEK_CUR:
            self.pos += offset
        elif whence == os.SEEK_END:
            self.pos = self.size + offset
        return self.pos

    def tell(self) -> int:
        return self.pos

    def fetch_range(self, start: int, end: int, *, cancel_evt=None, on_bytes=None) -> bytes:
        """Fetch exact inclusive byte range [start, end] with strict 206 validation, partial resume & stall recovery."""
        want = end - start + 1
        if want <= 0:
            return b""
        cancel = cancel_evt or self.cancel_evt
        got = bytearray()
        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            if cancel and cancel.is_set():
                raise RuntimeError("用户取消了下载")
            cur_start = start + len(got)
            if cur_start > end:
                return bytes(got)
            attempt_got = 0
            t0 = time.monotonic()
            try:
                headers = {
                    "Range": f"bytes={cur_start}-{end}",
                    "User-Agent": "yudi-installer/1.1",
                    "Accept-Encoding": "identity",
                }
                if attempt > 0:
                    headers["Connection"] = "close"
                req = urllib.request.Request(self.url, headers=headers)
                with self._opener(req, timeout=30) as r:
                    status = getattr(r, "status", None)
                    if status is None and hasattr(r, "getcode"):
                        status = r.getcode()
                    if status != 206:
                        raise OSError(f"Expected HTTP 206 Partial Content for bytes={cur_start}-{end}, got status={status}")
                    cr = (r.headers.get("Content-Range") or "").strip() if hasattr(r, "headers") else ""
                    if not cr.startswith(f"bytes {cur_start}-"):
                        raise OSError(f"Missing/unexpected Content-Range {cr!r} for bytes={cur_start}-{end}")
                    while len(got) < want:
                        if cancel and cancel.is_set():
                            raise RuntimeError("用户取消了下载")
                        piece = r.read(min(self.READ_CHUNK_BYTES, want - len(got)))
                        if not piece:
                            break
                        got.extend(piece)
                        attempt_got += len(piece)
                        if on_bytes:
                            on_bytes(len(piece))
                        elapsed = time.monotonic() - t0
                        if (
                            (end - cur_start + 1) >= (1 << 20)
                            and elapsed >= self.stall_check_s
                            and (attempt_got / elapsed) < self.min_rate_bps
                        ):
                            raise TimeoutError(
                                f"Apple CDN edge stalled ({attempt_got / elapsed / 1024:.1f} KiB/s < "
                                f"{self.min_rate_bps / 1024:.0f} KiB/s after {elapsed:.1f}s)"
                            )
                if len(got) == want:
                    return bytes(got)
                raise OSError(f"Short HTTP Range read: got {len(got)}/{want} bytes at {start}..{end}")
            except urllib.error.HTTPError as e:
                last_err = e
                if 400 <= e.code < 500 and e.code != 429:
                    raise
            except Exception as e:
                last_err = e
                if cancel and cancel.is_set():
                    raise
            if attempt + 1 < self.max_retries:
                delay = self._retry_sleep_s if self._retry_sleep_s is not None else min(8.0, 1.5 * (attempt + 1))
                if delay > 0:
                    time.sleep(delay)
        raise RuntimeError(f"Apple CDN Range read failed at {start}..{end} (got {len(got)}/{want}): {last_err}") from last_err

    def read(self, n: int = -1) -> bytes:
        if self.pos >= self.size:
            return b""
        if n < 0:
            want = self.size - self.pos
        elif n == 0:
            return b""
        else:
            want = min(n, self.size - self.pos)

        # Serve directly from read-ahead buffer whenever pos falls inside cached span
        if self._buf_start <= self.pos < self._buf_end:
            rel = self.pos - self._buf_start
            avail = self._buf_end - self.pos
            if want <= avail:
                out = self._buf[rel : rel + want]
                self.pos += want
                return out

        # For sequential small reads (e.g. ZipExtFile reading 4 KiB..64 KiB on ZIP_DEFLATED App DMG),
        # fill an 8 MiB read-ahead window in one Range request.
        if want < self.readahead_bytes:
            fetch_len = min(self.size - self.pos, self.readahead_bytes)
            data = self.fetch_range(self.pos, self.pos + fetch_len - 1)
            self._buf = data
            self._buf_start = self.pos
            self._buf_end = self.pos + len(data)
            out = data[:want]
            self.pos += len(out)
            return out

        data = self.fetch_range(self.pos, self.pos + want - 1)
        self.pos += len(data)
        return data


def parse_im4p_payload(raw: bytes) -> bytes:
    """Parse ASN.1 DER IM4P container and return the inner payload bytes."""
    def read_tlv(buf: bytes, off: int) -> tuple[int, bytes, int]:
        tag = buf[off]
        off += 1
        ln = buf[off]
        off += 1
        if ln & 0x80:
            n = ln & 0x7F
            ln = int.from_bytes(buf[off : off + n], "big")
            off += n
        return tag, buf[off : off + ln], off + ln

    tag, seq, _ = read_tlv(raw, 0)
    if tag != 0x30:
        raise RuntimeError("Invalid IM4P ASN.1 SEQUENCE")
    pos = 0
    _, magic, pos = read_tlv(seq, pos)
    if magic != b"IM4P":
        raise RuntimeError(f"Expected IM4P magic, got {magic!r}")
    _, _typ, pos = read_tlv(seq, pos)
    _, _desc, pos = read_tlv(seq, pos)
    _, payload, _ = read_tlv(seq, pos)
    return payload


def decompress_im4p_lzfse(im4p_path: Path, out_path: Path, max_out: int) -> Path:
    """Decompress Apple IM4P LZFSE payload (kernelcache or DeviceTree) via liblzfse.so."""
    payload = parse_im4p_payload(im4p_path.read_bytes())
    if payload[:4] not in (b"bvx2", b"bvxn", b"bvx1", b"bvx-"):
        out_path.write_bytes(payload)
        return out_path
    lib_name = ctypes.util.find_library("lzfse") or "/usr/lib/aarch64-linux-gnu/liblzfse.so.1"
    lib = ctypes.CDLL(lib_name)
    lib.lzfse_decode_scratch_size.restype = ctypes.c_size_t
    lib.lzfse_decode_buffer.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
    ]
    lib.lzfse_decode_buffer.restype = ctypes.c_size_t
    scratch = ctypes.create_string_buffer(lib.lzfse_decode_scratch_size())
    out_buf = ctypes.create_string_buffer(max_out)
    n = lib.lzfse_decode_buffer(out_buf, max_out, payload, len(payload), scratch)
    if n <= 0 or n >= max_out:
        raise RuntimeError(f"LZFSE decode failed for {im4p_path.name} (n={n})")
    out_path.write_bytes(out_buf.raw[:n])
    return out_path


def current_slot() -> str:
    # DarwinBoot may omit Android's slot parameters when launching the Linux installer.
    slot = boot_slot.active_slot(PART_DIR, readonly=True)
    for source in (Path("/run/yudi/cmdline"), Path("/proc/bootconfig")):
        if not source.is_file():
            continue
        for value in re.findall(r'(?<!\S)androidboot\.slot(?:_suffix)?[ \t]*=[ \t]*(\S*)', source.read_text(errors="ignore")):
            if value not in (slot, f"_{slot}", f'"{slot}"', f'"_{slot}"'):
                raise RuntimeError(f"Android slot {value!r} conflicts with active GPT slot {slot}")
    return slot


def _extract_dtb_from_single_vendor_boot(vb: Path) -> bytes:
    if not vb.exists():
        raise RuntimeError(f"Missing {vb.name} partition on tablet")
    with vb.open("rb") as f:
        hdr = f.read(4096)
        if hdr[:8] != b"VNDRBOOT":
            raise RuntimeError(f"{vb.name} header magic != VNDRBOOT")
        page_sz, _, _, vrd_sz = struct.unpack_from("<4I", hdr, 12)
        dtb_sz = struct.unpack_from("<I", hdr, 2100)[0]
        page_sz = page_sz or 4096
        align = lambda x: ((x + page_sz - 1) // page_sz) * page_sz
        f.seek(align(2128) + align(vrd_sz))
        blob = f.read(dtb_sz)

    pos, best = 0, b""
    while pos + 8 <= len(blob):
        if blob[pos : pos + 4] != b"\xd0\x0d\xfe\xed":
            nxt = blob.find(b"\xd0\x0d\xfe\xed", pos + 1)
            if nxt < 0:
                break
            pos = nxt
        sz = struct.unpack_from(">I", blob, pos + 4)[0]
        if sz < 64 or pos + sz > len(blob):
            pos += 4
            continue
        cand = blob[pos : pos + sz]
        # Match SM8475 CapeP (qcom,msm-id = <0x213 0x10000>) specifically!
        if b"\x00\x00\x02\x13\x00\x01\x00\x00" in cand[:1024]:
            best = cand
            break
        if sz > len(best):
            best = cand
        pos += sz
    if len(best) < 300000 or best[:4] != b"\xd0\x0d\xfe\xed":
        raise RuntimeError(f"Failed to locate valid SM8475 DTB inside {vb}")
    return best


def extract_stock_dtb_from_vendor_boot(slot: str, out_dtb: Path) -> Path:
    """Extract yudi's own legal stock CapeP SM8475 DTB from vendor_boot_<slot>, with cross-slot rescue."""
    other = "b" if slot == "a" else "a"
    errors: list[str] = []
    for cand_slot in (slot, other):
        vb = PART_DIR / f"vendor_boot_{cand_slot}"
        try:
            best = _extract_dtb_from_single_vendor_boot(vb)
            if cand_slot != slot:
                print(f"[dtb] rescued stock SM8475 DTB from inactive vendor_boot_{cand_slot}", flush=True)
            out_dtb.write_bytes(best)
            return out_dtb
        except Exception as err:
            errors.append(f"vendor_boot_{cand_slot}: {err}")
    raise RuntimeError("Failed to locate valid SM8475 DTB: " + "; ".join(errors))


def _extract_valid_android_boot(raw: bytes) -> bytes | None:
    """Return raw stock Android boot bytes if `raw` is a genuine Android boot or YDSTART1 carrying one."""
    if not raw:
        return None
    info = yudi_start_image.inspect_boot_image(raw)
    kind = info.get("kind")
    if kind == "android":
        return raw
    if kind == "ydstart1" and info.get("has_android"):
        try:
            return yudi_start_image.android_boot(raw)
        except Exception:
            return None
    return None


def discover_android_boot(
    active_slot: str,
    *,
    part_dir: Path | None = None,
    extra_paths: list[Path] | None = None,
) -> dict:
    """4-tier Android boot discovery: active slot -> staged backup -> inactive slot rescue -> none."""
    pdir = Path(part_dir) if part_dir is not None else PART_DIR
    other_slot = "b" if active_slot == "a" else "a"
    active_dev = pdir / f"boot_{active_slot}"
    active_raw = active_dev.read_bytes() if active_dev.exists() else b""
    active_kind = yudi_start_image.inspect_boot_image(active_raw).get("kind", "unknown") if active_raw else "missing"

    # Tier 1: active slot
    got = _extract_valid_android_boot(active_raw)
    if got is not None:
        return {
            "bytes": got,
            "source": f"active_slot:boot_{active_slot}",
            "cross_slot_warning": None,
            "active_kind": active_kind,
        }

    # Tier 2: staged backup files
    staged_candidates: list[Path] = [
        WORK / "stock-android-boot.img",
        Path("/opt/yudi/stock-android-boot.img"),
    ]
    if extra_paths:
        staged_candidates.extend(extra_paths)
    for cand in staged_candidates:
        try:
            if cand.is_file():
                raw = cand.read_bytes()
                got = _extract_valid_android_boot(raw)
                if got is not None:
                    return {
                        "bytes": got,
                        "source": f"staged_backup:{cand}",
                        "cross_slot_warning": None,
                        "active_kind": active_kind,
                    }
        except OSError:
            continue

    # Tier 3: inactive slot rescue (strictly rejects uefi_foreign / pongfat1)
    other_dev = pdir / f"boot_{other_slot}"
    if other_dev.exists():
        try:
            other_raw = other_dev.read_bytes()
            got = _extract_valid_android_boot(other_raw)
            if got is not None:
                return {
                    "bytes": got,
                    "source": f"inactive_slot:boot_{other_slot}",
                    "cross_slot_warning": (
                        f"Active boot_{active_slot} ({active_kind}) did not contain Android; "
                        f"rescued stock Android boot from inactive boot_{other_slot}"
                    ),
                    "active_kind": active_kind,
                }
        except OSError:
            pass

    # Tier 4: none found
    return {
        "bytes": None,
        "source": "none",
        "cross_slot_warning": None,
        "active_kind": active_kind,
    }


def extract_existing_boot_payload(slot: str, out_dir: Path) -> dict[str, Path]:
    """Extract existing PONGFAT1 Payloads/* files from current boot_<slot> (supports both YDSTART1 and PONGFAT1)."""
    import gzip
    boot_dev = PART_DIR / f"boot_{slot}"
    raw = boot_dev.read_bytes()
    yd_parts = yudi_start_image.read(raw)
    if yd_parts is not None and "macos" in yd_parts:
        pong_blob = gzip.decompress(yd_parts["macos"])
    else:
        pong_blob = raw
    idx = pong_blob.find(b"PONGFAT1")
    if idx < 0:
        raise RuntimeError(f"boot_{slot} does not contain an existing UniXNU PONGFAT1 payload; use full install")
    _, _, hdr_len, fat_len, _ = struct.unpack_from("<8sIIQI", pong_blob, idx)
    out_dir.mkdir(parents=True, exist_ok=True)
    fat_img = out_dir / "existing-payload.fat"
    fat_img.write_bytes(pong_blob[idx + hdr_len : idx + hdr_len + fat_len])
    ext_dir = out_dir / "existing-payloads"
    shutil.rmtree(ext_dir, ignore_errors=True)
    ext_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1", GCONV_PATH="/usr/lib/aarch64-linux-gnu/gconv")
    subprocess.run(
        ["mcopy", "-i", str(fat_img), "-s", "-o", "::/EFI/UniXNU/Payloads/*", str(ext_dir)],
        env=env, stdin=subprocess.DEVNULL, check=True,
    )
    fat_img.unlink(missing_ok=True)
    return {p.name: p for p in ext_dir.iterdir() if p.is_file()}


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest().lower()


def download_url(url: str, dest: Path, expected_sha: str | None = None, report=None, cancel_evt=None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if expected_sha and dest.is_file() and _file_sha256(dest) == expected_sha.lower():
        return dest
    candidates = [f"{p}{url}" for p in GITHUB_MIRRORS] if url.startswith("https://github.com/") else [url]
    last_err = None
    for cand in candidates:
        for attempt in range(2):
            if cancel_evt and cancel_evt.is_set():
                raise RuntimeError("用户取消了下载")
            try:
                req = urllib.request.Request(cand, headers={"User-Agent": "yudi-installer/1.0"})
                h = hashlib.sha256()
                t0 = time.monotonic()
                done = 0
                with urllib.request.urlopen(req, timeout=15) as r, dest.open("wb") as out:
                    total = int(r.headers.get("Content-Length") or 0)
                    while True:
                        if cancel_evt and cancel_evt.is_set():
                            raise RuntimeError("用户取消了下载")
                        buf = r.read(256 << 10)
                        if not buf:
                            break
                        out.write(buf)
                        h.update(buf)
                        done += len(buf)
                        if report and total > 0:
                            dt = max(0.3, time.monotonic() - t0)
                            rate = int(done / dt)
                            report("download", 12, done, total, rate, int(max(0, total - done) / rate) if rate > 0 else None)
                if expected_sha and h.hexdigest().lower() != expected_sha.lower():
                    dest.unlink(missing_ok=True)
                    raise RuntimeError(f"SHA-256 mismatch for {dest.name}: got {h.hexdigest()} != {expected_sha}")
                return dest
            except Exception as e:
                last_err = e
                dest.unlink(missing_ok=True)
                if cancel_evt and cancel_evt.is_set():
                    raise
                if attempt == 0:
                    time.sleep(1)
    raise RuntimeError(f"Download failed for {url}: {last_err}") from last_err


def _parse_sha256sums(path: Path) -> dict[str, str]:
    sums: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.strip().split()
        if len(parts) == 2:
            sums[parts[1]] = parts[0].lower()
    return sums


def _local_prebuilts_version() -> str:
    ver_file = LOCAL_PREBUILTS / "VERSION"
    if ver_file.is_file():
        return ver_file.read_text(encoding="utf-8", errors="ignore").strip() or "0.0.0"
    local_sums = LOCAL_PREBUILTS / "PREBUILT-SHA256SUMS"
    if local_sums.is_file():
        for name in _parse_sha256sums(local_sums):
            m = re.search(r"v(\d+\.\d+\.\d+)", name)
            if m:
                return m.group(1)
    return "0.0.0"


def fetch_github_prebuilts(
    work: Path,
    need_userland: bool = True,
    report=None,
    cancel_evt=None,
    *,
    manifest: dict | None = None,
    prefer_online: bool = False,
    custom_mirror: str | None = None,
) -> dict[str, Path]:
    """Fetch verified kernel/boot/userland prebuilts.

    Fixes stale LOCAL_PREBUILTS pin: when `manifest` (or online yudi-ota-manifest.json in
    prefer_online/update mode) reports a newer semantic version than bundled LOCAL_PREBUILTS,
    downloads the newer verified archives via CN mirror failover instead of reusing older local files.
    """
    local_ver = _local_prebuilts_version()
    if manifest is None and prefer_online:
        try:
            manifest = yudi_ota_common.fetch_ota_manifest(custom_mirror=custom_mirror)
        except Exception as e:
            print(f"[prebuilt] online manifest unavailable ({e}); falling back to bundled/release sums", flush=True)

    key_map = {
        "kernel": ("prebuilt_kernel", "yudi-prebuilt-kernel.tar.zst"),
        "boot": ("prebuilt_boot", "yudi-prebuilt-boot.tar.gz"),
        "userland": ("prebuilt_userland", "yudi-prebuilt-userland.tar.gz"),
    }
    wanted_keys = ("kernel", "boot", "userland") if need_userland else ("kernel", "boot")

    use_manifest = False
    if manifest is not None:
        manifest = yudi_ota_common.validate_ota_manifest(manifest)
        remote_ver = str(manifest.get("version") or "")
        manifest_assets = manifest.get("assets") or {}
        has_all_prebuilts = all(key_map[role][0] in manifest_assets for role in wanted_keys)
        if has_all_prebuilts and (prefer_online or yudi_ota_common.is_newer_version(remote_ver, local_ver)):
            use_manifest = True

    out: dict[str, Path] = {}
    if use_manifest and manifest is not None:
        assets = manifest["assets"]
        for role in wanted_keys:
            asset_key, fallback_fname = key_map[role]
            info = assets.get(asset_key)
            if not info:
                raise RuntimeError(f"OTA manifest missing required asset {asset_key!r}")
            fname = Path(urllib.parse.urlsplit(info["url"]).path).name or fallback_fname
            dest = work / fname
            out[role] = yudi_ota_common.download_verified(
                info["url"],
                dest,
                expected_sha256=info["sha256"],
                expected_size=info["size"],
                custom_mirror=custom_mirror,
                cancel_evt=cancel_evt,
                on_progress=(
                    (lambda d, t, r, eta: report("download", 12, d, t, r, eta)) if report is not None else None
                ),
            )
        k_pkg, b_pkg, u_pkg = out["kernel"], out["boot"], out.get("userland")
    else:
        local_sums = LOCAL_PREBUILTS / "PREBUILT-SHA256SUMS"
        base = RELEASE_BASE
        if local_sums.is_file():
            sums = _parse_sha256sums(local_sums)
        else:
            try:
                sums_path = download_url(f"{base}/PREBUILT-SHA256SUMS", work / "PREBUILT-SHA256SUMS", cancel_evt=cancel_evt)
            except Exception:
                base = RELEASE_FALLBACK
                sums_path = download_url(f"{base}/PREBUILT-SHA256SUMS", work / "PREBUILT-SHA256SUMS", cancel_evt=cancel_evt)
            sums = _parse_sha256sums(sums_path)

        def pick_name(prefix: str, ext: str) -> str:
            for k in sorted(sums.keys(), reverse=True):
                if k.startswith(prefix) and k.endswith(ext):
                    return k
            return f"{prefix}-v1.0.1{ext}"

        k_name = pick_name("yudi-prebuilt-kernel", ".tar.zst")
        b_name = pick_name("yudi-prebuilt-boot", ".tar.gz")
        u_name = pick_name("yudi-prebuilt-userland", ".tar.gz")
        want = (k_name, b_name, u_name) if need_userland else (k_name, b_name)
        for name in want:
            expected = sums.get(name)
            local_pkg = LOCAL_PREBUILTS / name
            if local_pkg.is_file() and (not expected or _file_sha256(local_pkg) == expected):
                print(f"[prebuilt] using bundled verified {local_pkg}", flush=True)
                out[name] = local_pkg
                continue
            try:
                out[name] = download_url(f"{base}/{name}", work / name, expected_sha=expected, report=report, cancel_evt=cancel_evt)
            except Exception:
                if base != RELEASE_FALLBACK and "-v1.0.1." in name:
                    out[name] = download_url(f"{RELEASE_FALLBACK}/{name}", work / name, expected_sha=expected, report=report, cancel_evt=cancel_evt)
                else:
                    raise
        k_pkg, b_pkg, u_pkg = out[k_name], out[b_name], out.get(u_name)

    # Unpack prebuilt kernel, boot, and (if needed) userland; unlink downloaded archives in work/ for 8 GB RAM safety
    k_dir = work / "prebuilt-kernel"
    b_dir = work / "prebuilt-boot"
    u_dir = work / "prebuilt-userland"
    for d in (k_dir, b_dir, u_dir):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
    subprocess.run(["sh", "-c", f"zstd -dc '{k_pkg}' | tar -xf - -C '{k_dir}'"], check=True)
    with tarfile.open(b_pkg, "r:gz") as tf:
        tf.extractall(b_dir)
    if need_userland and u_pkg is not None:
        with tarfile.open(u_pkg, "r:gz") as tf:
            tf.extractall(u_dir)
    for pkg in (k_pkg, b_pkg, u_pkg):
        if pkg is not None and pkg.parent == work:
            pkg.unlink(missing_ok=True)
    uefi_fd = (
        next(b_dir.rglob("SILICIUM_UEFI_yudi_darwinboot_multiram_16k.fd"), None)
        or next(b_dir.rglob("SILICIUM_UEFI_yudi_darwinboot_10g_16k.fd"))
    )
    base_adt = next(b_dir.rglob("yudi-base.adt"), None)
    return {
        "unprelinked": next(k_dir.rglob("mach.development.bcm2837.unstripped.noctf")),
        "uefi_fd": uefi_fd,
        "bootshim": next(b_dir.rglob("BootShim.bin")),
        "base_adt": base_adt,
        "userland_dir": u_dir,
    }


def extract_ipsw_member(
    zf: zipfile.ZipFile,
    member: str,
    dest: Path,
    report=None,
    cancel_evt=None,
    base_done: int = 0,
    grand_total: int = 1,
    pct_start: int = 10,
    pct_end: int = 14,
) -> Path:
    info = zf.getinfo(member)
    dest.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    done = 0
    span = max(0, pct_end - pct_start)
    with zf.open(info) as src, dest.open("wb") as dst:
        while True:
            if cancel_evt and cancel_evt.is_set():
                raise RuntimeError("用户取消了下载")
            chunk = src.read(2 << 20)
            if not chunk:
                break
            write_all(dst, chunk)
            done += len(chunk)
            if report:
                dt = max(0.5, time.monotonic() - t0)
                rate = int(done / dt)
                frac = min(1.0, done / max(1, info.file_size))
                pct = pct_start + int(span * frac)
                rem = max(0, grand_total - (base_done + done))
                eta = int(rem / rate) if rate > 0 else None
                report("download", pct, base_done + done, grand_total, rate, eta)
    return dest


def stream_ipsw_member_to_dev(
    zf: zipfile.ZipFile,
    member: str,
    dev: Path,
    offset: int,
    report=None,
    cancel_evt=None,
    base_done: int = 0,
    grand_total: int = 1,
    pct_start: int = 14,
    pct_end: int = 75,
    rf: HttpRangeFile | None = None,
    workers: int = 4,
    piece_bytes: int = 8 << 20,
) -> int:
    """Stream a large IPSW member straight to a block device offset (avoids tmpfs RAM exhaustion).

    For ZIP_STORED members backed by HttpRangeFile (OS, SystemOS), uses a 4-worker parallel 8 MiB
    sliding-window prefetcher (modeled after liuqin apple.py Remote) for maximum Apple CDN throughput
    and automatic stalled-edge recovery. For ZIP_DEFLATED members (App), streams through HttpRangeFile's
    8 MiB read-ahead buffer so ZipExtFile never issues thousands of tiny Range requests.
    """
    info = zf.getinfo(member)
    total_sz = info.file_size
    t0 = time.monotonic()
    span = max(0, pct_end - pct_start)

    if rf is not None and info.compress_type == zipfile.ZIP_STORED and total_sz > 0:
        # Resolve exact local data offset inside the remote ZIP archive
        lfh = rf.fetch_range(info.header_offset, info.header_offset + 29, cancel_evt=cancel_evt)
        if lfh[:4] != b"PK\x03\x04":
            raise RuntimeError(f"Bad ZIP local file header for {member}")
        fname_len, extra_len = struct.unpack_from("<HH", lfh, 26)
        data_start = info.header_offset + 30 + fname_len + extra_len

        rx_lock = threading.Lock()
        rx_bytes = 0
        last_ui = 0.0

        def on_rx(n: int) -> None:
            nonlocal rx_bytes, last_ui
            if not report:
                return
            now = time.monotonic()
            with rx_lock:
                rx_bytes += n
                if now - last_ui < 0.35 and rx_bytes < total_sz:
                    return
                last_ui = now
                cur = min(rx_bytes, total_sz)
            dt = max(0.5, now - t0)
            rate = int(cur / dt)
            pct = pct_start + int(span * (cur / max(1, total_sz)))
            rem = max(0, grand_total - (base_done + cur))
            eta = int(rem / rate) if rate > 0 else None
            report("download", pct, base_done + cur, grand_total, rate, eta)

        ahead = max(workers + 2, 6)
        done = 0
        asked = 0
        pending = deque()
        with ThreadPoolExecutor(max_workers=workers) as pool, dev.open("r+b", buffering=0) as dst:
            dst.seek(offset)
            try:
                while done < total_sz:
                    if cancel_evt and cancel_evt.is_set():
                        raise RuntimeError("用户取消了下载")
                    while len(pending) < ahead and asked < total_sz:
                        sz = min(piece_bytes, total_sz - asked)
                        s = data_start + asked
                        e = s + sz - 1
                        pending.append(pool.submit(rf.fetch_range, s, e, cancel_evt=cancel_evt, on_bytes=on_rx))
                        asked += sz
                    chunk = pending.popleft().result()
                    write_all(dst, chunk)
                    done += len(chunk)
                dst.flush()
                os.fsync(dst.fileno())
            except BaseException:
                for fut in pending:
                    fut.cancel()
                raise
        if report:
            dt = max(0.5, time.monotonic() - t0)
            rate = int(done / dt)
            rem = max(0, grand_total - (base_done + done))
            report("download", pct_end, base_done + done, grand_total, rate, int(rem / rate) if rate > 0 else None)
        return done

    # Fallback path (ZIP_DEFLATED App DMG or local ZipFile): uses buffered HttpRangeFile read-ahead
    done = 0
    with zf.open(info) as src, dev.open("r+b", buffering=0) as dst:
        dst.seek(offset)
        while True:
            if cancel_evt and cancel_evt.is_set():
                raise RuntimeError("用户取消了下载")
            chunk = src.read(4 << 20)
            if not chunk:
                break
            write_all(dst, chunk)
            done += len(chunk)
            if report:
                dt = max(0.5, time.monotonic() - t0)
                rate = int(done / dt)
                pct = pct_start + int(span * min(1.0, done / max(1, total_sz)))
                rem = max(0, grand_total - (base_done + done))
                eta = int(rem / rate) if rate > 0 else None
                report("download", pct, base_done + done, grand_total, rate, eta)
        dst.flush()
        os.fsync(dst.fileno())
    return done


def build_shngroot_v2_header(
    window_entries: list[tuple[str, int, int, bytes]],
    object_entries: list[tuple[str, int, int, bytes]],
    total_img_bytes: int = SHNGROOT_TOTAL_BYTES,
) -> bytes:
    """Pack exact 4096-byte SHNGROOT v2 manifest matching UniXNU NativeUfs / userdata.py.

    Format (little-endian):
      0..23     "SHNGROOT", u32 version=2, u32 count, u64 image_bytes
      24 + 128*i  128-byte entry: <32sQQII32s40s
                  {name[32], offset, size, block_size, flags, sha256[32], reserved[40]}
                  windows: block_size=512, flags=1; data objects (.vroot): block_size=4096, flags=3
      4064..4095  SHA-256 of bytes 0..4063
    """
    rows = [(e, 512, 1) for e in window_entries] + [(e, 4096, 3) for e in object_entries]
    if not rows or len(rows) > 8 or len(window_entries) > 4 or len(object_entries) > 4:
        raise ValueError(f"Invalid SHNGROOT v2 entry counts: windows={len(window_entries)}, objects={len(object_entries)}")
    shng = bytearray(4096)
    struct.pack_into("<8sIIQ", shng, 0, b"SHNGROOT", 2, len(rows), total_img_bytes)
    for idx, ((ename, eoff, esz, esha), blk, flg) in enumerate(rows):
        raw_name = ename.encode("ascii")
        if not raw_name or len(raw_name) > 31:
            raise ValueError(f"Invalid SHNGROOT entry name: {ename!r}")
        if len(esha) != 32:
            raise ValueError(f"Invalid SHA-256 digest length for {ename}: {len(esha)}")
        struct.pack_into(
            "<32sQQII32s40s",
            shng,
            24 + 128 * idx,
            raw_name.ljust(32, b"\x00"),
            eoff,
            esz,
            blk,
            flg,
            esha,
            bytes(40),
        )
    shng[4064:4096] = hashlib.sha256(shng[:4064]).digest()
    return bytes(shng)


def verify_shngroot_v2_header(hdr: bytes, expected_total: int = SHNGROOT_TOTAL_BYTES) -> list[dict]:
    """Strict SHNGROOT v2 structural + SHA-256 + bounds validator mirroring NativeUfs RootLayout.h."""
    if len(hdr) != 4096 or hdr[:8] != b"SHNGROOT":
        raise RuntimeError("SHNGROOT v2 verification failed: bad magic or length")
    ver, cnt, total = struct.unpack_from("<IIQ", hdr, 8)
    if ver != 2 or cnt != 6 or total != expected_total:
        raise RuntimeError(f"SHNGROOT v2 verification failed: ver={ver}, count={cnt}, total={total}")
    if hashlib.sha256(hdr[:4064]).digest() != hdr[4064:4096]:
        raise RuntimeError("SHNGROOT v2 verification failed: header SHA-256 mismatch")
    parsed = []
    seen_names: set[str] = set()
    ranges: list[tuple[int, int, str]] = []
    for idx in range(cnt):
        rec = hdr[24 + 128 * idx : 24 + 128 * (idx + 1)]
        name = rec[:32].split(b"\x00", 1)[0].decode("ascii")
        eoff, esz, blk, flg = struct.unpack_from("<QQII", rec, 32)
        if not name or name in seen_names:
            raise RuntimeError(f"SHNGROOT v2 verification failed: duplicate/empty name {name!r}")
        seen_names.add(name)
        if (eoff & 4095) or eoff < 4096 or esz == 0 or (esz & 511) or eoff + ((esz + 4095) & ~4095) > total:
            raise RuntimeError(f"SHNGROOT v2 verification failed: bad bounds for {name} (off={eoff}, sz={esz})")
        if idx < 3:
            if (blk, flg) != (512, 1):
                raise RuntimeError(f"SHNGROOT v2 verification failed: window {name} has blk={blk}, flags={flg} != (512, 1)")
        else:
            if (blk, flg) != (4096, 3):
                raise RuntimeError(f"SHNGROOT v2 verification failed: object {name} has blk={blk}, flags={flg} != (4096, 3)")
        end_4k = eoff + ((esz + 4095) & ~4095)
        for p_start, p_end, p_name in ranges:
            if eoff < p_end and p_start < end_4k:
                raise RuntimeError(f"SHNGROOT v2 verification failed: {name} overlaps {p_name}")
        ranges.append((eoff, end_4k, name))
        parsed.append({"name": name, "offset": eoff, "size": esz, "block_size": blk, "flags": flg})
    return parsed


def extract_vroot_key_from_kernel(kernel_macho: Path) -> bytes:
    """Extract the unique 395-byte VROOTKEY trust anchor from an existing prelinked kernel.macho."""
    data = kernel_macho.read_bytes()
    first = data.find(b"VROOTKEY")
    if first < 0 or data.find(b"VROOTKEY", first + 1) >= 0 or first + 395 > len(data):
        raise RuntimeError(f"Cannot locate unique 395-byte VROOTKEY anchor inside {kernel_macho}")
    anchor = data[first : first + 395]
    if not (anchor[8] & 0x80) or not (anchor[391] & 1) or anchor[392:395] != b"\x01\x00\x01":
        raise RuntimeError(f"Corrupt VROOTKEY anchor inside {kernel_macho}")
    return anchor


def verify_kernel_vroot_binding(
    kernel_macho: Path,
    root_policies: Path,
    trusted_key: Path,
    pub_pem: Path | None = None,
) -> None:
    """Hard gate: prove kernel.macho embeds trusted_key and authenticates all VROOT01 headers in root_policies."""
    anchor = trusted_key.read_bytes()
    if len(anchor) != 395 or anchor[:8] != b"VROOTKEY":
        raise RuntimeError(f"Invalid trusted_key {trusted_key}")
    key_sha = hashlib.sha256(anchor).digest()
    kbytes = kernel_macho.read_bytes()
    if kbytes.count(anchor) != 1:
        raise RuntimeError(f"ABORT: kernel.macho does not embed expected VROOTKEY anchor (count={kbytes.count(anchor)})")

    rp = root_policies.read_bytes()
    if len(rp) < 32 or rp[:8] != b"VROOTB01":
        raise RuntimeError("ABORT: root-policies.bin missing VROOTB01 magic")
    ver, cnt, tot = struct.unpack_from("<QQQ", rp, 8)
    if ver != 1 or cnt != 3 or tot != len(rp):
        raise RuntimeError(f"ABORT: invalid VROOTB01 header (ver={ver}, cnt={cnt}, tot={tot}, len={len(rp)})")
    cursor = 32 + 16 * cnt
    for i in range(cnt):
        off, sz = struct.unpack_from("<QQ", rp, 32 + 16 * i)
        if off != cursor or sz != 544 or off + sz > len(rp):
            raise RuntimeError(f"ABORT: invalid VROOTB01 entry[{i}] (off={off}, sz={sz})")
        hdr = rp[off : off + 160]
        sig = rp[off + 160 : off + 544]
        if hdr[:8] != b"VROOT01\x00" or struct.unpack_from("<4I", hdr, 8) != (1, 160, 4096, 0):
            raise RuntimeError(f"ABORT: invalid VROOT01 header in entry[{i}]")
        if hdr[120:152] != key_sha:
            raise RuntimeError(
                f"ABORT: VROOTB01 entry[{i}] key_sha mismatch ({hdr[120:152].hex()[:16]} != {key_sha.hex()[:16]})"
            )
        if pub_pem is not None and pub_pem.is_file():
            h_tmp = root_policies.parent / f".verify-hdr-{i}.bin"
            s_tmp = root_policies.parent / f".verify-sig-{i}.bin"
            try:
                h_tmp.write_bytes(hdr)
                s_tmp.write_bytes(sig)
                subprocess.run(
                    ["openssl", "dgst", "-sha256", "-verify", str(pub_pem), "-signature", str(s_tmp), str(h_tmp)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
            finally:
                h_tmp.unlink(missing_ok=True)
                s_tmp.unlink(missing_ok=True)
        cursor += sz
    if cursor != len(rp):
        raise RuntimeError("ABORT: trailing bytes in VROOTB01 bundle")


def extract_macho_pagesize(body: bytes) -> int | None:
    """Return AMFI CodeDirectory page size (e.g. 16384 or 4096) for an arm64 Mach-O, or None if not Mach-O."""
    if len(body) < 64 or body[:4] != b"\xcf\xfa\xed\xfe":
        return None
    ncmds = struct.unpack_from("<I", body, 16)[0]
    off = 32
    for _ in range(ncmds):
        if off + 8 > len(body):
            break
        cmd, cmdsize = struct.unpack_from("<II", body, off)
        if cmd == 0x1D and off + 16 <= len(body):
            doff, dsz = struct.unpack_from("<II", body, off + 8)
            sb = body[doff : doff + dsz]
            if len(sb) >= 12 and sb[:4] == b"\xfa\xde\x0c\xc0":
                nb = struct.unpack_from(">I", sb, 8)[0]
                for bi in range(nb):
                    btype, boff = struct.unpack_from(">II", sb, 12 + bi * 8)
                    if btype == 0 and boff + 40 <= len(sb):
                        return 1 << sb[boff + 39]
        off += cmdsize
    return 0


def build_root_policies_and_shngroot(
    zf: zipfile.ZipFile,
    work: Path,
    report,
    cancel_evt,
    rf: HttpRangeFile | None = None,
) -> tuple[Path, Path, Path]:
    """Download/decrypt OS, SystemOS, App directly onto userdata, vroot-hash & sign with fresh RSA-3072 key.

    Returns `(root_policies_bin, trusted_key_bin, owner_pub_pem)`.
    """
    ud = yudi_disk.resolve_macos_partition(PART_DIR)
    if not ud.exists():
        raise RuntimeError(f"Missing target macOS partition {ud}")
    if ud.is_block_device() and shutil.which("blockdev"):
        subprocess.run(["blockdev", "--setrw", str(ud)], check=False)
    if ud.is_block_device():
        ud_bytes = int(subprocess.check_output(["blockdev", "--getsize64", str(ud)], text=True).strip())
    else:
        ud_bytes = ud.stat().st_size
    scratch_off = ud_bytes - (16 << 30)  # Use upper 16 GiB tail of macOS partition as AEA staging buffer!
    if scratch_off < 32 << 30:
        raise RuntimeError(f"macOS partition {ud.name} too small ({ud_bytes} B) for in-place AEA staging (need >= 48 GiB)")

    # Generate fresh local ephemeral owner RSA-3072 key (always unlinked in finally!)
    priv = work / "owner.pem"
    pub = work / "owner-pub.pem"
    lba0_zeroed = False

    def ensure_lba0_invalidated() -> None:
        nonlocal lba0_zeroed
        if lba0_zeroed:
            return
        if cancel_evt and cancel_evt.is_set():
            raise RuntimeError("用户取消了下载")
        with ud.open("r+b", buffering=0) as f:
            f.seek(0)
            write_all(f, bytes(4096))
            f.flush()
            os.fsync(f.fileno())
        lba0_zeroed = True

    try:
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(priv)], check=True)
        subprocess.run(["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)], check=True)
        mod_line = subprocess.check_output(["openssl", "rsa", "-pubin", "-in", str(pub), "-modulus", "-noout"], text=True)
        modulus = bytes.fromhex(mod_line.strip().split("=", 1)[1])
        if len(modulus) != 384 or not (modulus[0] & 0x80) or not (modulus[-1] & 1):
            raise RuntimeError(f"Invalid RSA-3072 modulus length/bits ({len(modulus)} B)")
        anchor = b"VROOTKEY" + modulus + b"\x01\x00\x01"
        key_bin = work / "trusted-key.bin"
        key_bin.write_bytes(anchor)

        grand_total = 13_950_000_000
        base_done = 50 << 20
        signed_headers = []
        window_entries: list[tuple[str, int, int, bytes]] = []
        object_entries: list[tuple[str, int, int, bytes]] = []

        # Strictly monotonic per-volume percent bands:
        # OS download 14..50, decrypt+hash 50..60; SystemOS download 60..70, decrypt+hash 70..74; App 74..77.
        vol_pct_bands = {
            "OS": (14, 50, 56, 60),
            "SystemOS": (60, 70, 72, 74),
            "App": (74, 76, 76, 77),
        }

        for name, member, is_aea, vol_uuid, plain_sz, win_off, tbl_off, tbl_sz, expected_sha in SHNG_VOLUMES:
            dl_s, dl_e, dec_p, hash_p = vol_pct_bands.get(name, (14, 70, 72, 76))
            if is_aea:
                aea_sz = stream_ipsw_member_to_dev(
                    zf, member, ud, scratch_off, report, cancel_evt, base_done, grand_total,
                    pct_start=dl_s, pct_end=dl_e, rf=rf,
                )
                base_done += aea_sz
                report("assemble", dec_p)
                ensure_lba0_invalidated()
                subprocess.run(["/bin/losetup", "-d", "/dev/loop1"], stderr=subprocess.DEVNULL)
                subprocess.run(["/bin/losetup", "-r", "-o", str(scratch_off), "--sizelimit", str(aea_sz), "/dev/loop1", str(ud)], check=True)
                try:
                    import apple_aea
                    _, _, vals = apple_aea.metadata("/dev/loop1")
                    pem = apple_aea.fcs_key_pem(vals)
                    key = apple_aea.archive_key(vals, pem)
                    dec_sz, dec_sha = apple_aea.decrypt("/dev/loop1", str(ud), key, offset=win_off)
                finally:
                    subprocess.run(["/bin/losetup", "-d", "/dev/loop1"], stderr=subprocess.DEVNULL)
                if dec_sz != plain_sz or dec_sha != expected_sha:
                    raise RuntimeError(f"{name}: decrypted mismatch ({dec_sz} B, {dec_sha})")
            else:
                ensure_lba0_invalidated()
                got_sz = stream_ipsw_member_to_dev(
                    zf, member, ud, win_off, report, cancel_evt, base_done, grand_total,
                    pct_start=dl_s, pct_end=dl_e, rf=rf,
                )
                base_done += got_sz
                if got_sz != plain_sz:
                    raise RuntimeError(f"{name}: size mismatch ({got_sz} != {plain_sz})")

            # Hash window directly off UFS via /dev/loop1 with native ARM64 C vroot_fast!
            report("assemble", hash_p)
            subprocess.run(["/bin/losetup", "-d", "/dev/loop1"], stderr=subprocess.DEVNULL)
            subprocess.run(["/bin/losetup", "-r", "-o", str(win_off), "--sizelimit", str(plain_sz), "/dev/loop1", str(ud)], check=True)
            try:
                vroot_tbl = work / f"{name}.vroot"
                hdr_bin = work / f"{name}.hdr"
                sig_bin = work / f"{name}.sig"
                subprocess.run(["/bin/vroot_fast", "hash", "/dev/loop1", str(key_bin), vol_uuid, "1", str(vroot_tbl), str(hdr_bin)], check=True)
                subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(priv), "-out", str(sig_bin), str(hdr_bin)], check=True)
                sig_bytes = sig_bin.read_bytes()
                if len(sig_bytes) != 384:
                    raise RuntimeError(f"{name}: unexpected RSA-3072 signature size {len(sig_bytes)}")
                signed_hdr = hdr_bin.read_bytes() + sig_bytes
                signed_headers.append(signed_hdr)
                # Write .vroot hash table directly to its SHNGROOT v2 slot
                tbl_data = vroot_tbl.read_bytes()
                if len(tbl_data) != tbl_sz:
                    raise RuntimeError(f"{name}.vroot size mismatch: {len(tbl_data)} != {tbl_sz}")
                with ud.open("r+b", buffering=0) as f:
                    f.seek(tbl_off)
                    write_all(f, tbl_data)
                    os.fsync(f.fileno())
                window_entries.append((name, win_off, plain_sz, bytes.fromhex(expected_sha)))
                object_entries.append((f"{name}.vroot", tbl_off, len(tbl_data), hashlib.sha256(tbl_data).digest()))
                vroot_tbl.unlink(missing_ok=True)
            finally:
                subprocess.run(["/bin/losetup", "-d", "/dev/loop1"], stderr=subprocess.DEVNULL)

        # Atomically write exact 128-byte-entry 4096-byte SHNGROOT v2 header at offset 0 LAST, then read back & verify!
        shng = build_shngroot_v2_header(window_entries, object_entries, SHNGROOT_TOTAL_BYTES)
        verify_shngroot_v2_header(shng, SHNGROOT_TOTAL_BYTES)
        with ud.open("r+b", buffering=0) as f:
            f.seek(0)
            write_all(f, shng)
            f.flush()
            os.fsync(f.fileno())
            f.seek(0)
            readback = f.read(4096)
        if readback != shng:
            raise RuntimeError("SHNGROOT v2 readback mismatch after fsync on userdata")
        verify_shngroot_v2_header(readback, SHNGROOT_TOTAL_BYTES)

        # Pack VROOTB01 root-policies.bin (1712 B)
        hdr_bytes = 32 + 16 * len(signed_headers)
        cursor = hdr_bytes
        vroot_bundle = bytearray(struct.pack("<8sQQQ", b"VROOTB01", 1, len(signed_headers), hdr_bytes + sum(len(x) for x in signed_headers)))
        for item in signed_headers:
            vroot_bundle.extend(struct.pack("<QQ", cursor, len(item)))
            cursor += len(item)
        for item in signed_headers:
            vroot_bundle.extend(item)
        out_rp = work / "root-policies.bin"
        out_rp.write_bytes(bytes(vroot_bundle))
        return out_rp, key_bin, pub
    finally:
        priv.unlink(missing_ok=True)


def prelink_kernel_on_tablet(
    unprelinked: Path,
    kc_im4p: Path,
    out_macho: Path,
    work: Path,
    vroot_key: Path | None = None,
) -> Path:
    kc_raw = decompress_im4p_lzfse(kc_im4p, work / "kernelcache.decompressed", 200 << 20)
    nvt_fw = FW_DIR / "novatek_nt36532_m80_fw_csot.bin"
    zap_fw = FW_DIR / "a730_zap.mbn"
    if not nvt_fw.is_file() or not zap_fw.is_file():
        raise RuntimeError(f"Missing tablet vendor firmware ({nvt_fw.is_file()=}, {zap_fw.is_file()=})")
    cmd = [
        sys.executable, "/opt/yudi/scripts/local_prelink_yudi.py",
        "--unprelinked", str(unprelinked),
        "--unixnu-dir", str(UNIXNU_DIR),
        "--kernelcache", str(kc_raw),
        "--nvt-fw", str(nvt_fw),
        "--zap-fw", str(zap_fw),
        "--page-size", "16384",
        "--output", str(out_macho),
    ]
    if vroot_key is not None:
        cmd += ["--vroot-key", str(vroot_key)]
    subprocess.run(cmd, check=True)
    kc_raw.unlink(missing_ok=True)
    if b"__NATIVE_DATA\x00" in out_macho.read_bytes():
        raise RuntimeError(
            "ABORT: prelinked kernel.macho spilled native __DATA into LETHAL __NATIVE_DATA segment!"
        )
    return out_macho


def _verify_pongfat_blob(rd: bytes) -> None:
    import zlib
    if len(rd) < 4096 or rd[:8] != b"PONGFAT1":
        raise RuntimeError("Boot image payload missing PONGFAT1 header")
    _, pver, phdr, flen, fcrc = struct.unpack_from("<8sIIQI", rd, 0)
    fat = rd[phdr : phdr + flen]
    if pver != 1 or len(fat) != flen or (zlib.crc32(fat) & 0xFFFFFFFF) != fcrc:
        raise RuntimeError("Boot image PONGFAT1 CRC32 verification failed")


def verify_boot_image_before_flash(boot_img: Path, *, allow_stock_android: bool = False) -> None:
    """Hard pre-flash gate verifying Android boot v4/v3 header, 192 MiB ceiling, and YDSTART1/PONGFAT1 CRC32."""
    import gzip
    raw = boot_img.read_bytes()
    if len(raw) > BOOT_PARTITION_MAX_BYTES:
        raise RuntimeError(f"Refusing unsafe boot image ({len(raw)} B > {BOOT_PARTITION_MAX_BYTES} B)")
    if len(raw) < 8192 or raw[:8] != b"ANDROID!":
        raise RuntimeError("Refusing boot image with invalid ANDROID! header")
    yd = yudi_start_image.read(raw)
    if yd is not None:
        if "macos" not in yd or "uefi" not in yd:
            raise RuntimeError("YDSTART1 image missing macOS or UEFI payload")
        _verify_pongfat_blob(gzip.decompress(yd["macos"]))
        if "setup" in yd:
            _verify_pongfat_blob(gzip.decompress(yd["setup"]))
        return
    if allow_stock_android:
        info = yudi_start_image.inspect_boot_image(raw)
        if info.get("kind") == "android":
            return
        raise RuntimeError(f"Expected stock Android boot image, got {info.get('kind')!r}")
    ksz, rsz, _osv, hsz = struct.unpack_from("<4I", raw, 8)
    hver = struct.unpack_from("<I", raw, 40)[0]
    sigsz = struct.unpack_from("<I", raw, 1580)[0]
    if hver != 4 or hsz != 1584 or sigsz != 4096:
        raise RuntimeError(f"Invalid Android boot v4 fields (ver={hver}, hsz={hsz}, sigsz={sigsz})")
    roff = 4096 + ((ksz + 4095) // 4096) * 4096
    _verify_pongfat_blob(raw[roff : roff + rsz])


def write_boot_partition(boot_img: Path, slot: str, *, allow_stock_android: bool = False) -> None:
    """Flash boot_<slot> with full readback verification and automatic pre-flash rollback on mismatch."""
    verify_boot_image_before_flash(boot_img, allow_stock_android=allow_stock_android)
    target = PART_DIR / f"boot_{slot}"
    if not target.exists():
        raise RuntimeError(f"Missing target partition {target}")
    raw = boot_img.read_bytes()
    if target.is_block_device() and shutil.which("blockdev"):
        subprocess.run(["blockdev", "--setrw", str(target)], check=False)
    with target.open("rb") as f:
        backup = f.read(len(raw))
    try:
        with target.open("r+b", buffering=0) as f:
            write_all(f, raw)
            f.flush()
            os.fsync(f.fileno())
            f.seek(0)
            readback = f.read(len(raw))
        if readback != raw:
            raise RuntimeError(f"boot_{slot} full readback verification mismatch ({len(readback)} B)")
    except Exception:
        if backup:
            try:
                with target.open("r+b", buffering=0) as f:
                    write_all(f, backup)
                    f.flush()
                    os.fsync(f.fileno())
            except Exception:
                pass
        raise
    os.sync()


def _resolve_stage_bin(stage_bin: Path | None = None) -> Path | None:
    candidates = [
        stage_bin,
        START_STAGE_BIN,
        _REPO_ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin",
    ]
    for p in candidates:
        if p is not None and p.is_file():
            return p
    return None


def pack_dualboot_image(
    macos_boot_img: Path,
    slot: str,
    work: Path,
    *,
    default_system: str = "macos",
    timeout_s: int = 5,
    layout: str = "android-macos",
    version: str = BUNDLED_VERSION,
    stage_bin: Path | None = None,
    setup_img: Path | None = None,
    android_boot_bytes: bytes | None = None,
) -> Path:
    """Wrap a single-OS macOS boot image into YDSTART1 preserving stock Android boot & harvested touch FW."""
    stage_p = _resolve_stage_bin(stage_bin)
    if stage_p is None:
        return macos_boot_img
    boot_dev = PART_DIR / f"boot_{slot}"
    cur_raw = boot_dev.read_bytes() if boot_dev.exists() else b""
    existing_yd = yudi_start_image.read(cur_raw) if cur_raw else None

    android_arg = None
    if layout != "macos":
        if android_boot_bytes is not None:
            # Verify caller-supplied bytes are genuine Android/Linux (reject uefi_foreign!)
            if isinstance(android_boot_bytes, bytes):
                valid_ab = _extract_valid_android_boot(android_boot_bytes)
                if valid_ab is None:
                    raise RuntimeError("Supplied Android boot image is invalid or foreign UEFI; refusing dual-boot pack")
                android_arg = valid_ab
            else:
                android_arg = android_boot_bytes
        elif existing_yd is not None and "keep" in existing_yd and "android" in existing_yd:
            android_arg = {
                "android": existing_yd["android"],
                "ramdisk": existing_yd["ramdisk"],
                "page": existing_yd["page"],
                "keep": existing_yd["keep"],
            }
        else:
            disc = discover_android_boot(slot, part_dir=PART_DIR)
            if disc["bytes"] is not None:
                android_arg = disc["bytes"]
        if android_arg is None and layout in ("android-macos", "android-macos-coexist"):
            raise RuntimeError(
                "No valid Linux/Android boot image found in active or inactive boot slot; "
                "cannot assemble dual-boot YDSTART1"
            )

    setup_bytes = None
    if setup_img is not None and setup_img.is_file():
        setup_bytes = setup_img.read_bytes()
    elif SETUP_PONGFAT_PATH.is_file():
        setup_bytes = SETUP_PONGFAT_PATH.read_bytes()
    elif BUNDLED_SETUP_IMG.is_file():
        setup_bytes = BUNDLED_SETUP_IMG.read_bytes()
    elif existing_yd is not None and "setup" in existing_yd:
        import gzip
        setup_bytes = gzip.decompress(existing_yd["setup"])
    if setup_bytes is not None:
        setup_pf = yudi_start_image._extract_pongfat(setup_bytes)
        if b"yudi.wish=" not in setup_pf:
            raise RuntimeError("Embedded setup PONGFAT1 payload is missing fixed-width 'yudi.wish=' OTA slot")
        setup_bytes = setup_pf

    touch_fw_bytes = None
    tfw_path = FW_DIR / "novatek_nt36532_m80_fw_csot.bin"
    if tfw_path.is_file() and tfw_path.stat().st_size >= 4096:
        touch_fw_bytes = tfw_path.read_bytes()
    elif existing_yd is not None and "touch_fw" in existing_yd:
        touch_fw_bytes = existing_yd["touch_fw"]

    if android_arg is None and layout == "macos" and setup_bytes is None:
        return macos_boot_img

    macos_raw = macos_boot_img.read_bytes()
    yd_out = yudi_start_image.make(
        stage=stage_p.read_bytes(),
        uefi=macos_raw,
        macos_fat=macos_raw,
        android=android_arg,
        setup_fat=setup_bytes,
        touch_fw=touch_fw_bytes,
        about={"version": version, "layout": "android-macos" if android_arg is not None else layout},
        default_system=default_system,
        timeout_s=timeout_s,
    )
    out_path = work / "boot-out" / "boot-yudi-ydstart1.img"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(yd_out)
    return out_path


def run_update(
    report,
    cancel_evt,
    *,
    manifest: dict | None = None,
    custom_mirror: str | None = None,
    default_system: str | None = None,
    stage_bin: Path | None = None,
) -> bool:
    """Lossless on-tablet OTA update: rebuilds & flashes ONLY boot_<slot> without touching userdata/macos/metadata/SHNGDATA.

    Preserves the tablet's existing VROOTKEY trust anchor, stock Android boot (if dual-boot YDSTART1),
    and bypasses stale LOCAL_PREBUILTS when a newer yudi-ota-manifest.json is available.
    Returns `unmarked` (True if GPT slot-successful could not be marked, False on full success).
    """
    import merge_addon_trustcache as mtc
    report = MonotonicReporter(report)
    slot = current_slot()
    WORK.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(WORK / "boot-out", ignore_errors=True)
    report("check", 5)
    dtb = extract_stock_dtb_from_vendor_boot(slot, WORK / "yudi-stock.dtb")
    boot_dev = PART_DIR / f"boot_{slot}"
    cur_boot_info = yudi_start_image.inspect_boot_image(boot_dev.read_bytes()) if boot_dev.exists() else {}
    existing = extract_existing_boot_payload(slot, WORK)
    if "kernel.macho" not in existing or "kernel.macho.vroot" not in existing:
        raise RuntimeError("Existing boot payload missing kernel.macho or kernel.macho.vroot; use full install")
    existing_vroot_key = WORK / "existing-trusted-key.bin"
    existing_vroot_key.write_bytes(extract_vroot_key_from_kernel(existing["kernel.macho"]))
    verify_kernel_vroot_binding(existing["kernel.macho"], existing["kernel.macho.vroot"], existing_vroot_key)
    report("check", 10)

    pre = fetch_github_prebuilts(
        WORK,
        need_userland=True,
        report=report,
        cancel_evt=cancel_evt,
        manifest=manifest,
        prefer_online=True,
        custom_mirror=custom_mirror,
    )
    kc_total = 32_709_948
    report("download", 12, 0, kc_total, None, 10)
    rf = HttpRangeFile(IPSW_URL, cancel_evt=cancel_evt)
    with zipfile.ZipFile(rf) as zf:
        kc_im4p = extract_ipsw_member(
            zf, IPSW_SMALL["kernelcache"][0], WORK / "kernelcache.release.mac17j",
            report, cancel_evt, 0, kc_total, pct_start=12, pct_end=68,
        )
        if hashlib.sha256(kc_im4p.read_bytes()).hexdigest() != IPSW_SMALL["kernelcache"][1]:
            raise RuntimeError("Apple kernelcache SHA-256 mismatch!")

    report("assemble", 70)
    kernel_macho = prelink_kernel_on_tablet(
        pre["unprelinked"], kc_im4p, WORK / "kernel.macho", WORK, vroot_key=existing_vroot_key
    )
    verify_kernel_vroot_binding(kernel_macho, existing["kernel.macho.vroot"], existing_vroot_key)

    report("assemble", 88)
    # Patch existing ADT: maxvnodes=131072 + zero-cutout + SoC name + strip any legacy outside-memory
    # (clean Multi-RAM FD c3909726 auto-sizes high bank across 8/12/16 GB and does NOT implement outside-kept!)
    adt_out = WORK / "kernel.macho.adt"
    subprocess.run([
        sys.executable, "/opt/yudi/scripts/patch_yudi_adt.py",
        str(existing["kernel.macho.adt"]), "-o", str(adt_out),
        "--no-camera-housing", "--soc-name", "Snapdragon 8+ Gen 1",
        "--fairplay-defaults", "--identity-nvram", "--no-effaceable-storage", "--strip-outside-memory", "--maxvnodes", "131072", "--macos27-text-fixups",
    ], check=True)

    # Merge new open-source 16K GPU/userland entries (incl. TurnipMetal.bundle) onto existing addon,
    # preserving any existing device-side extras (e.g. BT firmware / bluetoothd), and merge CDHashes into trustcache!
    addon_out = WORK / "desktop-addon-clean.bin"
    tc_out = WORK / "kernel.macho.trustcache"
    existing_entries = (
        [e for e in read_addon(existing["kernel.macho.gpuaddon"]) if e[0] not in STRIPPED_LEGACY_PLISTS]
        if "kernel.macho.gpuaddon" in existing
        else []
    )
    target_ver = str((manifest or {}).get("version") or BUNDLED_VERSION)
    new_entries, new_cdhashes = collect_userland_addon_entries(
        pre["userland_dir"], include_modem_bt=True, release_version=target_ver
    )
    # If updating an older install whose addon lacked on-tablet Type0-patched bluetoothd, extract & patch it now.
    have_bt_daemon = any(e[0] == "sbin/bluetoothd" for e in existing_entries) or any(e[0] == "sbin/bluetoothd" for e in new_entries)
    if not have_bt_daemon:
        ud = yudi_disk.resolve_macos_partition(PART_DIR)
        if ud.exists():
            import yudi_bt_patcher
            subprocess.run(["modprobe", "apfs"], check=False)
            os_mp = WORK / "mnt-os-upd"
            os_mp.mkdir(parents=True, exist_ok=True)
            subprocess.run(["/bin/losetup", "-d", "/dev/loop3"], stderr=subprocess.DEVNULL)
            rc_lo = subprocess.run(
                ["/bin/losetup", "-r", "-o", str(SHNG_VOLUMES[0][5]), "--sizelimit", str(SHNG_VOLUMES[0][4]), "/dev/loop3", str(ud)],
                check=False,
            ).returncode
            if rc_lo == 0:
                try:
                    if subprocess.run(["mount", "-t", "apfs", "-o", "ro", "/dev/loop3", str(os_mp)], check=False).returncode == 0:
                        try:
                            bt_src = os_mp / "usr/sbin/bluetoothd"
                            if bt_src.is_file():
                                bt_signed, bt_cdhash = yudi_bt_patcher.patch_and_sign_bluetoothd(bt_src, WORK / "bt-patch-upd", page_size=16384)
                                new_entries.append(("sbin/bluetoothd", 0o755, bt_signed))
                                new_cdhashes.append(bt_cdhash)
                                print(f"[bluetooth] update patched tablet bluetoothd ({len(bt_signed)} B, cdhash={bt_cdhash.hex()})", flush=True)
                        finally:
                            subprocess.run(["umount", str(os_mp)], check=False)
                finally:
                    subprocess.run(["/bin/losetup", "-d", "/dev/loop3"], stderr=subprocess.DEVNULL)
    new_names = {e[0] for e in new_entries}
    merged_entries = [e for e in existing_entries if e[0] not in new_names] + new_entries
    write_addon(addon_out, merged_entries)
    if new_cdhashes:
        cdh_json = WORK / "update-cdhashes.json"
        cdh_json.write_text(json.dumps({"cdhashes": sorted({h.hex() for h in new_cdhashes})}), encoding="utf-8")
        mtc.merge_trustcache(existing["kernel.macho.trustcache"], cdh_json, tc_out, replace_owner=False)
    else:
        shutil.copy2(existing["kernel.macho.trustcache"], tc_out)
    if not mtc.valid_like_the_loader(tc_out.read_bytes()):
        raise RuntimeError("Updated trustcache failed ValidTrustCaches loader check")

    report("boot", 92)
    cmd = [
        sys.executable, "/opt/yudi/scripts/build_yudi_boot_image.py",
        "--bootshim", str(pre["bootshim"]),
        "--uefi-fd", str(pre["uefi_fd"]),
        "--stock-dtb", str(dtb),
        "--kernel-macho", str(kernel_macho),
        "--adt", str(adt_out),
        "--root-policies", str(existing["kernel.macho.vroot"]),
        "--trustcache", str(tc_out),
        "--mkbootimg", "/opt/yudi/mkbootimg_v4.py",
        "--out-dir", str(WORK / "boot-out"),
        "--size-mib", "188",
        "--kernel-args", f"{V110_KERNEL_ARGS} aks-data-identity=1",
    ]
    if addon_out.is_file():
        cmd += ["--gpu-addon", str(addon_out)]
    if "scratch-data.img" in existing:
        cmd += ["--data-ramdisk", str(existing["scratch-data.img"])]
    subprocess.run(cmd, check=True)
    report("boot", 96)
    if cancel_evt and cancel_evt.is_set():
        raise RuntimeError("用户取消了更新")
    raw_boot = WORK / "boot-out/boot-yudi-macos-26C5035r.img"
    final_boot = raw_boot
    def_sys = default_system or cur_boot_info.get("default_system", "macos")
    target_ver = str((manifest or {}).get("version") or BUNDLED_VERSION)
    # Wrap/upgrade into YDSTART1 for BOTH dual-boot AND single-OS whenever start.bin + setup are available
    if cur_boot_info.get("kind") == "ydstart1" or (PART_DIR / "macos").exists() or (
        _resolve_stage_bin(stage_bin) is not None and (SETUP_PONGFAT_PATH.is_file() or BUNDLED_SETUP_IMG.is_file())
    ):
        final_boot = pack_dualboot_image(
            raw_boot,
            slot,
            WORK,
            default_system=def_sys,
            layout=cur_boot_info.get("layout", "android-macos" if (PART_DIR / "macos").exists() else "macos"),
            version=target_ver,
            stage_bin=stage_bin,
        )
    write_boot_partition(final_boot, slot)
    if final_boot != raw_boot:
        raw_boot.unlink(missing_ok=True)
    report("boot", 98)
    marked_ok, mark_msg = boot_slot.mark_boot_slot(slot, backup_dir=WORK / "gpt-backup")
    print(f"[boot_slot] {mark_msg}", flush=True)
    os.sync()
    report("boot", 100)
    return not marked_ok


def extract_macho_cdhash(body: bytes) -> bytes | None:
    """Extract 20-byte AMFI CDHash directly from an arm64 Mach-O LC_CODE_SIGNATURE."""
    if len(body) < 64 or body[:4] != b"\xcf\xfa\xed\xfe":
        return None
    ncmds = struct.unpack_from("<I", body, 16)[0]
    off = 32
    for _ in range(ncmds):
        if off + 8 > len(body):
            break
        cmd, cmdsize = struct.unpack_from("<II", body, off)
        if cmd == 0x1D and off + 16 <= len(body):
            doff, dsz = struct.unpack_from("<II", body, off + 8)
            sb = body[doff : doff + dsz]
            if len(sb) >= 12 and sb[:4] == b"\xfa\xde\x0c\xc0":
                nb = struct.unpack_from(">I", sb, 8)[0]
                for bi in range(nb):
                    btype, boff = struct.unpack_from(">II", sb, 12 + bi * 8)
                    if btype == 0 and boff + 38 <= len(sb):
                        cdlen = struct.unpack_from(">I", sb, boff + 4)[0]
                        htype = sb[boff + 37]
                        cd = sb[boff : boff + cdlen]
                        return hashlib.sha256(cd).digest()[:20] if htype == 2 else hashlib.sha1(cd).digest()[:20]
        off += cmdsize
    return None


def compute_dbr_seed_identity(dbr_path: Path) -> tuple[int, str]:
    """Compute `(disk_bytes, sha256_hex)` matching RamBlock `SeedDisk.h` / liuqin `seed.py` (`SHNGSEED2`)."""
    blob = dbr_path.read_bytes()
    if len(blob) < 32:
        raise RuntimeError(f"DBRDISK1 seed too small: {dbr_path}")
    magic, version, page, size, count = struct.unpack_from("<8sIIQQ", blob, 0)
    if magic != b"DBRDISK1" or version != 1 or page != 4096 or count > 65536:
        raise RuntimeError(f"Invalid DBRDISK1 header in {dbr_path}: magic={magic!r}, ver={version}, page={page}, count={count}")
    pages: dict[int, bytes] = {}
    at, end = 32 + 16 * count, 0
    for idx in range(count):
        offset, length = struct.unpack_from("<QQ", blob, 32 + 16 * idx)
        if not length or ((offset | length) & 4095) or offset < end or offset + length > size or at + length > len(blob):
            raise RuntimeError(f"Corrupt DBRDISK1 run[{idx}] in {dbr_path}")
        for step in range(0, length, 4096):
            chunk = blob[at + step : at + step + 4096]
            if any(chunk):
                pages[(offset + step) // 4096] = chunk
        at += length
        end = offset + length
    if at != len(blob):
        raise RuntimeError(f"DBRDISK1 trailing bytes in {dbr_path}: {at} != {len(blob)}")
    digest = hashlib.sha256(b"SHNGSEED2" + struct.pack("<Q", size))
    for pno in sorted(pages):
        digest.update(struct.pack("<Q", pno) + pages[pno])
    return size, digest.hexdigest()


def init_shngdata_store(
    userdata_dev: Path,
    seed_bytes: int,
    identity_hex: str,
    *,
    userdata_bytes: int | None = None,
    root_img_bytes: int = SHNGROOT_TOTAL_BYTES,
    reserve_mib: int = SHNGDATA_RESERVE_MIB,
) -> int:
    """Initialize and CRC32-verify an empty SHNGDATA v1 store at the tail of `userdata` (liuqin `system.py:new_store`).

    Returns `first_lba` (4096-byte block index of the SHNGDATA header).
    """
    import zlib

    block = 4096
    if seed_bytes <= 0 or (seed_bytes % block) != 0:
        raise RuntimeError(f"Invalid SHNGDATA seed_bytes={seed_bytes}")
    ident_bytes = bytes.fromhex(identity_hex)
    if len(ident_bytes) != 32:
        raise RuntimeError(f"Invalid SHNGDATA identity length: {len(ident_bytes)}")

    fd = os.open(str(userdata_dev), os.O_RDWR)
    try:
        ud_bytes = userdata_bytes if userdata_bytes is not None else os.lseek(fd, 0, os.SEEK_END)
        pages = seed_bytes // block
        bitmap_blocks = (pages + 8 * block - 1) // (8 * block)
        reserve_blocks = (reserve_mib * 1024 * 1024) // block
        first = (ud_bytes // block) - reserve_blocks - (1 + bitmap_blocks + pages)
        min_first = ((root_img_bytes + block - 1) // block) + SHNGDATA_GUARD_BLOCKS
        if first < min_first:
            raise RuntimeError(
                f"SHNGDATA store overlaps SHNGROOT (first={first} < min={min_first}, ud={ud_bytes}, seed={seed_bytes})"
            )

        def pwrite_all(data: bytes, offset: int) -> None:
            view = memoryview(data)
            pos = offset
            while view:
                written = os.pwrite(fd, view, pos)
                if written <= 0:
                    raise RuntimeError(f"Short pwrite to {userdata_dev} at {pos}")
                view = view[written:]
                pos += written

        at = first * block
        # 0. Invalidate any stale legacy 200 GiB SHNGDATA header if different from our new first_lba
        legacy_pages = (200 << 30) // block
        legacy_bm = (legacy_pages + 8 * block - 1) // (8 * block)
        legacy_first = (ud_bytes // block) - reserve_blocks - (1 + legacy_bm + legacy_pages)
        if legacy_first != first and legacy_first >= min_first:
            if os.pread(fd, 8, legacy_first * block) == b"SHNGDATA":
                pwrite_all(bytes(block), legacy_first * block)
                os.fsync(fd)
        # 1. Invalidate any prior header first and flush
        pwrite_all(bytes(block), at)
        os.fsync(fd)
        # 2. Zero the entire dirty-page bitmap
        for start in range(0, bitmap_blocks, 1024):
            chunk_blocks = min(1024, bitmap_blocks - start)
            pwrite_all(bytes(chunk_blocks * block), at + block * (1 + start))
        os.fsync(fd)
        # 3. Write signed SHNGDATA v1 header (gen=1, CRC32 over bytes 0..59) and flush
        header = struct.pack("<8sIIQ32sI", b"SHNGDATA", 1, 64, pages, ident_bytes, 1)
        crc = zlib.crc32(header) & 0xFFFFFFFF
        hdr_block = (header + struct.pack("<I", crc)).ljust(block, b"\x00")
        pwrite_all(hdr_block, at)
        os.fsync(fd)
        # 4. Readback verification gate
        rb = os.pread(fd, 64, at)
        if (
            len(rb) != 64
            or rb[:8] != b"SHNGDATA"
            or (zlib.crc32(rb[:60]) & 0xFFFFFFFF) != struct.unpack_from("<I", rb, 60)[0]
            or struct.unpack_from("<Q", rb, 16)[0] != pages
            or rb[24:56] != ident_bytes
        ):
            raise RuntimeError(f"SHNGDATA readback verification FAILED at first_lba={first}")
        print(
            f"[SHNGDATA] initialized clean persistent store at first_lba={first} "
            f"(pages={pages} [{seed_bytes >> 30} GiB], bitmap={bitmap_blocks} blks, id={identity_hex[:16]}...)",
            flush=True,
        )
        return first
    finally:
        os.close(fd)


def build_owner_trustcache_module(hashes: list[bytes]) -> bytes:
    """Build a strictly-sorted DarwinBoot v2 owner trustcache module from 20-byte CDHashes."""
    uniq = sorted({h for h in hashes if len(h) == 20})
    uid = uuid.uuid5(uuid.NAMESPACE_URL, "org.yudi.nativemetal:" + "".join(h.hex() for h in uniq))
    return struct.pack("<I16sI", 2, uid.bytes, len(uniq)) + b"".join(h + bytes([2, 0, 0, 0]) for h in uniq)


def collect_userland_addon_entries(
    u_dir: Path,
    include_modem_bt: bool = True,
    *,
    release_version: str = BUNDLED_VERSION,
    fw_dir: Path = FW_DIR,
) -> tuple[list[tuple[str, int, bytes]], list[bytes]]:
    """Collect verified 16K open-source userland addon entries + all Mach-O CDHashes for trustcache."""
    addon_entries: list[tuple[str, int, bytes]] = []
    owner_cdhashes: list[bytes] = []
    seen_names: set[str] = set()
    for rel in sorted(u_dir.rglob("*")):
        if not rel.is_file():
            continue
        rstr = rel.relative_to(u_dir).as_posix().lstrip("./")
        body = rel.read_bytes()
        pg = extract_macho_pagesize(body)
        if pg is not None and pg != 16384:
            raise RuntimeError(
                f"ABORT: userland Mach-O {rstr} has AMFI codesign page={pg} (16K XNU requires page=16384)"
            )
        cdh = extract_macho_cdhash(body)
        if cdh:
            owner_cdhashes.append(cdh)
        if rstr.startswith("YudiStats.app/"):
            target_rel = "Applications/" + rstr
            if target_rel not in seen_names:
                addon_entries.append((target_rel, rel.stat().st_mode & 0o777, body))
                seen_names.add(target_rel)
        elif rstr.startswith(("Applications/", "GPUBundles/", "Library/", "bootshim/", "etc/", "lib/", "libexec/", "sbin/")) or rstr in (
            "bin/unixnu-osk",
            "bin/yudi-npu-cli",
            "bin/unixnu-absentd",
            "bin/yudi-init",
            "bin/yudi-prewarm.sh",
        ):
            if rstr not in STRIPPED_LEGACY_PLISTS:
                addon_entries.append((rstr, rel.stat().st_mode & 0o777, body))
                seen_names.add(rstr)
    # Whenever YudiStats.app is staged, guarantee its Aqua LaunchAgent plist is present for every-boot auto-start
    if any(n.startswith("Applications/YudiStats.app/") for n in seen_names) and "Library/LaunchAgents/com.yudi.stats.plist" not in seen_names:
        agent_plist = plistlib.dumps(
            {
                "Label": "com.yudi.stats",
                "ProgramArguments": ["/Applications/YudiStats.app/Contents/MacOS/YudiStats"],
                "RunAtLoad": True,
                "LimitLoadToSessionType": "Aqua",
                "KeepAlive": {"SuccessfulExit": False},
                "ProcessType": "Interactive",
                "ThrottleInterval": 5,
            },
            fmt=plistlib.FMT_XML,
        )
        addon_entries.append(("Library/LaunchAgents/com.yudi.stats.plist", 0o644, agent_plist))
        seen_names.add("Library/LaunchAgents/com.yudi.stats.plist")
    # Always stage authoritative zero-Python OTA CLI, boot prewarm init, & release metadata
    # (replaces any stale Python sbin/yudi-ota or older bin/yudi-init from prebuilt userland tarballs).
    ota_src = BUNDLED_OTA_CLI if BUNDLED_OTA_CLI.is_file() else (_REPO_ROOT / "tools" / "yudi-ota.sh")
    if ota_src.is_file():
        addon_entries = [e for e in addon_entries if e[0] != "sbin/yudi-ota"]
        addon_entries.append(("sbin/yudi-ota", 0o755, ota_src.read_bytes()))
        seen_names.add("sbin/yudi-ota")
    prewarm_src = BUNDLED_PREWARM_SH if BUNDLED_PREWARM_SH.is_file() else (_REPO_ROOT / "tools" / "tuning" / "yudi-prewarm.sh")
    if prewarm_src.is_file():
        prewarm_bytes = prewarm_src.read_bytes()
        replace_prewarm = {"bin/yudi-init", "bin/yudi-prewarm.sh", "Library/LaunchDaemons/com.yudi.prewarm.plist"}
        addon_entries = [e for e in addon_entries if e[0] not in replace_prewarm]
        for prewarm_rel in ("bin/yudi-init", "bin/yudi-prewarm.sh"):
            addon_entries.append((prewarm_rel, 0o755, prewarm_bytes))
            seen_names.add(prewarm_rel)
        addon_entries.append(("Library/LaunchDaemons/com.yudi.prewarm.plist", 0o644, build_prewarm_daemon_plist()))
        seen_names.add("Library/LaunchDaemons/com.yudi.prewarm.plist")
    rel_ver_clean = str(release_version or BUNDLED_VERSION).lstrip("v")
    rel_blob = json.dumps(
        {"version": rel_ver_clean, "device": "yudi", "channel": "stable"},
        indent=2,
    ).encode("utf-8") + b"\n"
    addon_entries = [e for e in addon_entries if e[0] != "etc/yudi-release.json"]
    addon_entries.append(("etc/yudi-release.json", 0o644, rel_blob))
    seen_names.add("etc/yudi-release.json")
    hidpi_rel = "Library/Displays/Contents/Resources/Overrides/DisplayVendorID-610/DisplayProductID-a00e"
    if hidpi_rel not in seen_names:
        addon_entries.append((hidpi_rel, 0o644, build_hidpi_override_xml()))
    if "GPUBundles/NativeAdrenoMetal.publish" not in seen_names and "gpu-turnip=1" not in V110_KERNEL_ARGS.split():
        addon_entries.append(("GPUBundles/NativeAdrenoMetal.publish", 0o644, b"1\n"))
    if "Library/User Template/Non_localized/.skipbuddy" not in seen_names:
        addon_entries.append(("Library/User Template/Non_localized/.skipbuddy", 0o644, b"\n"))
    if include_modem_bt:
        # Xiaomi Pad 6 Max 14 stores WCN6855 BT firmware (hpbtfw21.tlv + hpnv21g.*) in bluetooth_a:/image/
        # (fallback to /mnt/modem/image/ if present).
        bt_added: set[str] = set()
        searched = (Path("/mnt/bluetooth/image"), Path("/mnt/modem/image"))
        for fw_root in searched:
            if not fw_root.is_dir():
                continue
            for fw in sorted(fw_root.glob("hp*")):
                if fw.is_file() and fw.name not in bt_added:
                    addon_entries.append((f"firmware/qca/{fw.name}", 0o755, fw.read_bytes()))
                    bt_added.add(fw.name)
        print(f"[bluetooth] collected {len(bt_added)} WCN6855 BT firmware file(s): {sorted(bt_added)[:8]}", flush=True)
        if "hpbtfw21.tlv" not in bt_added:
            print(
                f"[bluetooth] WARN: hpbtfw21.tlv missing under {[str(p) for p in searched]} (collected={len(bt_added)}); "
                "Bluetooth controller firmware may fail to load until bluetooth_<slot> is accessible",
                flush=True,
            )
    vpu_rel = "firmware/qcom/sm8475/yudi/vpu20_4v.mbn"
    if vpu_rel not in seen_names:
        vpu_candidates = (fw_dir / "vpu20_4v.mbn", Path("/mnt/modem/image/vpu20_4v.mbn"))
        vpu_src = next((p for p in vpu_candidates if p.is_file() and p.stat().st_size > 4096), None)
        if vpu_src is not None:
            vpu_blob = vpu_src.read_bytes()
            addon_entries.append((vpu_rel, 0o644, vpu_blob))
            seen_names.add(vpu_rel)
            print(f"[video] packed {vpu_rel} from {vpu_src} ({len(vpu_blob)} B)", flush=True)
        else:
            print(
                f"[video] WARN: vpu20_4v.mbn not found under {[str(p) for p in vpu_candidates]}; "
                "VPU 2.0 video acceleration firmware omitted (non-fatal)",
                flush=True,
            )
    sensors_dir = fw_dir / "sensors"
    if sensors_dir.is_dir() and not sensors_dir.is_symlink():
        sns_packed = 0
        for top_name in ("sns_reg_config", "config.list"):
            sp = sensors_dir / top_name
            rel_s = f"firmware/sensors/{top_name}"
            if rel_s not in seen_names and not sp.is_symlink() and sp.is_file():
                addon_entries.append((rel_s, 0o644, sp.read_bytes()))
                seen_names.add(rel_s)
                sns_packed += 1
        for sub_name in ("config", "registry"):
            sub_dir = sensors_dir / sub_name
            if not sub_dir.is_dir() or sub_dir.is_symlink():
                continue
            for entry in sorted(sub_dir.iterdir(), key=lambda p: p.name):
                ename = entry.name
                if not ename or ename.startswith(".") or ".." in ename or entry.is_symlink() or not entry.is_file():
                    continue
                rel_s = f"firmware/sensors/{sub_name}/{ename}"
                if rel_s not in seen_names:
                    addon_entries.append((rel_s, 0o644, entry.read_bytes()))
                    seen_names.add(rel_s)
                    sns_packed += 1
        if sns_packed:
            print(f"[slpi] packed {sns_packed} SLPI sensor config file(s) from {sensors_dir}", flush=True)
    return addon_entries, owner_cdhashes


def run_install(
    report,
    cancel_evt,
    *,
    layout: str = "android-macos",
    android_gib: int | None = None,
    default_system: str = "macos",
    disk_path: str | Path | None = None,
    manifest: dict | None = None,
    custom_mirror: str | None = None,
    reinstall_only: bool = False,
    stage_bin: Path | None = None,
) -> bool:
    """Full clean on-tablet install (dual-boot or single-OS) or macOS-only reinstall.

    - layout == 'android-macos' (and not reinstall_only): splits LUN 0 GPT via yudi_disk.Storage.shared(android_gib)
      and wipes first 16 MiB of userdata & metadata so HyperOS boots cleanly after shrinking userdata.
    - reinstall_only == True: flashes ONLY the 'macos' partition and repacks YDSTART1 preserving
      stock Android boot, Android userdata, and metadata 100% untouched!
    Returns `unmarked` (True if GPT slot-successful could not be marked, False on full success).
    """
    import merge_addon_trustcache as mtc
    report = MonotonicReporter(report)
    slot = current_slot()
    WORK.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(WORK / "boot-out", ignore_errors=True)
    report("check", 5)

    # Backup stock Android boot to disk under WORK (never hold 192 MiB in RAM across 8 GB SKU install!)
    # Only backup when keeping Android (dual-boot/coexist or reinstall-macos); single-OS 'macos' wipes userdata.
    is_dual = layout in ("android-macos", "android-macos-coexist")
    stock_android_boot_path = WORK / "stock-android-boot.img"
    stock_android_boot_path.unlink(missing_ok=True)
    if is_dual or reinstall_only:
        disc = discover_android_boot(slot, part_dir=PART_DIR)
        if disc["bytes"] is not None:
            stock_android_boot_path.write_bytes(disc["bytes"])
            if disc.get("cross_slot_warning"):
                print(f"[boot] {disc['cross_slot_warning']}", flush=True)
        elif is_dual:
            raise RuntimeError("No valid Android boot image found on boot_a/boot_b for dual-boot installation")
        del disc

    blk = Path(disk_path) if disk_path else Path("/dev/sda")
    if not reinstall_only and blk.exists():
        if layout == "android-macos-coexist":
            storage = yudi_disk.Storage(blk)
            entries, ud_resized = storage.coexist_macos(int(android_gib) if android_gib is not None else None)
            storage.apply(entries)
            if ud_resized:
                yudi_disk.wipe_android_metadata(PART_DIR)
        elif layout == "android-macos" and android_gib is not None:
            storage = yudi_disk.Storage(blk)
            entries = storage.shared(int(android_gib), reclaim_foreign=True)
            storage.apply(entries)
            yudi_disk.wipe_android_metadata(PART_DIR)
        elif layout == "macos":
            storage = yudi_disk.Storage(blk)
            if storage.macos is not None or storage.foreign_parts:
                entries = storage.whole(reclaim_foreign=True)
                storage.apply(entries)

    dtb = extract_stock_dtb_from_vendor_boot(slot, WORK / "yudi-stock.dtb")

    report("download", 10, 0, 13_950_000_000, None, 900)
    pre = fetch_github_prebuilts(
        WORK,
        need_userland=True,
        report=report,
        cancel_evt=cancel_evt,
        manifest=manifest,
        prefer_online=False,
        custom_mirror=custom_mirror,
    )
    rf = HttpRangeFile(IPSW_URL, cancel_evt=cancel_evt)
    with zipfile.ZipFile(rf) as zf:
        small = {}
        for idx, (key, (member, sha)) in enumerate(IPSW_SMALL.items()):
            p = extract_ipsw_member(
                zf, member, WORK / Path(member).name, report, cancel_evt,
                15 << 20, 13_950_000_000, pct_start=10 + idx, pct_end=11 + idx,
            )
            if hashlib.sha256(p.read_bytes()).hexdigest() != sha:
                raise RuntimeError(f"Apple IPSW {member} SHA-256 mismatch!")
            small[key] = p
        root_policies, trusted_key_bin, owner_pub_pem = build_root_policies_and_shngroot(
            zf, WORK, report, cancel_evt, rf=rf,
        )

    report("assemble", 78)
    kernel_macho = prelink_kernel_on_tablet(
        pre["unprelinked"], small["kernelcache"], WORK / "kernel.macho", WORK, vroot_key=trusted_key_bin
    )
    verify_kernel_vroot_binding(kernel_macho, root_policies, trusted_key_bin, pub_pem=owner_pub_pem)

    # Build clean 128K-vnode multi-RAM ADT from open-source UniXNU yudi-base.adt with fresh per-tablet identity
    adt_out = WORK / "kernel.macho.adt"
    if pre.get("base_adt") and Path(pre["base_adt"]).is_file():
        import patch_yudi_adt as pa
        root_adt = pa.parse_adt(Path(pre["base_adt"]).read_bytes())
        import yudi_identity
        rnd = os.urandom(8)
        ser = yudi_identity.pad_serial(yudi_identity.serial_from_entropy(os.urandom(10)))
        mlb = yudi_identity.mlb_from_entropy(os.urandom(17))
        mac = yudi_identity.wifi_mac_from_chip_id(rnd)
        root_adt.set_property("serial-number", ser)
        root_adt.set_property("mlb-serial-number", yudi_identity.pad_mlb(mlb))
        ch = root_adt.find("/chosen")
        if ch is not None:
            ch.set_property("unique-chip-id", rnd)
            ch.set_property("mac-address-wifi0", mac)
        opts = root_adt.find("/options")
        if opts is not None:
            opts.set_property("MLB", mlb.encode("ascii"))
            opts.set_property("ROM", mac)
        tmp_adt = WORK / "yudi-base-unique.adt"
        tmp_adt.write_bytes(pa.serialize_adt(root_adt))
        adt_src = tmp_adt
    else:
        adt_src = decompress_im4p_lzfse(small["devicetree"], WORK / "apple-k114cap.adt", 4 << 20)
    subprocess.run([
        sys.executable, "/opt/yudi/scripts/patch_yudi_adt.py",
        str(adt_src), "-o", str(adt_out),
        "--no-camera-housing", "--soc-name", "Snapdragon 8+ Gen 1",
        "--fairplay-defaults", "--identity-nvram", "--no-effaceable-storage", "--strip-outside-memory", "--maxvnodes", "131072", "--macos27-text-fixups",
    ], check=True)

    # Build real ~20 MiB DBRDISK1 APFS Data seed from userdata's decrypted OS window (via apfs.ko + mkapfs)
    # and simultaneously extract the tablet's own Apple usr/sbin/bluetoothd for pure-Python Type0 patching!
    import yudi_bt_patcher
    import yudi_data_seed
    u_dir = pre["userland_dir"]
    ud = yudi_disk.resolve_macos_partition(PART_DIR)
    if ud.is_block_device():
        ud_bytes = int(subprocess.check_output(["blockdev", "--getsize64", str(ud)], text=True).strip())
    else:
        ud_bytes = ud.stat().st_size
    apple_bt_orig = WORK / "apple-bluetoothd-orig"
    apple_bt_orig.unlink(missing_ok=True)
    seed_out = yudi_data_seed.build_data_seed_from_os_window(
        userdata_dev=ud,
        os_win_off=SHNG_VOLUMES[0][5],
        os_win_sz=SHNG_VOLUMES[0][4],
        userdata_bytes=ud_bytes,
        out_dbr=WORK / "scratch-data.img",
        work_dir=WORK,
        userland_dir=u_dir,
        extract_bluetoothd_to=apple_bt_orig,
    )
    # Initialize clean CRC32-signed SHNGDATA v1 persistent store at the tail of userdata matching seed_out!
    seed_disk_bytes, seed_identity = compute_dbr_seed_identity(seed_out)
    init_shngdata_store(ud, seed_disk_bytes, seed_identity, userdata_bytes=ud_bytes)

    # Build clean NGPUADD2 addon from open-source 16K userland + HiDPI override + tablet's own BT firmware
    # + on-tablet Type0-patched & 16K-signed Apple bluetoothd (zero Apple binaries shipped in installer!).
    target_ver = str((manifest or {}).get("version") or BUNDLED_VERSION)
    addon_entries, owner_cdhashes = collect_userland_addon_entries(
        u_dir, include_modem_bt=True, release_version=target_ver
    )
    if apple_bt_orig.is_file():
        bt_signed, bt_cdhash = yudi_bt_patcher.patch_and_sign_bluetoothd(apple_bt_orig, WORK / "bt-patch", page_size=16384)
        addon_entries = [e for e in addon_entries if e[0] != "sbin/bluetoothd"]
        addon_entries.append(("sbin/bluetoothd", 0o755, bt_signed))
        owner_cdhashes.append(bt_cdhash)
        apple_bt_orig.unlink(missing_ok=True)
        print(f"[bluetooth] patched & 16K-signed tablet's own bluetoothd ({len(bt_signed)} B, cdhash={bt_cdhash.hex()})", flush=True)
    else:
        raise RuntimeError("Missing usr/sbin/bluetoothd on decrypted Apple OS volume")
    addon_out = WORK / "desktop-addon-clean.bin"
    write_addon(addon_out, addon_entries)

    # Build clean multi-module TrustCache (Apple's 3 IM4P trustcaches + owner CDHashes for ALL 16K userland Mach-Os)
    tc_mods = [parse_im4p_payload(small[k].read_bytes()) for k in ("tc_os", "tc_sys", "tc_app")]
    if owner_cdhashes:
        tc_mods.append(build_owner_trustcache_module(owner_cdhashes))
    cursor = 4 + 4 * len(tc_mods)
    starts = []
    for m in tc_mods:
        starts.append(cursor)
        cursor += len(m)
    tc_blob = struct.pack(f"<{1 + len(tc_mods)}I", len(tc_mods), *starts) + b"".join(tc_mods)
    if not mtc.valid_like_the_loader(tc_blob):
        raise RuntimeError("Generated TrustCache failed ValidTrustCaches loader check")
    tc_out = WORK / "kernel.macho.trustcache"
    tc_out.write_bytes(tc_blob)

    report("boot", 92)
    subprocess.run([
        sys.executable, "/opt/yudi/scripts/build_yudi_boot_image.py",
        "--bootshim", str(pre["bootshim"]),
        "--uefi-fd", str(pre["uefi_fd"]),
        "--stock-dtb", str(dtb),
        "--kernel-macho", str(kernel_macho),
        "--adt", str(adt_out),
        "--root-policies", str(root_policies),
        "--trustcache", str(tc_out),
        "--gpu-addon", str(addon_out),
        "--data-ramdisk", str(seed_out),
        "--mkbootimg", "/opt/yudi/mkbootimg_v4.py",
        "--out-dir", str(WORK / "boot-out"),
        "--size-mib", "188",
        "--kernel-args", f"{V110_KERNEL_ARGS} aks-data-identity=2",
    ], check=True)
    report("boot", 96)
    if cancel_evt and cancel_evt.is_set():
        raise RuntimeError("用户取消了安装")
    raw_boot = WORK / "boot-out/boot-yudi-macos-26C5035r.img"
    final_boot = raw_boot
    if layout in ("android-macos", "android-macos-coexist") or reinstall_only or (PART_DIR / "macos").exists() or (
        _resolve_stage_bin(stage_bin) is not None and (SETUP_PONGFAT_PATH.is_file() or BUNDLED_SETUP_IMG.is_file())
    ):
        target_ver = str((manifest or {}).get("version") or BUNDLED_VERSION)
        keep_android = (layout in ("android-macos", "android-macos-coexist") or reinstall_only)
        stock_android_bytes = (
            stock_android_boot_path.read_bytes() if (keep_android and stock_android_boot_path.is_file()) else None
        )
        eff_layout = layout if keep_android else "macos"
        eff_default = "macos" if eff_layout == "macos" else default_system
        final_boot = pack_dualboot_image(
            raw_boot,
            slot,
            WORK,
            default_system=eff_default,
            layout=eff_layout,
            version=target_ver,
            stage_bin=stage_bin,
            android_boot_bytes=stock_android_bytes,
        )
        stock_android_boot_path.unlink(missing_ok=True)
    write_boot_partition(final_boot, slot)
    if final_boot != raw_boot:
        raw_boot.unlink(missing_ok=True)
    report("boot", 98)
    marked_ok, mark_msg = boot_slot.mark_boot_slot(slot, backup_dir=WORK / "gpt-backup")
    print(f"[boot_slot] {mark_msg}", flush=True)
    os.sync()
    report("boot", 100)
    return not marked_ok


def run_reinstall_macos(
    report,
    cancel_evt,
    *,
    default_system: str = "macos",
    manifest: dict | None = None,
    custom_mirror: str | None = None,
    stage_bin: Path | None = None,
) -> bool:
    """Reinstall macOS onto the existing 'macos' partition ONLY; Android userdata & metadata are untouched."""
    if not (PART_DIR / "macos").exists():
        raise RuntimeError("Dual-boot 'macos' partition not found; use full install instead")
    return run_install(
        report,
        cancel_evt,
        layout="android-macos",
        android_gib=None,
        default_system=default_system,
        manifest=manifest,
        custom_mirror=custom_mirror,
        reinstall_only=True,
        stage_bin=stage_bin,
    )


def run_restore_android(report, cancel_evt, *, disk_path: str | Path | None = None) -> bool:
    """Restore byte-exact stock Android boot_<slot>, merge macos back into userdata, and wipe 16 MiB userdata/metadata."""
    report = MonotonicReporter(report)
    slot = current_slot()
    WORK.mkdir(parents=True, exist_ok=True)
    report("check", 10)
    boot_dev = PART_DIR / f"boot_{slot}"
    if not boot_dev.exists():
        raise RuntimeError(f"Missing {boot_dev}")
    cur_raw = boot_dev.read_bytes()
    restored_boot = yudi_start_image.android_boot(cur_raw)
    if cancel_evt and cancel_evt.is_set():
        raise RuntimeError("用户取消了还原")
    report("boot", 45)
    out_boot = WORK / f"restored-android-boot-{slot}.img"
    out_boot.write_bytes(restored_boot)
    write_boot_partition(out_boot, slot, allow_stock_android=True)
    out_boot.unlink(missing_ok=True)

    report("assemble", 70)
    blk = Path(disk_path) if disk_path else Path("/dev/sda")
    if blk.exists():
        storage = yudi_disk.Storage(blk)
        if storage.macos is not None:
            storage.apply(storage.whole())
    yudi_disk.wipe_android_metadata(PART_DIR)

    report("boot", 92)
    marked_ok, mark_msg = boot_slot.mark_boot_slot(slot, backup_dir=WORK / "gpt-backup")
    print(f"[boot_slot] {mark_msg}", flush=True)
    os.sync()
    report("boot", 100)
    return not marked_ok


def run_update_installer(
    report,
    cancel_evt,
    *,
    manifest: dict | None = None,
    custom_mirror: str | None = None,
) -> bool:
    """Download & SHA-256 verify newer setup PONGFAT1 / yudi-installer.img and persistently update
    ONLY the `setup` slot inside boot_<slot>'s YDSTART1 image (preserving macOS, Android, touch_fw, default_system).

    Returns `unmarked` (True if GPT slot-successful could not be marked, False on full success).
    """
    import gzip
    report = MonotonicReporter(report)
    slot = current_slot()
    WORK.mkdir(parents=True, exist_ok=True)
    report("check", 10)
    boot_dev = PART_DIR / f"boot_{slot}"
    if not boot_dev.exists():
        raise RuntimeError(f"Missing {boot_dev}")
    cur_raw = boot_dev.read_bytes()
    cur_yd = yudi_start_image.read(cur_raw)
    if cur_yd is None:
        raise RuntimeError(
            f"boot_{slot} is not a YDSTART1 image; cannot persistently update embedded installer. "
            "Run macOS 'update' first to upgrade boot_<slot> to YDSTART1."
        )
    if manifest is None:
        manifest = yudi_ota_common.fetch_ota_manifest(custom_mirror=custom_mirror)
    manifest = yudi_ota_common.validate_ota_manifest(manifest)
    asset = manifest["assets"].get("setup_pongfat1") or manifest["assets"].get("installer")
    if not asset:
        raise RuntimeError("OTA manifest does not include a 'setup_pongfat1' or 'installer' asset")
    dest = WORK / "yudi-installer-new.img"
    report("download", 20, 0, asset["size"], None, None)
    yudi_ota_common.download_verified(
        asset["url"],
        dest,
        expected_sha256=asset["sha256"],
        expected_size=asset["size"],
        custom_mirror=custom_mirror,
        cancel_evt=cancel_evt,
        on_progress=lambda d, t, r, eta: report("download", 20 + int(50 * d / max(1, t)), d, t, r, eta),
    )

    report("assemble", 75)
    setup_pf = yudi_start_image._extract_pongfat(dest.read_bytes())
    dest.unlink(missing_ok=True)
    if b"yudi.wish=" not in setup_pf:
        raise RuntimeError("Downloaded installer PONGFAT1 is missing fixed-width 'yudi.wish=' OTA slot")

    android_arg = None
    if "keep" in cur_yd and "android" in cur_yd:
        android_arg = {
            "android": cur_yd["android"],
            "ramdisk": cur_yd["ramdisk"],
            "page": cur_yd["page"],
            "keep": cur_yd["keep"],
        }
    about = dict(cur_yd.get("about") or {})
    about["installer_version"] = str(manifest["version"])
    updated_yd = yudi_start_image.make(
        stage=cur_yd["stage"],
        uefi=cur_yd["uefi"],
        macos_fat=gzip.decompress(cur_yd["macos"]),
        android=android_arg,
        setup_fat=setup_pf,
        touch_fw=cur_yd.get("touch_fw"),
        about=about,
        default_system=cur_yd["default_system"],
        timeout_s=cur_yd["timeout_ms"] // 1000,
        cmdline=cur_yd.get("cmdline", ""),
        page=cur_yd["page"],
        tail=cur_yd["tail"],
    )
    out_boot = WORK / f"boot-installer-upd-{slot}.img"
    out_boot.write_bytes(updated_yd)
    report("boot", 88)
    write_boot_partition(out_boot, slot)
    out_boot.unlink(missing_ok=True)
    marked_ok, mark_msg = boot_slot.mark_boot_slot(slot, backup_dir=WORK / "gpt-backup")
    print(f"[boot_slot] {mark_msg}", flush=True)
    os.sync()
    report("boot", 100)
    return not marked_ok
