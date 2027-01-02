#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build a real first-install macOS 27.3 APFS Data seed (DBRDISK1) directly on Linux.

Mounts the decrypted official Apple OS DMG read-only via linux-apfs-rw (apfs.ko),
formats a sparse APFS container via apfsprogs (mkapfs) with yudi's exact
OWNER_DATA_VOLUME_UUID (79157BD4-6A8C-45D6-A0EB-11FEA89BDE46), populates
/System/Library/Templates/Data (collapsing READONLY/non-KEEP entries to template
symlinks so the packed seed stays ~20 MiB), creates a clean local admin account
(yudi / 1234, zero personal info, .AppleSetupDone + .skipbuddy + zh-Hans/zh_CN),
and packs the sparse raw container into DBRDISK1 via packed_ramdisk.pack().
"""
from __future__ import annotations

import datetime
import hashlib
import os
import plistlib
import shutil
import stat
import struct
import subprocess
import sys
import uuid
from pathlib import Path

import packed_ramdisk

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
for _scripts_dir in (Path("/opt/yudi/scripts"), _SCRIPTS):
    if _scripts_dir.is_dir() and str(_scripts_dir) not in sys.path:
        sys.path.insert(0, str(_scripts_dir))

OWNER_DATA_UUID = "79157BD4-6A8C-45D6-A0EB-11FEA89BDE46"
TEMPLATE = "System/Library/Templates/Data"
KEEP = ("private/", "Users/", "Library/Preferences/", "Library/Keychains/")
READONLY = ("Library/Apple", "Library/Application Support/Apple", "Library/Documentation", "Library/WebServer")
DSLOCAL = "private/var/db/dslocal/nodes/Default"
SETUP_SKIP = "Library/Managed Preferences/com.apple.SetupAssistant.managed.plist"
LOGINWINDOW_PREFS = "Library/Preferences/com.apple.loginwindow.plist"
KCPASSWORD = "private/etc/kcpassword"
KCPASSWORD_KEY = bytes.fromhex("7d895223d2bcddeaa3b91f")
KEYBOARD_TYPE_PREFS = "Library/Preferences/com.apple.keyboardtype.plist"
GLOBAL_PREFS = "Library/Preferences/.GlobalPreferences.plist"
HITOOLBOX_PREFS = "Library/Preferences/com.apple.HIToolbox.plist"
UNIVERSAL_ACCESS_PREFS = "Library/Preferences/com.apple.universalaccess.plist"
WALLPAPER = "file:///System/Library/Desktop%20Pictures/Mac%20Blue.heic"
WALLPAPER_INDEX = "Library/Application Support/com.apple.wallpaper/Store/Index.plist"
USER_TEMPLATE = "Library/User Template"

SETUP_SKIP_ITEMS = [
    "Accessibility", "AdditionalPrivacySettings", "Appearance", "AppleID", "AppStore", "Biometric",
    "Diagnostics", "DisplayTone", "EnableLockdownMode", "FileVault", "iCloudDiagnostics", "iCloudStorage",
    "Intelligence", "Location", "OSShowcase", "Privacy", "Restore", "Safety", "ScreenTime", "Siri",
    "SoftwareUpdate", "TermsOfAddress", "TextSize", "TOS", "TouchIDPrompt", "UnlockWithWatch",
    "Wallpaper", "Welcome",
]

SKIP_XATTRS = {
    "osx.com.apple.decmpfs",
    "osx.com.apple.fs.symlink",
    "osx.com.apple.fs.firmlink",
    "osx.com.apple.ResourceFork",
}


def compute_data_gib(userdata_bytes: int, root_img_bytes: int = 17_603_493_888, reserve_mib: int = 1024) -> int:
    """Compute safe APFS Data container GiB for 256 GB / 512 GB / 1 TB yudi userdata partitions."""
    gib = 1024 ** 3
    guard_bytes = 1024 * 4096
    avail = userdata_bytes - (((root_img_bytes + 4095) // 4096) * 4096 + guard_bytes) - reserve_mib * (1024 ** 2)
    if avail <= 8 * gib:
        raise RuntimeError(f"userdata too small ({userdata_bytes} B) for persistent macOS Data volume")
    n = min(900, avail // gib)
    while n > 8:
        pages = (n * gib) // 4096
        bitmap = (pages + 8 * 4096 - 1) // (8 * 4096)
        if (1 + bitmap + pages) * 4096 <= avail:
            break
        n -= 1
    return max(8, n - 1)


def _copy_xattrs(src: Path, dst: Path) -> None:
    if not hasattr(os, "listxattr"):
        return
    try:
        names = os.listxattr(src, follow_symlinks=False)
    except OSError:
        return
    for name in names:
        if name in SKIP_XATTRS:
            continue
        if not (name == "trusted.apfs.archive_flags" or name.startswith("osx.")):
            continue
        try:
            val = os.getxattr(src, name, follow_symlinks=False)
            os.setxattr(dst, name, val, follow_symlinks=False)
        except OSError:
            pass


def _write_root(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chown(path, 0, 0)
    os.chmod(path, mode)


def _copy_entry(src: Path, dst: Path) -> None:
    st = os.lstat(src)
    mode = stat.S_IMODE(st.st_mode)
    if stat.S_ISLNK(st.st_mode):
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        os.symlink(os.readlink(src), dst)
        os.lchown(dst, st.st_uid, st.st_gid)
    elif stat.S_ISDIR(st.st_mode):
        dst.mkdir(parents=True, exist_ok=True)
        os.chown(dst, st.st_uid, st.st_gid)
        os.chmod(dst, mode)
        _copy_xattrs(src, dst)
    elif stat.S_ISREG(st.st_mode):
        dst.parent.mkdir(parents=True, exist_ok=True)
        with src.open("rb") as fin, dst.open("wb") as fout:
            shutil.copyfileobj(fin, fout, length=256 * 1024)
        os.chown(dst, st.st_uid, st.st_gid)
        os.chmod(dst, mode)
        _copy_xattrs(src, dst)


def _populate_template(os_root: Path, data_root: Path) -> tuple[int, int]:
    tpl = os_root / TEMPLATE
    if not (tpl / "private/var").is_dir():
        raise RuntimeError(f"Apple OS volume missing /{TEMPLATE}/private/var")

    kept = linked = 0
    readonly_set = set(READONLY)

    for cur_str, dirs, files in os.walk(tpl, topdown=True, followlinks=False):
        cur = Path(cur_str)
        rel_dir = cur.relative_to(tpl).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        dst_dir = data_root / rel_dir if rel_dir else data_root
        if rel_dir:
            _copy_entry(cur, dst_dir)

        pruned = []
        for dname in dirs:
            drel = f"{rel_dir}/{dname}" if rel_dir else dname
            dsrc = cur / dname
            ddst = data_root / drel
            if drel in readonly_set:
                st = os.lstat(dsrc)
                os.symlink(f"/{TEMPLATE}/{drel}", ddst)
                os.lchown(ddst, st.st_uid, st.st_gid)
                linked += 1
            elif os.path.islink(dsrc):
                _copy_entry(dsrc, ddst)
            else:
                pruned.append(dname)
        dirs[:] = pruned

        for fname in files:
            frel = f"{rel_dir}/{fname}" if rel_dir else fname
            fsrc = cur / fname
            fdst = data_root / frel
            st = os.lstat(fsrc)
            if stat.S_ISREG(st.st_mode) and not frel.startswith(KEEP):
                os.symlink(f"/{TEMPLATE}/{frel}", fdst)
                os.lchown(fdst, st.st_uid, st.st_gid)
                linked += 1
            else:
                _copy_entry(fsrc, fdst)
                if stat.S_ISREG(st.st_mode):
                    kept += 1

    # Ensure every firmlink target exists on Data volume
    firmlinks = os_root / "usr/share/firmlinks"
    if firmlinks.is_file():
        for line in firmlinks.read_text(errors="ignore").splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and (os_root / parts[0].lstrip("/")).exists():
                (data_root / parts[1].lstrip("/")).mkdir(parents=True, exist_ok=True)
    for p in ("private/var/tmp", "private/var/log", "private/var/run", "private/var/vm",
              "private/var/folders", f"{DSLOCAL}/users", f"{DSLOCAL}/groups", "private/tmp", "Volumes"):
        (data_root / p).mkdir(parents=True, exist_ok=True)
    for sticky in ("private/var/tmp", "private/tmp", "Volumes"):
        os.chmod(data_root / sticky, 0o1777)
    return kept, linked


def encode_kcpassword(password: str) -> bytes:
    """Encode /private/etc/kcpassword as macOS loginwindow reads it for auto-login."""
    data = password.encode("utf-8") + b"\x00"
    data += bytes(-len(data) % 12)
    return bytes(b ^ KCPASSWORD_KEY[i % len(KCPASSWORD_KEY)] for i, b in enumerate(data))


def _add_clean_user_and_settings(
    os_root: Path,
    data_root: Path,
    username: str = "yudi",
    password: str = "1234",
    real_name: str = "Yudi Pad",
    auto_login: bool = True,
    accessibility_keyboard: bool = True,
) -> None:
    tpl = os_root / TEMPLATE
    _write_root(data_root / "private/var/db/.AppleSetupDone", b"", 0o644)
    _write_root(data_root / SETUP_SKIP, plistlib.dumps({"SkipSetupItems": SETUP_SKIP_ITEMS}, fmt=plistlib.FMT_XML), 0o644)

    # zh-Hans / zh_CN localization & Asia/Shanghai timezone
    gpath = data_root / GLOBAL_PREFS
    gvals = plistlib.loads(gpath.read_bytes()) if gpath.is_file() else {}
    gvals.update({"AppleLanguages": ["zh-Hans-CN", "en-CN"], "AppleLocale": "zh_CN"})
    _write_root(gpath, plistlib.dumps(gvals, fmt=plistlib.FMT_BINARY), 0o644)

    lt = data_root / "private/etc/localtime"
    if lt.exists() or lt.is_symlink():
        lt.unlink()
    os.symlink("/var/db/timezone/zoneinfo/Asia/Shanghai", lt)

    # Pre-register ANSI layout for yudi magnetic keyboard cover so Keyboard Setup Assistant never pops up
    _write_root(
        data_root / KEYBOARD_TYPE_PREFS,
        plistlib.dumps({"keyboardtype": {"4800-10007-0": 40, "0-0-0": 40}}, fmt=plistlib.FMT_XML),
        0o644,
    )

    # Static Mac Blue wallpaper (avoids dynamic wallpaper GPU/CPU overhead on first boot)
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
    wp_cfg = plistlib.dumps({"type": "imageFile", "url": {"relative": WALLPAPER}}, fmt=plistlib.FMT_BINARY)
    wp_idx = plistlib.dumps({
        "AllSpacesAndDisplays": {
            "Desktop": {
                "Content": {"Choices": [{"Configuration": wp_cfg, "Files": [{"relative": WALLPAPER}], "Provider": "com.apple.wallpaper.choice.image"}], "Shuffle": "$null"},
                "LastSet": now,
                "LastUse": now,
            },
            "Type": "individual",
        },
        "Displays": {},
        "Spaces": {},
    }, fmt=plistlib.FMT_BINARY)
    _write_root(data_root / USER_TEMPLATE / "Non_localized" / WALLPAPER_INDEX, wp_idx, 0o644)

    # Disable automatic macOS OTA (not supported on non-Apple hardware)
    _write_root(
        data_root / "Library/Preferences/com.apple.SoftwareUpdate.plist",
        plistlib.dumps({
            "AutomaticDownload": False,
            "AutomaticallyInstallMacOSUpdates": False,
            "ConfigDataInstall": True,
            "CriticalUpdateInstall": True,
        }, fmt=plistlib.FMT_BINARY),
        0o644,
    )

    # Local administrator account (uid 501, staff + admin, clean default credentials).
    # IMPORTANT: Omit ";DisabledTags;SecureToken" so opendirectoryd/loginwindow never stalls
    # with a black-screen '"macOS" wants to make changes' admin prompt on first login.
    salt = os.urandom(32)
    iterations = 50000
    entropy = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations, 128)
    shadow = plistlib.dumps({"SALTED-SHA512-PBKDF2": {"entropy": entropy, "iterations": iterations, "salt": salt}}, fmt=plistlib.FMT_BINARY)
    guid = str(uuid.uuid4()).upper()
    dslocal = data_root / DSLOCAL
    _write_root(
        dslocal / "users" / f"{username}.plist",
        plistlib.dumps({
            "name": [username],
            "realname": [real_name],
            "uid": ["501"],
            "gid": ["20"],
            "home": [f"/Users/{username}"],
            "shell": ["/bin/zsh"],
            "generateduid": [guid],
            "passwd": ["********"],
            "authentication_authority": [
                ";ShadowHash;HASHLIST:<SALTED-SHA512-PBKDF2>",
            ],
            "ShadowHashData": [shadow],
            "_writers_passwd": [username],
            "_writers_realname": [username],
            "_writers_hint": [username],
        }, fmt=plistlib.FMT_BINARY),
        0o600,
    )
    for grp in ("admin", "staff"):
        gp = dslocal / "groups" / f"{grp}.plist"
        if not gp.is_file():
            raise RuntimeError(f"Template dslocal group plist missing: {gp}")
        rec = plistlib.loads(gp.read_bytes())
        rec["users"] = [u for u in rec.get("users", []) if u != username] + [username]
        rec["groupmembers"] = [g for g in rec.get("groupmembers", []) if g != guid] + [guid]
        _write_root(gp, plistlib.dumps(rec, fmt=plistlib.FMT_BINARY), 0o600)

    # Create user home from User Template with .skipbuddy + static wallpaper + zh-Hans prefs + Pinyin input
    home = data_root / "Users" / username
    home.mkdir(parents=True, exist_ok=True)
    for part in ("Non_localized", "zh_CN.lproj", "English.lproj"):
        src_part = tpl / USER_TEMPLATE / part
        if not src_part.is_dir():
            continue
        for c_str, ds, fs in os.walk(src_part, followlinks=False):
            c = Path(c_str)
            rel = c.relative_to(src_part)
            tdir = home / rel
            tdir.mkdir(parents=True, exist_ok=True)
            for fn in fs:
                _copy_entry(c / fn, tdir / fn)
        if part == "zh_CN.lproj":
            break
    (home / ".skipbuddy").write_bytes(b"")
    os.chmod(home / ".skipbuddy", 0o600)
    (home / "Library/Preferences").mkdir(parents=True, exist_ok=True)
    (home / GLOBAL_PREFS).write_bytes(plistlib.dumps({"AppleLanguages": ["zh-Hans-CN", "en-CN"], "AppleLocale": "zh_CN"}, fmt=plistlib.FMT_BINARY))
    abc_src = {"InputSourceKind": "Keyboard Layout", "KeyboardLayout ID": 252, "KeyboardLayout Name": "ABC"}
    (home / HITOOLBOX_PREFS).write_bytes(plistlib.dumps({
        "AppleEnabledInputSources": [
            abc_src,
            {"Bundle ID": "com.apple.inputmethod.SCIM", "InputSourceKind": "Keyboard Input Method"},
            {"Bundle ID": "com.apple.inputmethod.SCIM", "Input Mode": "com.apple.inputmethod.SCIM.ITABC", "InputSourceKind": "Input Mode"},
        ],
        "AppleSelectedInputSources": [abc_src],
        "AppleCurrentKeyboardLayoutInputSourceID": "com.apple.keylayout.ABC",
    }, fmt=plistlib.FMT_BINARY))
    (home / WALLPAPER_INDEX).parent.mkdir(parents=True, exist_ok=True)
    (home / WALLPAPER_INDEX).write_bytes(wp_idx)

    # Zero-keyboard tablet experience: auto-login straight to Desktop + Accessibility On-Screen Keyboard
    lw_path = data_root / LOGINWINDOW_PREFS
    lw_prefs = plistlib.loads(lw_path.read_bytes()) if lw_path.is_file() else {}
    if auto_login:
        lw_prefs["autoLoginUser"] = username
        _write_root(data_root / KCPASSWORD, encode_kcpassword(password), 0o600)
    if accessibility_keyboard:
        kb_cfg = {"virtualKeyboardOnOff": True, "AssistiveControlType": 2}
        lw_prefs["accessibilitySettings"] = kb_cfg
        ua_cfg = dict(kb_cfg, virtualKeyboardEnabledByAccessibility=True)
        (home / UNIVERSAL_ACCESS_PREFS).write_bytes(plistlib.dumps(ua_cfg, fmt=plistlib.FMT_BINARY))
    if lw_prefs:
        _write_root(lw_path, plistlib.dumps(lw_prefs, fmt=plistlib.FMT_BINARY), 0o644)

    for root_s, ds, fs in os.walk(home, followlinks=False):
        os.lchown(root_s, 501, 20)
        for dn in ds:
            os.lchown(Path(root_s) / dn, 501, 20)
        for fn in fs:
            os.lchown(Path(root_s) / fn, 501, 20)
    os.chmod(home, 0o750)
    for priv in ("Desktop", "Documents", "Downloads", "Library", "Movies", "Music", "Pictures"):
        if (home / priv).is_dir():
            os.chmod(home / priv, 0o700)
    perms_plist = tpl / USER_TEMPLATE / "__permissions.plist"
    if perms_plist.is_file():
        for entry in plistlib.loads(perms_plist.read_bytes()):
            if entry.get("Command") == "CHMOD":
                for rel_p in entry.get("Paths", []):
                    target = home / rel_p.lstrip("/")
                    if target.exists():
                        os.chmod(target, int(entry["Argument"], 8))


def _copy_tree_root(src_dir: Path, dst_dir: Path) -> int:
    """Copy a directory tree (e.g. .app or .driver bundle) owned by root:wheel (0:0)."""
    count = 0
    for cur_str, dirs, files in os.walk(src_dir, followlinks=False):
        cur = Path(cur_str)
        rel = cur.relative_to(src_dir)
        tdir = dst_dir / rel
        tdir.mkdir(parents=True, exist_ok=True)
        os.chown(tdir, 0, 0)
        os.chmod(tdir, 0o755)
        for fn in files:
            s = cur / fn
            d = tdir / fn
            st = os.lstat(s)
            if stat.S_ISLNK(st.st_mode):
                if d.exists() or d.is_symlink():
                    d.unlink()
                os.symlink(os.readlink(s), d)
                os.lchown(d, 0, 0)
            else:
                shutil.copyfile(s, d)
                os.chown(d, 0, 0)
                os.chmod(d, stat.S_IMODE(st.st_mode) | (0o755 if (st.st_mode & 0o111) else 0o644))
            count += 1
    return count


def _install_open_source_extras(data_root: Path, userland_dir: Path | None) -> int:
    """Install pure open-source 16K yudi apps/drivers/daemons directly into the clean Data seed."""
    if not userland_dir or not userland_dir.is_dir():
        return 0
    installed = 0
    yudi_stats = userland_dir / "Applications/YudiStats.app"
    if not yudi_stats.is_dir():
        yudi_stats = userland_dir / "YudiStats.app"
    if yudi_stats.is_dir():
        installed += _copy_tree_root(yudi_stats, data_root / "Applications/YudiStats.app")
        stats_agent = userland_dir / "Library/LaunchAgents/com.yudi.stats.plist"
        if stats_agent.is_file():
            agent_bytes = stats_agent.read_bytes()
        else:
            agent_bytes = plistlib.dumps(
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
        _write_root(data_root / "Library/LaunchAgents/com.yudi.stats.plist", agent_bytes, 0o644)
        installed += 1
    sheng_audio = userland_dir / "audio-hal/ShengAudio.driver"
    if sheng_audio.is_dir():
        installed += _copy_tree_root(sheng_audio, data_root / "Library/Audio/Plug-Ins/HAL/ShengAudio.driver")
    sleepd = userland_dir / "yudi-sleepd"
    sleepd_plist = userland_dir / "com.yudi.sleepd.plist"
    if sleepd.is_file():
        _write_root(data_root / "usr/local/bin/yudi-sleepd", sleepd.read_bytes(), 0o755)
        installed += 1
    if sleepd_plist.is_file():
        _write_root(data_root / "Library/LaunchDaemons/com.yudi.sleepd.plist", sleepd_plist.read_bytes(), 0o644)
        installed += 1
    powerbtn = userland_dir / "yudi-tools/yudi-powerbtn"
    if powerbtn.is_file():
        _write_root(data_root / "usr/local/bin/yudi-powerbtn", powerbtn.read_bytes(), 0o755)
        installed += 1
    osk_plist = userland_dir / "Library/LaunchAgents/org.unixnu.osk.plist"
    if osk_plist.is_file():
        _write_root(data_root / "Library/LaunchAgents/org.unixnu.osk.plist", osk_plist.read_bytes(), 0o644)
        installed += 1
    osk_app = userland_dir / "Library/Input Methods/UnixNUTouchKeyboard.app"
    if osk_app.is_dir():
        installed += _copy_tree_root(osk_app, data_root / "Library/Input Methods/UnixNUTouchKeyboard.app")
    return installed


def install_hidpi_override(data_root: Path) -> int:
    """Pre-place the 16:10 5-tier HiDPI override so WindowServer sees it on first boot."""
    from yudi_hidpi import HIDPI_OVERRIDE_REL, build_hidpi_override_xml

    dest = data_root / HIDPI_OVERRIDE_REL
    dest.parent.mkdir(parents=True, exist_ok=True)
    stop = data_root / "Library/Displays"
    cur = dest.parent
    while True:
        os.chown(cur, 0, 0)
        os.chmod(cur, 0o755)
        if cur == stop or cur == data_root:
            break
        cur = cur.parent
    _write_root(dest, build_hidpi_override_xml(), 0o644)
    return 1


def install_slpi_sensor_configs(
    data_root: Path,
    sensors_dir: Path = Path("/lib/firmware/qcom/sm8475/Xiaomi/yudi/sensors"),
    username: str = "yudi",
) -> int:
    """Seed /Users/<username>/.yudi-sensors/{sns_reg_config,config.list,config/*} for SLPI."""
    if not sensors_dir.is_dir() or sensors_dir.is_symlink():
        return 0
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    dst_root = data_root / "Users" / username / ".yudi-sensors"
    installed = 0

    def _chown_user(p: Path) -> None:
        if is_root:
            os.chown(p, 501, 20)

    def _copy_reg_file(src: Path, dst: Path) -> bool:
        if src.is_symlink() or not src.is_file():
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(dst.parent, 0o755)
        _chown_user(dst.parent)
        dst.write_bytes(src.read_bytes())
        os.chmod(dst, 0o644)
        _chown_user(dst)
        return True

    for top_name in ("sns_reg_config", "config.list"):
        src_p = sensors_dir / top_name
        if _copy_reg_file(src_p, dst_root / top_name):
            installed += 1

    for sub_name in ("config", "registry"):
        sub_src = sensors_dir / sub_name
        if not sub_src.is_dir() or sub_src.is_symlink():
            continue
        for entry in sorted(sub_src.iterdir(), key=lambda p: p.name):
            name = entry.name
            if not name or name.startswith(".") or ".." in name:
                continue
            if _copy_reg_file(entry, dst_root / sub_name / name):
                installed += 1

    if installed and dst_root.is_dir():
        os.chmod(dst_root, 0o755)
        _chown_user(dst_root)
    return installed


def build_data_seed_from_os_window(
    userdata_dev: Path,
    os_win_off: int,
    os_win_sz: int,
    userdata_bytes: int,
    out_dbr: Path,
    work_dir: Path,
    volume_uuid: str = OWNER_DATA_UUID,
    userland_dir: Path | None = None,
    extract_bluetoothd_to: Path | None = None,
) -> Path:
    """Create a real ~20 MiB DBRDISK1 APFS Data seed from userdata's decrypted OS window."""
    subprocess.run(["modprobe", "apfs"], check=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    gib = compute_data_gib(userdata_bytes)
    raw_img = work_dir / "data-seed-raw.img"
    raw_img.unlink(missing_ok=True)
    with raw_img.open("wb") as f:
        f.truncate(gib * (1024 ** 3))

    subprocess.run(["/bin/mkapfs", "-L", "Data", "-u", volume_uuid, str(raw_img)], check=True)

    os_mp = work_dir / "mnt-os"
    data_mp = work_dir / "mnt-data"
    os_mp.mkdir(parents=True, exist_ok=True)
    data_mp.mkdir(parents=True, exist_ok=True)

    for lp in ("/dev/loop3", "/dev/loop4"):
        subprocess.run(["/bin/losetup", "-d", lp], stderr=subprocess.DEVNULL)
    subprocess.run(["/bin/losetup", "-r", "-o", str(os_win_off), "--sizelimit", str(os_win_sz), "/dev/loop3", str(userdata_dev)], check=True)
    subprocess.run(["/bin/losetup", "/dev/loop4", str(raw_img)], check=True)
    try:
        subprocess.run(["mount", "-t", "apfs", "-o", "ro", "/dev/loop3", str(os_mp)], check=True)
        os_err = False
        try:
            if extract_bluetoothd_to is not None:
                bt_src = os_mp / "usr/sbin/bluetoothd"
                if bt_src.is_file():
                    extract_bluetoothd_to.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(bt_src, extract_bluetoothd_to)
                    print(f"Extracted Apple usr/sbin/bluetoothd from OS volume ({extract_bluetoothd_to.stat().st_size} B)", flush=True)
            subprocess.run(["mount", "-t", "apfs", "-o", "readwrite", "/dev/loop4", str(data_mp)], check=True)
            data_err = False
            try:
                kept, linked = _populate_template(os_mp, data_mp)
                _add_clean_user_and_settings(os_mp, data_mp)
                extras = _install_open_source_extras(data_mp, userland_dir)
                extras += install_hidpi_override(data_mp)
                extras += install_slpi_sensor_configs(data_mp)
                sharing = data_mp / "Library/Preferences/com.apple.Sharing.plist"
                prefs = {}
                if sharing.is_file():
                    prefs = plistlib.loads(sharing.read_bytes())
                if "PINPairingAirDrop" not in prefs:
                    prefs["PINPairingAirDrop"] = False
                    _write_root(sharing, plistlib.dumps(prefs, fmt=plistlib.FMT_BINARY), 0o644)
                subprocess.run(["sync"], check=False)
                print(f"APFS Data seed populated ({gib} GiB container): {kept} kept files, {linked} template symlinks, {extras} open-source extras", flush=True)
            except BaseException:
                data_err = True
                raise
            finally:
                subprocess.run(["umount", str(data_mp)], check=not data_err)
        except BaseException:
            os_err = True
            raise
        finally:
            subprocess.run(["umount", str(os_mp)], check=not os_err)
    finally:
        subprocess.run(["/bin/losetup", "-d", "/dev/loop4"], stderr=subprocess.DEVNULL)
        subprocess.run(["/bin/losetup", "-d", "/dev/loop3"], stderr=subprocess.DEVNULL)

    out_dbr.unlink(missing_ok=True)
    meta = packed_ramdisk.pack(raw_img, out_dbr)
    raw_img.unlink(missing_ok=True)
    print(f"Packed DBRDISK1 Data seed: {out_dbr} ({meta['encoded_bytes']} B for {meta['bytes'] >> 30} GiB)", flush=True)
    return out_dbr
