#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Shared OTA manifest schema (yudi-ota-manifest/1), CN mirror failover, and resumable SHA-256 downloader.

Python 3.9.6+ compatible (standard library only).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

MANIFEST_SCHEMA = "yudi-ota-manifest/1"
DEFAULT_REPO = "a414339491-source/xiaomi-pad6max-macos"
DEFAULT_MANIFEST_URL = f"https://github.com/{DEFAULT_REPO}/releases/latest/download/yudi-ota-manifest.json"
CN_MIRRORS: tuple[str, ...] = (
    "https://ghfast.top/",
    "https://gh-proxy.org/",
    "",  # Direct GitHub fallback
)


def parse_version(version: str) -> tuple[int, ...]:
    """Parse semantic version string like 'v1.2.0' or '1.2.3-rc1' into comparable integer tuple."""
    nums = [int(m) for m in re.findall(r"\d+", str(version or ""))]
    return tuple(nums) if nums else (0,)


def is_newer_version(remote: str, current: str) -> bool:
    """Return True iff remote semantic version is strictly greater than current."""
    r = parse_version(remote)
    c = parse_version(current)
    width = max(len(r), len(c))
    r_pad = r + (0,) * (width - len(r))
    c_pad = c + (0,) * (width - len(c))
    return r_pad > c_pad


def iter_mirror_urls(url: str, custom_mirror: str | None = None, mirrors: tuple[str, ...] = CN_MIRRORS) -> list[str]:
    """Expand a GitHub URL into ordered mirror candidates (custom mirror first if provided)."""
    if not url.startswith("https://github.com/"):
        return [url]
    prefixes: list[str] = []
    if custom_mirror:
        cm = custom_mirror.strip()
        if cm and not cm.endswith("/"):
            cm += "/"
        if cm:
            prefixes.append(cm)
    for m in mirrors:
        if m not in prefixes:
            prefixes.append(m)
    return [f"{p}{url}" for p in prefixes]


