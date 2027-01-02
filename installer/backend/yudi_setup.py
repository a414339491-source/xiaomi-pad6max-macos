#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""On-tablet LVGL Touch Installer controller for Xiaomi Pad 6 Max 14 (yudi).

Drives /bin/yudi-installer-ui via line-delimited JSON on stdin/stdout, joins Wi-Fi
via /bin/yudi-net (with 5 GHz prioritization), enforces low-battery safety gates (<30%
unplugged), and executes dual-boot GPT management + zero-compile macOS 27.3 assembly,
lossless OTA updates, macOS reinstall, installer self-update, and byte-exact Android restore.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

os.environ.setdefault("CRYPTOGRAPHY_OPENSSL_NO_LEGACY", "1")
os.environ.setdefault("SSL_CERT_FILE", "/etc/ssl/certs/ca-certificates.crt")
os.environ.setdefault("GCONV_PATH", "/usr/lib/aarch64-linux-gnu/gconv")

sys.path.insert(0, "/opt/yudi")
_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1] if len(_HERE.parents) >= 2 else _HERE
if str(_HERE) not in sys.path:
    sys.path.append(str(_HERE))
if str(_REPO_ROOT / "scripts") not in sys.path:
    sys.path.append(str(_REPO_ROOT / "scripts"))

import boot_slot  # noqa: E402
import yudi_assemble  # noqa: E402
import yudi_disk  # noqa: E402
import yudi_ota_common  # noqa: E402
import yudi_start_image  # noqa: E402

UI_BIN = "/bin/yudi-installer-ui"
FONT_PATH = "/opt/yudi/NotoSansCJKsc-Regular.otf"
LOG_PATH = Path("/run/yudi/setup.log")
VERSION = "1.2.0"
MACOS_LABEL = "27.3 (26C5035r)"
MIN_BATTERY_PCT = 30
SUPPORTED_MODES = ("install", "reinstall-macos", "update", "update-installer", "restore-android")


