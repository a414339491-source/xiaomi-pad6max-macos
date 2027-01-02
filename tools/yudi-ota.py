#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""In-macOS System-Level OTA & Dual-Boot Startup Disk CLI for Xiaomi Pad 6 Max 14 (yudi).

Compatible with macOS built-in /usr/bin/python3 (Python 3.9.6+, standard library only).
Installed at /private/var/ngpu/sbin/yudi-ota inside the macOS system addon.

Subcommands:
  yudi-ota status [--json]
  yudi-ota check [--json] [--manifest-url URL] [--proxy URL]
  yudi-ota set-next <macos|android|setup|menu|fastboot|none> [--reboot]
  yudi-ota start-ota [--yes] [--manifest-url URL] [--proxy URL]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

RELEASE_FILE = Path("/private/var/ngpu/etc/yudi-release.json")
DEFAULT_MANIFEST_URL = (
    "https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/latest/download/yudi-ota-manifest.json"
)
CN_MIRRORS: tuple[str, ...] = (
    "https://ghfast.top/",
    "https://gh-proxy.org/",
    "",
)
VALID_TARGETS = ("none", "macos", "android", "setup", "menu", "fastboot")
MIN_OTA_BATTERY_PCT = 30


def parse_version(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(v or ""))]
    return tuple(nums) if nums else (0,)


def is_newer(remote: str, current: str) -> bool:
    r, c = parse_version(remote), parse_version(current)
    w = max(len(r), len(c))
    return r + (0,) * (w - len(r)) > c + (0,) * (w - len(c))


def read_local_release(path: Path = RELEASE_FILE) -> dict:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"version": "1.2.0", "device": "yudi", "channel": "stable"}


def read_sysctl(name: str, default: str = "unknown") -> str:
    try:
        out = subprocess.check_output(["sysctl", "-n", name], text=True, stderr=subprocess.DEVNULL, timeout=3)
        return out.strip() or default
    except Exception:
        return default


def parse_pmset_battery(text: str) -> dict:
    """Parse `pmset -g batt` output into {'battery': int|None, 'charging': bool}."""
    charging = "AC Power" in text or "charging;" in text.lower() or "charged;" in text.lower()
    m = re.search(r"(\d{1,3})%", text)
    pct = max(0, min(100, int(m.group(1)))) if m else None
    return {"battery": pct, "charging": charging}


def read_macos_battery() -> dict:
    try:
        out = subprocess.check_output(["pmset", "-g", "batt"], text=True, stderr=subprocess.DEVNULL, timeout=4)
        return parse_pmset_battery(out)
    except Exception:
        return {"battery": None, "charging": True}


def check_battery_safe(batt: dict, min_pct: int = MIN_OTA_BATTERY_PCT) -> tuple[bool, str]:
    pct = batt.get("battery")
    charging = bool(batt.get("charging"))
    if pct is not None and pct < min_pct and not charging:
        return (
            False,
            f"电量过低（{pct}%，未接电源），为防止更新中断请连接充电器或充至 {min_pct}% 以上后重试。",
        )
    return True, ""


def fetch_manifest(
    url: str = DEFAULT_MANIFEST_URL,
    *,
    proxy: str | None = None,
    timeout: float = 10.0,
) -> tuple[dict, str]:
    """Fetch yudi-ota-manifest.json with CN mirror failover and optional HTTP proxy."""
    candidates = [f"{p}{url}" for p in CN_MIRRORS] if url.startswith("https://github.com/") else [url]
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        if proxy
        else urllib.request.build_opener()
    )
    last_err: Exception | None = None
    for cand in candidates:
        try:
            req = urllib.request.Request(cand, headers={"User-Agent": "yudi-ota-macos/1.2"})
            with opener.open(req, timeout=timeout) as resp:
                obj = json.loads(resp.read(2 << 20).decode("utf-8"))
            if obj.get("schema") != "yudi-ota-manifest/1" or not obj.get("version"):
                raise ValueError(f"invalid OTA manifest schema/version from {cand}")
            return obj, cand
        except Exception as err:
            last_err = err
    raise RuntimeError(f"无法获取在线更新清单：{last_err}") from last_err


