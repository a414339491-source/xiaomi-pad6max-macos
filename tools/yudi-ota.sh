#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Zero-Python POSIX /bin/sh In-macOS System-Level OTA & Dual-Boot Startup Disk CLI
# for Xiaomi Pad 6 Max 14 (yudi).
#
# Uses ONLY macOS built-in utilities (zero CLT or external interpreter dependency).
# Installed at /private/var/ngpu/sbin/yudi-ota inside the macOS system addon.
#
# Subcommands:
#   yudi-ota [--release-file PATH] status [--json]
#   yudi-ota [--release-file PATH] check [--json] [--manifest-url URL] [--proxy URL]
#   yudi-ota [--release-file PATH] set-next <macos|android|setup|menu|fastboot|none> [--reboot]
#   yudi-ota [--release-file PATH] start-ota [--yes] [--manifest-url URL] [--proxy URL]
set -eu

RELEASE_FILE="/private/var/ngpu/etc/yudi-release.json"
DEFAULT_MANIFEST_URL="https://github.com/a414339491-source/xiaomi-pad6max-macos/releases/latest/download/yudi-ota-manifest.json"
MIN_OTA_BATTERY_PCT=30
QQ_GROUP="513350424"

TMP_DIR=""
cleanup() {
    [ -n "$TMP_DIR" ] && /bin/rm -rf "$TMP_DIR" 2>/dev/null || true
}
trap cleanup EXIT INT TERM HUP

ensure_tmp_dir() {
    if [ -z "$TMP_DIR" ]; then
        TMP_DIR=$(/usr/bin/mktemp -d /tmp/yudi-ota.XXXXXX)
        /bin/chmod 0700 "$TMP_DIR"
    fi
}

validate_http_url() {
    _u="$1"
    case "$_u" in
        http://*|https://*) ;;
        *) return 1 ;;
    esac
    # Reject whitespace, quotes, shell metacharacters, and control chars
    case "$_u" in
        *[[:space:]]*|*\'*|*\"*|*\`*|*\;*|*\|*|*\&*|*\<*|*\>*|*\(*|*\)*|*\$*|*\\*)
            return 1 ;;
    esac
    return 0
}

json_escape() {
    LC_ALL=C /usr/bin/awk '
    BEGIN { ORS=""; first=1 }
    {
        if (!first) printf "\\n"
        first=0
        s=$0
        gsub(/\\/, "\\\\", s)
        gsub(/"/, "\\\"", s)
        gsub(/\b/, "\\b", s)
        gsub(/\f/, "\\f", s)
        gsub(/\r/, "\\r", s)
        gsub(/\t/, "\\t", s)
        printf "%s", s
    }'
}