def _read_sysfs_text(path: str | os.PathLike[str], max_bytes: int = 65536) -> str | None:
    """Read sysfs/procfs text safely without Python buffered I/O EAGAIN TypeError."""
    fd = -1
    buf = bytearray()
    try:
        fd = os.open(os.fspath(path), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        while len(buf) < max_bytes:
            chunk = os.read(fd, min(4096, max_bytes - len(buf)))
            if not chunk:
                break
            if isinstance(chunk, (bytes, bytearray)):
                buf.extend(chunk)
    except OSError:
        if not buf:
            return None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    return bytes(buf).decode("utf-8", errors="ignore")


def detect_ram_gib(meminfo_path: str | os.PathLike[str] = "/proc/meminfo") -> int:
    """Map Linux MemTotal back to Xiaomi Pad 6 Max 14 physical RAM SKU (8 / 12 / 16 GB)."""
    try:
        text = _read_sysfs_text(meminfo_path)
        if text is None:
            return 12
        for line in text.splitlines():
            if line.startswith("MemTotal:"):
                gib = int(line.split()[1]) / (1024.0 * 1024.0)
                if gib <= 8.5:
                    return 8
                if gib <= 12.8:
                    return 12
                return 16
    except Exception:
        pass
    return 12


def read_battery_status(
    ps_dir: str | os.PathLike[str] = "/sys/class/power_supply",
    udc_dir: str | os.PathLike[str] = "/sys/class/udc",
) -> dict:
    """Read real /sys/class/power_supply battery percentage & charging state, with UDC fallback."""
    ps_root = Path(ps_dir)
    capacity: int | None = None
    charging: bool | None = None
    usb_online = False

    if ps_root.is_dir():
        for entry in sorted(ps_root.iterdir()):
            if not entry.is_dir():
                continue
            raw_type = _read_sysfs_text(entry / "type")
            if raw_type is None:
                continue
            ptype = raw_type.strip().lower()
            if ptype == "battery":
                raw_cap = _read_sysfs_text(entry / "capacity")
                if raw_cap is not None:
                    try:
                        capacity = max(0, min(100, int(raw_cap.strip())))
                    except ValueError:
                        pass
                raw_st = _read_sysfs_text(entry / "status")
                if raw_st is not None:
                    st = raw_st.strip().lower()
                    if st in ("charging", "full"):
                        charging = True
                    elif st in ("discharging", "not charging"):
                        charging = False
            elif ptype in ("usb", "mains"):
                raw_online = _read_sysfs_text(entry / "online")
                if raw_online is not None and raw_online.strip() == "1":
                    usb_online = True

    if charging is None:
        if usb_online:
            charging = True
        else:
            udc_root = Path(udc_dir)
            if udc_root.is_dir():
                for udc in udc_root.iterdir():
                    raw_state = _read_sysfs_text(udc / "state")
                    if raw_state is not None and raw_state.strip().lower() == "configured":
                        charging = True
                        break
            if charging is None:
                charging = False

    return {"battery": capacity, "charging": bool(charging)}


def check_battery_gate(battery_info: dict, min_pct: int = MIN_BATTERY_PCT) -> tuple[bool, str]:
    """Enforce >= 30% battery or active charger before destructive partition/flash operations."""
    pct = battery_info.get("battery")
    charging = bool(battery_info.get("charging"))
    if pct is not None and pct < min_pct and not charging:
        return (
            False,
            f"电量过低（当前 {pct}%，未连接电源）。请连接充电器或将电量充至 {min_pct}% 以上后再继续。",
        )
    return True, ""


def haptics_pulse(ms: int = 35, leds_dir: str | os.PathLike[str] = "/sys/class/leds") -> bool:
    """Hardware-safe optional haptic feedback pulse; silent no-op when vibrator sysfs is absent."""
    ms = max(10, min(200, int(ms)))
    vib = Path(leds_dir) / "vibrator"
    if not vib.is_dir():
        return False
    try:
        dur = vib / "duration"
        act = vib / "activate"
        if dur.is_file() and act.is_file():
            dur.write_text(f"{ms}\n", encoding="utf-8")
            act.write_text("1\n", encoding="utf-8")
            return True
    except OSError:
        return False
    return False


def detect_installer_wish(cmdline_path: str | os.PathLike[str] = "/proc/cmdline") -> str | None:
    """Detect yudi.wish=<action> (e.g. 'update') from INSTALLER_WISH env or /proc/cmdline."""
    env_wish = (os.environ.get("INSTALLER_WISH") or "").strip()
    if env_wish:
        return env_wish
    text = _read_sysfs_text(cmdline_path)
    if text is not None:
        m = re.search(r"(?:^|\s)yudi\.wish=([A-Za-z0-9_-]+)", text)
        if m:
            return m.group(1)
    return None


def read_device_info(
    *,
    meminfo_path: str | os.PathLike[str] = "/proc/meminfo",
    ps_dir: str | os.PathLike[str] = "/sys/class/power_supply",
    part_dir: str | os.PathLike[str] = "/dev/disk/by-partlabel",
    disk_path: str | os.PathLike[str] = "/dev/sda",
    udc_dir: str | os.PathLike[str] = "/sys/class/udc",
    cmdline_path: str | os.PathLike[str] = "/proc/cmdline",
    sda_size_path: str | os.PathLike[str] = "/sys/class/block/sda/size",
) -> dict:
    ram_gb = detect_ram_gib(meminfo_path)

    disk_gb = 256
    try:
        raw_sec = _read_sysfs_text(sda_size_path)
        if raw_sec is not None:
            sec = int(raw_sec.strip())
            gb = round(sec * 512 / (1000 ** 3))
            disk_gb = 1024 if gb > 700 else (512 if gb > 350 else 256)
    except Exception:
        pass

    pdir = Path(part_dir)
    slot = "a"
    try:
        slot = boot_slot.active_slot()
    except Exception:
        pass

    boot_info: dict = {}
    boot_p = pdir / f"boot_{slot}"
    try:
        if boot_p.exists():
            boot_info = yudi_start_image.inspect_boot_image(boot_p.read_bytes())
    except Exception:
        pass

    has_macos_part = (pdir / "macos").exists()
    macos_dev = yudi_disk.resolve_macos_partition(pdir)
    has_shngroot = False
    try:
        if macos_dev.exists():
            with macos_dev.open("rb") as f:
                has_shngroot = f.read(8) == b"SHNGROOT"
    except Exception:
        pass

    installed = None
    systems = ["android"]
    layout = "android"
    if has_macos_part and has_shngroot:
        layout = "android-macos"
        systems = ["android", "macos"]
        def_sys = boot_info.get("default_system", "macos")
        inst_ver = boot_info.get("version", VERSION)
        installed = {
            "version": inst_ver,
            "layout": layout,
            "default_system": def_sys,
            "finished": True,
            "boot": {
                "default": def_sys,
                "systems": ["macos", "android"],
                "saved": False,
                "version": inst_ver,
            },
        }
    elif has_shngroot:
        layout = "macos"
        systems = ["macos"]
        inst_ver = boot_info.get("version", "1.1.0")
        installed = {
            "version": inst_ver,
            "layout": layout,
            "default_system": "macos",
            "finished": True,
            "boot": {
                "default": "macos",
                "systems": ["macos"],
                "saved": False,
                "version": inst_ver,
            },
        }

    batt = read_battery_status(ps_dir=ps_dir, udc_dir=udc_dir)
    usable_gib = max(96, int(disk_gb * 0.86))
    foreign_parts: list[str] = []
    coexist_plan: dict = {"possible": False, "strategy": "insufficient_space", "macos_gib": 0, "android_gib": 0, "foreign_names": []}
    try:
        blk_p = Path(disk_path)
        if blk_p.exists():
            st = yudi_disk.Storage(blk_p)
            usable_gib = st.room_gib
            foreign_parts = [p.name for p in st.foreign_parts]
            coexist_plan = st.coexist_plan()
    except Exception:
        pass

    android_disc = yudi_assemble.discover_android_boot(slot, part_dir=pdir)
    android_boot_source = android_disc.get("source", "none")
    cross_slot_warning = android_disc.get("cross_slot_warning")

    return {
        "model": "Xiaomi Pad 6 Max 14 (yudi / SM8475)",
        "ram_gb": ram_gb,
        "disk_gb": disk_gb,
        "usable_gib": usable_gib,
        "slot": slot,
        "layout": layout,
        "battery": batt["battery"],
        "charging": batt["charging"],
        "systems": systems,
        "installed": installed,
        "boot_kind": boot_info.get("kind", "unknown"),
        "default_system": boot_info.get("default_system", "macos"),
        "presets": yudi_disk.partition_presets(usable_gib),
        "wish": detect_installer_wish(cmdline_path),
        "foreign_parts": foreign_parts,
        "coexist_plan": coexist_plan,
        "android_boot_source": android_boot_source,
        "cross_slot_warning": cross_slot_warning,
    }


class InstallerApp:
    def __init__(self, *, info: dict | None = None, spawn_ui: bool = True, send_cb=None) -> None:
        self.lock = threading.Lock()
        self.info = info if info is not None else read_device_info()
        self.mode = "update" if self.info.get("wish") == "update" else "install"
        if self.info.get("android_boot_source") == "none":
            self.layout = "macos"
        else:
            self.layout = "android-macos"
        self.android_gib: int = self.info["presets"][1]["android_gib"]  # balanced preset default
        self.default_system = self.info.get("default_system", "macos")
        self.custom_mirror: str | None = None
        self.remote_manifest: dict | None = None
        self.cur_screen = "welcome"
        self.networks: list[dict] = []
        self.connected_ssid: str | None = None
        self.proxy: str = ""
        self.cancel_evt = threading.Event()
        self._tx_active = False
        self._tx_phase = "idle"
        self._tx_ever_wrote = False
        self._want_wifi_after_cancel = False
        self._gpt_damaged = False
        self._update_check_result: dict | None = None
        self._send_cb = send_cb
        self.ui = None

        if spawn_ui:
            cmd = [UI_BIN, "--lang", "zh"]
            if Path(FONT_PATH).is_file():
                cmd += ["--font", FONT_PATH]
            self.ui = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=sys.stderr,
                text=True,
                bufsize=1,
            )

    def _send_locked(self, obj: dict) -> None:
        if "screen" in obj:
            self.cur_screen = obj["screen"]
        if self._send_cb is not None:
            self._send_cb(obj)
        elif self.ui is not None and self.ui.stdin:
            self.ui.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self.ui.stdin.flush()

    def send(self, obj: dict) -> None:
        with self.lock:
            self._send_locked(obj)

    def available_modes(self) -> list[str]:
        inst = self.info.get("installed")
        if inst and inst.get("layout") == "android-macos":
            return ["update", "reinstall-macos", "restore-android", "update-installer"]
        if inst:
            return ["update", "install", "update-installer"]
        return ["install", "update-installer"]

    def _build_welcome_payload(self, update_check: dict | None = None) -> dict:
        return {
            "screen": "welcome",
            "device": {
                "model": self.info["model"],
                "ram_gb": self.info["ram_gb"],
                "disk_gb": self.info["disk_gb"],
                "usable_gib": self.info["usable_gib"],
                "battery": self.info["battery"],
                "charging": self.info["charging"],
                "systems": self.info["systems"],
                "layout": self.info["layout"],
                "default_system": self.default_system,
            },
            "version": VERSION,
            "macos": MACOS_LABEL,
            "installed": self.info["installed"],
            "modes": self.available_modes(),
            "presets": self.info["presets"],
            "wish": self.info.get("wish"),
            "change": None,
            "update_check": update_check,
        }

    def show_welcome(self, update_check: dict | None = None) -> None:
        batt = read_battery_status()
        with self.lock:
            self._update_check_result = update_check
            self.info.update(batt)
            self._send_locked(self._build_welcome_payload(update_check=update_check))

    def _refresh_welcome_if_active(self, batt: dict, update_check: dict | None = None) -> bool:
        with self.lock:
            if self.cur_screen != "welcome" or self._tx_active or self._gpt_damaged:
                return False
            self.info.update(batt)
            uc = update_check if update_check is not None else self._update_check_result
            self._send_locked(self._build_welcome_payload(update_check=uc))
            return True

    def _poll_late_battery(
        self,
        attempts: int = 8,
        interval_s: float = 1.0,
        ps_dir: str | os.PathLike[str] = "/sys/class/power_supply",
        udc_dir: str | os.PathLike[str] = "/sys/class/udc",
    ) -> bool:
        for _ in range(attempts):
            with self.lock:
                if self.cur_screen != "welcome" or self._tx_active or self._gpt_damaged:
                    return False
            if interval_s > 0:
                time.sleep(interval_s)
            batt = read_battery_status(ps_dir=ps_dir, udc_dir=udc_dir)
            if batt.get("battery") is not None:
                return self._refresh_welcome_if_active(batt)
        return False

    def scan_wifi(self) -> list[dict]:
        nets = []
        try:
            out = subprocess.check_output(["/bin/yudi-net", "scan"], text=True, stderr=subprocess.PIPE, timeout=25)
            for line in out.splitlines():
                line = line.strip()
                if line.startswith("{"):
                    nets.append(json.loads(line))
        except Exception as e:
            print(f"[wifi] scan error: {e}", flush=True)
        self.networks = nets
        return nets

    def show_layouts(self) -> None:
        usable = int(self.info["usable_gib"])
        a_gib = max(yudi_disk.LEAST_ANDROID_GIB, min(usable - yudi_disk.LEAST_MACOS_GIB, int(self.android_gib)))
        self.android_gib = a_gib
        m_gib = usable - a_gib
        has_android_boot = self.info.get("android_boot_source", "active_slot") != "none"
        foreign_parts = self.info.get("foreign_parts") or []
        coexist = self.info.get("coexist_plan") or {}

        options: list[dict] = []
        hint: str | None = None
        if has_android_boot:
            if foreign_parts and coexist.get("possible"):
                c_a = int(coexist.get("android_gib") or a_gib)
                c_m = int(coexist.get("macos_gib") or yudi_disk.LEAST_MACOS_GIB)
                if coexist.get("strategy") == "shrink_userdata":
                    c_parts = [
                        ["android", c_a, yudi_disk.LEAST_ANDROID_GIB],
                        ["macos", c_m, yudi_disk.LEAST_MACOS_GIB],
                    ]
                else:
                    # Non-resizable coexist (tail_free / existing_macos): lock least == size so UI hides Resize
                    c_parts = [
                        ["android", c_a, c_a],
                        ["macos", c_m, c_m],
                    ]
                options.append({
                    "id": "android-macos-coexist",
                    "parts": c_parts,
                })
            options.append({
                "id": "android-macos",
                "parts": [
                    ["android", a_gib, yudi_disk.LEAST_ANDROID_GIB],
                    ["macos", m_gib, yudi_disk.LEAST_MACOS_GIB],
                ],
            })
        else:
            self.layout = "macos"
            hint = (
                "未检测到原厂 Android/澎湃 OS 内核（当前 boot 为第三方 UEFI/单系统），已自动切换为单系统 macOS。"
                "如需双系统，请先刷回或提供原厂 boot.img。"
            )
        options.append({
            "id": "macos",
            "parts": [
                ["macos", usable, yudi_disk.LEAST_MACOS_GIB],
            ],
        })
        if self.layout not in {o["id"] for o in options}:
            self.layout = options[0]["id"]

        payload: dict = {
            "screen": "layouts",
            "selected": self.layout,
            "region": "zh-CN",
            "presets": self.info["presets"],
            "android_gib": a_gib,
            "total_gib": usable,
            "min_android_gib": yudi_disk.LEAST_ANDROID_GIB,
            "min_macos_gib": yudi_disk.LEAST_MACOS_GIB,
            "default_system": self.default_system,
            "foreign_parts": foreign_parts,
            "android_boot_source": self.info.get("android_boot_source", "active_slot"),
            "options": options,
        }
        if hint:
            payload["hint"] = hint
        if self.info.get("cross_slot_warning"):
            payload["cross_slot_warning"] = self.info["cross_slot_warning"]
        self.send(payload)

    def apply_default_system(self, target: str) -> bool:
        """Persist default_system ('macos' or 'android') into YDSTART1 on boot_<slot>."""
        if target not in ("macos", "android"):
            return False
        slot = self.info.get("slot") or yudi_assemble.current_slot()
        boot_dev = yudi_assemble.PART_DIR / f"boot_{slot}"
        if boot_dev.exists():
            raw = boot_dev.read_bytes()
            if yudi_start_image.is_start_image(raw):
                updated = yudi_start_image.set_default_system(raw, target)
                yudi_assemble.WORK.mkdir(parents=True, exist_ok=True)
                tmp_boot = yudi_assemble.WORK / f"boot-default-{slot}.img"
                tmp_boot.write_bytes(updated)
                yudi_assemble.write_boot_partition(tmp_boot, slot)
                tmp_boot.unlink(missing_ok=True)
                boot_slot.mark_boot_slot(slot, backup_dir=yudi_assemble.WORK / "gpt-backup")
        self.default_system = target
        self.info["default_system"] = target
        if isinstance(self.info.get("installed"), dict):
            self.info["installed"]["default_system"] = target
            boot_meta = self.info["installed"].setdefault("boot", {})
            boot_meta["default"] = target
            boot_meta["saved"] = True
        return True

    def show_wifi(self, connecting: str | None = None, error: str | None = None) -> None:
        dl_mib = 32 if self.mode in ("update", "update-installer") else 13900
        self.send({
            "screen": "wifi",
            "networks": self.networks,
            "connecting": connecting,
            "error": error,
            "download_mib": dl_mib,
        })

    def show_confirm(self) -> None:
        usable = self.info["usable_gib"]
        target_ver = (self.remote_manifest or {}).get("version")
        if self.mode == "update":
            self.send({
                "screen": "confirm",
                "mode": "update",
                "erase": [],
                "keep": ["macos_data", "android_data"],
                "sizes": [["macos", usable]],
                "minutes": 3,
                "reserved": [],
                "change": None,
                "target_version": target_ver,
            })
        elif self.mode == "reinstall-macos":
            self.send({
                "screen": "confirm",
                "mode": "reinstall-macos",
                "erase": ["macos_data"],
                "keep": ["android_data", "android_system"],
                "sizes": [["android", self.android_gib], ["macos", max(48, usable - self.android_gib)]],
                "minutes": 18,
                "reserved": [],
                "change": None,
                "target_version": target_ver,
            })
        elif self.mode == "restore-android":
            self.send({
                "screen": "confirm",
                "mode": "restore-android",
                "erase": ["macos_data", "android_data"],
                "keep": ["android_system"],
                "sizes": [["android", usable]],
                "minutes": 1,
                "reserved": [],
                "change": None,
                "target_version": None,
            })
        elif self.mode == "update-installer":
            self.send({
                "screen": "confirm",
                "mode": "update-installer",
                "erase": [],
                "keep": ["macos_data", "android_data"],
                "sizes": [],
                "minutes": 1,
                "reserved": [],
                "change": None,
                "target_version": target_ver,
            })
        else:
            coexist = self.info.get("coexist_plan") or {}
            if self.layout == "android-macos-coexist":
                strat = coexist.get("strategy")
                if strat == "shrink_userdata":
                    room = int(coexist.get("room_gib") or (int(coexist.get("android_gib") or 24) + int(coexist.get("macos_gib") or 48)))
                    c_a = max(yudi_disk.LEAST_ANDROID_GIB, min(room - yudi_disk.LEAST_MACOS_GIB, int(self.android_gib)))
                    c_m = max(yudi_disk.LEAST_MACOS_GIB, room - c_a)
                    erase_list = ["android_data"]
                    keep_list = ["android_system", "other_systems"]
                else:
                    c_a = int(coexist.get("android_gib") or 0)
                    c_m = int(coexist.get("macos_gib") or yudi_disk.LEAST_MACOS_GIB)
                    erase_list = []
                    keep_list = ["android_system", "android_data", "other_systems"]
                other_gib = max(0, usable - c_a - c_m)
                sizes = [["android", c_a], ["macos", c_m]]
                if other_gib > 0:
                    sizes.append(["other", other_gib])
                self.send({
                    "screen": "confirm",
                    "mode": "install",
                    "layout": self.layout,
                    "android_gib": c_a,
                    "default_system": self.default_system,
                    "erase": erase_list,
                    "keep": keep_list,
                    "sizes": sizes,
                    "minutes": 20,
                    "reserved": list(coexist.get("foreign_names") or []),
                    "change": None,
                    "target_version": target_ver,
                })
            else:
                sizes = (
                    [["android", self.android_gib], ["macos", max(48, usable - self.android_gib)]]
                    if self.layout == "android-macos"
                    else [["macos", usable]]
                )
                self.send({
                    "screen": "confirm",
                    "mode": "install",
                    "layout": self.layout,
                    "android_gib": self.android_gib,
                    "default_system": self.default_system,
                    "erase": ["android_data"],
                    "keep": ["android_system"],
                    "sizes": sizes,
                    "minutes": 20,
                    "reserved": [],
                    "change": None,
                    "target_version": target_ver,
                })

    def run_connect_bg(self, ssid: str, password: str, proxy: str) -> None:
        with self.lock:
            if self._tx_active or self._gpt_damaged:
                return
            proxy = (proxy or "").strip()
            env = dict(os.environ)
            if proxy:
                url = proxy if "://" in proxy else f"http://{proxy}"
                env["http_proxy"] = url
                env["https_proxy"] = url
                os.environ["http_proxy"] = url
                os.environ["https_proxy"] = url
            else:
                for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
                    env.pop(k, None)
                    os.environ.pop(k, None)
        self.show_wifi(connecting=ssid, error=None)
        args = ["/bin/yudi-net", "connect", ssid]
        if password:
            args.append(password)
        p = subprocess.run(args, env=env, capture_output=True, text=True)
        with self.lock:
            if self._tx_active or self._gpt_damaged:
                return
        if p.returncode == 0:
            self.connected_ssid = ssid
            haptics_pulse(30)
            self.show_confirm()
        else:
            reason = (p.stderr or p.stdout or "timeout").strip().split(":")[0].strip()
            if reason not in ("auth", "dhcp", "dns", "proxy", "timeout"):
                reason = "timeout"
            self.show_wifi(connecting=None, error=reason)

    def run_transaction_bg(self) -> None:
        steps = ["check", "download", "assemble", "boot"]
        step_state = {s: "pending" for s in steps}

        def report(step_id: str, percent: int, done_b: int = 0, total_b: int = 0, rate_bps: int | None = None, eta_s: int | None = None) -> None:
            for s in steps:
                if s == step_id:
                    step_state[s] = "active"
                    break
                step_state[s] = "done"
            slist = []
            for s in steps:
                item: dict = {"id": s, "state": step_state[s]}
                if s == "download" and step_state[s] == "active":
                    item.update(done_bytes=done_b, total_bytes=total_b, rate_bps=rate_bps)
                slist.append(item)
            batt = read_battery_status()
            self.send({
                "screen": "progress",
                "battery": batt["battery"],
                "charging": batt["charging"],
                "mode": self.mode,
                "percent": max(0, min(100, int(percent))),
                "eta_s": eta_s,
                "steps": slist,
            })

        cur_step = "check"
        show_wifi_on_exit = False
        try:
            batt = read_battery_status()
            ok_batt, batt_msg = check_battery_gate(batt)
            if not ok_batt and self.mode != "update-installer":
                raise RuntimeError(batt_msg)

            def wrapped_report(step_id: str, percent: int, done_b: int = 0, total_b: int = 0, rate_bps: int | None = None, eta_s: int | None = None) -> None:
                nonlocal cur_step
                cur_step = step_id
                with self.lock:
                    self._tx_phase = step_id
                    if step_id in ("assemble", "boot"):
                        self._tx_ever_wrote = True
                report(step_id, percent, done_b, total_b, rate_bps, eta_s)

            unmarked = False
            if self.mode == "update":
                unmarked = bool(
                    yudi_assemble.run_update(
                        wrapped_report,
                        self.cancel_evt,
                        manifest=self.remote_manifest,
                        custom_mirror=self.custom_mirror,
                        default_system=self.default_system,
                    )
                )
            elif self.mode == "reinstall-macos":
                unmarked = bool(
                    yudi_assemble.run_reinstall_macos(
                        wrapped_report,
                        self.cancel_evt,
                        default_system=self.default_system,
                        manifest=self.remote_manifest,
                        custom_mirror=self.custom_mirror,
                    )
                )
            elif self.mode == "restore-android":
                unmarked = bool(yudi_assemble.run_restore_android(wrapped_report, self.cancel_evt))
            elif self.mode == "update-installer":
                unmarked = bool(
                    yudi_assemble.run_update_installer(
                        wrapped_report,
                        self.cancel_evt,
                        manifest=self.remote_manifest,
                        custom_mirror=self.custom_mirror,
                    )
                )
            else:
                coexist_strat = (self.info.get("coexist_plan") or {}).get("strategy")
                pass_a_gib = (
                    self.android_gib
                    if (self.layout == "android-macos" or (self.layout == "android-macos-coexist" and coexist_strat == "shrink_userdata"))
                    else None
                )
                unmarked = bool(
                    yudi_assemble.run_install(
                        wrapped_report,
                        self.cancel_evt,
                        layout=self.layout,
                        android_gib=pass_a_gib,
                        default_system=self.default_system,
                        manifest=self.remote_manifest,
                        custom_mirror=self.custom_mirror,
                    )
                )

            haptics_pulse(60)
            self.send({
                "screen": "done",
                "mode": self.mode,
                "reboot_in": 10,
                "reserved": [],
                "unmarked": unmarked,
            })
        except boot_slot.Damaged as e:
            traceback.print_exc()
            with self.lock:
                self._gpt_damaged = True
            self.send({
                "screen": "error",
                "step": cur_step,
                "detail": boot_slot.DAMAGED.format(err=e)[:400],
                "log": str(LOG_PATH),
                "no_reboot": True,
            })
        except Exception as e:
            with self.lock:
                cancelled_for_wifi = self._want_wifi_after_cancel and self.cancel_evt.is_set()
            if cancelled_for_wifi:
                print(f"[tx] cleanly cancelled during {cur_step} to switch Wi-Fi", flush=True)
                show_wifi_on_exit = True
            else:
                traceback.print_exc()
                self.send({
                    "screen": "error",
                    "step": cur_step,
                    "detail": str(e)[:400],
                    "log": str(LOG_PATH),
                })
        finally:
            with self.lock:
                self._tx_active = False
                self._tx_phase = "idle"
                self._tx_ever_wrote = False
                self._want_wifi_after_cancel = False
        if show_wifi_on_exit:
            self.show_wifi()

    def _extract_android_gib(self, msg: dict) -> int | None:
        if msg.get("android_gib") is not None:
            return int(msg["android_gib"])
        sizes = msg.get("sizes")
        if isinstance(sizes, dict) and sizes.get("android") is not None:
            return int(sizes["android"])
        return None

    def handle_message(self, msg: dict, *, async_scan: bool = True) -> None:
        act = msg.get("action")
        safe_msg = {k: ("***" if k in ("psk", "password") and v else v) for k, v in msg.items()}
        print(f"[ui->backend] {safe_msg}", flush=True)
        with self.lock:
            if self._gpt_damaged:
                print(f"[ui->backend] BLOCKED action {act!r} because GPT rollback failed (boot_slot.Damaged)", flush=True)
                return
        if act in ("start", "mode"):
            with self.lock:
                if self._tx_active:
                    return
            haptics_pulse(25)
            chosen = msg.get("value") or msg.get("mode")
            if chosen in SUPPORTED_MODES:
                self.mode = chosen
            else:
                self.mode = "update" if self.info["installed"] else "install"
            if "layout" in msg and msg["layout"] in ("android-macos", "android-macos-coexist", "macos"):
                self.layout = msg["layout"]
            a_gib = self._extract_android_gib(msg)
            if a_gib is not None:
                self.android_gib = a_gib
            if "default_system" in msg and msg["default_system"] in ("macos", "android"):
                self.default_system = msg["default_system"]
            if self.mode == "restore-android":
                self.show_confirm()
                return
            if self.mode == "install":
                self.show_layouts()
                return
            self.show_wifi(connecting=None, error=None)
            if async_scan:
                def _scan_refresh():
                    self.scan_wifi()
                    with self.lock:
                        can_show = (self.cur_screen == "wifi" and not self._tx_active and not self._gpt_damaged)
                    if can_show:
                        self.show_wifi()
                threading.Thread(target=_scan_refresh, daemon=True).start()
        elif act == "layout":
            with self.lock:
                if self._tx_active:
                    return
            lay = msg.get("id") or msg.get("layout") or msg.get("value")
            if lay in ("android-macos", "android-macos-coexist", "macos"):
                self.layout = lay
            a_gib = self._extract_android_gib(msg)
            if a_gib is not None:
                usable = int(self.info["usable_gib"])
                self.android_gib = max(yudi_disk.LEAST_ANDROID_GIB, min(usable - yudi_disk.LEAST_MACOS_GIB, a_gib))
            haptics_pulse(25)
            self.show_wifi(connecting=None, error=None)
            if async_scan:
                def _scan_after_layout():
                    self.scan_wifi()
                    with self.lock:
                        can_show = (self.cur_screen == "wifi" and not self._tx_active and not self._gpt_damaged)
                    if can_show:
                        self.show_wifi()
                threading.Thread(target=_scan_after_layout, daemon=True).start()
        elif act == "set_partition":
            with self.lock:
                if self._tx_active:
                    return
            a_gib = self._extract_android_gib(msg)
            if a_gib is not None:
                usable = int(self.info["usable_gib"])
                self.android_gib = max(yudi_disk.LEAST_ANDROID_GIB, min(usable - yudi_disk.LEAST_MACOS_GIB, a_gib))
            if "layout" in msg and msg["layout"] in ("android-macos", "android-macos-coexist", "macos"):
                self.layout = msg["layout"]
            haptics_pulse(20)
        elif act == "default_system":
            with self.lock:
                if self._tx_active:
                    return
            target = msg.get("value") or msg.get("system")
            if target in ("macos", "android"):
                haptics_pulse(25)
                self.apply_default_system(target)
                self.show_welcome()
        elif act in ("wifi_scan", "scan"):
            with self.lock:
                if self._tx_active:
                    return
            if async_scan:
                def _scan_again():
                    self.scan_wifi()
                    with self.lock:
                        can_show = (self.cur_screen == "wifi" and not self._tx_active and not self._gpt_damaged)
                    if can_show:
                        self.show_wifi()
                threading.Thread(target=_scan_again, daemon=True).start()
        elif act in ("wifi_connect", "connect"):
            with self.lock:
                if self._tx_active:
                    return
            ssid = msg.get("ssid", "")
            pw = msg.get("psk") if "psk" in msg else msg.get("password", "")
            proxy = msg.get("proxy", "")
            self.custom_mirror = (msg.get("mirror") or "").strip() or None
            threading.Thread(target=self.run_connect_bg, args=(ssid, pw or "", proxy or ""), daemon=True).start()
        elif act == "check_update":
            with self.lock:
                if self._tx_active:
                    return
            try:
                m = yudi_ota_common.fetch_ota_manifest(custom_mirror=self.custom_mirror)
                self.remote_manifest = m
                rver = m["version"]
                state = "available" if yudi_ota_common.is_newer_version(rver, VERSION) else "up_to_date"
                self.show_welcome(update_check={"state": state, "version": rver})
            except Exception as e:
                self.show_welcome(update_check={"state": "error", "detail": str(e)[:120], "version": VERSION})
        elif act == "confirm":
            with self.lock:
                if self._tx_active:
                    print("[ui->backend] ignored duplicate confirm while transaction active", flush=True)
                    return
                self.cancel_evt.clear()
                self._tx_active = True
                self._tx_phase = "check"
                self._tx_ever_wrote = False
                self._want_wifi_after_cancel = False
            haptics_pulse(35)
            threading.Thread(target=self.run_transaction_bg, daemon=True).start()
        elif act == "back":
            with self.lock:
                if self._tx_active:
                    return
                cur = self.cur_screen
            if cur == "confirm":
                self.show_wifi()
            elif cur == "wifi" and self.mode == "install":
                self.show_layouts()
            else:
                self.show_welcome()
        elif act == "change_network":
            with self.lock:
                if self._tx_active:
                    if self._tx_ever_wrote or self._tx_phase not in ("check", "download"):
                        print(f"[ui->backend] ignored change_network during {self._tx_phase} (wrote={self._tx_ever_wrote})", flush=True)
                        return
                    self._want_wifi_after_cancel = True
                    self.cancel_evt.set()
                    return
            self.show_wifi()
        elif act == "retry":
            with self.lock:
                if self._tx_active:
                    return
            self.show_welcome()
        elif act == "reboot":
            with self.lock:
                if self._tx_active:
                    return
            os.sync()
            subprocess.run(["sync"])
            subprocess.run(["reboot", "-f"])
        elif act == "poweroff":
            with self.lock:
                if self._tx_active:
                    return
            os.sync()
            subprocess.run(["sync"])
            subprocess.run(["poweroff", "-f"])

    def start_initial_screen(self, *, async_scan: bool = True) -> None:
        """Open initial screen: auto-enter Wi-Fi/update flow when booted via yudi.wish=update."""
        if self.info.get("wish") == "update" and self.info.get("installed"):
            self.mode = "update"
            self.show_wifi(connecting=None, error=None)
            if async_scan:
                def _scan_wish():
                    self.scan_wifi()
                    with self.lock:
                        can_show = (self.cur_screen == "wifi" and not self._tx_active and not self._gpt_damaged)
                    if can_show:
                        self.show_wifi()
                threading.Thread(target=_scan_wish, daemon=True).start()
            return
        self.show_welcome()
        if async_scan and self.info.get("battery") is None:
            def _late_batt():
                try:
                    self._poll_late_battery()
                except Exception:
                    pass
            threading.Thread(target=_late_batt, daemon=True).start()

    def loop(self) -> int:
        self.start_initial_screen()
        assert self.ui is not None and self.ui.stdout is not None
        for raw in self.ui.stdout:
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            self.handle_message(msg)
        return self.ui.wait()


if __name__ == "__main__":
    raise SystemExit(InstallerApp().loop())