def set_next_start(target: str) -> None:
    if target not in VALID_TARGETS:
        raise ValueError(f"invalid next_start target: {target!r}")
    subprocess.run(["sysctl", "-w", f"kern.yudi.next_start={target}"], check=True)
    os.sync()


def trigger_reboot() -> None:
    os.sync()
    subprocess.run(["sync"], check=False)
    r = subprocess.run(["shutdown", "-r", "now"], check=False)
    if r.returncode != 0:
        subprocess.run(
            ["osascript", "-e", 'tell application "System Events" to restart'],
            check=False,
        )


def cmd_status(args) -> int:
    rel = read_local_release(args.release_file)
    batt = read_macos_battery()
    info = {
        "version": rel.get("version", "1.2.0"),
        "device": rel.get("device", "yudi"),
        "boot_layout": read_sysctl("kern.yudi.boot_layout", "unknown"),
        "next_start": read_sysctl("kern.yudi.next_start", "none"),
        "battery": batt["battery"],
        "charging": batt["charging"],
        "qq_group": "513350424",
    }
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(f"Yudi macOS 版本: {info['version']} ({info['device']})")
        print(f"磁盘布局:        {info['boot_layout']}")
        print(f"下次启动目标:    {info['next_start']}")
        print(f"当前电量:        {info['battery']}% ({'充电中/外接电源' if info['charging'] else '电池供电'})")
        print(f"交流反馈 QQ 群:  {info['qq_group']} (小米pad6max onMac 交流群)")
    return 0


def cmd_check(args) -> int:
    rel = read_local_release(args.release_file)
    cur_ver = str(rel.get("version", "1.2.0"))
    manifest, mirror_used = fetch_manifest(args.manifest_url, proxy=args.proxy)
    rem_ver = str(manifest["version"])
    avail = is_newer(rem_ver, cur_ver)
    res = {
        "current_version": cur_ver,
        "remote_version": rem_ver,
        "update_available": avail,
        "changelog": manifest.get("changelog", ""),
        "mirror": mirror_used,
    }
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if avail:
            print(f"发现新版本: {rem_ver}（当前 {cur_ver}）")
            if res["changelog"]:
                print(f"更新说明: {res['changelog']}")
        else:
            print(f"当前已是最新版本 ({cur_ver})")
    return 0


def cmd_set_next(args) -> int:
    set_next_start(args.target)
    print(f"已设置下次启动目标为: {args.target}")
    if args.reboot:
        trigger_reboot()
    return 0


def cmd_start_ota(args) -> int:
    batt = read_macos_battery()
    ok, msg = check_battery_safe(batt)
    if not ok:
        print(f"ERROR: {msg}", file=sys.stderr)
        return 2
    if not args.yes:
        print("请传入 --yes 以确认重启进入在线 OTA 更新环境。", file=sys.stderr)
        return 1
    set_next_start("setup")
    print("已写入 PMK8350 SDAM 下次启动目标 (setup / yudi.wish=update)，正在重启进入无损 OTA 更新…")
    trigger_reboot()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--release-file", type=Path, default=RELEASE_FILE)
    sub = ap.add_subparsers(dest="cmd", required=True)

    st = sub.add_parser("status")
    st.add_argument("--json", action="store_true")

    ck = sub.add_parser("check")
    ck.add_argument("--json", action="store_true")
    ck.add_argument("--manifest-url", default=DEFAULT_MANIFEST_URL)
    ck.add_argument("--proxy", default=None)

    sn = sub.add_parser("set-next")
    sn.add_argument("target", choices=VALID_TARGETS)
    sn.add_argument("--reboot", action="store_true")

    ota = sub.add_parser("start-ota")
    ota.add_argument("--yes", action="store_true")
    ota.add_argument("--manifest-url", default=DEFAULT_MANIFEST_URL)
    ota.add_argument("--proxy", default=None)

    args = ap.parse_args(argv)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "check":
        return cmd_check(args)
    if args.cmd == "set-next":
        return cmd_set_next(args)
    if args.cmd == "start-ota":
        return cmd_start_ota(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