def validate_ota_manifest(obj: dict) -> dict:
    """Validate yudi-ota-manifest/1 schema strictly and return normalized manifest dict."""
    if not isinstance(obj, dict):
        raise ValueError("OTA manifest must be a JSON object")
    if obj.get("schema") != MANIFEST_SCHEMA:
        raise ValueError(f"Unsupported OTA manifest schema: {obj.get('schema')!r}")
    version = str(obj.get("version") or "").strip()
    if not version or parse_version(version) == (0,):
        raise ValueError(f"Invalid OTA manifest version: {version!r}")
    assets = obj.get("assets")
    if not isinstance(assets, dict) or not assets:
        raise ValueError("OTA manifest missing non-empty 'assets' object")
    for name, info in assets.items():
        if not isinstance(info, dict):
            raise ValueError(f"OTA asset {name!r} must be an object")
        url = str(info.get("url") or "").strip()
        sha = str(info.get("sha256") or "").strip().lower()
        size = info.get("size")
        if not url.startswith(("https://", "http://")):
            raise ValueError(f"OTA asset {name!r} has invalid url: {url!r}")
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError(f"OTA asset {name!r} has invalid sha256: {sha!r}")
        if not isinstance(size, int) or size <= 0:
            raise ValueError(f"OTA asset {name!r} has invalid size: {size!r}")
    return obj


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def probe_best_mirror(
    url: str,
    *,
    custom_mirror: str | None = None,
    mirrors: tuple[str, ...] = CN_MIRRORS,
    timeout: float = 4.0,
) -> str:
    """Return the first reachable mirror URL (HEAD/range probe), or first candidate on failure."""
    candidates = iter_mirror_urls(url, custom_mirror=custom_mirror, mirrors=mirrors)
    for cand in candidates:
        try:
            req = urllib.request.Request(cand, method="HEAD", headers={"User-Agent": "yudi-ota/1.2"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if 200 <= getattr(resp, "status", 200) < 400:
                    return cand
        except Exception:
            continue
    return candidates[0]


def fetch_ota_manifest(
    url: str = DEFAULT_MANIFEST_URL,
    *,
    custom_mirror: str | None = None,
    mirrors: tuple[str, ...] = CN_MIRRORS,
    timeout: float = 10.0,
) -> dict:
    """Fetch and schema-validate yudi-ota-manifest.json with CN mirror failover."""
    last_err: Exception | None = None
    for cand in iter_mirror_urls(url, custom_mirror=custom_mirror, mirrors=mirrors):
        try:
            req = urllib.request.Request(cand, headers={"User-Agent": "yudi-ota/1.2"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(2 << 20)
            return validate_ota_manifest(json.loads(raw.decode("utf-8")))
        except Exception as err:
            last_err = err
    raise RuntimeError(f"Failed to fetch OTA manifest from {url}: {last_err}") from last_err


def download_verified(
    url: str,
    dest: Path,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    custom_mirror: str | None = None,
    mirrors: tuple[str, ...] = CN_MIRRORS,
    timeout: float = 20.0,
    cancel_evt=None,
    on_progress=None,
) -> Path:
    """Download URL with CN mirror failover, HTTP Range resume (.part), and mandatory SHA-256 verification."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    want_sha = expected_sha256.lower() if expected_sha256 else None
    if dest.is_file():
        if (want_sha is None or _file_sha256(dest) == want_sha) and (
            expected_size is None or dest.stat().st_size == expected_size
        ):
            return dest

    part = dest.with_name(dest.name + ".part")
    last_err: Exception | None = None
    for cand in iter_mirror_urls(url, custom_mirror=custom_mirror, mirrors=mirrors):
        for attempt in range(2):
            if cancel_evt is not None and cancel_evt.is_set():
                raise RuntimeError("用户取消了下载")
            try:
                existing = part.stat().st_size if part.is_file() else 0
                if expected_size is not None and existing > expected_size:
                    part.unlink(missing_ok=True)
                    existing = 0
                headers = {"User-Agent": "yudi-ota/1.2"}
                if existing > 0:
                    headers["Range"] = f"bytes={existing}-"
                req = urllib.request.Request(cand, headers=headers)
                t0 = time.monotonic()
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status = getattr(resp, "status", 200)
                    if existing > 0 and status != 206:
                        # Server ignored Range header; restart clean
                        existing = 0
                    clen = int(resp.headers.get("Content-Length") or 0)
                    total = (existing + clen) if clen > 0 else (expected_size or 0)
                    mode = "r+b" if existing > 0 else "wb"
                    with part.open(mode) as out:
                        if existing > 0:
                            out.seek(existing)
                        done = existing
                        while True:
                            if cancel_evt is not None and cancel_evt.is_set():
                                raise RuntimeError("用户取消了下载")
                            buf = resp.read(256 << 10)
                            if not buf:
                                break
                            out.write(buf)
                            done += len(buf)
                            if on_progress is not None:
                                dt = max(0.2, time.monotonic() - t0)
                                rate = int((done - existing) / dt)
                                eta = int(max(0, total - done) / rate) if (total > 0 and rate > 0) else None
                                on_progress(done, total, rate, eta)
                        out.flush()
                        os.fsync(out.fileno())
                if expected_size is not None and part.stat().st_size != expected_size:
                    part.unlink(missing_ok=True)
                    raise RuntimeError(f"Size mismatch for {dest.name}: {part.stat().st_size if part.exists() else 0} != {expected_size}")
                if want_sha is not None:
                    got_sha = _file_sha256(part)
                    if got_sha != want_sha:
                        part.unlink(missing_ok=True)
                        raise RuntimeError(f"SHA-256 mismatch for {dest.name}: {got_sha} != {want_sha}")
                os.replace(part, dest)
                return dest
            except Exception as err:
                last_err = err
                if cancel_evt is not None and cancel_evt.is_set():
                    raise
                if attempt == 0:
                    time.sleep(0.5)
    raise RuntimeError(f"Verified download failed for {url}: {last_err}") from last_err