# Strict RFC 8259 JSON object validator and top-level string field extractor.
# Decodes \uXXXX BMP escapes to UTF-8, validates nesting via recursive descent,
# and rejects trailing commas, mismatched brackets, and unquoted/trailing barewords.
# Exit 0 if JSON is valid (stdout = raw unescaped value if key is a string), exit 2 if invalid.
json_extract_string() {
    _file="$1"
    _key="$2"
    [ -f "$_file" ] || return 2
    LC_ALL=C /usr/bin/awk -v target_key="$_key" '
    function fail() { err = 1; exit 2 }
    function skip_ws() {
        while (pos <= n && substr(doc, pos, 1) ~ /[ \t\r\n]/) pos++
    }
    function hex_val(ch,   idx) {
        idx = index("0123456789abcdefABCDEF", ch)
        if (idx == 0) fail()
        if (idx <= 16) return idx - 1
        return idx - 7
    }
    function utf8_bmp(cp,   b1, b2, b3) {
        if (cp < 128) return sprintf("%c", cp)
        if (cp < 2048) {
            b1 = 192 + int(cp / 64)
            b2 = 128 + (cp % 64)
            return sprintf("%c%c", b1, b2)
        }
        b1 = 224 + int(cp / 4096)
        b2 = 128 + int((cp % 4096) / 64)
        b3 = 128 + (cp % 64)
        return sprintf("%c%c%c", b1, b2, b3)
    }
    function parse_string(   out, c, h1, h2, h3, h4, cp) {
        if (substr(doc, pos, 1) != "\"") fail()
        pos++
        out = ""
        while (pos <= n) {
            c = substr(doc, pos, 1)
            if (c == "\"") {
                pos++
                return out
            }
            if (c == "\\") {
                pos++
                if (pos > n) fail()
                c = substr(doc, pos, 1)
                if (c == "\"") { out = out "\""; pos++ }
                else if (c == "\\") { out = out "\\"; pos++ }
                else if (c == "/") { out = out "/"; pos++ }
                else if (c == "b") { out = out "\b"; pos++ }
                else if (c == "f") { out = out "\f"; pos++ }
                else if (c == "n") { out = out "\n"; pos++ }
                else if (c == "r") { out = out "\r"; pos++ }
                else if (c == "t") { out = out "\t"; pos++ }
                else if (c == "u") {
                    if (pos + 4 > n) fail()
                    h1 = hex_val(substr(doc, pos + 1, 1))
                    h2 = hex_val(substr(doc, pos + 2, 1))
                    h3 = hex_val(substr(doc, pos + 3, 1))
                    h4 = hex_val(substr(doc, pos + 4, 1))
                    cp = ((h1 * 16 + h2) * 16 + h3) * 16 + h4
                    out = out utf8_bmp(cp)
                    pos += 5
                } else {
                    fail()
                }
            } else {
                out = out c
                pos++
            }
        }
        fail()
    }
    function parse_number(   rest) {
        rest = substr(doc, pos)
        if (!match(rest, /^-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?/)) fail()
        pos += RLENGTH
    }
    function parse_array(   first) {
        if (substr(doc, pos, 1) != "[") fail()
        pos++
        skip_ws()
        if (pos <= n && substr(doc, pos, 1) == "]") { pos++; return }
        first = 1
        while (pos <= n) {
            if (!first) {
                if (substr(doc, pos, 1) != ",") fail()
                pos++
                skip_ws()
            }
            first = 0
            parse_value()
            skip_ws()
            if (pos <= n && substr(doc, pos, 1) == "]") { pos++; return }
            if (pos > n || substr(doc, pos, 1) != ",") fail()
        }
        fail()
    }
    function parse_object(is_top,   first, k, v, is_str) {
        if (substr(doc, pos, 1) != "{") fail()
        pos++
        skip_ws()
        if (pos <= n && substr(doc, pos, 1) == "}") { pos++; return }
        first = 1
        while (pos <= n) {
            if (!first) {
                if (substr(doc, pos, 1) != ",") fail()
                pos++
                skip_ws()
            }
            first = 0
            k = parse_string()
            skip_ws()
            if (pos > n || substr(doc, pos, 1) != ":") fail()
            pos++
            skip_ws()
            is_str = (pos <= n && substr(doc, pos, 1) == "\"")
            if (is_str) {
                v = parse_string()
                if (is_top && k == target_key) {
                    found_val = v
                    found = 1
                }
            } else {
                parse_value()
            }
            skip_ws()
            if (pos <= n && substr(doc, pos, 1) == "}") { pos++; return }
            if (pos > n || substr(doc, pos, 1) != ",") fail()
        }
        fail()
    }
    function parse_value(   c) {
        skip_ws()
        if (pos > n) fail()
        c = substr(doc, pos, 1)
        if (c == "\"") { parse_string(); return }
        if (c == "{") { parse_object(0); return }
        if (c == "[") { parse_array(); return }
        if (c == "t" && substr(doc, pos, 4) == "true") { pos += 4; return }
        if (c == "f" && substr(doc, pos, 5) == "false") { pos += 5; return }
        if (c == "n" && substr(doc, pos, 4) == "null") { pos += 4; return }
        if (c == "-" || c ~ /[0-9]/) { parse_number(); return }
        fail()
    }
    BEGIN {
        ORS = ""
        doc = ""
        err = 0
        found = 0
        found_val = ""
    }
    { doc = (NR == 1 ? $0 : doc "\n" $0) }
    END {
        if (err) exit 2
        n = length(doc)
        pos = 1
        skip_ws()
        parse_object(1)
        skip_ws()
        if (pos <= n) fail()
        if (found) printf "%s", found_val
        exit 0
    }' "$_file"
}

read_sysctl() {
    _name="$1"
    _default="$2"
    _val=$(/usr/sbin/sysctl -n "$_name" 2>/dev/null | /usr/bin/tr -d '\r\n' || true)
    if [ -n "$_val" ]; then
        printf '%s' "$_val"
    else
        printf '%s' "$_default"
    fi
}

# Sets global BATT_PCT (integer or empty for null) and BATT_CHARGING (1 or 0)
read_battery() {
    BATT_PCT=""
    BATT_CHARGING=1
    _pm_out=""
    if [ "${YUDI_OTA_PMSET_OUT+x}" = "x" ]; then
        _pm_out="$YUDI_OTA_PMSET_OUT"
    else
        _pm_out=$(/usr/bin/pmset -g batt 2>/dev/null || true)
        if [ -z "$_pm_out" ]; then
            return 0
        fi
    fi

    _parsed=$(printf '%s\n' "$_pm_out" | /usr/bin/awk '
    BEGIN { chg=0; pct="" }
    {
        low = tolower($0)
        if (index($0, "AC Power") > 0 || (index(low, "charging;") > 0 && index(low, "discharging;") == 0) || index(low, "charged;") > 0) {
            chg = 1
        }
        if (pct == "" && match($0, /[0-9]+%/)) {
            val = substr($0, RSTART, RLENGTH - 1) + 0
            if (val < 0) val = 0
            if (val > 100) val = 100
            pct = val
        }
    }
    END { printf "%s %d\n", pct, chg }')

    BATT_PCT=$(printf '%s' "$_parsed" | /usr/bin/awk '{if (NF == 2) print $1}')
    BATT_CHARGING=$(printf '%s' "$_parsed" | /usr/bin/awk '{print $NF}')
}

# Returns 0 if remote > current (multi-segment numeric comparison, strips leading v)
version_is_newer() {
    _rem="$1"
    _cur="$2"
    /usr/bin/awk -v r="$_rem" -v c="$_cur" '
    function split_nums(s, arr,   n, i, ch, cur, in_num) {
        n = 0; cur = ""; in_num = 0
        for (i = 1; i <= length(s); i++) {
            ch = substr(s, i, 1)
            if (ch ~ /[0-9]/) {
                cur = cur ch
                in_num = 1
            } else if (in_num) {
                arr[++n] = cur + 0
                cur = ""; in_num = 0
            }
        }
        if (in_num) arr[++n] = cur + 0
        if (n == 0) arr[++n] = 0
        return n
    }
    BEGIN {
        nr = split_nums(r, ra)
        nc = split_nums(c, ca)
        w = (nr > nc) ? nr : nc
        for (i = 1; i <= w; i++) {
            rv = (i <= nr) ? ra[i] : 0
            cv = (i <= nc) ? ca[i] : 0
            if (rv > cv) exit 0
            if (rv < cv) exit 1
        }
        exit 1
    }'
}

read_release_fields() {
    REL_VERSION="1.2.0"
    REL_DEVICE="yudi"
    REL_CHANNEL="stable"
    REL_COMMIT=""
    REL_BUILD_DATE=""
    REL_MANIFEST_URL=""
    if [ -f "$RELEASE_FILE" ]; then
        if _v=$(json_extract_string "$RELEASE_FILE" "version" 2>/dev/null); then
            [ -n "$_v" ] && REL_VERSION="$_v"
            _d=$(json_extract_string "$RELEASE_FILE" "device" 2>/dev/null || true)
            [ -n "$_d" ] && REL_DEVICE="$_d"
            _c=$(json_extract_string "$RELEASE_FILE" "channel" 2>/dev/null || true)
            [ -n "$_c" ] && REL_CHANNEL="$_c"
            REL_COMMIT=$(json_extract_string "$RELEASE_FILE" "commit" 2>/dev/null || true)
            REL_BUILD_DATE=$(json_extract_string "$RELEASE_FILE" "build_date" 2>/dev/null || true)
            REL_MANIFEST_URL=$(json_extract_string "$RELEASE_FILE" "manifest_url" 2>/dev/null || true)
        fi
    fi
}

set_next_start() {
    _target="$1"
    case "$_target" in
        none|macos|android|setup|menu|fastboot) ;;
        *)
            printf 'ERROR: invalid next_start target: %s\n' "$_target" >&2
            return 1
            ;;
    esac
    if [ "${YUDI_OTA_DRY_RUN:-0}" != "1" ]; then
        /usr/sbin/sysctl -w "kern.yudi.next_start=$_target"
        /bin/sync 2>/dev/null || true
    fi
    return 0
}

trigger_reboot() {
    if [ "${YUDI_OTA_DRY_RUN:-0}" = "1" ]; then
        return 0
    fi
    /bin/sync 2>/dev/null || true
    if ! /sbin/shutdown -r now 2>/dev/null; then
        /usr/bin/osascript -e 'tell application "System Events" to restart' 2>/dev/null || true
    fi
}

cmd_status() {
    _json=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --json) _json=1; shift ;;
            --release-file)
                [ $# -ge 2 ] || { printf 'ERROR: --release-file requires a path\n' >&2; exit 2; }
                RELEASE_FILE="$2"; shift 2 ;;
            *)
                printf 'ERROR: unknown option for status: %s\n' "$1" >&2
                exit 2 ;;
        esac
    done

    read_release_fields
    _layout=$(read_sysctl "kern.yudi.boot_layout" "unknown")
    _next=$(read_sysctl "kern.yudi.next_start" "none")
    read_battery

    _dualboot="false"
    case "$_layout" in
        *android*) _dualboot="true" ;;
    esac

    if [ "$_json" -eq 1 ]; then
        _batt_json="null"
        [ -n "$BATT_PCT" ] && _batt_json="$BATT_PCT"
        _chg_json="false"
        [ "$BATT_CHARGING" -eq 1 ] && _chg_json="true"
        printf '{\n'
        printf '  "version": "%s",\n' "$(printf '%s' "$REL_VERSION" | json_escape)"
        printf '  "device": "%s",\n' "$(printf '%s' "$REL_DEVICE" | json_escape)"
        printf '  "channel": "%s",\n' "$(printf '%s' "$REL_CHANNEL" | json_escape)"
        printf '  "commit": "%s",\n' "$(printf '%s' "$REL_COMMIT" | json_escape)"
        printf '  "build_date": "%s",\n' "$(printf '%s' "$REL_BUILD_DATE" | json_escape)"
        printf '  "manifest_url": "%s",\n' "$(printf '%s' "$REL_MANIFEST_URL" | json_escape)"
        printf '  "boot_layout": "%s",\n' "$(printf '%s' "$_layout" | json_escape)"
        printf '  "next_start": "%s",\n' "$(printf '%s' "$_next" | json_escape)"
        printf '  "dualboot": %s,\n' "$_dualboot"
        printf '  "battery": %s,\n' "$_batt_json"
        printf '  "charging": %s,\n' "$_chg_json"
        printf '  "qq_group": "%s"\n' "$QQ_GROUP"
        printf '}\n'
    else
        _chg_txt="电池供电"
        [ "$BATT_CHARGING" -eq 1 ] && _chg_txt="充电中/外接电源"
        _batt_disp="${BATT_PCT:-unknown}"
        printf 'Yudi macOS 版本: %s (%s)\n' "$REL_VERSION" "$REL_DEVICE"
        printf '磁盘布局:        %s\n' "$_layout"
        printf '下次启动目标:    %s\n' "$_next"
        printf '当前电量:        %s%% (%s)\n' "$_batt_disp" "$_chg_txt"
        printf '交流反馈 QQ 群:  %s (小米pad6max onMac 交流群)\n' "$QQ_GROUP"
    fi
}

cmd_check() {
    _json=0
    _manifest_url=""
    _proxy=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --json) _json=1; shift ;;
            --manifest-url)
                [ $# -ge 2 ] || { printf 'ERROR: --manifest-url requires a URL\n' >&2; exit 2; }
                _manifest_url="$2"; shift 2 ;;
            --proxy)
                [ $# -ge 2 ] || { printf 'ERROR: --proxy requires a URL\n' >&2; exit 2; }
                _proxy="$2"; shift 2 ;;
            --release-file)
                [ $# -ge 2 ] || { printf 'ERROR: --release-file requires a path\n' >&2; exit 2; }
                RELEASE_FILE="$2"; shift 2 ;;
            *)
                printf 'ERROR: unknown option for check: %s\n' "$1" >&2
                exit 2 ;;
        esac
    done

    read_release_fields
    if [ -z "$_manifest_url" ]; then
        if [ -n "$REL_MANIFEST_URL" ]; then
            _manifest_url="$REL_MANIFEST_URL"
        else
            _manifest_url="$DEFAULT_MANIFEST_URL"
        fi
    fi

    if ! validate_http_url "$_manifest_url"; then
        printf 'ERROR: invalid manifest URL: %s\n' "$_manifest_url" >&2
        exit 1
    fi
    if [ -n "$_proxy" ]; then
        if ! validate_http_url "$_proxy"; then
            printf 'ERROR: invalid proxy URL: %s\n' "$_proxy" >&2
            exit 1
        fi
    fi

    ensure_tmp_dir
    _tmp="$TMP_DIR/body"
    _cand_file="$TMP_DIR/cands"
    _fetched=0
    _mirror_used=""
    _rem_ver=""
    _changelog=""
    _min_ver=""
    _rel_url=""

    # Build candidate URL list (newline-separated)
    _cands=""
    if [ -n "${YUDI_OTA_MIRRORS:-}" ]; then
        _cands=$(printf '%s' "$YUDI_OTA_MIRRORS" | /usr/bin/tr ' ' '\n')
    elif [ -n "$_proxy" ]; then
        _cands="$_manifest_url"
    else
        case "$_manifest_url" in
            https://github.com/*)
                _cands="https://ghfast.top/${_manifest_url}
https://gh-proxy.org/${_manifest_url}
${_manifest_url}"
                ;;
            *)
                _cands="$_manifest_url"
                ;;
        esac
    fi

    printf '%s\n' "$_cands" > "$_cand_file"
    while IFS= read -r _cand; do
        [ -n "$_cand" ] || continue
        if ! validate_http_url "$_cand"; then
            continue
        fi
        /bin/rm -f "$_tmp"
        _rc=0
        if [ -n "$_proxy" ]; then
            /usr/bin/curl -fsSL --connect-timeout 8 --max-time 20 \
                --proxy "$_proxy" -A "yudi-ota-macos/1.2" \
                -o "$_tmp" "$_cand" 2>/dev/null || _rc=$?
        else
            /usr/bin/curl -fsSL --connect-timeout 8 --max-time 20 \
                -A "yudi-ota-macos/1.2" \
                -o "$_tmp" "$_cand" 2>/dev/null || _rc=$?
        fi
        if [ "$_rc" -ne 0 ] || [ ! -s "$_tmp" ]; then
            continue
        fi
        _schema=$(json_extract_string "$_tmp" "schema" 2>/dev/null) || continue
        if [ "$_schema" != "yudi-ota-manifest/1" ]; then
            continue
        fi
        _rem_ver=$(json_extract_string "$_tmp" "version" 2>/dev/null) || continue
        if [ -z "$_rem_ver" ]; then
            continue
        fi
        _changelog=$(json_extract_string "$_tmp" "changelog" 2>/dev/null || true)
        _min_ver=$(json_extract_string "$_tmp" "min_version" 2>/dev/null || true)
        _rel_url=$(json_extract_string "$_tmp" "release_url" 2>/dev/null || true)
        _mirror_used="$_cand"
        _fetched=1
        break
    done < "$_cand_file"

    if [ "$_fetched" -ne 1 ]; then
        printf 'ERROR: 无法获取在线更新清单（所有镜像均失败或返回无效 schema）\n' >&2
        exit 1
    fi

    _avail="false"
    if version_is_newer "$_rem_ver" "$REL_VERSION"; then
        _avail="true"
    fi

    if [ "$_json" -eq 1 ]; then
        printf '{\n'
        printf '  "current_version": "%s",\n' "$(printf '%s' "$REL_VERSION" | json_escape)"
        printf '  "remote_version": "%s",\n' "$(printf '%s' "$_rem_ver" | json_escape)"
        printf '  "update_available": %s,\n' "$_avail"
        printf '  "changelog": "%s",\n' "$(printf '%s' "$_changelog" | json_escape)"
        printf '  "min_version": "%s",\n' "$(printf '%s' "$_min_ver" | json_escape)"
        printf '  "release_url": "%s",\n' "$(printf '%s' "$_rel_url" | json_escape)"
        printf '  "mirror": "%s"\n' "$(printf '%s' "$_mirror_used" | json_escape)"
        printf '}\n'
    else
        if [ "$_avail" = "true" ]; then
            printf '发现新版本: %s（当前 %s）\n' "$_rem_ver" "$REL_VERSION"
            if [ -n "$_changelog" ]; then
                printf '更新说明: %s\n' "$_changelog"
            fi
        else
            printf '当前已是最新版本 (%s)\n' "$REL_VERSION"
        fi
    fi
}

cmd_set_next() {
    _target=""
    _reboot=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --reboot) _reboot=1; shift ;;
            --release-file)
                [ $# -ge 2 ] || { printf 'ERROR: --release-file requires a path\n' >&2; exit 2; }
                RELEASE_FILE="$2"; shift 2 ;;
            -*)
                printf 'ERROR: unknown option for set-next: %s\n' "$1" >&2
                exit 2 ;;
            *)
                if [ -z "$_target" ]; then
                    _target="$1"; shift
                else
                    printf 'ERROR: unexpected argument for set-next: %s\n' "$1" >&2
                    exit 2
                fi ;;
        esac
    done
    if [ -z "$_target" ]; then
        printf 'ERROR: set-next requires a target (none|macos|android|setup|menu|fastboot)\n' >&2
        exit 2
    fi
    set_next_start "$_target"
    printf '已设置下次启动目标为: %s\n' "$_target"
    if [ "$_reboot" -eq 1 ]; then
        trigger_reboot
    fi
}

cmd_start_ota() {
    _yes=0
    _manifest_url=""
    _proxy=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --yes) _yes=1; shift ;;
            --manifest-url)
                [ $# -ge 2 ] || { printf 'ERROR: --manifest-url requires a URL\n' >&2; exit 2; }
                _manifest_url="$2"; shift 2 ;;
            --proxy)
                [ $# -ge 2 ] || { printf 'ERROR: --proxy requires a URL\n' >&2; exit 2; }
                _proxy="$2"; shift 2 ;;
            --release-file)
                [ $# -ge 2 ] || { printf 'ERROR: --release-file requires a path\n' >&2; exit 2; }
                RELEASE_FILE="$2"; shift 2 ;;
            *)
                printf 'ERROR: unknown option for start-ota: %s\n' "$1" >&2
                exit 2 ;;
        esac
    done
    if [ -n "$_manifest_url" ] && ! validate_http_url "$_manifest_url"; then
        printf 'ERROR: invalid manifest URL: %s\n' "$_manifest_url" >&2
        exit 1
    fi
    if [ -n "$_proxy" ] && ! validate_http_url "$_proxy"; then
        printf 'ERROR: invalid proxy URL: %s\n' "$_proxy" >&2
        exit 1
    fi

    read_battery
    if [ -n "$BATT_PCT" ] && [ "$BATT_PCT" -lt "$MIN_OTA_BATTERY_PCT" ] && [ "$BATT_CHARGING" -eq 0 ]; then
        printf 'ERROR: 电量过低（%s%%，未接电源），为防止更新中断请连接充电器或充至 %s%% 以上后重试。\n' \
            "$BATT_PCT" "$MIN_OTA_BATTERY_PCT" >&2
        exit 2
    fi
    if [ "$_yes" -ne 1 ]; then
        printf '请传入 --yes 以确认重启进入在线 OTA 更新环境。\n' >&2
        exit 1
    fi

    set_next_start "setup"
    printf '已写入 PMK8350 SDAM 下次启动目标 (setup / yudi.wish=update)，正在重启进入无损 OTA 更新…\n'
    trigger_reboot
}

# Parse global options before subcommand
while [ $# -gt 0 ]; do
    case "$1" in
        --release-file)
            [ $# -ge 2 ] || { printf 'ERROR: --release-file requires a path\n' >&2; exit 2; }
            RELEASE_FILE="$2"; shift 2 ;;
        -h|--help)
            printf 'Usage: yudi-ota [--release-file PATH] <status|check|set-next|start-ota> [options]\n'
            exit 0 ;;
        *)
            break ;;
    esac
done

if [ $# -lt 1 ]; then
    printf 'Usage: yudi-ota [--release-file PATH] <status|check|set-next|start-ota> [options]\n' >&2
    exit 2
fi

SUBCMD="$1"
shift
case "$SUBCMD" in
    status) cmd_status "$@" ;;
    check) cmd_check "$@" ;;
    set-next) cmd_set_next "$@" ;;
    start-ota) cmd_start_ota "$@" ;;
    *)
        printf 'ERROR: unknown subcommand: %s\n' "$SUBCMD" >&2
        exit 2 ;;
esac
