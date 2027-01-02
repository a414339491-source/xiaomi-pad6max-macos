#!/usr/bin/env python3
"""yudi-only macOS 27.3 (26C5035r) GopFramebuffer + AppleKeyStoreState + SoftwareAES archive builder.

Derived from UniXNU-sheng/scripts/build-gop-legacy-display-27.py, stripped of all SM8550/sheng-specific
hardware drivers (Adreno 740, Ath12k Wi-Fi, QCA Bluetooth, Iris video, ADSP audio, Wn8030 keyboard,
touch/buttons/USB/Ethernet) so Xiaomi Pad 6 Max 14 (yudi, SM8475) gets clean 2880x1800 GOP scanout,
software AppleKeyStore state, and software IOAESAccelerator (so AppleImage4 does not block IOKit quiet).
"""
import hashlib
import json
import os
from pathlib import Path
import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent))
from yudi_dpu81_frontend import apply_dpu81_frontend
from yudi_patches import apply_replacements
from yudi_patches.adsp import ADSP_REPLS
from yudi_patches.audio_service import patch_sheng_audio_service_source
from yudi_patches.backlight import BL_REPLS
from yudi_patches.battery_fastcharge import build_battery_fastcharge
from yudi_patches.bluetooth import build_bluetooth
from yudi_patches.buttons import BTN_REPLS
from yudi_patches.camera import SMMU_BYPASS_H_REPLS, build_camera
from yudi_patches.cpufreq_thermal import CF_REPLS, TH_HREPLS, TH_REPLS
from yudi_patches.display_support import display_support_source
from yudi_patches.keyboard import KBP_REPLS
from yudi_patches.usb_dwc3 import DWC_REPLS
from yudi_patches.video_venus import build_video_venus
import struct
import subprocess
import sys

from kernel_target import ARCH, IOS_VERSION, TRIPLE

BUILD = os.environ.get('UNIXNU_IPSW_BUILD') or '26C5035r'
MACOS = os.environ.get('UNIXNU_XNU_TARGET') == 'macosx'
if ARCH != 'arm64e' or IOS_VERSION.split('.')[0] != '27' or (BUILD, MACOS) != ('26C5035r', True):
    raise SystemExit(f'build-yudi-legacy-display-27.py supports arm64e macOS 27.3 (26C5035r), got {ARCH}/{IOS_VERSION}/{BUILD}/macos={MACOS}.')

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'build/native-legacy-display'
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT / 'kits/XnuPrelink'))

ABI_PATH = Path(__file__).resolve().with_name(f'legacy-display-{BUILD}.json')
abi = json.loads(ABI_PATH.read_text())
# Upgrade macOS 27.3 (26C5035r) vtable slots to match GopFramebuffer@94af491 (UniXNU-sheng 8076f35):
#   slot 470 = are_timings_enabled() const (NEVER wipe live swap queue from slot 470!)
#   slot 471 = clear_up_swap_queue_gated() (called on 5s timeout/cancel)
#   slot 333 = getDigitalModeBlock(...) const (macOS IOMobileFramebufferGetDigitalOutMode block 65)
if BUILD == '26C5035r' and 'clear_up_swap_queue_gated' not in abi['methods']:
    abi['methods'].pop('cancelSwapsAfterTimeout', None)
    abi['methods']['are_timings_enabled'] = 470
    abi['methods']['clear_up_swap_queue_gated'] = 471
    abi['methods']['getDigitalModeBlock'] = 333
    abi['prototypes'].pop('cancelSwapsAfterTimeout', None)
    abi['prototypes']['are_timings_enabled'] = 'bool are_timings_enabled() const'
    abi['prototypes']['clear_up_swap_queue_gated'] = 'void clear_up_swap_queue_gated()'
    abi['prototypes']['getDigitalModeBlock'] = (
        'IOReturn getDigitalModeBlock(task_t,uint32_t,uint32_t,const uint64_t *,uint32_t,uint8_t *,size_t) const'
    )
    abi['bindings']['__ZN25IOMobileFramebufferLegacy25clear_up_swap_queue_gatedEv'] = '0xfffffe000ac26dbc'
    for old_k in ('cancelSwapsAfterTimeout', 'opaque471', 'opaque333'):
        abi['names'].pop(old_k, None)
    abi['names']['are_timings_enabled'] = ['are_timings_enabled', 'Ev']
    abi['names']['clear_up_swap_queue_gated'] = ['clear_up_swap_queue_gated', 'Ev']
    abi['names']['getDigitalModeBlock'] = ['opaque333_35712', 'EP4taskjjPKyjPhm']
if BUILD == '26C5035r' and 'setMatrix' not in abi['methods']:
    abi['methods']['setMatrix'] = 309
    abi['methods']['setBrightnessCorrection'] = 314
    abi['prototypes']['setMatrix'] = 'IOReturn setMatrix(uint32_t,const uint64_t (*)[3][3])'
    abi['prototypes']['setBrightnessCorrection'] = 'IOReturn setBrightnessCorrection(uint32_t)'
    for old_k in ('opaque309', 'opaque314'):
        abi['names'].pop(old_k, None)
    abi['names']['setMatrix'] = ['opaque309_70797', 'EjPA3_A3_Ky']
    abi['names']['setBrightnessCorrection'] = ['opaque314_12393', 'Ej']
PLANAR_BINDINGS_26C5035R = {
    '_native_legacy_surface_plane_offset': '0xfffffe000aee28dc',
    '_native_legacy_surface_plane_size': '0xfffffe000aee29a8',
    '_native_legacy_surface_plane_width': '0xfffffe000aee2a74',
    '_native_legacy_surface_plane_height': '0xfffffe000aee2b40',
    '_native_legacy_surface_plane_stride': '0xfffffe000aee2da4',
    '_native_legacy_surface_plane_element': '0xfffffe000aee2e70',
    '_native_legacy_surface_copy_value': '0xfffffe000aee8898',
}
if BUILD == '26C5035r':
    for sym, addr in PLANAR_BINDINGS_26C5035R.items():
        abi['bindings'].setdefault(sym, addr)
HAS_PLANAR_IOSURFACE = all(sym in abi['bindings'] for sym in PLANAR_BINDINGS_26C5035R)
BASE = abi.get('base_slots', 168)
slide = int(abi['collection_slide'], 16)
slots = [(int(t, 16), int(d, 16)) for t, d in abi['slots']]
D, R, N = abi['display'], abi['request'], abi.get('notify', {})


def run(cmd, **kw):
    return subprocess.check_output([str(x) for x in cmd], timeout=300, **kw)


def require(v, why):
    if not v:
        raise SystemExit(why)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def discriminator(name):
    """clang ptrauth_string_discriminator: SipHash-2-4 with fixed key, modulo 0xffff, plus one."""
    mask = (1 << 64) - 1
    rotl = lambda x, b: ((x << b) | (x >> (64 - b))) & mask  # noqa: E731
    key = bytes([0xb5, 0xd4, 0xc9, 0xeb, 0x79, 0x10, 0x4a, 0x79, 0x6f, 0xec, 0x8b, 0x1b, 0x42, 0x87, 0x81, 0xd4])
    k0, k1 = struct.unpack('<2Q', key)
    v = [0x736f6d6570736575 ^ k0, 0x646f72616e646f6d ^ k1, 0x6c7967656e657261 ^ k0, 0x7465646279746573 ^ k1]

    def rounds(n):
        for _ in range(n):
            v[0] = (v[0] + v[1]) & mask; v[1] = rotl(v[1], 13) ^ v[0]; v[0] = rotl(v[0], 32)
            v[2] = (v[2] + v[3]) & mask; v[3] = rotl(v[3], 16) ^ v[2]
            v[0] = (v[0] + v[3]) & mask; v[3] = rotl(v[3], 21) ^ v[0]
            v[2] = (v[2] + v[1]) & mask; v[1] = rotl(v[1], 17) ^ v[2]; v[2] = rotl(v[2], 32)

    data = name.encode()
    full = len(data) & ~7
    for i in range(0, full, 8):
        m = struct.unpack_from('<Q', data, i)[0]
        v[3] ^= m; rounds(2); v[0] ^= m
    b = len(data) << 56 & mask
    for i, c in enumerate(data[full:]):
        b |= c << (8 * i)
    v[3] ^= b; rounds(2); v[0] ^= b; v[2] ^= 0xff; rounds(4)
    return (v[0] ^ v[1] ^ v[2] ^ v[3]) % 0xffff + 1


def macho(data):
    magic, cpu, _, _, count = struct.unpack_from('<5I', data)
    require(magic == 0xfeedfacf and cpu == 0x100000c, 'arm64 Mach-O object')
    commands, segments, offset = [], [], 32
    for _ in range(count):
        command, size = struct.unpack_from('<2I', data, offset)
        commands.append((command, offset, size))
        if command == 0x19:
            nsects = struct.unpack_from('<I', data, offset + 64)[0]
            sections = []
            for i in range(nsects):
                at = offset + 72 + 80 * i
                va, length, fileoff = struct.unpack_from('<QQI', data, at + 32)
                sections.append({'name': data[at:at + 16].rstrip(b'\0').decode(), 'va': va, 'size': length,
                                 'fileoff': fileoff, 'command_offset': at})
            segments.append({'sections': sections})
        offset += size
    return {'commands': commands, 'segments': segments}


def object_symbols(data):
    commands = macho(data)['commands']
    st = next(p for c, p, _ in commands if c == 2)
    sy, count, strings, _ = struct.unpack_from('<4I', data, st + 8)
    found = []
    for i in range(count):
        ix, kind, _, _, va = struct.unpack_from('<IBBHQ', data, sy + i * 16)
        found.append((data[strings + ix:data.index(b'\0', strings + ix)].decode(), va, kind))
    return found


def object_vtable(data, found, name, count):
    va = next(v for n, v, _ in found if n == name)
    entries = {}
    for segment in macho(data)['segments']:
        for sec in segment['sections']:
            if sec['va'] <= va < sec['va'] + sec['size']:
                ro, rc = struct.unpack_from('<2I', data, sec['command_offset'] + 56)
                for i in range(rc):
                    offset, bits = struct.unpack_from('<2I', data, ro + i * 8)
                    if bits >> 27 & 1 and bits >> 25 & 3 == 3 and bits >> 28 == 11:
                        entries[sec['va'] + offset] = (found[bits & 0xffffff][0],
                                                       struct.unpack_from('<Q', data, sec['fileoff'] + offset)[0])
    return [entries.get(va + 16 + i * 8) for i in range(count)]


# 1. Generate OriginalLegacyFramebufferABI.h and compile NativeLegacyDisplay
PROTOTYPES = abi['prototypes']
by_slot = {slot: name for name, slot in abi['methods'].items()}
PURE_TARGET = int(abi['pure_target'], 16)
pure = {i for i, (t, _) in enumerate(slots) if t == PURE_TARGET}
renames = []
for base, (name, suffix) in abi['names'].items():
    cv = 'K' if PROTOTYPES.get(base, '').endswith(' const') else ''
    mangled = f'_ZN{cv}25IOMobileFramebufferLegacy{len(name)}{name}{suffix}'
    slot = abi['methods'].get(base) or int(base[len('opaque'):])
    require(discriminator(mangled) == slots[slot][1], f'Reviewed name {name} has the diversity of slot {slot}')
    renames.append(f'#define {base} {name}\n')
leaves = ' '.join(f'LEAF({i})' for i in abi['leaves'])
PROTECTION_DEFINE = '#define NATIVE_LEGACY_PROTECTION_BITS 1\n' if 'protectionBits' in abi['methods'] else ''
CLEAR_QUEUE_DEFINE = (
    '#define NATIVE_LEGACY_CLEAR_SWAP_QUEUE 1\n' if 'clear_up_swap_queue_gated' in abi['methods']
    else '#define NATIVE_LEGACY_CANCEL_SWAPS 1\n'
)
DIGITAL_MODE_BLOCK_DEFINE = '#define NATIVE_LEGACY_DIGITAL_MODE_BLOCK 1\n' if 'getDigitalModeBlock' in abi['methods'] else ''
PLANAR_IOSURFACE_DEFINE = f'#define NATIVE_LEGACY_HAS_PLANAR_IOSURFACE {1 if HAS_PLANAR_IOSURFACE else 0}\n'
MACOS_CONSTANTS = (
    '#define NATIVE_LEGACY_MACOS 1\n'
    f"static constexpr unsigned kLegacyCurrentSwap={D['current']};\n"
    f"static constexpr unsigned kRequestDropReasons={R.get('drop_reasons', 0)},kRequestSwapInfoA={R.get('swap_info_a', 0)},kRequestSwapInfoB={R.get('swap_info_b', 0)};\n"
    f"static constexpr unsigned kLegacySwapInfoTime={D.get('swap_info_time', 0)},kLegacySwapInfoHeld={D.get('swap_info_held', 0)};\n"
    f"static constexpr unsigned kNotifyAsyncReference={N.get('async_reference', 0)},kNotifyMask={N.get('mask', 0)},kNotifyLastTime={N.get('last_time', 0)};\n"
)

header = f'''// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <IOKit/IOService.h>
#include <libkern/libkern.h>
extern "C" OSObject *native_legacy_default_surface_create(OSObject *,uint32_t,uint32_t);
struct OriginalLegacySwapRequest;
struct OriginalLegacyStateRequest {{uint32_t skipRequested,requested,skipPowered,powered;uint8_t changed;uint8_t pad[11];}};
static constexpr unsigned kLegacyVsyncClients={D['vsync_clients']};
static constexpr unsigned kRequestRect0={R['rect0']},kRequestRect1={R['rect1']},kRequestMasks={R['masks']},kRequestOptions={R['options']},kRequestDims={R['dims']},kRequestSurfaces={R['surfaces']},kRequestNext={R['next']};
#define NATIVE_LEGACY_LEAVES(LEAF) {leaves}
#define NATIVE_LEGACY_DEFAULT_SURFACE 1
{CLEAR_QUEUE_DEFINE}{DIGITAL_MODE_BLOCK_DEFINE}{PROTECTION_DEFINE}{PLANAR_IOSURFACE_DEFINE}{MACOS_CONSTANTS}static constexpr unsigned kLegacyDefaultSurface={D['default_surface']};
{''.join(renames)}class IOMobileFramebufferLegacy : public IOService {{
 OSDeclareAbstractStructors(IOMobileFramebufferLegacy)
 unsigned char originalPrivate[{abi['instance_size']}-sizeof(IOService)];
public:
 bool installDefaultSurface(uint32_t width,uint32_t height) {{
  auto self=reinterpret_cast<unsigned char *>(this);
  OSObject *root=nullptr,*surface=nullptr;
  memcpy(&surface,self+kLegacyDefaultSurface,sizeof(surface));
  if(surface)return true;
  memcpy(&root,self+{D['surface_root']},sizeof(root));
  if(!root)return false;
  surface=native_legacy_default_surface_create(root,width,height);
  if(!surface)return false;
  memcpy(self+kLegacyDefaultSurface,&surface,sizeof(surface));
  return true;
 }}
 void installBootDimensions(uint32_t width,uint32_t height) {{
  memcpy(reinterpret_cast<unsigned char *>(this)+{D['width']},&width,4);memcpy(reinterpret_cast<unsigned char *>(this)+{D['height']},&height,4);
 }}
 const OriginalLegacySwapRequest *pendingSwapRequest() const {{
  const OriginalLegacySwapRequest *request=nullptr;
  memcpy(&request,reinterpret_cast<const unsigned char *>(this)+{D['head']},sizeof(request));return request;
 }}
 const OriginalLegacySwapRequest *queuedAfter(const OriginalLegacySwapRequest *request) const {{
  if(!request)return nullptr;
  const OriginalLegacySwapRequest *next=nullptr;
  memcpy(&next,reinterpret_cast<const unsigned char *>(request)+kRequestNext,sizeof(next));return next;
 }}
 bool activateOnlyPendingSwap(const OriginalLegacySwapRequest *request) {{
  auto self=reinterpret_cast<unsigned char *>(this);
  auto bytes=reinterpret_cast<const unsigned char *>(request);
  const void *current=nullptr,*head=nullptr,*tail=nullptr,*next=nullptr,*previous=nullptr;
  memcpy(&current,self+{D['current']},8);memcpy(&head,self+{D['head']},8);memcpy(&tail,self+{D['tail']},8);
  if(!request || current || head!=request)return false;
  memcpy(&next,bytes+{R['next']},8);memcpy(&previous,bytes+{R['prev']},8);
  if(previous!=self+{D['head']})return false;
  if(next) {{
   const void *link=self+{D['head']};
   memcpy(const_cast<unsigned char *>(reinterpret_cast<const unsigned char *>(next))+{R['prev']},&link,8);
  }} else if(tail!=bytes+{R['next']})return false;
  memcpy(self+{D['current']},&request,8);
  if(next) {{memcpy(self+{D['head']},&next,8);}}
  else {{const void *empty=nullptr,*emptyTail=self+{D['head']};memcpy(self+{D['head']},&empty,8);memcpy(self+{D['tail']},&emptyTail,8);}}
  return true;
 }}
 void free() override;
 bool init(OSDictionary *properties=nullptr) override;
 IOReturn setProperties(OSObject *) override;
 void systemWillShutdown(IOOptionBits) override;
 IOService *probe(IOService *,SInt32 *) override;
 bool start(IOService *) override;
 void stop(IOService *) override;
 IOWorkLoop *getWorkLoop() const override;
 IOReturn newUserClient(task_t,void *,UInt32,IOUserClient **) override;
 IOReturn setPowerState(unsigned long,IOService *) override;
'''
for i in range(BASE, len(slots)):
    if i in by_slot:
        header += f' virtual {PROTOTYPES[by_slot[i]]};\n'
    elif i in pure:
        header += f' virtual __attribute__((noreturn)) void opaque{i}()=0;\n'
    else:
        header += f' virtual __attribute__((deprecated("Unclassified ABI: never call from source"))) void opaque{i}();\n'
header += f'}};\nstatic_assert(sizeof(IOMobileFramebufferLegacy)=={abi["instance_size"]},"Actual original instance extent");\n'
(OUT / 'OriginalLegacyFramebufferABI.h').write_text(header)
# Apply SM8475 DPU 8.1 4-layer + video + motion frontend overlay on GopFramebuffer@9c23b508
# before applying board-specific yudi patches.
_overlay_candidates = (
    Path(__file__).resolve().parents[1] / 'package/display',
    ROOT / 'kits/sheng/display',
    Path(os.environ.get('UNIXNU_DEVICE') or Path(__file__).resolve().parents[1]) / 'package/display',
)
_overlay_dir = next((p for p in _overlay_candidates if (p / 'GopFramebuffer.patch').is_file()), None)
require(_overlay_dir is not None, 'Missing package/display/GopFramebuffer.patch overlay directory')
apply_dpu81_frontend(ROOT / 'drivers/GopFramebuffer', _overlay_dir)
# SM8475 (yudi): DPU 8.0 MDP range is 0xae01000+0x83000 (capep.dts 0xae00000+0x84000) and boot stride is 2880*4 = 0x2d00.
# Also enable Stage-5 Wave 2 rotated-layer support (90/180/270 deg) via cache-tiled BGRA copy when WindowServer rotates.
nld_src = ROOT / 'drivers/GopFramebuffer/NativeLegacyDisplay.cpp'
nld_txt = nld_src.read_text()
if 'kBootStride=0x2fa0;' in nld_txt:
    nld_txt = nld_txt.replace('kBootStride=0x2fa0;', 'kBootStride=0x2d00;', 1)
require('kBootStride=0x2d00;' in nld_txt, 'NativeLegacyDisplay.cpp missing yudi kBootStride=0x2d00')
if 'IODeviceMemory::withRange(0xae01000,0x8f000);' in nld_txt:
    # Align MDP mapping base/length to 16 KiB (0xae00000+0x84000) so both 4K and 16K kernels succeed,
    # then offset mdp by +0x1000 back to 0xae01000 AND upgrade SSPP_VIG_0/1 from UEFI's 60 Hz splash
    # low-priority QoS LUTs (CREQ_LUT_1=0x00112234 priority 0..1, DANGER_LUT=0x3ffff) to SM8475 capep.dts
    # 120 Hz real-time urgent QoS LUTs (DANGER=0x03ffffff, SAFE=0x0000e000, CREQ=0x77777777/0x02366677)
    # so Adreno 730 Metal bursts never starve dual-DSI VIG0/VIG1 scanout or trigger NT36532E ESD_ERR!
    nld_txt = nld_txt.replace('IODeviceMemory::withRange(0xae01000,0x8f000);', 'IODeviceMemory::withRange(0xae00000,0x84000);', 1)
    nld_txt = nld_txt.replace(
        'mdp=reinterpret_cast<volatile uint32_t *>(mdpMap->getVirtualAddress());',
        'mdp=reinterpret_cast<volatile uint32_t *>(mdpMap->getVirtualAddress()+0x1000);\n'
        '        {\n'
        '            const uint32_t preD=mdp[(0x4000+0x60)/4],preS=mdp[(0x4000+0x64)/4],preC0=mdp[(0x4000+0x74)/4],preC1=mdp[(0x4000+0x78)/4],preSt=mdp[0x14/4];\n'
        '            for(uint32_t vig:kVig){\n'
        '                mdp[(vig+0x60)/4]=0x03ffffffu; /* SSPP_DANGER_LUT (120Hz linear urgent) */\n'
        '                mdp[(vig+0x64)/4]=0x0000e000u; /* SSPP_SAFE_LUT */\n'
        '                mdp[(vig+0x74)/4]=0x77777777u; /* SSPP_CREQ_LUT_0 (max RT priority 7) */\n'
        '                mdp[(vig+0x78)/4]=0x02366677u; /* SSPP_CREQ_LUT_1 (capep.dts 120Hz RT) */\n'
        '                mdp[(vig+0x6c)/4]=mdp[(vig+0x6c)/4]|0x1u; /* SSPP_QOS_CTRL DANGER_SAFE_EN */\n'
        '            }\n'
        '            if(preSt)mdp[0x18/4]=preSt; /* clear boot MDP_INTR_STATUS so runtime underruns read cleanly */\n'
        '            __asm__ volatile("dsb sy" ::: "memory");\n'
        '            mdp[kCtlFlush/4]=0x3u;\n'
        '            __asm__ volatile("dsb sy" ::: "memory");\n'
        '            IOLog("[YUDI-DPU-QOS] vig0_1 danger=%x->3ffffff safe=%x->e000 creq=%x/%x->77777777/2366677 pre_st=%x\\n",preD,preS,preC0,preC1,preSt);\n'
        '        }',
        1,
    )
require('IODeviceMemory::withRange(0xae00000,0x84000);' in nld_txt, 'NativeLegacyDisplay.cpp missing yudi 16K-aligned MDP range 0xae00000+0x84000')
# Lock vsyncTick() cadence to the panel's real measured hardware latch period (~8314 us / 120.28 Hz)
# instead of nominal 8333.3 us (120.00 Hz), eliminating 19 us/frame beat drift and testufo SYNC FAILURE,
# AND add adaptive idle refresh cadence (`vsync-idle=1` default on; `vsync-idle=0` disables;
# `vsync-idle-hz=30|60`): smoothly drops VSync delivery 120 -> 60 Hz after 1.0 s static and -> 30 Hz
# after 3.0 s static without disturbing DSI panel timing, snapping back to 120 Hz in 0 ms on any swap
# commit or HID/touch/keyboard input event!
# Write YudiPanelRefresh.h beside OriginalLegacyFramebufferABI.h so NativeLegacyDisplay.cpp can include it.
ypr_src = ROOT / 'kits/sheng/YudiPanelRefresh.h'
require(ypr_src.is_file(), f'Missing {ypr_src}')
(OUT / 'YudiPanelRefresh.h').write_bytes(ypr_src.read_bytes())

VSYNC_EXTERN_OLD = 'extern "C" {volatile uint32_t native_legacy_panel_off=0;}'
VSYNC_EXTERN_NEW = (
    '#include "YudiPanelRefresh.h"\n'
    'extern "C" {volatile uint32_t native_legacy_panel_off=0; volatile uint32_t native_legacy_vsync_eff_hz=120u; volatile uint32_t native_legacy_panel_refresh_mhz=0u;}\n'
    'extern "C" volatile uint32_t yudi_dpu_vblank_refresh_mhz __attribute__((weak_import));\n'
    'extern "C" volatile uint32_t yudi_dpu_timing_refresh_mhz __attribute__((weak_import));\n'
    'extern "C" volatile uint32_t native_hid_input_events[8] __attribute__((weak_import));'
)
if 'native_legacy_panel_refresh_mhz' not in nld_txt:
    require(VSYNC_EXTERN_OLD in nld_txt, 'NativeLegacyDisplay.cpp missing native_legacy_panel_off anchor')
    nld_txt = nld_txt.replace(VSYNC_EXTERN_OLD, VSYNC_EXTERN_NEW, 1)

VSYNC_FIELDS_OLD = (
    '    unsigned vsyncHz=0;\n'
    '    bool vsyncArmed=false,gopVsyncPll=false,gopLatch2Stage=false,latchCoarseWake=false;'
)
VSYNC_FIELDS_NEW = (
    '    unsigned vsyncHz=0;\n'
    '    uint32_t publishedPanelMhz=0u;\n'
    '    uint64_t vsyncLastActAbs=0,vsyncIdle1sAbs=0,vsyncIdle3sAbs=0;\n'
    '    uint32_t vsyncLastHidSum=0,vsyncIdleDiv=1u,vsyncHwSkip=0u,vsyncIdleEn=1u,vsyncIdleMinHz=30u;\n'
    '    bool vsyncArmed=false,gopVsyncPll=false,gopLatch2Stage=false,latchCoarseWake=false;\n'
    '    void publishPanelRefreshMhz() {\n'
    '        const uint32_t vblankMhz=&yudi_dpu_vblank_refresh_mhz?__atomic_load_n(&yudi_dpu_vblank_refresh_mhz,__ATOMIC_ACQUIRE):0u;\n'
    '        const uint32_t legacyMhz=__atomic_load_n(&native_legacy_panel_refresh_mhz,__ATOMIC_ACQUIRE);\n'
    '        const uint32_t timingMhz=&yudi_dpu_timing_refresh_mhz?__atomic_load_n(&yudi_dpu_timing_refresh_mhz,__ATOMIC_ACQUIRE):0u;\n'
    '        const uint32_t resolved=yudi_resolve_panel_refresh_mhz(vblankMhz,legacyMhz,timingMhz);\n'
    '        if(yudi_panel_mhz_should_publish(publishedPanelMhz,resolved)) {\n'
    '            publishedPanelMhz=resolved;\n'
    '            setProperty("yudi-dpu-refresh-mhz",(unsigned long long)resolved,32);\n'
    '        }\n'
    '    }\n'
    '    static uint32_t readHidActivitySum() {\n'
    '        if(!&native_hid_input_events)return 0u;\n'
    '        return __atomic_load_n(&native_hid_input_events[0],__ATOMIC_RELAXED)+\n'
    '               __atomic_load_n(&native_hid_input_events[1],__ATOMIC_RELAXED)+\n'
    '               __atomic_load_n(&native_hid_input_events[2],__ATOMIC_RELAXED);\n'
    '    }\n'
    '    void noteDisplayActivity(uint64_t now) {\n'
    '        vsyncLastActAbs=now;\n'
    '        vsyncLastHidSum=readHidActivitySum();\n'
    '        if(vsyncIdleDiv>1u) {\n'
    '            vsyncIdleDiv=1u;\n'
    '            vsyncHwSkip=0u;\n'
    '            if(vsyncHz)__atomic_store_n(&native_legacy_vsync_eff_hz,vsyncHz,__ATOMIC_RELAXED);\n'
    '            if(vsyncArmed && vsyncTimer && !gopHwVblank && vsyncInterval) {\n'
    '                const uint64_t effInt=(gopVsyncPll && measuredPeriod)?measuredPeriod:vsyncInterval;\n'
    '                const uint64_t soon=now+effInt;\n'
    '                if(vsyncNext>soon){vsyncNext=soon;vsyncTimer->wakeAtTime(vsyncNext);}\n'
    '            }\n'
    '        }\n'
    '    }\n'
    '    uint32_t computeIdleDiv(uint64_t now) {\n'
    '        publishPanelRefreshMhz();\n'
    '        const uint32_t hidSum=readHidActivitySum();\n'
    '        if(hidSum!=vsyncLastHidSum){vsyncLastHidSum=hidSum;vsyncLastActAbs=now;}\n'
    '        if(!vsyncIdleEn || vsyncHz<90u || latchRequest || pendingSwapRequest() || !vsyncLastActAbs) {\n'
    '            if(vsyncIdleDiv!=1u){vsyncIdleDiv=1u;if(vsyncHz)__atomic_store_n(&native_legacy_vsync_eff_hz,vsyncHz,__ATOMIC_RELAXED);}\n'
    '            return 1u;\n'
    '        }\n'
    '        const uint64_t idleAbs=(now>vsyncLastActAbs)?(now-vsyncLastActAbs):0ull;\n'
    '        uint32_t div=1u;\n'
    '        if(vsyncIdle3sAbs && idleAbs>=vsyncIdle3sAbs && vsyncIdleMinHz<=30u)div=4u;\n'
    '        else if(vsyncIdle1sAbs && idleAbs>=vsyncIdle1sAbs && vsyncIdleMinHz<=60u)div=2u;\n'
    '        if(div!=vsyncIdleDiv) {\n'
    '            vsyncIdleDiv=div;\n'
    '            __atomic_store_n(&native_legacy_vsync_eff_hz,vsyncHz/div,__ATOMIC_RELAXED);\n'
    '        }\n'
    '        return div;\n'
    '    }'
)
if 'computeIdleDiv(' not in nld_txt:
    require(VSYNC_FIELDS_OLD in nld_txt, 'NativeLegacyDisplay.cpp missing vsync fields anchor')
    nld_txt = nld_txt.replace(VSYNC_FIELDS_OLD, VSYNC_FIELDS_NEW, 1)

HWVB_OLD = (
    '        if(vsyncArmed && vsyncWanted() && vsyncTimer) {\n'
    '            native_legacy_vsync_notify(this,now,mach_continuous_time(),vsyncInterval);\n'
    '            native_legacy_vsync_observed(1,vsyncHz);\n'
    '            vsyncNext=now+vsyncInterval;'
)
HWVB_NEW = (
    '        if(vsyncArmed && vsyncWanted() && vsyncTimer) {\n'
    '            const uint32_t div=computeIdleDiv(now);\n'
    '            const uint64_t baseInt=(gopVsyncPll && measuredPeriod)?measuredPeriod:vsyncInterval;\n'
    '            if(div>1u && (++vsyncHwSkip % div)!=0u) {\n'
    '                uint64_t wd=0;nanoseconds_to_absolutetime(25000000ull*div,&wd);\n'
    '                vsyncTimer->wakeAtTime(now+wd);\n'
    '                return;\n'
    '            }\n'
    '            vsyncHwSkip=0u;\n'
    '            const uint64_t delivInt=baseInt*div;\n'
    '            native_legacy_vsync_notify(this,now,mach_continuous_time(),delivInt);\n'
    '            native_legacy_vsync_observed(1,vsyncHz/div);\n'
    '            vsyncNext=now+delivInt;'
)
if 'vsyncHwSkip' not in nld_txt or HWVB_OLD in nld_txt:
    require(HWVB_OLD in nld_txt, 'NativeLegacyDisplay.cpp missing hwVblankTick anchor')
    nld_txt = nld_txt.replace(HWVB_OLD, HWVB_NEW, 1)

VSYNC_START_OLD = (
    '        vsyncHz=hz;vsyncTimer=timer;native_legacy_vsync_observed(4,hz);'
)
VSYNC_START_NEW = (
    '        vsyncHz=hz;vsyncTimer=timer;native_legacy_vsync_observed(4,hz);\n'
    '        vsyncIdleEn=1u;PE_parse_boot_argn("vsync-idle",&vsyncIdleEn,sizeof(vsyncIdleEn));\n'
    '        vsyncIdleMinHz=30u;PE_parse_boot_argn("vsync-idle-hz",&vsyncIdleMinHz,sizeof(vsyncIdleMinHz));\n'
    '        if(vsyncIdleMinHz!=30u && vsyncIdleMinHz!=60u)vsyncIdleMinHz=30u;\n'
    '        nanoseconds_to_absolutetime(1000000000ull,&vsyncIdle1sAbs);\n'
    '        nanoseconds_to_absolutetime(3000000000ull,&vsyncIdle3sAbs);\n'
    '        vsyncLastActAbs=mach_absolute_time();vsyncLastHidSum=readHidActivitySum();vsyncIdleDiv=1u;\n'
    '        __atomic_store_n(&native_legacy_vsync_eff_hz,hz,__ATOMIC_RELAXED);'
)
if VSYNC_START_NEW not in nld_txt:
    require(VSYNC_START_OLD in nld_txt, 'NativeLegacyDisplay.cpp missing startVsync anchor')
    nld_txt = nld_txt.replace(VSYNC_START_OLD, VSYNC_START_NEW, 1)

KICK_ACT_OLD = (
    '    void kickSwapQueue() override {\n'
    '        armVsync();'
)
KICK_ACT_NEW = (
    '    void kickSwapQueue() override {\n'
    '        if(pendingSwapRequest())noteDisplayActivity(mach_absolute_time());\n'
    '        armVsync();'
)
if 'if(pendingSwapRequest())noteDisplayActivity(' not in nld_txt:
    require(KICK_ACT_OLD in nld_txt, 'NativeLegacyDisplay.cpp missing kickSwapQueue anchor')
    nld_txt = nld_txt.replace(KICK_ACT_OLD, KICK_ACT_NEW, 1)

VSYNC_OLD = (
    '        native_legacy_vsync_notify(this,now,mach_continuous_time(),vsyncInterval);\n'
    '        native_legacy_vsync_observed(1,vsyncHz);\n'
    '        vsyncNext+=vsyncInterval;\n'
    '        if(vsyncNext<=now){vsyncNext=now+vsyncInterval;native_legacy_vsync_observed(3,vsyncHz);}\n'
    '        if(gopVsyncPll && vsyncInterval && vsyncPllMaxSlew && vsyncPllAnchor &&\n'
    '           now>=vsyncPllAnchor && (now-vsyncPllAnchor)<=vsyncInterval*16ull && vsyncNext>vsyncPllAnchor) {\n'
    '            const uint64_t rem=(vsyncNext-vsyncPllAnchor)%vsyncInterval;\n'
    '            if(rem<=vsyncInterval/2) {\n'
    '                uint64_t step=rem/2;\n'
    '                if(step>vsyncPllMaxSlew)step=vsyncPllMaxSlew;\n'
    '                const uint64_t minNext=now+vsyncInterval/2;\n'
    '                if(vsyncNext>minNext) {\n'
    '                    const uint64_t avail=vsyncNext-minNext;\n'
    '                    if(step>avail)step=avail;\n'
    '                    vsyncNext-=step;\n'
    '                }\n'
    '            } else {\n'
    '                uint64_t step=(vsyncInterval-rem)/2;\n'
    '                if(step>vsyncPllMaxSlew)step=vsyncPllMaxSlew;\n'
    '                vsyncNext+=step;\n'
    '            }\n'
    '        }'
)
VSYNC_NEW = (
    '        const uint32_t idleDiv=computeIdleDiv(now);\n'
    '        const uint64_t baseInt=(gopVsyncPll && measuredPeriod)?measuredPeriod:vsyncInterval;\n'
    '        const uint64_t effInt=baseInt*idleDiv;\n'
    '        native_legacy_vsync_notify(this,now,mach_continuous_time(),effInt);\n'
    '        native_legacy_vsync_observed(1,vsyncHz/idleDiv);\n'
    '        vsyncNext+=effInt;\n'
    '        const bool missedTick=vsyncNext<=now;\n'
    '        if(missedTick){vsyncNext=now+effInt;native_legacy_vsync_observed(3,vsyncHz/idleDiv);}\n'
    '        if(gopVsyncPll && idleDiv==1u && baseInt && vsyncPllMaxSlew && vsyncPllAnchor &&\n'
    '           now>=vsyncPllAnchor && (now-vsyncPllAnchor)<=baseInt*16ull && vsyncNext>vsyncPllAnchor) {\n'
    '            const uint64_t rem=(vsyncNext-vsyncPllAnchor)%baseInt;\n'
    '            if(rem<=baseInt/2) {\n'
    '                // After a software timer overrun, recover late phase within the existing slew cap.\n'
    '                uint64_t step=(missedTick && measuredPeriod && !gopHwVblank)?rem:rem/2;\n'
    '                if(step>vsyncPllMaxSlew)step=vsyncPllMaxSlew;\n'
    '                const uint64_t minNext=now+baseInt/2;\n'
    '                if(vsyncNext>minNext) {\n'
    '                    const uint64_t avail=vsyncNext-minNext;\n'
    '                    if(step>avail)step=avail;\n'
    '                    vsyncNext-=step;\n'
    '                }\n'
    '            } else {\n'
    '                uint64_t step=(baseInt-rem)/2;\n'
    '                if(step>vsyncPllMaxSlew)step=vsyncPllMaxSlew;\n'
    '                vsyncNext+=step;\n'
    '            }\n'
    '        }'
)
if VSYNC_OLD in nld_txt:
    nld_txt = nld_txt.replace(VSYNC_OLD, VSYNC_NEW, 1)
require(VSYNC_NEW in nld_txt,
        'NativeLegacyDisplay.cpp missing yudi measuredPeriod + idleDiv VSync lock')

LATCH_MHZ_OLD = (
    '                if(periodEst.observe(latchNow,lastConfirmedLatchAbs,vsyncInterval)) {\n'
    '                    measuredPeriod=periodEst.measured;\n'
    '                }'
)
LATCH_MHZ_NEW = (
    '                if(periodEst.observe(latchNow,lastConfirmedLatchAbs,vsyncInterval)) {\n'
    '                    measuredPeriod=periodEst.measured;\n'
    '                    uint64_t periodNs=0ull;\n'
    '                    absolutetime_to_nanoseconds(measuredPeriod,&periodNs);\n'
    '                    const uint32_t mhz=yudi_period_ns_to_mhz(periodNs);\n'
    '                    if(mhz) {\n'
    '                        __atomic_store_n(&native_legacy_panel_refresh_mhz,mhz,__ATOMIC_RELEASE);\n'
    '                        publishPanelRefreshMhz();\n'
    '                    }\n'
    '                }'
)
if LATCH_MHZ_NEW not in nld_txt:
    require(LATCH_MHZ_OLD in nld_txt, 'NativeLegacyDisplay.cpp missing measuredPeriod latchTick anchor')
    nld_txt = nld_txt.replace(LATCH_MHZ_OLD, LATCH_MHZ_NEW, 1)

ROT_HELPER = '''static bool copyRotatedBgra(volatile void *dst,uint64_t dstLength,uint64_t dstStride,const void *src,uint64_t srcLength,uint64_t srcStride,
                            uint32_t width,uint32_t height,uint32_t rotOpt,bool swapped) {
    const uint32_t srcW=swapped?height:width, srcH=swapped?width:height;
    if(!width || !height || !srcW || !srcH || dstStride<uint64_t(width)*4 || srcStride<uint64_t(srcW)*4 ||
       dstStride*(height-1)+uint64_t(width)*4>dstLength || srcStride*(srcH-1)+uint64_t(srcW)*4>srcLength)return false;
    const uint8_t *sBase=static_cast<const uint8_t *>(src);
    volatile uint8_t *dBase=static_cast<volatile uint8_t *>(dst);
    if(!swapped) {
        const bool flipH=(rotOpt&1u)!=0, flipV=(rotOpt&2u)!=0;
        for(uint32_t y=0;y<height;++y) {
            const uint32_t dy=flipV?(height-1u-y):y;
            const uint32_t *in=reinterpret_cast<const uint32_t *>(sBase+srcStride*y);
            volatile uint32_t *out=reinterpret_cast<volatile uint32_t *>(dBase+dstStride*dy);
            if(flipH) {for(uint32_t x=0;x<width;++x)out[width-1u-x]=in[x];}
            else {for(uint32_t x=0;x<width;++x)out[x]=in[x];}
        }
        return true;
    }
    const bool ccw=(rotOpt==7u || rotOpt==6u || rotOpt==2u);
    constexpr uint32_t kTile=16u;
    for(uint32_t ty=0;ty<srcH;ty+=kTile) {
        const uint32_t ye=(ty+kTile<srcH)?(ty+kTile):srcH;
        for(uint32_t tx=0;tx<srcW;tx+=kTile) {
            const uint32_t xe=(tx+kTile<srcW)?(tx+kTile):srcW;
            if(!ccw) {
                for(uint32_t y=ty;y<ye;++y) {
                    const uint32_t *in=reinterpret_cast<const uint32_t *>(sBase+srcStride*y);
                    const uint32_t dx=width-1u-y;
                    for(uint32_t x=tx;x<xe;++x) {
                        reinterpret_cast<volatile uint32_t *>(dBase+dstStride*x)[dx]=in[x];
                    }
                }
            } else {
                for(uint32_t y=ty;y<ye;++y) {
                    const uint32_t *in=reinterpret_cast<const uint32_t *>(sBase+srcStride*y);
                    for(uint32_t x=tx;x<xe;++x) {
                        reinterpret_cast<volatile uint32_t *>(dBase+dstStride*(height-1u-x))[y]=in[x];
                    }
                }
            }
        }
    }
    return true;
}
'''
if 'copyRotatedBgra(' not in nld_txt:
    anchor_helper = 'static bool convertHalfRows('
    require(anchor_helper in nld_txt, 'NativeLegacyDisplay.cpp missing convertHalfRows anchor')
    nld_txt = nld_txt.replace(anchor_helper, ROT_HELPER + anchor_helper, 1)

    old_val_v2 = '''                bool options=true;for(unsigned offset=kRequestOptions;offset<=kRequestOptions+8;offset+=4)options=options && word(offset)==0;
                const bool layer0Ok=word(0x268u)==0u && word(0x214u)<=1u &&
                                    (word(0x258u)&0x7fffffffu)==0u && (bytes[0x22du+8u]&1u)==0u;
                if(width && height &&
                   native_legacy_rect_in_bounds(srcRect,16384,16384) &&
                   native_legacy_rect_in_bounds(dstRect,width,height) &&
                   options && layer0Ok && word(kRequestDims)==width && word(kRequestDims+4)==height) {'''
    new_val_v2 = '''                const uint32_t opt0=word(kRequestOptions), opt1=word(kRequestOptions+4), opt2=word(kRequestOptions+8);
                const uint32_t dimW=word(kRequestDims), dimH=word(kRequestDims+4);
                const bool swapRect=(srcRect[0]==0 && srcRect[1]==0 && srcRect[2]==height && srcRect[3]==width);
                const bool options=((opt0 & ~0x7u)==0 && opt1==0 && opt2==0);
                const bool layer0Ok=word(0x268u)==0u && word(0x214u)<=1u &&
                                    (word(0x258u)&0x7fffffffu)==0u && (bytes[0x22du+8u]&1u)==0u;
                const bool dstOk=native_legacy_rect_in_bounds(dstRect,width,height) ||
                    (swapRect && dstRect[0]==0 && dstRect[1]==0 && dstRect[2]==height && dstRect[3]==width);
                const bool dimsOk=(dimW==width && dimH==height) || (swapRect && dimW==height && dimH==width);
                if(width && height &&
                   native_legacy_rect_in_bounds(srcRect,16384,16384) &&
                   dstOk && options && layer0Ok && dimsOk) {'''
    old_val = '''                bool options=true;for(unsigned offset=kRequestOptions;offset<=kRequestOptions+8;offset+=4)options=options && word(offset)==0;
                if(width && height &&
                   native_legacy_rect_in_bounds(srcRect,16384,16384) &&
                   native_legacy_rect_in_bounds(dstRect,width,height) &&
                   options && word(kRequestDims)==width && word(kRequestDims+4)==height) {'''
    new_val = '''                const uint32_t opt0=word(kRequestOptions), opt1=word(kRequestOptions+4), opt2=word(kRequestOptions+8);
                const uint32_t dimW=word(kRequestDims), dimH=word(kRequestDims+4);
                const bool swapRect=(srcRect[0]==0 && srcRect[1]==0 && srcRect[2]==height && srcRect[3]==width);
                const bool options=((opt0 & ~0x7u)==0 && opt1==0 && opt2==0);
                const bool dstOk=native_legacy_rect_in_bounds(dstRect,width,height) ||
                    (swapRect && dstRect[0]==0 && dstRect[1]==0 && dstRect[2]==height && dstRect[3]==width);
                const bool dimsOk=(dimW==width && dimH==height) || (swapRect && dimW==height && dimH==width);
                if(width && height &&
                   native_legacy_rect_in_bounds(srcRect,16384,16384) &&
                   dstOk && options && dimsOk) {'''
    if old_val_v2 in nld_txt:
        nld_txt = nld_txt.replace(old_val_v2, new_val_v2, 1)
    else:
        require(old_val in nld_txt, 'NativeLegacyDisplay.cpp missing validateSwap anchor')
        nld_txt = nld_txt.replace(old_val, new_val, 1)

    old_xfer = '''        if(!memory || !memory->metaCast("IOMemoryDescriptor") ||
           !nativeScanoutFormat(format,planes) ||
           !native_legacy_rect_in_bounds(srcRect,surfW,surfH) ||
           !native_legacy_rect_in_bounds(dstRect,width,height) ||
           !native_legacy_surface_bounds_bpp(srcRect[0]+srcRect[2],srcRect[1]+srcRect[3],bpp,sourceStride,allocation,memory->getLength()) ||
           PE_current_console(&video) || video.v_baseAddr!=bootMapping->getPhysicalAddress() ||
           video.v_width!=width || video.v_height!=height || video.v_depth!=32 || video.v_rotate ||
           !native_legacy_surface_bounds(width,height,video.v_rowBytes,bootMapping->getLength(),bootMapping->getLength())) {
            native_legacy_transfer_observed(kIOReturnNotReady,request,0);return;
        }'''
    new_xfer = '''        uint32_t rotOpt=0;memcpy(&rotOpt,reinterpret_cast<const unsigned char *>(request)+kRequestOptions,4);rotOpt&=0x7u;
        const bool swapped=(srcRect[0]==0 && srcRect[1]==0 && srcRect[2]==height && srcRect[3]==width);
        const bool dstOk=native_legacy_rect_in_bounds(dstRect,width,height) ||
            (swapped && dstRect[0]==0 && dstRect[1]==0 && dstRect[2]==height && dstRect[3]==width);
        if(!memory || !memory->metaCast("IOMemoryDescriptor") ||
           !nativeScanoutFormat(format,planes) ||
           !native_legacy_rect_in_bounds(srcRect,surfW,surfH) ||
           !dstOk ||
           !native_legacy_surface_bounds_bpp(srcRect[0]+srcRect[2],srcRect[1]+srcRect[3],bpp,sourceStride,allocation,memory->getLength()) ||
           PE_current_console(&video) || video.v_baseAddr!=bootMapping->getPhysicalAddress() ||
           video.v_width!=width || video.v_height!=height || video.v_depth!=32 || video.v_rotate ||
           !native_legacy_surface_bounds(width,height,video.v_rowBytes,bootMapping->getLength(),bootMapping->getLength())) {
            native_legacy_transfer_observed(kIOReturnNotReady,request,0);return;
        }
        if((swapped || rotOpt!=0) && !half) {
            static uint32_t lastRotLog=0xffffffffu;
            const uint32_t rotTag=(swapped?0x100u:0u)|rotOpt;
            if(lastRotLog!=rotTag){lastRotLog=rotTag;IOLog("[YUDI-ROT] active swapped=%u rotOpt=%u surf=%llux%llu\\n",swapped?1u:0u,rotOpt,(unsigned long long)surfW,(unsigned long long)surfH);}
            if(snapshotPin.deferFallbackKickIfActive())return;
            directToBoot();
            noteScanTaken(request,&scanBlank);
            if(!native_legacy_prepare_scanout()){native_legacy_transfer_observed(kIOReturnNotReady,request,0);return;}
            IOMemoryMap *source=memory->map(kIOMapAnywhere|kIOMapReadOnly|kIOMapCopybackCache);
            if(!source || !source->getVirtualAddress() || source->getLength()<allocation){OSSafeReleaseNULL(source);native_legacy_transfer_observed(kIOReturnNoMemory,request,0);return;}
            flush_dcache64((addr64_t)source->getVirtualAddress(),(unsigned)source->getLength(),false);
            if(!copyRotatedBgra(reinterpret_cast<volatile void *>(bootMapping->getVirtualAddress()),bootMapping->getLength(),video.v_rowBytes,
                reinterpret_cast<const void *>(source->getVirtualAddress()),source->getLength(),sourceStride,width,height,rotOpt,swapped)) {
                OSSafeReleaseNULL(source);native_legacy_transfer_observed(kIOReturnBadArgument,request,0);return;
            }
            __asm__ volatile("dsb sy" ::: "memory");
            shadowValid=false;OSSafeReleaseNULL(source);transferred=true;
            native_legacy_transfer_observed(kIOReturnSuccess,request,length);
            finishTransfer(request,false,mach_absolute_time());
            return;
        }'''
    require(old_xfer in nld_txt, 'NativeLegacyDisplay.cpp missing kickOnce transfer anchor')
    nld_txt = nld_txt.replace(old_xfer, new_xfer, 1)

# Strongly bind SM8475 hardware DPU INTF_1 VBlank hooks (YudiDpuVblank.o in libNativeLegacyDisplay.late.a)
# and clamp 2880x1800@120Hz EDID hBlank from 160 -> 112 (646.93 MHz <= 655.35 MHz EDID 1.4 16-bit cap).
for weak_vb, strong_vb in (
    ('extern "C" int sheng_dpu_vblank_register(void (*cb)(void *), void *ctx) __attribute__((weak_import));',
     'extern "C" int sheng_dpu_vblank_register(void (*cb)(void *), void *ctx);'),
    ('extern "C" void sheng_dpu_vblank_arm(bool enable) __attribute__((weak_import));',
     'extern "C" void sheng_dpu_vblank_arm(bool enable);'),
    ('extern "C" uint64_t sheng_dpu_vblank_last_abs(void) __attribute__((weak_import));',
     'extern "C" uint64_t sheng_dpu_vblank_last_abs(void);'),
):
    if weak_vb in nld_txt:
        nld_txt = nld_txt.replace(weak_vb, strong_vb, 1)

old_htotal = 'uint32_t hTotal=width+160,vTotal=height+23;'
new_htotal = 'uint32_t hTotal=width+((width>=2800 && hz>=120)?112:160),vTotal=height+23;'
old_hblank = 'const uint32_t hBlank=160,vBlank=23,hFront=48,hSync=32,vFront=3,vSync=6;'
new_hblank = 'const uint32_t hBlank=(width>=2800 && hz>=120)?112:160,vBlank=23,hFront=48,hSync=32,vFront=3,vSync=6;'
if new_htotal not in nld_txt:
    for old_v, new_v in ((old_htotal, new_htotal), (old_hblank, new_hblank)):
        require(old_v in nld_txt, f'NativeLegacyDisplay.cpp missing edid 120Hz anchor: {old_v[:60]!r}')
        nld_txt = nld_txt.replace(old_v, new_v, 1)

# Stage 146 Native Retina HiDPI + Display P3 Wide Color Gamut (CSOT NT36532E 14.0" 2880x1800@120Hz):
# - display-p3 (default 1; pass display-p3=0 to revert to legacy sRGB chromaticity)
# - display-hidpi (default 1; pass display-hidpi=0 to revert to UNX/0x0001): advertises Apple built-in
#   Retina DisplayVendorID=0x0610 ("APP") + DisplayProductID=0xa00e. WindowServer then loads the
#   yudi /Library override DisplayProductID-a00e (16:10-only 5-tier 2.0x HiDPI @ 120Hz:
#   1024x640, 1280x800, 1440x900, 1680x1050, 1920x1200). Touch ContainerID uses unique-chip-id.
# - display-rgb-scale (default 1; pass display-rgb-scale=4 to opt into unscaled IOMFB submission)
old_p3_attr = (
    '            if(!putString(product,"ManufacturerID","UNX") || !putNumber(product,"ProductID",0) || !putNumber(product,"SerialNumber",0) ||\n'
    '               !putString(product,"ProductName","UniXNU Display"))break;\n'
    '            if(!putPoint(chromaticity,"Red",41943,21627) || !putPoint(chromaticity,"Green",19661,39322) ||\n'
    '               !putPoint(chromaticity,"Blue",9830,3932) || !putNumber(white,"Gamma",144179))break;'
)
new_p3_attr = (
    '            unsigned p3En=1u,hidpiEn=1u;\n'
    '            PE_parse_boot_argn("display-p3",&p3En,sizeof(p3En));\n'
    '            PE_parse_boot_argn("display-hidpi",&hidpiEn,sizeof(hidpiEn));\n'
    '            if(!putString(product,"ManufacturerID",hidpiEn?"APP":"UNX") ||\n'
    '               !putNumber(product,"ProductID",hidpiEn?0xa00eu:0u) || !putNumber(product,"SerialNumber",0) ||\n'
    '               !putString(product,"ProductName",(hidpiEn||p3En)?"Built-in Retina Display":"UniXNU Display"))break;\n'
    '            if(!putPoint(chromaticity,"Red",p3En?44564u:41943u,p3En?20972u:21627u) ||\n'
    '               !putPoint(chromaticity,"Green",p3En?17367u:19661u,p3En?45220u:39322u) ||\n'
    '               !putPoint(chromaticity,"Blue",9830,3932) || !putNumber(white,"Gamma",144179))break;'
)
old_rgb_scale = '            if(!putNumber(scaling,"RGBLayer_MinScaleFraction",4) || !putNumber(scaling,"RGBLayer_MaxScale",4))break;'
new_rgb_scale = (
    '            unsigned rgbScale=1u;PE_parse_boot_argn("display-rgb-scale",&rgbScale,sizeof(rgbScale));\n'
    '            if(rgbScale<1u || rgbScale>4u)rgbScale=1u;\n'
    '            if(!putNumber(scaling,"RGBLayer_MinScaleFraction",rgbScale) || !putNumber(scaling,"RGBLayer_MaxScale",rgbScale))break;'
)
old_hidpi_edid = (
    '        edid[8]=0x55;edid[9]=0xd8;            // manufacturer "UNX", as the display attributes\' ManufacturerID\n'
    '        edid[10]=0x01;                         // product 1'
)
new_hidpi_edid = (
    '        unsigned hidpiEdid=1u;PE_parse_boot_argn("display-hidpi",&hidpiEdid,sizeof(hidpiEdid));\n'
    '        if(hidpiEdid){edid[8]=0x06;edid[9]=0x10;edid[10]=0x0e;edid[11]=0xa0;} /* APP 0x0610 / 0xa00e Retina */\n'
    '        else{edid[8]=0x55;edid[9]=0xd8;edid[10]=0x01;}'
)
old_p3_edid = (
    '        static const uint8_t srgb[10]={0xee,0x91,0xa3,0x54,0x4c,0x99,0x26,0x0f,0x50,0x54};\n'
    '        memcpy(edid+25,srgb,10);'
)
new_p3_edid = (
    '        unsigned p3Edid=1u;PE_parse_boot_argn("display-p3",&p3Edid,sizeof(p3Edid));\n'
    '        static const uint8_t srgb[10]={0xee,0x91,0xa3,0x54,0x4c,0x99,0x26,0x0f,0x50,0x54};\n'
    '        static const uint8_t dispP3[10]={0x0f,0x91,0xae,0x52,0x43,0xb0,0x26,0x0f,0x50,0x54};\n'
    '        memcpy(edid+25,p3Edid?dispP3:srgb,10);'
)
for old_s, new_s, lbl in (
    (old_p3_attr, new_p3_attr, 'DisplayAttributes P3/HiDPI'),
    (old_rgb_scale, new_rgb_scale, 'IOMFBScalingLimits display-rgb-scale'),
    (old_hidpi_edid, new_hidpi_edid, 'EDID Vendor/ProductID a00e'),
    (old_p3_edid, new_p3_edid, 'EDID Display P3 chromaticity'),
):
    if new_s not in nld_txt:
        require(old_s in nld_txt, f'NativeLegacyDisplay.cpp missing {lbl} anchor')
        nld_txt = nld_txt.replace(old_s, new_s, 1)

# 14.0" 16:10 panel: publish 301 x 188 mm so macOS treats the built-in as a native Retina display.
old_image_cm = (
    '                if(!putNumber(attributes,"MaxHorizontalImageSize",(width*254ULL/pitch+50)/100) ||\n'
    '                   !putNumber(attributes,"MaxVerticalImageSize",(height*254ULL/pitch+50)/100))break;'
)
new_image_cm = (
    '                if(!putNumber(attributes,"MaxHorizontalImageSize",(width==2880&&height==1800)?30:(width*254ULL/pitch+50)/100) ||\n'
    '                   !putNumber(attributes,"MaxVerticalImageSize",(width==2880&&height==1800)?19:(height*254ULL/pitch+50)/100))break;'
)
old_edid_mm = (
    '        if(getDotPitch(&pitch)==kIOReturnSuccess && pitch){widthMm=(uint32_t)(width*254ULL/pitch/10);heightMm=(uint32_t)(height*254ULL/pitch/10);}'
)
new_edid_mm = (
    '        if(width==2880 && height==1800){widthMm=301;heightMm=188;}\n'
    '        else if(getDotPitch(&pitch)==kIOReturnSuccess && pitch){widthMm=(uint32_t)(width*254ULL/pitch/10);heightMm=(uint32_t)(height*254ULL/pitch/10);}'
)
old_edid_name = "        static const uint8_t name[18]={0,0,0,0xfc,0,'U','n','i','X','N','U','\\n',' ',' ',' ',' ',' ',' '};"
new_edid_name = "        static const uint8_t name[18]={0,0,0,0xfc,0,'Y','u','d','i',' ','R','e','t','i','n','a','\\n',' '};"
for old_s, new_s, lbl in (
    (old_image_cm, new_image_cm, 'DisplayAttributes 14.0-inch 16:10 image size'),
    (old_edid_mm, new_edid_mm, 'EDID 301x188 mm panel size'),
    (old_edid_name, new_edid_name, 'EDID monitor name Yudi Retina'),
):
    if new_s not in nld_txt:
        require(old_s in nld_txt, f'NativeLegacyDisplay.cpp missing {lbl} anchor')
        nld_txt = nld_txt.replace(old_s, new_s, 1)

# TurnipMetal display synchronization hooks (non-blocking waitSurface + IRQ-driven display wake when gpu-turnip=1)
transfer_old = '        unsigned enabled=1;PE_parse_boot_argn("offline-legacy-transfer",&enabled,sizeof(enabled));'
transfer_new = """        // Boot arguments are fixed. Concurrent first kicks may parse the same value.
        static unsigned transferGate=0; // 0 unknown, 1 enabled, 2 disabled
        unsigned enabled=__atomic_load_n(&transferGate,__ATOMIC_RELAXED);
        if(!enabled) {
            enabled=1;
            PE_parse_boot_argn("offline-legacy-transfer",&enabled,sizeof(enabled));
            enabled=enabled==1?1u:2u;
            __atomic_store_n(&transferGate,enabled,__ATOMIC_RELAXED);
        }"""
if transfer_new not in nld_txt:
    require(nld_txt.count(transfer_old)==1, 'Expected one legacy transfer gate')
    nld_txt=nld_txt.replace(transfer_old,transfer_new,1)

turnip_decl_old = 'extern "C" void native_adreno_register_display_wake(void (*cb)(void *ctx),void *ctx) __attribute__((weak_import));'
turnip_decl_new = (
    'extern "C" void native_adreno_register_display_wake(void (*cb)(void *ctx),void *ctx) __attribute__((weak_import));\n'
    'extern "C" bool yudi_turnip_active(void) __attribute__((weak_import));\n'
    'extern "C" bool yudi_turnip_surface_ready(const void *surface) __attribute__((weak_import));\n'
    'extern "C" void yudi_turnip_register_display_wake(void (*cb)(void *ctx),void *ctx) __attribute__((weak_import));\n'
    'extern "C" void yudi_turnip_arm_display_wake(void) __attribute__((weak_import));\n'
    'extern "C" void yudi_turnip_disarm_display_wake(void) __attribute__((weak_import));'
)
turnip_disarm_old = '            if(&native_adreno_disarm_display_watch)native_adreno_disarm_display_watch();'
turnip_disarm_new = (
    '            if(&native_adreno_disarm_display_watch)native_adreno_disarm_display_watch();\n'
    '            if(&yudi_turnip_disarm_display_wake)yudi_turnip_disarm_display_wake();'
)
# A queued IRQ callback can belong to the previous frame. Disarm the
# current watch before rechecking the current request, just as on timeout.
turnip_timeout_old = (
    '        if(fromIrq) {\n'
    '            if(fenceTimer)fenceTimer->cancelTimeout();\n'
    '            fenceWatchArmed=false;\n'
    '            if(fenceFor)native_legacy_e1_stats[12]=native_legacy_e1_stats[12]+1;\n'
    '        } else if(fenceWatchArmed) {\n'
    '            fenceWatchArmed=false;\n'
    + turnip_disarm_old
)
turnip_timeout_new = (
    '        if(fromIrq) {\n'
    '            if(fenceTimer)fenceTimer->cancelTimeout();\n'
    '            disarmFenceWatch();\n'
    '            if(fenceFor)native_legacy_e1_stats[12]=native_legacy_e1_stats[12]+1;\n'
    '        } else if(fenceWatchArmed) {\n'
    '            disarmFenceWatch();'
)
turnip_reg_old = '                    native_adreno_register_display_wake(&NativeLegacyDisplay::fenceWakeCallback,this);'
turnip_reg_new = (
    '                    native_adreno_register_display_wake(&NativeLegacyDisplay::fenceWakeCallback,this);\n'
    '                    if(&yudi_turnip_register_display_wake)yudi_turnip_register_display_wake(&NativeLegacyDisplay::fenceWakeCallback,this);'
)
turnip_unreg_old = '        if(&native_adreno_register_display_wake)native_adreno_register_display_wake(nullptr,nullptr);'
turnip_unreg_new = (
    '        if(&native_adreno_register_display_wake)native_adreno_register_display_wake(nullptr,nullptr);\n'
    '        if(&yudi_turnip_register_display_wake)yudi_turnip_register_display_wake(nullptr,nullptr);'
)
turnip_wrote_old = '        // Preserve the CPU-only backend when no GPU fence interface is linked.'
turnip_wrote_new = (
    '        if(&yudi_turnip_active && yudi_turnip_active()) {\n'
    '            OSObject *tSurf=nullptr;\n'
    '            if(slot && slot->surface)tSurf=slot->surface;\n'
    '            else if(request)memcpy(&tSurf,reinterpret_cast<const unsigned char *>(request)+kRequestSurfaces,sizeof(tSurf));\n'
    '            bool ready=!tSurf || !&yudi_turnip_surface_ready || yudi_turnip_surface_ready(tSurf);\n'
    '            const bool watch=!ready && gopFenceIrq && fenceWakeSource && &yudi_turnip_arm_display_wake;\n'
    '            if(watch) {\n'
    '                fenceWatchArmed=true;\n'
    '                yudi_turnip_arm_display_wake();\n'
    '                // Completion may have raced the first probe before the IRQ watch was armed.\n'
    '                ready=yudi_turnip_surface_ready(tSurf);\n'
    '            }\n'
    '            if(ready) {\n'
    '                disarmFenceWatch();\n'
    '                if(fenceTimer)fenceTimer->cancelTimeout();\n'
    '                traceGpuComplete=true;\n'
    '                lastFenceWaitUs=0;\n'
    '                if(fenceSince) {\n'
    '                    uint64_t ns=0;absolutetime_to_nanoseconds(mach_absolute_time()-fenceSince,&ns);\n'
    '                    const uint32_t us=uint32_t(ns/1000);\n'
    '                    lastFenceWaitUs=us;\n'
    '                    native_legacy_direct[10]=native_legacy_direct[10]+us;\n'
    '                    if(us>native_legacy_direct[11])native_legacy_direct[11]=us;\n'
    '                    if(us>=8000)native_legacy_direct[13]=native_legacy_direct[13]+1;\n'
    '                }\n'
    '                *outE1={};outE1->fenceWaitUs=lastFenceWaitUs;\n'
    '                fenceFor=nullptr;return true;\n'
    '            }\n'
    '            if(!fenceSince){fenceSince=mach_absolute_time();__atomic_store_n(&native_legacy_last_display_wait,fenceSince,__ATOMIC_RELAXED);native_legacy_direct[9]=native_legacy_direct[9]+1;stat(6);note(2,-1,request);}\n'
    '            if(watch) {\n'
    '                fenceTimer->setTimeoutUS(8000);\n'
    '            } else {\n'
    '                fenceTimer->setTimeoutUS(200);\n'
    '            }\n'
    '            return false;\n'
    '        }\n'
    '        // Preserve the CPU-only backend when no GPU fence interface is linked.'
)
# An older injected block also contains the CPU fallback anchor. Never nest two probes.
if turnip_wrote_new not in nld_txt:
    require("yudi_turnip_surface_ready(tSurf)" not in nld_txt,
            "Stale TurnipMetal display hook: restage NativeLegacyDisplay.cpp from clean sources")
turnip_wrote_layers_old = (
    '        const DirectSlot *pool=mlSlotPoolConst();\n'
    '        const unsigned maxSlots=mlSlotCount();'
)
turnip_wrote_layers_new = (
    '        const DirectSlot *pool=mlSlotPoolConst();\n'
    '        const unsigned maxSlots=mlSlotCount();\n'
    '        if(&yudi_turnip_active && yudi_turnip_active()) {\n'
    '            auto probeAll=[&]() -> bool {\n'
    '                if(!&yudi_turnip_surface_ready)return true;\n'
    '                for(unsigned i=0;i<count;++i) {\n'
    '                    const int idx=slots?slots[i]:-1;\n'
    '                    if(idx>=0 && unsigned(idx)<maxSlots && pool[idx].surface &&\n'
    '                       !yudi_turnip_surface_ready(pool[idx].surface)) {\n'
    '                        return false;\n'
    '                    }\n'
    '                }\n'
    '                return true;\n'
    '            };\n'
    '            bool allReady=probeAll();\n'
    '            const bool watch=!allReady && gopFenceIrq && fenceWakeSource && &yudi_turnip_arm_display_wake;\n'
    '            if(watch) {\n'
    '                fenceWatchArmed=true;\n'
    '                yudi_turnip_arm_display_wake();\n'
    '                // Completion may have raced the first probe before the IRQ watch was armed.\n'
    '                allReady=probeAll();\n'
    '            }\n'
    '            if(allReady) {\n'
    '                disarmFenceWatch();\n'
    '                if(fenceTimer)fenceTimer->cancelTimeout();\n'
    '                traceGpuComplete=true;\n'
    '                lastFenceWaitUs=0;\n'
    '                if(fenceSince) {\n'
    '                    uint64_t ns=0;absolutetime_to_nanoseconds(mach_absolute_time()-fenceSince,&ns);\n'
    '                    const uint32_t us=uint32_t(ns/1000);\n'
    '                    lastFenceWaitUs=us;\n'
    '                    native_legacy_direct[10]=native_legacy_direct[10]+us;\n'
    '                    if(us>native_legacy_direct[11])native_legacy_direct[11]=us;\n'
    '                    if(us>=8000)native_legacy_direct[13]=native_legacy_direct[13]+1;\n'
    '                }\n'
    '                *outE1={};outE1->fenceWaitUs=lastFenceWaitUs;\n'
    '                fenceFor=nullptr;return true;\n'
    '            }\n'
    '            if(!fenceSince){fenceSince=mach_absolute_time();__atomic_store_n(&native_legacy_last_display_wait,fenceSince,__ATOMIC_RELAXED);native_legacy_direct[9]=native_legacy_direct[9]+1;stat(6);note(2,-1,request);}\n'
    '            if(watch) {\n'
    '                if(fenceTimer)fenceTimer->setTimeoutUS(8000);\n'
    '            } else {\n'
    '                disarmFenceWatch();\n'
    '                if(fenceTimer)fenceTimer->setTimeoutUS(200);\n'
    '            }\n'
    '            return false;\n'
    '        }'
)
for old_s, new_s, lbl in (
    (turnip_decl_old, turnip_decl_new, 'TurnipMetal display weak decls'),
    (turnip_disarm_old, turnip_disarm_new, 'TurnipMetal disarmFenceWatch'),
    (turnip_timeout_old, turnip_timeout_new, 'TurnipMetal fence timeout cleanup'),
    (turnip_reg_old, turnip_reg_new, 'TurnipMetal register_display_wake'),
    (turnip_unreg_old, turnip_unreg_new, 'TurnipMetal unregister_display_wake'),
    (turnip_wrote_layers_old, turnip_wrote_layers_new, 'TurnipMetal gpuWroteLayers sync'),
    (turnip_wrote_old, turnip_wrote_new, 'TurnipMetal gpuWrote sync'),
):
    if new_s not in nld_txt:
        require(old_s in nld_txt, f'NativeLegacyDisplay.cpp missing {lbl} anchor')
        nld_txt = nld_txt.replace(old_s, new_s, 1)

# DPU 8.1 DSPP_0/DSPP_1 PCC color calibration hooks (True Tone, Night Shift, Color Filters, GammaTable)
pcc_decl_old = 'extern "C" void yudi_turnip_disarm_display_wake(void) __attribute__((weak_import));'
pcc_decl_new = (
    'extern "C" void yudi_turnip_disarm_display_wake(void) __attribute__((weak_import));\n'
    'extern "C" int yudi_dpu81_set_night_shift_matrix(const uint64_t raw[9]) __attribute__((weak_import));\n'
    'extern "C" int yudi_dpu81_set_brightness_correction(uint32_t scale_q16) __attribute__((weak_import));\n'
    'extern "C" int yudi_dpu81_set_swap_color_matrix(const void *matrix_abi2, uint32_t function, uint32_t arg) __attribute__((weak_import));\n'
    'extern "C" int yudi_dpu81_set_gamma_table(const void *table, uint32_t byte_len) __attribute__((weak_import));'
)
pcc_methods_old = (
    '    IOReturn setGammaTable(void *) override {return legacyHwColorEnabled()?kIOReturnSuccess:kIOReturnUnsupported;}\n'
    '    IOReturn setColorRemapMode(uint32_t mode) override {colorRemapMode=mode;return kIOReturnSuccess;}\n'
    '    IOReturn getColorRemapMode(uint32_t *mode) override {if(!mode)return kIOReturnBadArgument;*mode=colorRemapMode;return kIOReturnSuccess;}\n'
    '    IOReturn swapSetColorMatrix(void *,uint32_t,uint32_t) override {return legacyHwColorEnabled()?kIOReturnSuccess:kIOReturnUnsupported;}'
)
pcc_methods_new = (
    '    IOReturn setGammaTable(void *table) override {\n'
    '        if(&yudi_dpu81_set_gamma_table && table) {\n'
    '            const IOReturn rc=yudi_dpu81_set_gamma_table(table,0xc0cu);\n'
    '            if(rc==kIOReturnSuccess)return kIOReturnSuccess;\n'
    '        }\n'
    '        return legacyHwColorEnabled()?kIOReturnSuccess:kIOReturnUnsupported;\n'
    '    }\n'
    '    IOReturn setMatrix(uint32_t location,const uint64_t (*matrix)[3][3]) override {\n'
    '        if(location==9u && matrix && &yudi_dpu81_set_night_shift_matrix) {\n'
    '            const IOReturn rc=yudi_dpu81_set_night_shift_matrix(&(*matrix)[0][0]);\n'
    '            if(rc==kIOReturnSuccess)return kIOReturnSuccess;\n'
    '        }\n'
    '        return legacyHwColorEnabled()?kIOReturnSuccess:kIOReturnUnsupported;\n'
    '    }\n'
    '    IOReturn setBrightnessCorrection(uint32_t value) override {\n'
    '        if(&yudi_dpu81_set_brightness_correction) {\n'
    '            const IOReturn rc=yudi_dpu81_set_brightness_correction(value);\n'
    '            if(rc==kIOReturnSuccess)return kIOReturnSuccess;\n'
    '        }\n'
    '        return legacyHwColorEnabled()?kIOReturnSuccess:kIOReturnUnsupported;\n'
    '    }\n'
    '    IOReturn setColorRemapMode(uint32_t mode) override {colorRemapMode=mode;return kIOReturnSuccess;}\n'
    '    IOReturn getColorRemapMode(uint32_t *mode) override {if(!mode)return kIOReturnBadArgument;*mode=colorRemapMode;return kIOReturnSuccess;}\n'
    '    IOReturn swapSetColorMatrix(void *matrix,uint32_t function,uint32_t arg) override {\n'
    '        if(&yudi_dpu81_set_swap_color_matrix) {\n'
    '            const IOReturn rc=yudi_dpu81_set_swap_color_matrix(matrix,function,arg);\n'
    '            if(rc==kIOReturnSuccess)return kIOReturnSuccess;\n'
    '        }\n'
    '        return legacyHwColorEnabled()?kIOReturnSuccess:kIOReturnUnsupported;\n'
    '    }'
)
for old_s, new_s, lbl in (
    (pcc_decl_old, pcc_decl_new, 'DPU 8.1 PCC weak decls'),
    (pcc_methods_old, pcc_methods_new, 'DPU 8.1 PCC color method overrides'),
):
    if new_s not in nld_txt:
        require(old_s in nld_txt, f'NativeLegacyDisplay.cpp missing {lbl} anchor')
        nld_txt = nld_txt.replace(old_s, new_s, 1)

nld_src.write_text(nld_txt)
print(run(['python3', ROOT / 'scripts/build-arm-driver.py', 'NativeLegacyDisplay'], text=True), end='')

obj = OUT / 'NativeLegacyDisplay.o'
raw = obj.read_bytes()
symbols = object_symbols(raw)
compiled = object_vtable(raw, symbols, '__ZTV19NativeLegacyDisplay', len(slots))
require(all(compiled), f'Exact owned {len(slots)}-entry vtable')
for i, (name, word) in enumerate(compiled):
    require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == slots[i][1],
            f'Slot {i} ({name}) signed with IA, address diversity and original diversity {slots[i][1]:#x}')
family = range(*(int(x, 16) for x in abi['family_text']))
bindings = {name: int(va, 16) + slide for name, va in abi['bindings'].items()}
owned, native = [], []
for i, (name, _) in enumerate(compiled):
    if name.startswith(('__ZN19NativeLegacyDisplay', '__ZNK19NativeLegacyDisplay')):
        owned.append(i)
    elif '25IOMobileFramebufferLegacy' in name:
        require(i not in pure, f'No unresolved original abstract target at slot {i}')
        require(bindings.get(name, slots[i][0] + slide) == slots[i][0] + slide, 'One original address per name')
        bindings[name] = slots[i][0] + slide
    else:
        require(i < BASE and slots[i][0] not in family, f'Slot {i} ({name}) is inherited unchanged')
        native.append(i)
require(pure <= set(owned), 'Every original abstract slot is implemented by the owned backend')
undefined = {n for n, _, k in symbols if k == 1 and 'IOMobileFramebufferLegacy' in n}
require(undefined <= set(bindings), 'Every original-class import is bound: ' + ', '.join(sorted(undefined - set(bindings))))

sdk = run(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
llvm = Path(run(['brew', '--prefix', 'llvm'], text=True).strip()) / 'bin'
late = OUT / 'NativeLegacyDisplay.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_NativeLegacyDisplay.cpp', obj, late])

# 2. Compile ShengExternalDisplay (PAC vtable verified), ShengDp, LegacyDisplayProbe, LegacyDisplaySupport27, KeyStoreProbe, NativeKeyStoreEvents, NativeGOPPresenter
r = json.loads((ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json').read_text().strip().rstrip(','))


def compile_cpp(src, dst, extra=()):
    cmd, args, i = [], r['arguments'], 0
    while i < len(args):
        value = args[i]
        if value == r['file']:
            cmd.append(str(src))
        elif value == '-o':
            cmd += ['-o', str(dst)]
            i += 1
        elif value in ('-MF', '-MT', '-MJ'):
            i += 1
        elif value == '-Xclang' and args[i + 1].startswith('-W'):
            i += 1
        elif not value.startswith('-W'):
            cmd.append(value)
        i += 1
    cmd += ['-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-Wno-unnecessary-virtual-specifier', '-Wno-c99-designator',
            '-Wno-reorder-init-list', '-Wno-deprecated-enum-enum-conversion', '-I', str(ROOT / '.cache/xnu-work/osfmk'), *extra]
    run(cmd, cwd=r['directory'])


def compile_c(src, dst, recipe='osfmk/DEVELOPMENT/startup.o.json', extra=()):
    rc = json.loads((ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837' / recipe).read_text().strip().rstrip(','))
    cmd, args, i = [], rc['arguments'], 0
    while i < len(args):
        value = args[i]
        if value == rc['file']:
            cmd.append(str(src))
        elif value == '-o':
            cmd += ['-o', str(dst)]
            i += 1
        elif value in ('-MF', '-MT', '-MJ'):
            i += 1
        elif value == '-Xclang' and args[i + 1].startswith('-W'):
            i += 1
        elif not value.startswith('-W'):
            cmd.append(value)
        i += 1
    cmd += ['-Wall', '-Wextra', '-Werror', '-mgeneral-regs-only', *extra, '-I', str(ROOT / '.cache/xnu-work/osfmk'), '-I', str(ROOT / 'kits/sheng')]
    run(cmd, cwd=rc['directory'])


KITS = ROOT / 'kits/sheng'
DEVICE = Path(os.environ.get('UNIXNU_DEVICE') or KITS.resolve().parent)

# Compile ShengDp.o (Type-C DP Alt-Mode + QMP v6 DP PHY + DPU 8.1 CTL_1/INTF_0) and ShengExternalDisplay.o
# (second IOMobileFramebufferLegacy /arm-io/dispext0, PAC vtable verified against OriginalIOFramebuffer27.json).
compile_cpp(KITS / 'ShengDp.cpp', OUT / 'ShengDp.o',
            ('-I', str(KITS), '-mgeneral-regs-only', '-Wno-unused-function', '-Wno-unused-const-variable'))
ext_obj = OUT / 'ShengExternalDisplay.o'
compile_cpp(KITS / 'ShengExternalDisplay.cpp', ext_obj,
            ('-Oz', '-I', str(OUT), '-I', str(ROOT / 'drivers/GopFramebuffer'), '-I', str(KITS)))
ext_raw = ext_obj.read_bytes()
ext_found = object_symbols(ext_raw)
ext_vt = '__ZTV20ShengExternalDisplay'
ext_own = ('__ZN20ShengExternalDisplay', '__ZNK20ShengExternalDisplay')
ext_entries = object_vtable(ext_raw, ext_found, ext_vt, len(slots) + 1)
require(all(ext_entries[:len(slots)]) and not ext_entries[len(slots)],
        f'{ext_vt}: exact {len(slots)}-entry IOMobileFramebufferLegacy vtable')
ext_owned = []
for i, (name, word) in enumerate(ext_entries[:len(slots)]):
    require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == slots[i][1],
            f'{ext_vt} slot {i} ({name}) signed with IA, address diversity and original diversity {slots[i][1]:#x}')
    if name.startswith(ext_own):
        ext_owned.append(i)
    elif '25IOMobileFramebufferLegacy' in name:
        require(i not in pure, f'{ext_vt}: unresolved abstract target at slot {i}')
        require(bindings.setdefault(name, slots[i][0] + slide) == slots[i][0] + slide,
                f'{ext_vt} slot {i} ({name}) one original address per name')
    else:
        require(i < BASE and slots[i][0] not in family,
                f'{ext_vt} slot {i} ({name}) inherited unchanged by original family')
require(pure <= set(ext_owned), f'{ext_vt}: every original abstract slot is implemented')
ext_undef = {n for n, _, k in ext_found if k == 1 and 'IOMobileFramebufferLegacy' in n}
require(ext_undef <= set(bindings),
        f'{ext_vt}: every original-class import is bound: ' + ', '.join(sorted(ext_undef - set(bindings))))
ext_late = OUT / 'ShengExternalDisplay.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func',
     '--globalize-symbol=__GLOBAL__sub_I_ShengExternalDisplay.cpp', ext_obj, ext_late])
print(f'ExternalDisplay: {len(ext_owned)} owned, {ext_vt} matches all {len(slots)} original diversities')

# Emit shared IOMobileFramebufferLegacy stubs AFTER both NativeLegacyDisplay and ShengExternalDisplay are verified.
DATA = {'__ZN25IOMobileFramebufferLegacy10gMetaClassE', '__ZTV25IOMobileFramebufferLegacy'}
text, addresses = '.text\n.p2align 2\n', ''
for name, va in sorted(bindings.items()):
    if name in DATA:
        addresses += f'.globl {name}\n.set {name}, {va:#x}\n'
    else:
        addresses += f'.globl {name}.original\n.set {name}.original, {va:#x}\n'
        text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
(OUT / 'original-bindings.S').write_text(text)
(OUT / 'original-addresses.S').write_text(addresses)
run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', OUT / 'original-bindings.S', '-o', OUT / 'original-bindings.o'])
run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', OUT / 'original-addresses.S', '-o', OUT / 'original-addresses.o'])
# Set Xiaomi Pad 6 Max 14 (yudi) 14.0" 2880x1800 panel density (242 DPI) + IOLog breadcrumbs + yudi-no-dt-attach=1 bypass
probe_src = OUT / 'YudiLegacyDisplayProbe.cpp'
probe_txt = (KITS / 'LegacyDisplayProbe.cpp').read_text()
probe_txt = probe_txt.replace('const uint32_t dotsPerInch=294;', 'const uint32_t dotsPerInch=242;')
probe_txt = probe_txt.replace(
    'displayTreeParent=IORegistryEntry::fromPath("/arm-io",gIODTPlane);',
    'unsigned noDtAttach=0; PE_parse_boot_argn("yudi-no-dt-attach",&noDtAttach,sizeof(noDtAttach)); '
    'IOLog("YUDI_DISP: 1 phase=4 noDtAttach=%u\\n", noDtAttach); '
    'displayTreeParent=noDtAttach?nullptr:IORegistryEntry::fromPath("/arm-io",gIODTPlane); '
    'IOLog("YUDI_DISP: 2 displayTreeParent=%p\\n", displayTreeParent);'
)
probe_txt = probe_txt.replace(
    'dtAttached=nub->attachToParent(displayTreeParent,gIODTPlane);',
    'IOLog("YUDI_DISP: 3 before attachToParent\\n"); dtAttached=nub->attachToParent(displayTreeParent,gIODTPlane); IOLog("YUDI_DISP: 4 dtAttached=%u\\n", dtAttached);'
)
probe_txt = probe_txt.replace(
    'OSSafeReleaseNULL(data);native_legacy_dt_attached=dtAttached;',
    'if(noDtAttach){dtAttached=true;} OSSafeReleaseNULL(data);native_legacy_dt_attached=dtAttached; IOLog("YUDI_DISP: 4b final dtAttached=%u\\n", dtAttached);'
)
probe_txt = probe_txt.replace(
    'SInt32 score=0;native_legacy_probe_match=(phase!=4 || dtAttached) && display->probe(nub,&score)==display;',
    'IOLog("YUDI_DISP: 5 before probe phase=%u dt=%u\\n", phase, dtAttached); SInt32 score=0;native_legacy_probe_match=(phase!=4 || dtAttached) && display->probe(nub,&score)==display; IOLog("YUDI_DISP: 6 probe=%u\\n", native_legacy_probe_match);'
)
probe_txt = probe_txt.replace(
    'if(attached){native_legacy_stage=5;started=display->start(nub);native_legacy_start_result=started;}',
    'if(attached){IOLog("YUDI_DISP: 7 before display->start\\n"); native_legacy_stage=5;started=display->start(nub);native_legacy_start_result=started; IOLog("YUDI_DISP: 8 after display->start=%u\\n", started);}'
)
probe_txt = probe_txt.replace(
    'if(dtAttached)nub->detachFromParent(displayTreeParent,gIODTPlane);',
    'if(dtAttached && displayTreeParent)nub->detachFromParent(displayTreeParent,gIODTPlane);'
)
# Pull SM8475 ShengSleep.o strongly out of libYudiLegacyDisplay.a (avoid weak_import skipping archive member).
require('extern "C" void sheng_sleep_probe(void) __attribute__((weak_import));' in probe_txt,
        'LegacyDisplayProbe.cpp missing sheng_sleep_probe weak_import declaration')
require('if (sheng_sleep_probe) sheng_sleep_probe();' in probe_txt,
        'LegacyDisplayProbe.cpp missing sheng_sleep_probe call')
probe_txt = probe_txt.replace(
    'extern "C" void sheng_sleep_probe(void) __attribute__((weak_import));',
    'extern "C" void sheng_sleep_probe(void);\n'
    'extern "C" void yudi_panel_esd_start(void);\n'
    'extern "C" void sheng_dp_probe(void);\n'
    'extern "C" void sheng_external_display_static_init(void) __asm__("__GLOBAL__sub_I_ShengExternalDisplay.cpp");\n'
    'extern "C" IOService *sheng_external_display_allocate(void);\n'
    'static IOService *activeExternalDisplay = nullptr, *activeExternalNub = nullptr;\n'
    'extern "C" void sheng_ext_display_register(void) {\n'
    '    unsigned dpLvl = 0;\n'
    '    if (PE_parse_boot_argn("dp", &dpLvl, sizeof dpLvl) && dpLvl >= 3u) sheng_external_display_static_init();\n'
    '}\n'
    'extern "C" int sheng_ext_display_probe(void) {\n'
    '    if (activeExternalDisplay) return 0;\n'
    '    unsigned dpLvl = 0;\n'
    '    if (!PE_parse_boot_argn("dp", &dpLvl, sizeof dpLvl) || dpLvl < 3u) return 0;\n'
    '    IOService *parent = IOService::getResourceService();\n'
    '    IORegistryEntry *dtParent = IORegistryEntry::fromPath("/arm-io", gIODTPlane);\n'
    '    if (!parent || !dtParent) { OSSafeReleaseNULL(dtParent); return -2; }\n'
    '    IOService *extDisp = sheng_external_display_allocate();\n'
    '    IOService *extNub = new IOService;\n'
    '    int rc = -3;\n'
    '    if (extDisp && extNub && extDisp->init() && extNub->init()) {\n'
    '        extNub->setName("ShengExternalFramebuffer");\n'
    '        const char extType[] = "ext-display-subsystem";\n'
    '        OSData *extTypeData = OSData::withBytes(extType, sizeof(extType));\n'
    '        if (extNub->attach(parent) && extNub->start(parent)) {\n'
    '            bool extDt = false;\n'
    '            if (extTypeData && extNub->setProperty("device_type", extTypeData)) {\n'
    '                extNub->setProperty("external", kOSBooleanTrue);\n'
    '                extNub->setName("dispext0", gIODTPlane);\n'
    '                extDt = extNub->attachToParent(dtParent, gIODTPlane);\n'
    '            }\n'
    '            SInt32 extScore = 0;\n'
    '            bool extAttached = false, extStarted = false;\n'
    '            if (extDt && extDisp->probe(extNub, &extScore) == extDisp) {\n'
    '                extAttached = extDisp->attach(extNub);\n'
    '                if (extAttached) extStarted = extDisp->start(extNub);\n'
    '            }\n'
    '            if (extStarted) {\n'
    '                activeExternalDisplay = extDisp; activeExternalNub = extNub;\n'
    '                extDisp = nullptr; extNub = nullptr; rc = 0;\n'
    '            } else {\n'
    '                if (extAttached) extDisp->detach(extNub);\n'
    '                if (extDt) extNub->detachFromParent(dtParent, gIODTPlane);\n'
    '                extNub->stop(parent); extNub->detach(parent);\n'
    '                rc = extDt ? (extAttached ? -6 : -5) : -4;\n'
    '            }\n'
    '        }\n'
    '        OSSafeReleaseNULL(extTypeData);\n'
    '    }\n'
    '    OSSafeReleaseNULL(extDisp); OSSafeReleaseNULL(extNub); OSSafeReleaseNULL(dtParent);\n'
    '    return rc;\n'
    '}',
    1,
)
probe_txt = probe_txt.replace(
    'if (sheng_sleep_probe) sheng_sleep_probe();',
    'sheng_sleep_probe();\n    yudi_panel_esd_start();\n    sheng_dp_probe();',
    1,
)
require('native_legacy_display_static_init();' in probe_txt,
        'LegacyDisplayProbe.cpp missing native_legacy_display_static_init call')
static_init_decl = 'extern "C" void native_legacy_display_static_init(void) __asm__("__GLOBAL__sub_I_NativeLegacyDisplay.cpp");'
require(static_init_decl in probe_txt,
        'LegacyDisplayProbe.cpp missing native_legacy_display_static_init declaration')
probe_txt = probe_txt.replace(
    static_init_decl,
    static_init_decl + '\n'
    'extern "C" void sheng_ext_display_register(void);\n'
    'extern "C" int sheng_ext_display_probe(void);',
    1,
)
probe_txt = probe_txt.replace(
    'native_legacy_display_static_init();',
    'native_legacy_display_static_init();\n    sheng_ext_display_register();',
    1,
)
require('finishUnitScalePolicy(true);' in probe_txt,
        'LegacyDisplayProbe.cpp missing finishUnitScalePolicy(true)')
probe_txt = probe_txt.replace(
    'finishUnitScalePolicy(true);',
    'finishUnitScalePolicy(true);\n                        (void)sheng_ext_display_probe();',
    1,
)
# Pull SM8475 YudiFingerprintProbe.o strongly; keep fingerprint=1 opt-in inside the probe.
# UniXNU-sheng 632d260 (yudi CI pin) has no fingerprint hook; newer sheng does.
if 'sheng_fingerprint_probe' not in probe_txt:
    require('extern "C" void sheng_sleep_probe(void);' in probe_txt,
            'LegacyDisplayProbe.cpp missing strong sheng_sleep_probe declaration for fingerprint insert')
    probe_txt = probe_txt.replace(
        'extern "C" void sheng_sleep_probe(void);',
        'extern "C" void sheng_sleep_probe(void);\nextern "C" void sheng_fingerprint_probe(void);',
        1,
    )
    require('sheng_sleep_probe();' in probe_txt,
            'LegacyDisplayProbe.cpp missing sheng_sleep_probe call for fingerprint insert')
    probe_txt = probe_txt.replace(
        'sheng_sleep_probe();',
        'sheng_sleep_probe();\n    sheng_fingerprint_probe();',
        1,
    )
else:
    probe_txt = probe_txt.replace(
        'extern "C" void sheng_fingerprint_probe(void) __attribute__((weak_import));',
        'extern "C" void sheng_fingerprint_probe(void);',
        1,
    )
    probe_txt = probe_txt.replace(
        'if (sheng_fingerprint_probe) sheng_fingerprint_probe();',
        'sheng_fingerprint_probe();',
        1,
    )
require('sheng_fingerprint_probe();' in probe_txt,
        'LegacyDisplayProbe.cpp missing sheng_fingerprint_probe call')
# Pull SM8475 YudiDpu81Backend.o strongly out of libNativeLegacyDisplay.late.a (registers NativeDpuBackend + UBWC 4.0).
if 'sheng_dpu9_backend_probe' in probe_txt:
    require('extern "C" void sheng_dpu9_backend_probe(void) __attribute__((weak_import));' in probe_txt,
            'LegacyDisplayProbe.cpp missing sheng_dpu9_backend_probe weak_import declaration')
    require('if (sheng_dpu9_backend_probe) sheng_dpu9_backend_probe();' in probe_txt,
            'LegacyDisplayProbe.cpp missing sheng_dpu9_backend_probe call')
    probe_txt = probe_txt.replace(
        'extern "C" void sheng_dpu9_backend_probe(void) __attribute__((weak_import));',
        'extern "C" void sheng_dpu9_backend_probe(void);',
        1,
    )
    probe_txt = probe_txt.replace(
        'if (sheng_dpu9_backend_probe) sheng_dpu9_backend_probe();',
        'sheng_dpu9_backend_probe();',
        1,
    )
else:
    require('extern "C" void sheng_dpu_probe(void);' in probe_txt,
            'LegacyDisplayProbe.cpp missing sheng_dpu_probe declaration')
    require('sheng_dpu_probe();' in probe_txt,
            'LegacyDisplayProbe.cpp missing sheng_dpu_probe call')
    probe_txt = probe_txt.replace(
        'extern "C" void sheng_dpu_probe(void);',
        'extern "C" void sheng_dpu9_backend_probe(void);\nextern "C" void sheng_dpu_probe(void);',
        1,
    )
    probe_txt = probe_txt.replace(
        '    sheng_dpu_probe();',
        '    sheng_dpu9_backend_probe();\n    sheng_dpu_probe();',
        1,
    )
# Pull SM8475 WCN6855 BluetoothProbe.o strongly out of libYudiLegacyDisplay.a (opt-in via bluetooth=1).
QBT_DIR = DEVICE / 'drivers/QcaBluetooth'
if QBT_DIR.is_dir():
    require('extern void sheng_bluetooth_probe(void) __attribute__((weak_import));' in probe_txt,
            'LegacyDisplayProbe.cpp missing sheng_bluetooth_probe weak_import declaration')
    require('if (sheng_bluetooth_probe) sheng_bluetooth_probe();' in probe_txt,
            'LegacyDisplayProbe.cpp missing sheng_bluetooth_probe call')
    probe_txt = probe_txt.replace(
        'extern void sheng_bluetooth_probe(void) __attribute__((weak_import));',
        'extern "C" void sheng_bluetooth_probe(void);',
        1,
    )
    probe_txt = probe_txt.replace(
        'if (sheng_bluetooth_probe) sheng_bluetooth_probe();',
        'sheng_bluetooth_probe();',
        1,
    )
CAM_DIR = DEVICE / 'drivers/QcomCamera'
if (CAM_DIR / 'include/QcomCamPipeline.h').is_file():
    if 'sheng_camera_probe' in probe_txt:
        require('extern "C" void sheng_camera_probe(void) __attribute__((weak_import));' in probe_txt,
                'LegacyDisplayProbe.cpp missing sheng_camera_probe weak_import declaration')
        require('if (sheng_camera_probe) sheng_camera_probe();' in probe_txt,
                'LegacyDisplayProbe.cpp missing sheng_camera_probe call')
        probe_txt = probe_txt.replace(
            'extern "C" void sheng_camera_probe(void) __attribute__((weak_import));',
            'extern "C" void sheng_camera_probe(void);',
            1,
        )
        probe_txt = probe_txt.replace(
            'if (sheng_camera_probe) sheng_camera_probe();',
            'sheng_camera_probe();',
            1,
        )
    else:
        require('extern "C" void sheng_video_probe(void) __attribute__((weak_import));' in probe_txt,
                'LegacyDisplayProbe.cpp missing sheng_video_probe anchor for sheng_camera_probe decl')
        require('if (sheng_video_probe) sheng_video_probe();' in probe_txt,
                'LegacyDisplayProbe.cpp missing sheng_video_probe anchor for sheng_camera_probe call')
        probe_txt = probe_txt.replace(
            'extern "C" void sheng_video_probe(void) __attribute__((weak_import));',
            'extern "C" void sheng_video_probe(void) __attribute__((weak_import));\n'
            'extern "C" void sheng_camera_probe(void);',
            1,
        )
        probe_txt = probe_txt.replace(
            'if (sheng_video_probe) sheng_video_probe();',
            'if (sheng_video_probe) sheng_video_probe();\n'
            '    sheng_camera_probe();',
            1,
        )
probe_src.write_text(probe_txt)
compile_cpp(probe_src, OUT / 'LegacyDisplayProbe.o')

support = OUT / 'LegacyDisplaySupport27.cpp'
support.write_text(display_support_source(has_planar_iosurface=HAS_PLANAR_IOSURFACE))
compile_cpp(support, OUT / 'LegacyDisplaySupport27.o')

keystore_src = KITS / 'YudiKeyStoreProbe.cpp' if (KITS / 'YudiKeyStoreProbe.cpp').is_file() else KITS / 'KeyStoreProbe.cpp'
compile_cpp(keystore_src, OUT / 'KeyStoreProbe.o', ('-I', str(KITS), '-I', str(ROOT / 'drivers/AppleKeyStoreState'), '-DXNU_TARGET_OS_OSX=1', '-Wframe-larger-than=1024'))
print(run(['python3', ROOT / 'scripts/build-arm-driver.py', 'NativeKeyStoreEvents'], text=True), end='')
keyevents = ROOT / 'build/apple-key-store-state'
keyevents_late = keyevents / 'NativeKeyStoreEvents.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_NativeKeyStoreEvents.cpp',
     keyevents / 'NativeKeyStoreEvents.o', keyevents_late])

print(run(['python3', ROOT / 'scripts/build-arm-driver.py', 'NativeGOPPresenter'], text=True), end='')
gop = ROOT / 'build/native-gop-presenter'
gop_late = gop / 'NativeGOPPresenter.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_NativeGOPPresenter.cpp',
     gop / 'NativeGOPPresenter.o', gop_late])

# 3. Compile SoftwareAES (IOAESAccelerator for AppleImage4; CONFIG_XNU_NATIVE_AES stays unset)
AES_OUT = OUT / 'software-aes'
AES_OUT.mkdir(parents=True, exist_ok=True)
aes_abi = json.loads(Path(__file__).resolve().with_name(f'software-aes-{BUILD}.json').read_text())
require(aes_abi['kernelcache_sha256'] == abi['kernelcache_sha256'], 'AES fixture of the same collection')
require(int(aes_abi['instance_size'], 16) == 0x120, 'IOAESAccelerator instance size of OriginalAESABI.h')
compile_cpp(ROOT / 'drivers/SoftwareAES/NativeAES.cpp', AES_OUT / 'NativeAES.o', ('-DNATIVE_AES_DARWIN26=1',))
aes_raw = (AES_OUT / 'NativeAES.o').read_bytes()
aes_found = object_symbols(aes_raw)
aes_slots = [(int(t, 16), int(d, 16)) for t, d in aes_abi['slots']]
aes_pure = int(aes_abi['pure_target'], 16)
aes_bindings = {n: int(v, 16) + slide for n, v in aes_abi['bindings'].items()}
aes_vt = '__ZTV9NativeAES'
aes_family = ('19IOCryptoAccelerator', '16IOAESAccelerator')
aes_entries = object_vtable(aes_raw, aes_found, aes_vt, len(aes_slots) + 1)
require(all(aes_entries[:len(aes_slots)]) and not aes_entries[len(aes_slots)], f'{aes_vt}: exact {len(aes_slots)} IOAESAccelerator entries')
aes_own = ('__ZN9NativeAES', '__ZNK9NativeAES')
for i, (name, word) in enumerate(aes_entries[:len(aes_slots)]):
    require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == aes_slots[i][1],
            f'{aes_vt} slot {i} ({name}) signed with original diversity {aes_slots[i][1]:#x}')
    if name.startswith(aes_own):
        continue
    if any(c in name for c in aes_family):
        require(aes_slots[i][0] != aes_pure, f'{aes_vt} slot {i}: abstract original slot implemented')
        require(aes_bindings.setdefault(name, aes_slots[i][0] + slide) == aes_slots[i][0] + slide,
                f'{aes_vt} slot {i} ({name}) is original entry')
    else:
        require(i < BASE, f'{aes_vt} slot {i} ({name}) is a kernel method')
aes_used = {n for n, _, k in aes_found if k == 1 and any(c in n for c in aes_family)}
require(not (aes_used - set(aes_bindings)), f'AES imports bound: {sorted(aes_used - set(aes_bindings))}')
aes_used |= {e[0] for e in aes_entries[:len(aes_slots)] if not e[0].startswith(aes_own) and any(c in e[0] for c in aes_family)}
aes_text, aes_addresses = '.text\n.p2align 2\n', ''
for name in sorted(aes_used):
    va = aes_bindings[name]
    if name.endswith('10gMetaClassE') or name.startswith('__ZTV'):
        aes_addresses += f'.globl {name}\n.set {name}, {va:#x}\n'
    else:
        aes_addresses += f'.globl {name}.original\n.set {name}.original, {va:#x}\n'
        aes_text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
(AES_OUT / 'aes-bindings.S').write_text(aes_text)
(AES_OUT / 'aes-addresses.S').write_text(aes_addresses)
for stem in ('aes-bindings', 'aes-addresses'):
    run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', AES_OUT / (stem + '.S'), '-o', AES_OUT / (stem + '.o')])
aes_late = AES_OUT / 'NativeAES.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_NativeAES.cpp',
     AES_OUT / 'NativeAES.o', aes_late])
compile_cpp(KITS / 'SoftwareAesProbe.cpp', AES_OUT / 'SoftwareAesProbe.o', ())
compile_cpp(KITS / 'FairPlayIdentity.cpp', AES_OUT / 'FairPlayIdentity.o', ('-I', str(KITS)))
print(f'AES: {len(aes_used)} original bindings, {aes_vt} matches {len(aes_slots)} diversities')

# 3b. Compile virtual en0 (ShengEthernet, IOEthernetController for IOTimeSyncFamily / clocksyncd / WindowServer)
ETH_OUT = OUT / 'ethernet'
ETH_OUT.mkdir(parents=True, exist_ok=True)
eth_abi = json.loads(Path(__file__).resolve().with_name(f'net-ether-{BUILD}.json').read_text())
require(eth_abi['kernelcache_sha256'] == abi['kernelcache_sha256'], 'Ethernet fixture of the same collection')
macsdk = run(['xcrun', '--sdk', 'macosx', '--show-sdk-path'], text=True).strip()
ionet = ROOT / '.cache/IONetworkingFamily-188'
if not (ionet / 'IONetworkController.h').is_file():
    subprocess.run(['git', 'clone', '-q', '--depth', '1', '--branch', 'IONetworkingFamily-188',
                    'https://github.com/apple-oss-distributions/IONetworkingFamily.git', str(ionet)], check=True)
ionet_include = ETH_OUT / 'include/IOKit'
ionet_include.mkdir(parents=True, exist_ok=True)
if not (ionet_include / 'network').exists():
    (ionet_include / 'network').symlink_to(ionet)
compile_cpp(KITS / 'ShengEthernet.cpp', ETH_OUT / 'ShengEthernet.o',
            ('-I', str(ETH_OUT / 'include'), '-I', str(KITS),
             '-idirafter', f'{macsdk}/System/Library/Frameworks/Kernel.framework/Headers',
             f'-DSHENG_ETHERNET_CONTROLLER_SIZE={eth_abi["instance_size"]}',
             f'-DSHENG_ETHERNET_INTERFACE_SIZE={eth_abi["interface_instance_size"]}'))
awdl_late = None
if (KITS / 'WifiAwdl.cpp').is_file():
    awdl_inc = os.environ.get('YUDI_ATH12K_INC', '').strip()
    awdl_candidates = [Path(awdl_inc)] if awdl_inc else []
    awdl_candidates += [
        ROOT / 'drivers/Ath12kWifi/include',
        DEVICE / 'drivers/Ath12kWifi/include',
        ROOT.parent / 'UniXNU-sheng/drivers/Ath12kWifi/include',
    ]
    awdl_abi = next((p for p in awdl_candidates if (p / 'nw_abi.h').is_file()), None)
    require(awdl_abi is not None, 'WifiAwdl.cpp needs Ath12kWifi include/nw_abi.h')
    compile_cpp(KITS / 'WifiAwdl.cpp', ETH_OUT / 'WifiAwdl.o',
                ('-I', str(KITS), '-I', str(awdl_abi), '-I', str(ETH_OUT / 'include'),
                 '-idirafter', f'{macsdk}/System/Library/Frameworks/Kernel.framework/Headers',
                 '-DXNU_TARGET_OS_OSX=1'))
    awdl_late = ETH_OUT / 'WifiAwdl.late.o'
    run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func',
         ETH_OUT / 'WifiAwdl.o', awdl_late])
    print('AWDL: compiled WifiAwdl.cpp for awdl0')
eth_raw = (ETH_OUT / 'ShengEthernet.o').read_bytes()
eth_found = object_symbols(eth_raw)
eth_pure = int(eth_abi['pure_target'], 16)
eth_bindings = {n: int(v, 16) + slide for n, v in eth_abi['bindings'].items()}
eth_family = tuple(f'{len(c)}{c}' for c in ('IONetworkController', 'IOEthernetController', 'IONetworkMedium', 'IONetworkInterface',
                                            'IOEthernetInterface', 'IOOutputQueue'))
eth_used = {n for n, _, k in eth_found if k == 1 and any(c in n for c in eth_family)}


def eth_family_vtable(cls, base, fslots):
    vt = f'__ZTV{len(cls)}{cls}'
    own = (f'__ZN{len(cls)}{cls}', f'__ZNK{len(cls)}{cls}')
    entries = object_vtable(eth_raw, eth_found, vt, len(fslots) + 1)
    require(all(entries[:len(fslots)]) and not entries[len(fslots)], f'{vt}: exact {len(fslots)} {base} entries')
    override_slot = {}
    for i, (name, word) in enumerate(entries[:len(fslots)]):
        require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == fslots[i][1],
                f'{vt} slot {i} ({name}) signed with original diversity {fslots[i][1]:#x}')
        if name.startswith(own):
            override_slot[name[len(own[0]) if name.startswith(own[0]) else len(own[1]):]] = i
        elif any(c in name for c in eth_family):
            require(fslots[i][0] != eth_pure, f'{vt} slot {i}: abstract original slot implemented')
            require(eth_bindings.setdefault(name, fslots[i][0] + slide) == fslots[i][0] + slide,
                    f'{vt} slot {i} ({name}) is original entry')
        else:
            require(i < BASE, f'{vt} slot {i} ({name}) is a kernel method')
    for name in sorted(eth_used - set(eth_bindings)):
        tail = next((name[len(q):] for q in (f'__ZN{len(base)}{base}', f'__ZNK{len(base)}{base}') if name.startswith(q)), None)
        if tail in override_slot:
            eth_bindings[name] = fslots[override_slot[tail]][0] + slide
    eth_used.update(e[0] for e in entries[:len(fslots)] if not e[0].startswith(own) and any(c in e[0] for c in eth_family))
    return vt


eth_slots = [(int(t, 16), int(d, 16)) for t, d in eth_abi['slots']]
interface_slots = [(int(t, 16), int(d, 16)) for t, d in eth_abi['interface_slots']]
eth_vt = eth_family_vtable('ShengEthernet', 'IOEthernetController', eth_slots)
interface_vt = eth_family_vtable('ShengWifiInterface', 'IOEthernetInterface', interface_slots)
require(not (eth_used - set(eth_bindings)), f'Ethernet imports bound: {sorted(eth_used - set(eth_bindings))}')
eth_text, eth_addresses = '.text\n.p2align 2\n', ''
for name in sorted(eth_used):
    va = eth_bindings[name]
    if name.endswith('10gMetaClassE') or name.startswith('__ZTV'):
        eth_addresses += f'.globl {name}\n.set {name}, {va:#x}\n'
    else:
        eth_addresses += f'.globl {name}.original\n.set {name}.original, {va:#x}\n'
        eth_text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
(ETH_OUT / 'eth-bindings.S').write_text(eth_text)
(ETH_OUT / 'eth-addresses.S').write_text(eth_addresses)
for stem in ('eth-bindings', 'eth-addresses'):
    run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', ETH_OUT / (stem + '.S'), '-o', ETH_OUT / (stem + '.o')])
eth_late = ETH_OUT / 'ShengEthernet.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_ShengEthernet.cpp',
     ETH_OUT / 'ShengEthernet.o', eth_late])
print(f'Ethernet: {len(eth_used)} original bindings, {eth_vt} ({len(eth_slots)}), {interface_vt} ({len(interface_slots)})')

# 3c. SM8475 (yudi) Adreno 730 GPU power/GMU/Metal probe + GPU memory pool + TurnipMetal kernel core
GPU_OUT = OUT / 'yudi-gpu'
GPU_OUT.mkdir(parents=True, exist_ok=True)
compile_cpp(KITS / 'GpuMemoryPool.cpp', GPU_OUT / 'GpuMemoryPool.o', ())
gpu_inc = tuple(x for d in ('drivers/Adreno740', 'kits/ArmSmmu4K', 'kits/AdrenoFirmware', 'kits/AdrenoPM4', 'kits/Sm8550Platform')
                for x in ('-I', str(ROOT / d)))
compile_cpp(KITS / 'GpuPowerProbe.cpp', GPU_OUT / 'GpuPowerProbe.o', (*gpu_inc, '-I', str(KITS)))

# TurnipMetal portable kernel core + YudiTurnipA730 hardware adapter + 26C5035r IOSurface.kext symbol bindings
turnip_objs = []
TURNIP_DIR = DEVICE / 'drivers/TurnipMetal'
require((TURNIP_DIR / 'kernel/GpuDevice.cpp').is_file(), f'Missing staged TurnipMetal kernel at {TURNIP_DIR}')
TURNIP_OUT = GPU_OUT / 'turnip'
TURNIP_OUT.mkdir(parents=True, exist_ok=True)
tm_inc = (
    '-I', str(TURNIP_DIR),
    '-I', str(TURNIP_DIR / 'kernel'),
    '-I', str(TURNIP_DIR / 'kernel/ArmSmmu4K'),
    '-I', str(KITS),
    '-I', str(ROOT / 'kits/AdrenoPM4'),
    '-DXNU_TARGET_OS_OSX=1',
    '-mgeneral-regs-only',
    '-Wno-unused-function',
    '-Wno-missing-field-initializers',
    '-Wno-sign-compare',
)
compile_c(TURNIP_DIR / 'kernel/ArmSmmu4K/ArmSmmu4KPaged.c', TURNIP_OUT / 'ArmSmmu4KPaged.o',
          extra=('-I', str(TURNIP_DIR / 'kernel/ArmSmmu4K')))
turnip_objs.append(TURNIP_OUT / 'ArmSmmu4KPaged.o')
for stem in (
    'GpuCache', 'GpuDevice', 'GpuMemory', 'GpuResidency', 'GpuScheduler',
    'GpuSpace', 'GpuSurfaceCache', 'GpuUserClient', 'GpuWindows',
):
    obj_tm = TURNIP_OUT / f'{stem}.o'
    compile_cpp(TURNIP_DIR / 'kernel' / f'{stem}.cpp', obj_tm, tm_inc)
    turnip_objs.append(obj_tm)
compile_cpp(KITS / 'YudiTurnipA730.cpp', TURNIP_OUT / 'YudiTurnipA730.o', tm_inc)
turnip_objs.append(TURNIP_OUT / 'YudiTurnipA730.o')

# Exact verified 26C5035r IOSurface.kext unslid VAs (cross-checked against legacy-display-26C5035r.json
# and kernelcache.decompressed bti c prologues) so TurnipMetal links cleanly into core XNU pre-prelink.
TURNIP_IOSURFACE_VAS = {
    '__ZN13IOSurfaceRoot13lookupSurfaceEjP4task': 0xfffffe000aef3e80,
    '__ZN13IOSurfaceRoot28copyPortNameForSurfaceInTaskEP4taskP9IOSurfacePj': 0xfffffe000aef40b4,
    '__ZNK9IOSurface19getMemoryDescriptorEv': 0xfffffe000aee2648,
    '__ZNK9IOSurface14getAllocOffsetEv': 0xfffffe000aee27bc,
    '__ZNK9IOSurface12getAllocSizeEv': 0xfffffe000aedf3d8,
    '__ZN9IOSurface25deviceCacheForAcceleratorEPvjj': 0xfffffe000aedff28,
    '__ZN20IOSurfaceDeviceCache14setControlFuncEPvPFvS0_PS_jyyE': 0xfffffe000aeee280,
    '__ZN20IOSurfaceDeviceCache10setCurrentEv': 0xfffffe000aeee298,
    '__ZN20IOSurfaceDeviceCache20processorDataUpdatedEb': 0xfffffe000aeee2cc,
    '__ZN20IOSurfaceSharedEvent15signalCompletedEy': 0xfffffe000aed67c8,
}
tm_bind_text, tm_bind_addrs = '.text\n.p2align 2\n', ''
for sym, raw_va in sorted(TURNIP_IOSURFACE_VAS.items()):
    va = raw_va + slide
    tm_bind_addrs += f'.globl {sym}.original\n.set {sym}.original, {va:#x}\n'
    tm_bind_text += f'.globl {sym}\n{sym}:\n bti c\n b {sym}.original\n'
(TURNIP_OUT / 'turnip-iosurface-bindings.S').write_text(tm_bind_text)
(TURNIP_OUT / 'turnip-iosurface-addresses.S').write_text(tm_bind_addrs)
for stem in ('turnip-iosurface-bindings', 'turnip-iosurface-addresses'):
    run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c',
         TURNIP_OUT / (stem + '.S'), '-o', TURNIP_OUT / (stem + '.o')])
    turnip_objs.append(TURNIP_OUT / (stem + '.o'))
print(f'GPU: compiled GpuMemoryPool.o + GpuPowerProbe.o + TurnipMetal A730 kernel ({len(turnip_objs)} objs, 10 IOSurface bindings)')

# 3d. SM8475 (yudi) HID + Novatek NT36532 SPI Touchscreen + PMK8350/PM8350 Buttons
DEVICE = Path(os.environ.get('UNIXNU_DEVICE') or (ROOT / 'kits/sheng').resolve().parent)
HID_OUT = OUT / 'yudi-hid'
HID_OUT.mkdir(parents=True, exist_ok=True)
hid_inc = HID_OUT / 'include'
hid_ref = ROOT / 'refer/IOHIDFamily'
require((hid_ref / 'IOHIDFamily/IOHIDDevice.h').is_file(), f'IOHIDFamily refer source missing at {hid_ref}')
import shutil
for src_dir, rel in ((hid_ref / 'IOHIDFamily', 'IOKit/hid'),
                     (hid_ref / 'IOHIDSystem/IOKit/hidsystem', 'IOKit/hidsystem')):
    dst_dir = hid_inc / rel
    dst_dir.mkdir(parents=True, exist_ok=True)
    for hp in sorted(src_dir.glob('*.h')):
        shutil.copyfile(hp, dst_dir / hp.name)
shutil.copyfile(Path(macsdk) / 'usr/include/TargetConditionals.h', hid_inc / 'TargetConditionals.h')

hid_src_orig = DEVICE / 'drivers/ShengHidInput/NativeHidInput.cpp'
require(hid_src_orig.is_file(), f'Missing {hid_src_orig}')
hid_src = HID_OUT / 'NativeHidInput.cpp'
hid_txt = hid_src_orig.read_text()
# Patch panel dimensions from sheng (3048x2032) to yudi (2880x1800), split Consumer Control Report 2
# into its own top-level Application Collection (0x0C, 0x01) for macOS Volume Up/Down/Power, and keep
# touchEnabled false on the keyboard+consumer device when touch-split=1 so digitizer properties stay on
# the separate Offline touch digitizer instance.
for old, new in [
    ('    0x75,0x08,0x95,0x06,0x81,0x00,\n'
     '    0x85,0x02,0x05,0x0c,0x09,0x40,0x09,0x30,0x09,0xe9,0x09,0xea,0x15,0x00,0x25,0x01,',
     '    0x75,0x08,0x95,0x06,0x81,0x00,0xc0,\n'
     '    0x05,0x0c,0x09,0x01,0xa1,0x01,\n'
     '    0x85,0x02,0x05,0x0c,0x09,0x40,0x09,0x30,0x09,0xe9,0x09,0xea,0x15,0x00,0x25,0x01,'),
    ('48*65536/3048,kEdgeY=48*65536/2032', '48*65536/2880,kEdgeY=48*65536/1800'),
    ('transformCoordinate(xs[i],30480),y=transformCoordinate(ys[i],20320)',
     'transformCoordinate(xs[i],28800),y=transformCoordinate(ys[i],18000)'),
    ('        unsigned touch=0;\n'
     '        touchEnabled=PE_parse_boot_argn("touch-hid",&touch,sizeof(touch)) && touch==1;',
     '        unsigned touch=0,split=1;\n'
     '        PE_parse_boot_argn("touch-split",&split,sizeof(split));\n'
     '        touchEnabled=!touchOnly && split==0 && PE_parse_boot_argn("touch-hid",&touch,sizeof(touch)) && touch==1;'),
    # touch-props=N (diagnostic, default 0): bit0 drops the Built-In property, bit1 DisplayIntegrated, bit2 DigitizerCollectionDispatch.
    # Taps are absolute but drags behave like a transposed trackpad delta; these properties decide how macOS treats the digitizer.
    ('if(touchOnly||touchEnabled){setProperty("Built-In",true);setProperty("DisplayIntegrated",true);setProperty("DigitizerCollectionDispatch",true);}',
     'if(touchOnly||touchEnabled){unsigned tp=0;PE_parse_boot_argn("touch-props",&tp,sizeof(tp));if(!(tp&1u))setProperty("Built-In",true);if(!(tp&2u))setProperty("DisplayIntegrated",true);if(!(tp&4u))setProperty("DigitizerCollectionDispatch",true);}'),
]:
    require(old in hid_txt, f'NativeHidInput.cpp missing: {old}')
    hid_txt = hid_txt.replace(old, new, 1)
hid_src.write_text(hid_txt)

compile_cpp(hid_src, HID_OUT / 'NativeHidInput.o', (
    '-I', str(hid_inc),
    '-idirafter', f'{macsdk}/System/Library/Frameworks/Kernel.framework/Versions/A/Headers',
    '-DNATIVE_HID_SOURCE_API=1',
    '-DXNU_TARGET_OS_OSX=1',
    '-mgeneral-regs-only',
))
# SM8475 (yudi) Nanosic 803 magnetic keyboard + native Apple Multitouch Trackpad (MTCompactV7 FIFO)
KBD_OUT = OUT / 'yudi-keyboard'
KBD_OUT.mkdir(parents=True, exist_ok=True)
wn_h_src = KBD_OUT / 'Wn8030.h'
wn_h_txt = (KITS / 'Wn8030.h').read_text()
# yudi nanosic,803 prefixes I2C write commands with client addr 0x4c (not 0x5c) and reports 2880x1800 raw touchpad coords
for old_wn, new_wn in [
    ('#define WN8030_REG_WRITE 0x5cu', '#define WN8030_REG_WRITE 0x4cu'),
    ('#define WN8030_TOUCHPAD_X_MAX 3047u', '#define WN8030_TOUCHPAD_X_MAX 2880u'),
    ('#define WN8030_TOUCHPAD_Y_MAX 2031u', '#define WN8030_TOUCHPAD_Y_MAX 1800u'),
]:
    require(old_wn in wn_h_txt, f'Wn8030.h missing {old_wn}')
    wn_h_txt = wn_h_txt.replace(old_wn, new_wn, 1)
wn_h_src.write_text(wn_h_txt)
wn_c_src = KBD_OUT / 'Wn8030.c'
wn_c_txt = (KITS / 'Wn8030.c').read_text()
# Preserve single-packet 4..8-finger 0x19 touchpad reports (27..51 bytes), unless the frame packs back-to-back 21-byte 0x19 sub-reports.
old_tp_parse = 'case WN8030_TOUCHPAD_ID: out->length = WN8030_TOUCHPAD_REPORT; return out->kind = Wn8030Touchpad;'
new_tp_parse = ('case WN8030_TOUCHPAD_ID: out->length = (frame[2] >= WN8030_TOUCHPAD_REPORT && frame[2] <= 51u && ((frame[2] - 3u) % 6u) == 0u '
                '&& !(frame[2] >= 2u * WN8030_TOUCHPAD_REPORT && frame[3u + WN8030_TOUCHPAD_REPORT] == WN8030_TOUCHPAD_ID)) '
                '? frame[2] : WN8030_TOUCHPAD_REPORT; return out->kind = Wn8030Touchpad;')
require(old_tp_parse in wn_c_txt, 'Wn8030.c missing WN8030_TOUCHPAD_ID parse anchor')
wn_c_src.write_text(wn_c_txt.replace(old_tp_parse, new_tp_parse, 1))
compile_c(wn_c_src, KBD_OUT / 'Wn8030.o', extra=('-I', str(KBD_OUT), '-I', str(KITS)))
compile_c(KITS / 'YudiTrackpadMtFrame.c', KBD_OUT / 'YudiTrackpadMtFrame.o', extra=('-I', str(KBD_OUT), '-I', str(KITS)))

# Keep compiled filename KeyboardCover.cpp so clang emits __GLOBAL__sub_I_KeyboardCover.cpp expected by KeyboardProbe.cpp.
kbd_cover_src = KBD_OUT / 'KeyboardCover.cpp'
kbd_cover_src.write_text((KITS / 'YudiKeyboardCover.cpp').read_text())
compile_cpp(kbd_cover_src, KBD_OUT / 'KeyboardCover.o', (
    '-I', str(KBD_OUT),
    '-I', str(hid_inc),
    '-I', str(KITS),
    '-idirafter', f'{macsdk}/System/Library/Frameworks/Kernel.framework/Versions/A/Headers',
    '-DXNU_TARGET_OS_OSX=1',
    '-mgeneral-regs-only',
))
hid_abi = json.loads(Path(__file__).resolve().with_name(f'hid-device-{BUILD}.json').read_text())
hid_slots = [(int(t, 16), int(d, 16)) for t, d in hid_abi['slots']]
hid_pure = {i for i, (t, _) in enumerate(hid_slots) if t == PURE_TARGET}
hid_bindings = {n: int(v, 16) + slide for n, v in hid_abi['bindings'].items()}
hid_by_div = {}
for i, (_, d) in enumerate(hid_slots):
    hid_by_div.setdefault(d, []).append(i)
hid_vtables = []
hid_slot_of = {}
for hid_obj in (HID_OUT / 'NativeHidInput.o', KBD_OUT / 'KeyboardCover.o'):
    hid_raw = hid_obj.read_bytes()
    hid_found = object_symbols(hid_raw)
    vtables = [n for n, _, k in hid_found if n.startswith('__ZTV') and k != 1 and '9MetaClassE' not in n]
    for vt_name in vtables:
        for i, entry in enumerate(object_vtable(hid_raw, hid_found, vt_name, len(hid_slots))):
            if entry and '11IOHIDDevice' in entry[0]:
                require(hid_slot_of.setdefault(entry[0], i) == i, f'{entry[0]}: one slot')
    for name in sorted({n for n, _, k in hid_found if k == 1 and '11IOHIDDevice' in n} - set(hid_bindings)):
        if name in hid_slot_of:
            slot = hid_slot_of[name]
        else:
            matches = hid_by_div.get(discriminator(name[1:]), [])
            require(len(matches) == 1, f'{name}: one original IOHIDDevice slot')
            slot = matches[0]
        require(slot not in hid_pure, f'{name}: not abstract')
        hid_bindings[name] = hid_slots[slot][0] + slide
    for vt_name in vtables:
        entries = object_vtable(hid_raw, hid_found, vt_name, len(hid_slots))
        require(all(entries), f'{vt_name}: {len(hid_slots)} IOHIDDevice entries')
        for i, (name, word) in enumerate(entries):
            require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == hid_slots[i][1],
                    f'{vt_name} slot {i} ({name}) diversity {hid_slots[i][1]:#x}')
            if '11IOHIDDevice' in name:
                require(hid_bindings.get(name) == hid_slots[i][0] + slide, f'{vt_name} slot {i} ({name}) original entry')
    hid_vtables += vtables
HID_DATA = {'__ZN11IOHIDDevice10gMetaClassE', '__ZTV11IOHIDDevice'}
hid_text, hid_addrs = '.text\n.p2align 2\n', ''
for name, va in sorted(hid_bindings.items()):
    if name in HID_DATA:
        hid_addrs += f'.globl {name}\n.set {name}, {va:#x}\n'
    else:
        hid_addrs += f'.globl {name}.original\n.set {name}.original, {va:#x}\n'
        hid_text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
(HID_OUT / 'hid-bindings.S').write_text(hid_text)
(HID_OUT / 'hid-addresses.S').write_text(hid_addrs)
for stem in ('hid-bindings', 'hid-addresses'):
    run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', HID_OUT / (stem + '.S'), '-o', HID_OUT / (stem + '.o')])
hid_late = HID_OUT / 'NativeHidInput.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_NativeHidInput.cpp',
     HID_OUT / 'NativeHidInput.o', hid_late])
kbd_late = KBD_OUT / 'KeyboardCover.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_KeyboardCover.cpp',
     KBD_OUT / 'KeyboardCover.o', kbd_late])

# Patch KeyboardProbe.cpp for SM8475 (yudi): QUP1 SE5 (i2c@a94000, SPI 358), GCC 0x62008, TLMM pins 46/42/83/48/49/50/10/23, internal-flash nanosic,803
kbp_src = KBD_OUT / 'KeyboardProbe.cpp'
kbp_txt = (KITS / 'KeyboardProbe.cpp').read_text()
kbp_txt = apply_replacements(kbp_txt, KBP_REPLS, 'KeyboardProbe.cpp')
kbp_src.write_text(kbp_txt)
compile_cpp(kbp_src, KBD_OUT / 'KeyboardProbe.o', (
    '-I', str(KBD_OUT), '-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only',
    '-Wno-unused-function', '-Wno-unused-variable', '-Wno-unused-const-variable'
))
print('Keyboard: compiled SM8475 yudi Nanosic 803 magnetic keyboard + trackpad (QUP1 SE5 @ 0xa94000, SPI 358)')

hid_probe_src = HID_OUT / 'HidInputProbe.cpp'
hid_probe_txt = (KITS / 'HidInputProbe.cpp').read_text()
hid_probe_decl_old = 'extern "C" IOService *native_hid_touch_allocate(void);'
hid_probe_decl_new = (
    'extern "C" IOService *native_hid_touch_allocate(void);\n'
    'extern "C" void yudi_hid_sensors_publish(IOService *provider) __attribute__((weak_import));'
)
require(hid_probe_decl_old in hid_probe_txt, 'HidInputProbe.cpp missing native_hid_touch_allocate anchor')
hid_probe_txt = hid_probe_txt.replace(hid_probe_decl_old, hid_probe_decl_new, 1)
hid_probe_call_old = '        OSSafeReleaseNULL(resource);OSSafeReleaseNULL(match);'
hid_probe_call_new = (
    '#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n'
    '        {\n'
    '            unsigned hidSensorsEn = 1u;\n'
    '            PE_parse_boot_argn("hid-sensors", &hidSensorsEn, sizeof(hidSensorsEn));\n'
    '            if (hidSensorsEn != 0u && resource && native_hid_class_sizes[2] == 200u && &yudi_hid_sensors_publish) {\n'
    '                yudi_hid_sensors_publish(resource);\n'
    '            }\n'
    '        }\n'
    '#endif\n'
    '        OSSafeReleaseNULL(resource);OSSafeReleaseNULL(match);'
)
require(hid_probe_call_old in hid_probe_txt, 'HidInputProbe.cpp missing resource release anchor')
hid_probe_txt = hid_probe_txt.replace(hid_probe_call_old, hid_probe_call_new, 1)
hid_probe_src.write_text(hid_probe_txt)
compile_cpp(hid_probe_src, HID_OUT / 'HidInputProbe.o', ('-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only'))

# AppleVendor HID temperature & battery power sensors (YudiHidSensors.cpp -> IOHIDEventService, PAC-verified)
HID_EV_ABI_PATH = Path(__file__).resolve().with_name(f'hid-event-service-{BUILD}.json')
require(HID_EV_ABI_PATH.is_file(), f'Missing {HID_EV_ABI_PATH}')
hid_ev_abi = json.loads(HID_EV_ABI_PATH.read_text())
require(hid_ev_abi['kernelcache_sha256'] == abi['kernelcache_sha256'], 'HIDEventService fixture of the same collection')
require(int(hid_ev_abi['instance_size'], 16) == 0xc8, 'IOHIDEventService instance size must be 0xc8 (200)')
hid_ev_slots = [(int(t, 16), int(d, 16)) for t, d in hid_ev_abi['slots']]
require(len(hid_ev_slots) == 326, f'Expected 326 IOHIDEventService slots, got {len(hid_ev_slots)}')
hid_ev_pure = {i for i, (t, _) in enumerate(hid_ev_slots) if t == PURE_TARGET}

hid_ev_inc = HID_OUT / 'event-include/IOKit/hid'
hid_ev_inc.mkdir(parents=True, exist_ok=True)
(hid_ev_inc / 'IOHIDEventTypes.h').write_text(
    '#ifndef _IOKIT_HID_IOHIDEVENTTYPES_H\n'
    '#define _IOKIT_HID_IOHIDEVENTTYPES_H\n'
    '#include <stdint.h>\n'
    'typedef uint32_t IOHIDEventType;\n'
    'typedef uint32_t IOHIDEventField;\n'
    'typedef uint32_t IOHIDEventOptionBits;\n'
    'typedef uint8_t IOHIDEventPhaseBits;\n'
    'typedef uint32_t IOHIDEventTimestampType;\n'
    'typedef uint32_t IOHIDBiometricEventType;\n'
    'typedef uint32_t IOHIDDigitizerTransducerType;\n'
    'typedef uint32_t IOHIDUnicodeEncodingType;\n'
    'typedef uint32_t IOHIDGenericGestureType;\n'
    'typedef uint32_t IOHIDMotionType;\n'
    'typedef uint32_t IOHIDMotionPath;\n'
    'typedef uint32_t IOHIDPowerType;\n'
    'typedef uint32_t IOHIDPowerSubType;\n'
    'typedef uint32_t IOHIDProximityDetectionMask;\n'
    'typedef double IOHIDDouble;\n'
    'typedef double IOHIDFloat;\n'
    'enum {\n'
    '    kIOHIDEventTypeNULL = 0,\n'
    '    kIOHIDEventTypeAmbientLightSensor = 12,\n'
    '    kIOHIDEventTypeTemperature = 15,\n'
    '    kIOHIDEventTypePower = 25,\n'
    '};\n'
    'enum {\n'
    '    kIOHIDEventOptionNone = 0,\n'
    '    kIOHIDEventOptionContinuousTime = (1u << 23),\n'
    '};\n'
    '#endif\n'
)
compile_cpp(KITS / 'YudiHidSensors.cpp', HID_OUT / 'YudiHidSensors.o', (
    '-Oz',
    '-I', str(HID_OUT / 'event-include'),
    '-I', str(hid_inc),
    '-I', str(KITS),
    '-idirafter', f'{macsdk}/System/Library/Frameworks/Kernel.framework/Versions/A/Headers',
    '-DXNU_TARGET_OS_OSX=1',
    '-mgeneral-regs-only',
))
hid_ev_raw = (HID_OUT / 'YudiHidSensors.o').read_bytes()
hid_ev_found = object_symbols(hid_ev_raw)
hid_ev_vtables = [n for n, _, k in hid_ev_found if n.startswith('__ZTV') and k != 1 and '9MetaClassE' not in n]
require(hid_ev_vtables, 'YudiHidSensors.o missing vtable')
hid_ev_bindings = {n: int(v, 16) + slide for n, v in hid_ev_abi['bindings'].items()}
hid_ev_bindings['__ZN10IOHIDEvent16temperatureEventEyij'] = 0xfffffe000ab65318 + slide
hid_ev_bindings['__ZN10IOHIDEvent10powerEventEyxjjj'] = 0xfffffe000ab65c50 + slide
hid_ev_by_div = {}
for idx, (_, d) in enumerate(hid_ev_slots):
    hid_ev_by_div.setdefault(d, []).append(idx)
hid_ev_slot_of = {}
for vt_name in hid_ev_vtables:
    for idx, entry in enumerate(object_vtable(hid_ev_raw, hid_ev_found, vt_name, len(hid_ev_slots))):
        if entry and '17IOHIDEventService' in entry[0]:
            require(hid_ev_slot_of.setdefault(entry[0], idx) == idx, f'{entry[0]}: one slot in {vt_name}')
for name in sorted({n for n, _, k in hid_ev_found if k == 1 and '17IOHIDEventService' in n} - set(hid_ev_bindings)):
    if name in hid_ev_slot_of:
        slot = hid_ev_slot_of[name]
    else:
        matches = hid_ev_by_div.get(discriminator(name[1:]), [])
        require(len(matches) == 1, f'{name}: one original IOHIDEventService slot')
        slot = matches[0]
    require(slot not in hid_ev_pure, f'{name}: not an abstract original slot')
    hid_ev_bindings[name] = hid_ev_slots[slot][0] + slide
for vt_name in hid_ev_vtables:
    entries = object_vtable(hid_ev_raw, hid_ev_found, vt_name, len(hid_ev_slots))
    require(all(entries), f'{vt_name}: {len(hid_ev_slots)} IOHIDEventService entries')
    for idx, (name, word) in enumerate(entries):
        require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == hid_ev_slots[idx][1],
                f'{vt_name} slot {idx} ({name}) diversity {hid_ev_slots[idx][1]:#x}')
        if '17IOHIDEventService' in name:
            require(hid_ev_bindings.get(name) == hid_ev_slots[idx][0] + slide, f'{vt_name} slot {idx} ({name}) original entry')
HID_EV_DATA = {'__ZN17IOHIDEventService10gMetaClassE', '__ZTV17IOHIDEventService'}
hid_ev_text, hid_ev_addrs = '.text\n.p2align 2\n', ''
for name, va in sorted(hid_ev_bindings.items()):
    if name in hid_bindings:
        continue
    if name in HID_EV_DATA:
        hid_ev_addrs += f'.globl {name}\n.set {name}, {va:#x}\n'
    else:
        hid_ev_addrs += f'.globl {name}.original\n.set {name}.original, {va:#x}\n'
        hid_ev_text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
(HID_OUT / 'hid-event-bindings.S').write_text(hid_ev_text)
(HID_OUT / 'hid-event-addresses.S').write_text(hid_ev_addrs)
for stem in ('hid-event-bindings', 'hid-event-addresses'):
    run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', HID_OUT / (stem + '.S'), '-o', HID_OUT / (stem + '.o')])
hid_sensors_late = HID_OUT / 'YudiHidSensors.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_YudiHidSensors.cpp',
     HID_OUT / 'YudiHidSensors.o', hid_sensors_late])
print(f'HID Sensors: {len(hid_ev_bindings)} IOHIDEventService bindings, vtables {hid_ev_vtables} match {len(hid_ev_slots)} diversities')
compile_cpp(KITS / 'YudiTouchProbe.cpp', HID_OUT / 'YudiTouchProbe.o', ('-I', str(KITS), '-mgeneral-regs-only'))
# yudi Goodix REE probe. Do not compile UniXNU-sheng FingerprintProbe.cpp (FPC1020 / fpcsheng.mbn).
require((KITS / 'YudiFingerprintProbe.cpp').is_file(), 'missing package/YudiFingerprintProbe.cpp')
require((KITS / 'YudiFingerprint.h').is_file(), 'missing package/YudiFingerprint.h')
require(not (KITS / 'FingerprintProbe.cpp').is_file(), 'sheng FingerprintProbe.cpp must not be staged on yudi')
def parse_macho_data_bss_bytes(size_m_output: str) -> int:
    total = 0
    for line in size_m_output.splitlines():
        s = line.strip()
        if s.startswith((
            'Section (__DATA, __data):', 'Section (__DATA, __bss):', 'Section (__DATA, __common):',
            'Section __data:', 'Section __bss:', 'Section __common:',
        )):
            total += int(s.split(':', 1)[1].strip().split()[0])
    return total


compile_cpp(KITS / 'YudiFingerprintProbe.cpp', HID_OUT / 'YudiFingerprintProbe.o',
            ('-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Oz'))
# Hard gate: Track B static .data + .bss in YudiFingerprintProbe.o MUST stay 0 < bytes < 2,048 B.
fp_size_out = run([llvm / 'llvm-size', '-m', HID_OUT / 'YudiFingerprintProbe.o'], text=True)
fp_data_bss = parse_macho_data_bss_bytes(fp_size_out)
require(0 < fp_data_bss < 2048, f'YudiFingerprintProbe.o static .data+.bss={fp_data_bss} B (expected 0 < bytes < 2048)')
print(f'Fingerprint: compiled yudi Goodix QTEE/gfyudi probe (fingerprint=1, static .data+.bss={fp_data_bss} B < 2048 B)')
btn_src = HID_OUT / 'ButtonProbe.cpp'
btn_txt = apply_replacements((KITS / 'ButtonProbe.cpp').read_text(), BTN_REPLS, 'ButtonProbe.cpp')
btn_src.write_text(btn_txt)
compile_cpp(btn_src, HID_OUT / 'ButtonProbe.o', ('-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only'))

# SM8475 (yudi) Platform Deep Sleep (lid GPIO 10 + power key SPMI PDC pin 1 / SPI 481).
# capep.dts pinctrl@f000000: 210 GPIOs, summary SPI 208 (0xd0), qcom,gpios-reserved = 28..31 AND 36..39.
SLEEP_OUT = OUT / 'yudi-sleep'
SLEEP_OUT.mkdir(parents=True, exist_ok=True)
sleep_h = (KITS / 'ShengSleep.h').read_text()
require('#define SHENG_SLEEP_LID_GPIO 171u' in sleep_h, 'ShengSleep.h missing SHENG_SLEEP_LID_GPIO 171u')
require('!(gpio >= SHENG_SLEEP_RESERVED_FIRST && gpio < SHENG_SLEEP_RESERVED_FIRST + SHENG_SLEEP_RESERVED_COUNT);' in sleep_h,
        'ShengSleep.h missing sheng_sleep_pin_usable reserved check')
sleep_h = sleep_h.replace('#define SHENG_SLEEP_LID_GPIO 171u', '#define SHENG_SLEEP_LID_GPIO 10u', 1)
sleep_h = sleep_h.replace(
    '!(gpio >= SHENG_SLEEP_RESERVED_FIRST && gpio < SHENG_SLEEP_RESERVED_FIRST + SHENG_SLEEP_RESERVED_COUNT);',
    '!(gpio >= 28u && gpio < 32u) && !(gpio >= SHENG_SLEEP_RESERVED_FIRST && gpio < SHENG_SLEEP_RESERVED_FIRST + SHENG_SLEEP_RESERVED_COUNT);',
    1,
)
(SLEEP_OUT / 'ShengSleep.h').write_text(sleep_h)
sleep_src = SLEEP_OUT / 'ShengSleep.cpp'
sleep_txt = (KITS / 'ShengSleep.cpp').read_text()
if 'sheng_dp_sleep_quiesce' not in sleep_txt:
    require('extern "C" int sheng_buttons_sleep_check(void) __attribute__((weak_import));' in sleep_txt,
            'ShengSleep.cpp missing sheng_buttons_sleep_check declaration')
    sleep_txt = sleep_txt.replace(
        'extern "C" int sheng_buttons_sleep_check(void) __attribute__((weak_import));',
        'extern "C" int sheng_buttons_sleep_check(void) __attribute__((weak_import));\n'
        'extern "C" void sheng_dp_sleep_quiesce(void) __attribute__((weak_import));\n'
        'extern "C" void sheng_dp_sleep_wake(void) __attribute__((weak_import));',
        1,
    )
    require('case kIOMessageSystemWillSleep:\n' in sleep_txt,
            'ShengSleep.cpp missing kIOMessageSystemWillSleep')
    sleep_txt = sleep_txt.replace(
        'case kIOMessageSystemWillSleep:\n',
        'case kIOMessageSystemWillSleep:\n        if (sheng_dp_sleep_quiesce) sheng_dp_sleep_quiesce();\n',
        1,
    )
    require('case kIOMessageSystemHasPoweredOn: {\n' in sleep_txt,
            'ShengSleep.cpp missing kIOMessageSystemHasPoweredOn')
    sleep_txt = sleep_txt.replace(
        'case kIOMessageSystemHasPoweredOn: {\n',
        'case kIOMessageSystemHasPoweredOn: {\n        if (sheng_dp_sleep_wake) sheng_dp_sleep_wake();\n',
        1,
    )
sleep_src.write_text(sleep_txt)
compile_cpp(sleep_src, SLEEP_OUT / 'ShengSleep.o',
            ('-I', str(SLEEP_OUT), '-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only'))
print('Sleep: compiled SM8475 ShengSleep.o (lid GPIO 10, reserved GPIOs 28..31 & 36..39 skipped)')

touch_fw_path = DEVICE / 'firmware/novatek/novatek_nt36532_m80_fw_csot.bin'
if os.environ.get('YUDI_PLACEHOLDER_FW') == '1' and not touch_fw_path.is_file():
    touch_fw_bytes = b'YUDI_OSS_PLACEHOLDER_NVT_245760!' + b'\x00' * (245760 - 32)
    print('Using 245760-byte open-source placeholder for native_touch_firmware (inject locally before prelink)')
else:
    require(touch_fw_path.is_file(), f'Missing yudi Novatek touch firmware at {touch_fw_path}')
    touch_fw_bytes = touch_fw_path.read_bytes()
    require(hashlib.sha256(touch_fw_bytes).hexdigest() == 'ae80f4f83041fb763293acc4cde7f656fcbacc5b566c3fe64f362dd8c8d7aae4',
            'novatek_nt36532_m80_fw_csot.bin sha256 mismatch')
(HID_OUT / 'NvtFirmware.c').write_text(
    '/* Xiaomi yudi OEM Novatek NT36532 firmware */\n#include <stdint.h>\n'
    f'const uint32_t native_touch_firmware_size = {len(touch_fw_bytes)};\n'
    f'__attribute__((section("__DATA,__firmware"))) const uint8_t native_touch_firmware[{len(touch_fw_bytes)}] = {{'
    + ','.join(str(b) for b in touch_fw_bytes) + '};\n'
)
compile_c(HID_OUT / 'NvtFirmware.c', HID_OUT / 'NvtFirmware.o')
print(f'HID+Touch+Buttons: {len(hid_bindings)} IOHIDDevice bindings, NT36532 fw={len(touch_fw_bytes)} B')

# 3e. SM8475 (yudi) Dual KTZ8866 Backlight (QUP0 SE1 @ 0x984000 + QUP0 SE5 @ 0x994000) + GeniI2c
BL_OUT = OUT / 'yudi-backlight'
BL_OUT.mkdir(parents=True, exist_ok=True)
compile_c(KITS / 'GeniI2c.c', BL_OUT / 'GeniI2c.o')
compile_cpp(KITS / 'BacklightProbe.cpp', BL_OUT / 'BacklightProbe.o', ('-I', str(KITS), '-mgeneral-regs-only'))
compile_cpp(KITS / 'YudiPanelEsd.cpp', BL_OUT / 'YudiPanelEsd.o', ('-I', str(KITS), '-mgeneral-regs-only'))

bl_src = BL_OUT / 'AppleARMBacklight.cpp'
bl_txt = (KITS / 'AppleARMBacklight.cpp').read_text()
bl_txt = apply_replacements(bl_txt, BL_REPLS, 'AppleARMBacklight.cpp')
bl_src.write_text(bl_txt)

compile_cpp(bl_src, BL_OUT / 'AppleARMBacklight.o', ('-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Wno-unused-function'))
bl_late = BL_OUT / 'AppleARMBacklight.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_AppleARMBacklight.cpp',
     BL_OUT / 'AppleARMBacklight.o', bl_late])
print('Backlight: compiled SM8475 yudi dual KTZ8866 (SE1 0x984000 + SE5 0x994000, poll-only + Port 0 diag)')

# 3f. SM8475 (yudi) USB-C Device (AppleUSBXDCI) + Host (AppleUSBXHCI) via QcomDwc3 + NXP eusb2_repeater@4f
USB_SRC = DEVICE / 'drivers/QcomDwc3'
require((USB_SRC / 'QcomDwc3.cpp').is_file(), f'Missing {USB_SRC / "QcomDwc3.cpp"}')
USB_OUT = OUT / 'yudi-usb'
USB_OUT.mkdir(parents=True, exist_ok=True)
compile_c(KITS / 'QcomRpmh.c', USB_OUT / 'QcomRpmh.o')

usb_abi = json.loads(Path(__file__).resolve().with_name(f'usb-xdci-{BUILD}.json').read_text())
usb_slots = [(int(t, 16), int(d, 16)) for t, d in usb_abi['slots']]
usb_methods = {int(k): v for k, v in usb_abi['methods'].items()}
usb_pure = {i for i, (t, _) in enumerate(usb_slots) if t == PURE_TARGET}
usb_names = ({int(k): v for k, v in usb_abi['macros'].items()} if 'macros' in usb_abi else
             {179: 'XDCI_KEEP_CONFIGURATIONS', 227: 'XDCI_DESIRED_POWER', 267: 'XDCI_TRANSPORT_ACTIVE', 268: 'XDCI_POWER_ON',
              269: 'XDCI_POWER_OFF', 270: 'XDCI_PARAMETERS', 275: 'XDCI_CONTROLLER_RESET', 277: 'XDCI_PERIODIC_USAGE',
              278: 'XDCI_PERIODIC_SET'})
usb_header = '// Generated from reviewed AppleUSBXDCI fixture\n#pragma once\n#include <IOKit/IOService.h>\n'
for slot, macro in usb_names.items():
    usb_header += f'#define {macro} {usb_methods[slot]["name"]}\n'
usb_header += f'''class AppleUSBXDCI : public IOService {{
 OSDeclareAbstractStructors(AppleUSBXDCI)
 unsigned char originalPrivate[{usb_abi['instance_size']}-sizeof(IOService)];
public:
 void free() override;
 bool init(OSDictionary *properties=nullptr) override;
 IOReturn setProperties(OSObject *) override;
 bool start(IOService *) override;
 void stop(IOService *) override;
 bool terminate(IOOptionBits options=0) override;
 IOWorkLoop *getWorkLoop() const override;
 IOReturn callPlatformFunction(const OSSymbol *,bool,void *,void *,void *,void *) override;
 IOReturn setPowerState(unsigned long,IOService *) override;
 unsigned long maxCapabilityForDomainState(IOPMPowerFlags) override;
 unsigned long initialPowerStateForDomainState(IOPMPowerFlags) override;
 IOReturn powerStateWillChangeTo(IOPMPowerFlags,unsigned long,IOService *) override;
 IOReturn powerStateDidChangeTo(IOPMPowerFlags,unsigned long,IOService *) override;
'''
for i in range(usb_abi.get('base_slots', 168), len(usb_slots)):
    m = usb_methods[i]
    suffix = '=0' if i in usb_pure else ''
    usb_header += f' virtual {m["returns"]} {m["name"]}({m["parameters"]}){suffix};\n'
usb_header += f'}};\nstatic_assert(sizeof(AppleUSBXDCI)=={usb_abi["instance_size"]},"Original controller instance size");\n'
(USB_OUT / 'OriginalUsbXdciABI.h').write_text(usb_header)

xhci_abi = json.loads(Path(__file__).resolve().with_name(f'usb-xhci-{BUILD}.json').read_text())
xhci_slots = [(int(t, 16), int(d, 16)) for t, d in xhci_abi['slots']]
xhci_methods = {int(k): v for k, v in xhci_abi['methods'].items()}
# SM8475 QcomDwc3Xhci interrupter 1+ polling & doorbell barrier overrides (macOS 26C5035r verified slots):
for _slot, _spec in (
    (390, {'name': 'isochronousFilterInterrupt', 'returns': 'bool', 'parameters': 'IOFilterInterruptEventSource *'}),
    (391, {'name': 'isochronousInterrupt', 'returns': 'void', 'parameters': 'IOInterruptEventSource *,int'}),
    (393, {'name': 'ioInterrupt', 'returns': 'void', 'parameters': 'IOInterruptEventSource *,int'}),
    (398, {'name': 'ringDoorbell', 'returns': 'IOReturn', 'parameters': 'uint32_t,uint32_t'}),
):
    if _slot in xhci_methods:
        xhci_methods[_slot] = {**xhci_methods[_slot], **_spec}
xhci_names = ({int(k): v for k, v in xhci_abi['macros'].items()} if 'macros' in xhci_abi else
              {188: 'XHCI_DESIRED_POWER', 315: 'XHCI_READ64', 317: 'XHCI_WRITE64'})
xhci_header = (
    '// Generated from reviewed AppleUSBXHCI fixture\n'
    '#pragma once\n'
    '#include <IOKit/IOService.h>\n'
    'class IOFilterInterruptEventSource;\n'
    'class IOInterruptEventSource;\n'
)
for slot, macro in xhci_names.items():
    xhci_header += f'#define {macro} {xhci_methods[slot]["name"]}\n'
xhci_header += f'''class AppleUSBXHCI : public IOService {{
 OSDeclareAbstractStructors(AppleUSBXHCI)
 unsigned char originalPrivate[{xhci_abi['instance_size']}-sizeof(IOService)];
public:
 void free() override;
 bool init(OSDictionary *properties=nullptr) override;
 IOReturn setProperties(OSObject *) override;
 bool didTerminate(IOService *,IOOptionBits,bool *) override;
 void systemWillShutdown(IOOptionBits) override;
 void registerService(IOOptionBits options=0) override;
 bool start(IOService *) override;
 void stop(IOService *) override;
 bool open(IOService *,IOOptionBits options=0,void *arg=nullptr) override;
 void close(IOService *,IOOptionBits options=0) override;
 bool handleOpen(IOService *,IOOptionBits,void *) override;
 void handleClose(IOService *,IOOptionBits) override;
 bool handleIsOpen(const IOService *) const override;
 bool terminate(IOOptionBits options=0) override;
 bool matchPropertyTable(OSDictionary *,SInt32 *) override;
 bool attach(IOService *) override;
 IOWorkLoop *getWorkLoop() const override;
 IOReturn message(UInt32,IOService *,void *arg=nullptr) override;
 void PMstop() override;
 IOReturn setPowerState(unsigned long,IOService *) override;
 unsigned long maxCapabilityForDomainState(IOPMPowerFlags) override;
 unsigned long initialPowerStateForDomainState(IOPMPowerFlags) override;
 IOReturn powerStateWillChangeTo(IOPMPowerFlags,unsigned long,IOService *) override;
 IOReturn powerStateDidChangeTo(IOPMPowerFlags,unsigned long,IOService *) override;
'''
for i in range(xhci_abi.get('base_slots', 168), len(xhci_slots)):
    m = xhci_methods[i]
    xhci_header += f' virtual {m["returns"]} {m["name"]}({m["parameters"]});\n'
xhci_header += f'}};\nstatic_assert(sizeof(AppleUSBXHCI)=={xhci_abi["instance_size"]},"Original controller instance size");\n'
(USB_OUT / 'OriginalUsbXhciABI.h').write_text(xhci_header)

# Patch QcomDwc3.cpp for SM8475 (yudi): cmd-db 0x80860000, SID 0x00, TCS 4, SM8475 rails/GCC/NXP repeater@4f/eUSB2 PHY/safe SMMU bank
# Overlay upgraded SharkyWoA-aligned QcomUcsi.h (7c13943) into USB_OUT (searched before USB_SRC) for reliable MiPPS DR_Swap.
if (KITS / 'QcomUcsi.h').is_file():
    shutil.copy2(KITS / 'QcomUcsi.h', USB_OUT / 'QcomUcsi.h')
dwc_src = USB_OUT / 'QcomDwc3.cpp'
dwc_txt = (USB_SRC / 'QcomDwc3.cpp').read_text()
dwc_txt = apply_replacements(dwc_txt, DWC_REPLS, 'QcomDwc3.cpp')
dwc_src.write_text(dwc_txt)

usb_flags = ('-I', str(USB_OUT), '-I', str(USB_SRC), '-I', str(KITS), '-Wno-unused-function', '-Wno-unused-const-variable')
compile_cpp(dwc_src, USB_OUT / 'QcomDwc3.o', usb_flags)
compile_cpp(KITS / 'YudiUsbCdc.cpp', USB_OUT / 'YudiUsbCdc.o', ('-I', str(KITS), '-mgeneral-regs-only'))
usb_probe_src = USB_OUT / 'UsbProbe.cpp'
usb_probe_txt = (KITS / 'UsbProbe.cpp').read_text()
usb_probe_decl_old = 'extern "C" void qcom_dwc3_host_load(int);'
require(usb_probe_decl_old in usb_probe_txt, 'UsbProbe.cpp missing qcom_dwc3_host_load declaration')
usb_probe_txt = usb_probe_txt.replace(
    usb_probe_decl_old,
    'extern "C" void qcom_dwc3_host_load(int);\n'
    'extern "C" bool qcom_dwc3_bring_up_beside(void);\n'
    'extern "C" bool qcom_dwc3_publish_beside(int (*)(void), int (*)(void));\n'
    'extern "C" void yudi_usb_cdc_start_async(void);\n'
    'extern "C" int yudi_usb_cdc_pause(void);\n'
    'extern "C" int yudi_usb_cdc_resume(void);\n'
    'extern "C" int boot_reset_probe(char *, unsigned);\n'
    'extern "C" int boot_reset_mark_bootloader(char *, unsigned);',
    1
)
usb_probe_sleep_old = '    IOSleep(3000);\n'
require(usb_probe_sleep_old in usb_probe_txt, 'UsbProbe.cpp missing IOSleep(3000) anchor')
usb_probe_txt = usb_probe_txt.replace(
    usb_probe_sleep_old,
    '    unsigned usbDelay = 3000;\n'
    '    PE_parse_boot_argn("usb-delay", &usbDelay, sizeof usbDelay);\n'
    '    if (usbDelay > 60000) usbDelay = 60000;\n'
    '    unsigned markFb = 0;\n'
    '    if (PE_parse_boot_argn("boot-fastboot", &markFb, sizeof markFb) && markFb) {\n'
    '        char pbuf[200] = {}, mbuf[80] = {};\n'
    '        int prc = boot_reset_probe(pbuf, sizeof pbuf);\n'
    '        int mrc = (prc == 0) ? boot_reset_mark_bootloader(mbuf, sizeof mbuf) : -1;\n'
    '        IOLog("[YUDI-FASTBOOT] probe=%d (%s) mark=%d (%s)\\n", prc, pbuf, mrc, mbuf);\n'
    '    }\n'
    '    IOSleep(usbDelay);\n'
    '    unsigned yudiCdc = 0, usbEnabled = 0;\n'
    '    PE_parse_boot_argn("yudi-cdc", &yudiCdc, sizeof yudiCdc);\n'
    '    PE_parse_boot_argn("usb", &usbEnabled, sizeof usbEnabled);\n'
    '    if (yudiCdc) {\n'
    '        yudi_usb_cdc_start_async();\n'
    '        if (usbEnabled && qcom_dwc3_bring_up_beside()) {\n'
    '            const OSReturn xdciLoaded = OSKextLoadKextWithIdentifier("com.apple.driver.AppleUSBXDCI");\n'
    '            native_usb_stats[21] = (uint32_t)xdciLoaded;\n'
    '            IOLog("[YUDI-USB] beside AppleUSBXDCI load=0x%x\\n", (unsigned)xdciLoaded);\n'
    '            if (xdciLoaded != kOSReturnSuccess && xdciLoaded != kOSKextReturnStartStopError) {\n'
    '                native_usb_stats[0] = (uint32_t)-9;\n'
    '            } else {\n'
    '                qcom_dwc3_host_load((int)OSKextLoadKextWithIdentifier("com.apple.driver.usb.AppleUSBXHCI"));\n'
    '                void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);\n'
    '                if (!handle) native_usb_stats[0] = (uint32_t)-10;\n'
    '                else {\n'
    '                    qcom_dwc3_static_init();\n'
    '                    if (OSMetaClass::postModLoad(handle)) native_usb_stats[0] = (uint32_t)-11;\n'
    '                    else (void)qcom_dwc3_publish_beside(&yudi_usb_cdc_pause, &yudi_usb_cdc_resume);\n'
    '                }\n'
    '            }\n'
    '        }\n'
    '        thread_terminate(current_thread());\n'
    '    }\n',
    1
)
usb_probe_en_old = '    unsigned enabled = 0;\n    if (!PE_parse_boot_argn("usb", &enabled, sizeof enabled) || !enabled) return;'
require(usb_probe_en_old in usb_probe_txt, 'UsbProbe.cpp missing sheng_usb_probe enabled guard')
usb_probe_txt = usb_probe_txt.replace(
    usb_probe_en_old,
    '    unsigned enabled = 0, yudiCdc = 0;\n    PE_parse_boot_argn("usb", &enabled, sizeof enabled);\n    PE_parse_boot_argn("yudi-cdc", &yudiCdc, sizeof yudiCdc);\n    if (!enabled && !yudiCdc) return;',
    1
)
usb_probe_old = '                qcom_dwc3_publish();\n'
usb_probe_new = (
    '                qcom_dwc3_publish();\n'
    '                IOLog("[YUDI-USB] stats st=%d id=0x%x gdsc=0x%x smmu=0x%x kext=0x%x start=%u pwr=%u dsts=0x%x dcfg=0x%x gctl=0x%x host=0x%x\\n",\n'
    '                      (int)native_usb_stats[0], native_usb_stats[1], native_usb_stats[5], native_usb_stats[7],\n'
    '                      native_usb_stats[21], native_usb_stats[19], native_usb_stats[20], native_usb_stats[15],\n'
    '                      native_usb_stats[16], native_usb_stats[17], native_usb_stats[46]);\n'
)
require(usb_probe_old in usb_probe_txt, 'UsbProbe.cpp missing qcom_dwc3_publish')
usb_probe_txt = usb_probe_txt.replace(usb_probe_old, usb_probe_new, 1)
usb_probe_xdci_old = 'if (loaded != kOSReturnSuccess && loaded != kOSKextReturnStartStopError) {native_usb_stats[0] = (uint32_t)-9; thread_terminate(current_thread());}'
require(usb_probe_xdci_old in usb_probe_txt, 'UsbProbe.cpp missing AppleUSBXDCI load check')
usb_probe_txt = usb_probe_txt.replace(
    usb_probe_xdci_old,
    'IOLog("[YUDI-USB] AppleUSBXDCI load=0x%x\\n", (unsigned)loaded);\n'
    '        if (loaded != kOSReturnSuccess && loaded != kOSKextReturnStartStopError) {native_usb_stats[0] = (uint32_t)-9; thread_terminate(current_thread());}',
    1
)
usb_probe_src.write_text(usb_probe_txt)
compile_cpp(usb_probe_src, USB_OUT / 'UsbProbe.o', usb_flags)

usb_raw = (USB_OUT / 'QcomDwc3.o').read_bytes()
usb_found = object_symbols(usb_raw)
usb_bindings = {n: int(v, 16) + slide for n, v in usb_abi['bindings'].items()}
usb_vt = '__ZTV12QcomDwc3Xdci'
usb_entries = object_vtable(usb_raw, usb_found, usb_vt, len(usb_slots))
require(all(usb_entries), f'{usb_vt}: {len(usb_slots)} AppleUSBXDCI entries')
for i, (name, word) in enumerate(usb_entries):
    require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == usb_slots[i][1],
            f'{usb_vt} slot {i} ({name}) diversity {usb_slots[i][1]:#x}')
    if '12AppleUSBXDCI' in name:
        require(i not in usb_pure, f'{usb_vt} slot {i} abstract')
        require(usb_bindings.setdefault(name, usb_slots[i][0] + slide) == usb_slots[i][0] + slide, f'{name} address')
    elif not name.startswith(('__ZN12QcomDwc3Xdci', '__ZNK12QcomDwc3Xdci')):
        require(i < usb_abi.get('base_slots', 168), f'{usb_vt} slot {i} inherited')
usb_slot_by_div = {d: i for i, (_, d) in enumerate(usb_slots)}
for name in sorted({n for n, _, k in usb_found if k == 1 and '12AppleUSBXDCI' in n} - set(usb_bindings)):
    slot = usb_slot_by_div.get(discriminator(name[1:]))
    require(slot is not None and slot not in usb_pure, f'{name}: concrete AppleUSBXDCI slot')
    usb_bindings[name] = usb_slots[slot][0] + slide

xhci_bindings = {n: int(v, 16) + slide for n, v in xhci_abi['bindings'].items()}
xhci_vt = '__ZTV12QcomDwc3Xhci'
xhci_entries = object_vtable(usb_raw, usb_found, xhci_vt, len(xhci_slots))
require(all(xhci_entries), f'{xhci_vt}: {len(xhci_slots)} AppleUSBXHCI entries')
for i, (name, word) in enumerate(xhci_entries):
    require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == xhci_slots[i][1],
            f'{xhci_vt} slot {i} ({name}) diversity {xhci_slots[i][1]:#x}')
    if '12AppleUSBXHCI' in name:
        require(xhci_bindings.setdefault(name, xhci_slots[i][0] + slide) == xhci_slots[i][0] + slide, f'{name} address')
    elif not name.startswith(('__ZN12QcomDwc3Xhci', '__ZNK12QcomDwc3Xhci')):
        require(i < xhci_abi.get('base_slots', 168), f'{xhci_vt} slot {i} inherited')
XHCI_BASE = xhci_abi.get('base_slots', 168)
kernel_text = range(*(int(x, 16) for x in xhci_abi['kernel_text']))
xhci_io = {i for i, (t, _) in enumerate(xhci_slots[:XHCI_BASE]) if t not in kernel_text and i not in (0, 1, 7)}
for i in sorted(xhci_io):
    require('12AppleUSBXHCI' in xhci_entries[i][0] or 'QcomDwc3Xhci' in xhci_entries[i][0], f'{xhci_vt} slot {i} override')
xhci_slot_by_div = {d: i for i, (_, d) in enumerate(xhci_slots)}
for name in sorted({n for n, _, k in usb_found if k == 1 and '12AppleUSBXHCI' in n} - set(xhci_bindings)):
    slot = xhci_slot_by_div.get(discriminator(name[1:]))
    require(slot is not None, f'{name}: concrete AppleUSBXHCI slot')
    xhci_bindings[name] = xhci_slots[slot][0] + slide
usb_bindings.update(xhci_bindings)
USB_DATA = {'__ZN12AppleUSBXDCI10gMetaClassE', '__ZTV12AppleUSBXDCI', '__ZN12AppleUSBXHCI10gMetaClassE', '__ZTV12AppleUSBXHCI'}
usb_text, usb_addrs = '.text\n.p2align 2\n', ''
for name, va in sorted(usb_bindings.items()):
    if name in USB_DATA:
        usb_addrs += f'.globl {name}\n.set {name}, {va:#x}\n'
    else:
        usb_addrs += f'.globl {name}.original\n.set {name}.original, {va:#x}\n'
        usb_text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
(USB_OUT / 'usb-bindings.S').write_text(usb_text)
(USB_OUT / 'usb-addresses.S').write_text(usb_addrs)
for stem in ('usb-bindings', 'usb-addresses'):
    run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', USB_OUT / (stem + '.S'), '-o', USB_OUT / (stem + '.o')])
usb_late = USB_OUT / 'QcomDwc3.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_QcomDwc3.cpp',
     USB_OUT / 'QcomDwc3.o', usb_late])
print(f'USB: {len(usb_bindings)} original bindings, {usb_vt} and {xhci_vt} verified')

# 3g. SM8475 (yudi) 3-Cluster EPSS CPU Frequency Governor + L3 DCVS (4xA510 + 3xA710 + 1xX2)
CF_OUT = OUT / 'yudi-cpufreq'
CF_OUT.mkdir(parents=True, exist_ok=True)
cf_src = CF_OUT / 'CpuFreqProbe.cpp'
cf_txt = (KITS / 'CpuFreqProbe.cpp').read_text()
cf_txt = apply_replacements(cf_txt, CF_REPLS, 'CpuFreqProbe.cpp')
cf_src.write_text(cf_txt)

# SM8475 (yudi) real TSENS v2 thermal sensor driver (2 controllers: 0x0c263000/0x0c222000 + 0x0c265000/0x0c223000)
th_hdr = CF_OUT / 'ThermalProbe.h'
th_htxt = (KITS / 'ThermalProbe.h').read_text()
th_htxt = apply_replacements(th_htxt, TH_HREPLS, 'ThermalProbe.h')
th_hdr.write_text(th_htxt)

th_src = CF_OUT / 'ThermalProbe.cpp'
th_txt = (KITS / 'ThermalProbe.cpp').read_text()
th_txt = apply_replacements(th_txt, TH_REPLS, 'ThermalProbe.cpp')
th_src.write_text(th_txt)

compile_cpp(cf_src, CF_OUT / 'CpuFreqProbe.o', ('-I', str(CF_OUT), '-I', str(KITS), '-mgeneral-regs-only', '-Wno-unused-function'))
compile_cpp(th_src, CF_OUT / 'ThermalProbe.o', ('-I', str(CF_OUT), '-I', str(KITS), '-mgeneral-regs-only', '-Wno-unused-function'))

# SM8475 (yudi) DPU 8.0 read-only timing & pipe inspector (DisplayTimingProbe.cpp, dpu=1/2)
# SM8475 MDP range is 0xae01000+0x83000 and has 8 SSPP pipes (4 VIG + 4 DMA; no DMA4/DMA5 at 0x2c000/0x2e000).
dpu_src = CF_OUT / 'DisplayTimingProbe.cpp'
dpu_txt = (KITS / 'DisplayTimingProbe.cpp').read_text()
require('IOSleep(150000);' in dpu_txt, 'DisplayTimingProbe.cpp missing IOSleep(150000)')
require('kMdpBytes = 0x8f000;' in dpu_txt, 'DisplayTimingProbe.cpp missing kMdpBytes')
require('for (unsigned p = 0; p < 10; ++p) {' in dpu_txt, 'DisplayTimingProbe.cpp missing 10-pipe loop')
dpu_txt = dpu_txt.replace('IOSleep(150000);', 'IOSleep(15000);', 1)
dpu_txt = dpu_txt.replace('kMdpBytes = 0x8f000;', 'kMdpBytes = 0x83000;', 1)
dpu_txt = dpu_txt.replace('for (unsigned p = 0; p < 10; ++p) {', 'for (unsigned p = 0; p < 8; ++p) {', 1)
dpu_hdr_old = 'extern "C" {volatile uint32_t native_dpu_stats[20];}'
dpu_hdr_new = (
    '#include "YudiPanelRefresh.h"\n'
    'extern "C" {volatile uint32_t native_dpu_stats[20]; volatile uint32_t yudi_dpu_timing_refresh_mhz = 0;}'
)
require(dpu_hdr_old in dpu_txt, 'DisplayTimingProbe.cpp missing native_dpu_stats anchor')
dpu_txt = dpu_txt.replace(dpu_hdr_old, dpu_hdr_new, 1)
dpu_mhz_old = '        const uint32_t counted = us ? uint32_t(uint64_t(frames) * 1000000000ull / us) : 0, timed = period ? 1000000000u / period : 0;'
dpu_mhz_new = (
    '        const uint32_t counted = yudi_frames_us_to_mhz(frames, us), timed = period ? yudi_period_ns_to_mhz(uint64_t(period) * 1000ull) : 0u;\n'
    '        const uint32_t resolvedMhz = yudi_resolve_panel_refresh_mhz(counted, timed, 0u);\n'
    '        if (resolvedMhz) __atomic_store_n(&yudi_dpu_timing_refresh_mhz, resolvedMhz, __ATOMIC_RELEASE);'
)
require(dpu_mhz_old in dpu_txt, 'DisplayTimingProbe.cpp missing counted/timed anchor')
dpu_txt = dpu_txt.replace(dpu_mhz_old, dpu_mhz_new, 1)
dpu_src.write_text(dpu_txt)
compile_cpp(dpu_src, CF_OUT / 'DisplayTimingProbe.o', ('-I', str(KITS), '-mgeneral-regs-only', '-Wno-unused-function'))
compile_cpp(KITS / 'YudiDpuVblank.cpp', CF_OUT / 'YudiDpuVblank.o', ('-I', str(KITS), '-mgeneral-regs-only', '-Wno-unused-function'))
compile_cpp(KITS / 'YudiDpu81Backend.cpp', CF_OUT / 'YudiDpu81Backend.o',
            ('-I', str(ROOT / 'drivers/GopFramebuffer'), '-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Wno-unused-function'))
print('CpuFreq+Thermal+DPU: compiled SM8475 3-cluster EPSS governor + L3 DCVS + 2xTSENS v2 + DPU 8.1 UBWC 4.0 backend')

# SM8475 (yudi) ADSP (PAS 1, no PAS 36 DTB) + GLINK + PMIC Battery (IOPMPowerSource)
# Dual-source verified against stock yudi capep.dts & PongAdsp.cpp:
#   SMEM=0x80900000+0x200000, TCSR mutex=0x1f40000+3*0x1000, IPCC=0x0ed18000 (SPI 229),
#   AOSS QMP=0xc300000, Apps RSC DRV2=0x17a20000 (TCS+0xd00, SPI 5), cmd-db=0x80860000+0x20000,
#   adsp_region=0x9fd00000+0x3100000 (PAS 1), SMP2P in=443 out=429, GLINK=478/479/480.
# Firmware is read live from the device's own UFS modem_a/modem_b FAT partition ("modem:adsp") via AdspFirmware.c.
ADSP_OUT = OUT / 'adsp-battery'
ADSP_OUT.mkdir(parents=True, exist_ok=True)
smmu_byp = (KITS / 'SmmuBypass.h').read_text()
(ADSP_OUT / 'SmmuBypass.h').write_text(apply_replacements(smmu_byp, SMMU_BYPASS_H_REPLS, 'SmmuBypass.h'))
adsp_src = ADSP_OUT / 'AdspProbe.cpp'
adsp_txt = (KITS / 'AdspProbe.cpp').read_text()
adsp_txt = apply_replacements(adsp_txt, ADSP_REPLS, 'AdspProbe.cpp')
adsp_src.write_text(adsp_txt)

# Patch QcomQmp.h / QcomQmp.c for mainline Linux qcom_aoss.c QMP_MSG_LEN = 64 (0x40, fixing 0x64=100B hex/dec typo) + readback before kick
qmp_h = (KITS / 'QcomQmp.h').read_text()
require('#define QCOM_QMP_MESSAGE 0x64u' in qmp_h, 'QcomQmp.h missing QCOM_QMP_MESSAGE 0x64u')
(ADSP_OUT / 'QcomQmp.h').write_text(qmp_h.replace('#define QCOM_QMP_MESSAGE 0x64u', '#define QCOM_QMP_MESSAGE 0x40u', 1))
qmp_c = (KITS / 'QcomQmp.c').read_text()
require('r[q->box / 4] = QCOM_QMP_MESSAGE;\n    kick(q);' in qmp_c, 'QcomQmp.c missing kick anchor')
(ADSP_OUT / 'QcomQmp.c').write_text(qmp_c.replace(
    'r[q->box / 4] = QCOM_QMP_MESSAGE;\n    kick(q);',
    'r[q->box / 4] = QCOM_QMP_MESSAGE;\n    barrier();\n    (void)r[q->box / 4];\n    kick(q);', 1))

# Patch AdspFirmware.c with IOLock serialization around gPart/gVolume (shared concurrently at boot
# by AdspProbe, YudiWifiPlatform, YudiUsbCdc, and YudiFingerprintProbe) + yudi_modem_probe/read_file.
fw_c = (KITS / 'AdspFirmware.c').read_text()
require('#include <IOKit/IOLib.h>' in fw_c, 'AdspFirmware.c missing IOLib.h include')
fw_c = fw_c.replace(
    '#include <IOKit/IOLib.h>',
    '#include <IOKit/IOLib.h>\n#include <IOKit/IOLocks.h>\n\n'
    'static IOLock *gFwModemLock;\n'
    'static IOLock *fwModemGetLock(void)\n'
    '{\n'
    '    IOLock *l = __atomic_load_n(&gFwModemLock, __ATOMIC_ACQUIRE);\n'
    '    while (!l) {\n'
    '        IOLock *c = IOLockAlloc();\n'
    '        if (!c) { IOSleep(1); continue; }\n'
    '        if (__atomic_compare_exchange_n(&gFwModemLock, &l, c, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) l = c;\n'
    '        else IOLockFree(c);\n'
    '    }\n'
    '    return l;\n'
    '}\n'
    'static void fwModemLock(void) { IOLockLock(fwModemGetLock()); }\n'
    'static void fwModemUnlock(void) { IOLockUnlock(__atomic_load_n(&gFwModemLock, __ATOMIC_ACQUIRE)); }',
    1,
)
require('error = openModem(path + 6, &fw->modem, size);' in fw_c, 'AdspFirmware.c missing openModem call')
fw_c = fw_c.replace(
    'error = openModem(path + 6, &fw->modem, size);',
    'fwModemLock(); error = openModem(path + 6, &fw->modem, size); fwModemUnlock();',
    1,
)
require('if (fw->modem) return qcom_mdt_split_read(&fw->modem->split, pieceRead, fw->modem, offset, to, length) ? EIO : 0;' in fw_c,
        'AdspFirmware.c missing qcom_mdt_split_read call')
fw_c = fw_c.replace(
    'if (fw->modem) return qcom_mdt_split_read(&fw->modem->split, pieceRead, fw->modem, offset, to, length) ? EIO : 0;',
    'if (fw->modem) { fwModemLock(); int mrc = qcom_mdt_split_read(&fw->modem->split, pieceRead, fw->modem, offset, to, length) ? EIO : 0; fwModemUnlock(); return mrc; }',
    1,
)
require('if (fw->modem) IOFreeType(fw->modem, struct modem_image);' in fw_c, 'AdspFirmware.c missing modem close')
fw_c = fw_c.replace(
    'if (fw->modem) IOFreeType(fw->modem, struct modem_image);',
    'if (fw->modem) { fwModemLock(); IOFreeType(fw->modem, struct modem_image); fwModemUnlock(); }',
    1,
)
fw_c += '''
int yudi_modem_probe(char *out, size_t cap)
{
    if (!out || !cap) return -22;
    out[0] = 0;
    fwModemLock();
    int rc = mountPartition();
    if (rc) { fwModemUnlock(); snprintf(out, cap, "mount fail rc=%d", rc); return rc; }
    static const char *const kPaths[] = {
        "image/qca6490/amss20.bin", "image/qca6490/amss.bin", "image/qca6490/m3.bin",
        "image/qca6490/regdb.bin", "image/qca6490/bd_m80.elf", "image/qca6490/bdwlang.elf",
        "image/qca6490/bdwlan.elf", "image/qca6490/board-2.bin",
        "image/amss20.bin", "image/amss.bin", "image/m3.bin", "image/regdb.bin",
        "image/bd_m80.elf", "image/bdwlan.elf", "image/wlanmdsp.mbn", "image/adsp.mdt", "image/cdsp.mdt",
        "image/gfyudi.mdt"
    };
    size_t pos = 0;
    int found = 0;
    for (unsigned i = 0; i < sizeof(kPaths) / sizeof(kPaths[0]); ++i) {
        FatFile f;
        if (fat_open(gVolume, kPaths[i], &f) == FatOk) {
            ++found;
            if (pos + 1 < cap) {
                int w = snprintf(out + pos, cap - pos, "%s%s=%u", pos ? " " : "", kPaths[i] + 6, f.size);
                if (w > 0) pos += (size_t)w < cap - pos ? (size_t)w : cap - pos - 1;
            }
        }
    }
    fwModemUnlock();
    if (!found) snprintf(out, cap, "none of 15 known paths found");
    return found > 0 ? 0 : -2;
}

int yudi_modem_read_file(const char *relpath, uint8_t **data, size_t *size)
{
    if (!relpath || !data || !size) return -22;
    *data = NULL;
    *size = 0;
    fwModemLock();
    int rc = mountPartition();
    if (rc) { fwModemUnlock(); return -rc; }
    FatFile f;
    rc = fat_open(gVolume, relpath, &f);
    if (rc != FatOk) { fwModemUnlock(); return -2; }
    if (f.directory || !f.size || f.size > 16u * 1024u * 1024u) { fwModemUnlock(); return -22; }
    uint8_t *buf = IOMallocData(f.size);
    if (!buf) { fwModemUnlock(); return -12; }
    if (fat_read(gVolume, &f, 0, buf, f.size) != FatOk) {
        fwModemUnlock();
        IOFreeData(buf, f.size);
        return -5;
    }
    fwModemUnlock();
    *data = buf;
    *size = f.size;
    return 0;
}
'''
(ADSP_OUT / 'AdspFirmware.c').write_text(fw_c)

compile_cpp(adsp_src, ADSP_OUT / 'AdspProbe.o', ('-I', str(ADSP_OUT), '-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Wno-unused-function'))
compile_cpp(KITS / 'YudiHwProbe.cpp', ADSP_OUT / 'YudiHwProbe.o', ('-I', str(ADSP_OUT), '-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Wno-unused-function'))
compile_cpp(KITS / 'YudiCdspService.cpp', ADSP_OUT / 'YudiCdspService.o', ('-I', str(ADSP_OUT), '-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Wno-unused-function'))
cdsp_svc_late = ADSP_OUT / 'YudiCdspService.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_YudiCdspService.cpp',
     ADSP_OUT / 'YudiCdspService.o', cdsp_svc_late])
print('NPU: compiled SM8475 Hexagon v69 CDSP NPU (PAS 18 + Stage-1 SMMU zero-copy tensors + YudiCdspNpuUserClient)')

# Track 1: SM8475 Xiaomi MiPPS 40W-67W fast-charging & UCSI battery driver
batt_objs = build_battery_fastcharge(
    out_root=OUT,
    kits_dir=KITS,
    llvm_dir=llvm,
    run_fn=run,
    require_fn=require,
    compile_c_fn=compile_c,
    compile_cpp_fn=compile_cpp,
)

# Track 3: SM8475 8x CS35L43 + 4x DMIC audio stack (YudiAudioProbe + ShengAudioService.late.o)
AUDIO_OUT = OUT / 'yudi-audio'
AUDIO_OUT.mkdir(parents=True, exist_ok=True)
compile_c(KITS / 'YudiSpeakerRoute.c', AUDIO_OUT / 'YudiSpeakerRoute.o', extra=('-I', str(KITS)))
compile_c(KITS / 'YudiCs35l43.c', AUDIO_OUT / 'YudiCs35l43.o', extra=('-I', str(KITS)))
compile_c(KITS / 'YudiAudioReach.c', AUDIO_OUT / 'YudiAudioReach.o', extra=('-I', str(KITS)))
compile_c(KITS / 'ShengGpr.c', AUDIO_OUT / 'ShengGpr.o', extra=('-I', str(KITS)))
compile_cpp(KITS / 'YudiAudioProbe.cpp', AUDIO_OUT / 'YudiAudioProbe.o', ('-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Wno-unused-function'))
audio_svc_src = AUDIO_OUT / 'ShengAudioService.cpp'
audio_svc_src.write_text(patch_sheng_audio_service_source((KITS / 'ShengAudioService.cpp').read_text()))
compile_cpp(audio_svc_src, AUDIO_OUT / 'ShengAudioService.o', ('-I', str(KITS), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Wno-unused-function'))
audio_late = AUDIO_OUT / 'ShengAudioService.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_ShengAudioService.cpp',
     AUDIO_OUT / 'ShengAudioService.o', audio_late])

# Track 2: SM8475 QCA6490 Wi-Fi platform (reads firmware live from UFS modem_a; optional ath11k + WifiNet)
WIFI_OUT = OUT / 'yudi-wifi'
WIFI_OUT.mkdir(parents=True, exist_ok=True)
wifi_objs = []
ath11k_obj_env = os.environ.get('YUDI_ATH11K_OBJ', '').strip()
ath12k_inc_env = os.environ.get('YUDI_ATH12K_INC', '').strip()
wifi_flags = ['-I', str(KITS), '-I', str(ROOT / 'kits/ArmSmmu4K'), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Wno-unused-function']
if ath11k_obj_env and Path(ath11k_obj_env).is_file() and ath12k_inc_env and (Path(ath12k_inc_env) / 'nw_abi.h').is_file():
    wifi_flags += ['-DYUDI_WIFI_ATH11K_LINKED=1', '-I', ath12k_inc_env]
    compile_cpp(KITS / 'WifiNet.cpp', WIFI_OUT / 'WifiNet.o',
                ('-I', str(KITS), '-I', ath12k_inc_env, '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Wno-unused-function'))
    wifinet_late = WIFI_OUT / 'WifiNet.late.o'
    run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_WifiNet.cpp',
         WIFI_OUT / 'WifiNet.o', wifinet_late])
    wifi_objs.extend([wifinet_late, Path(ath11k_obj_env)])
    print(f'Wi-Fi: linking full QCA6490 ath11k ({ath11k_obj_env}) + Darwin27 WifiNet.late.o')
else:
    print('Wi-Fi: compiling YudiWifiPlatform (modem_a live loader + PCIe0/SMMU; set YUDI_ATH11K_OBJ + YUDI_ATH12K_INC for full ath11k)')
compile_cpp(KITS / 'YudiWifiPlatform.cpp', WIFI_OUT / 'YudiWifiPlatform.o', tuple(wifi_flags))
wifi_objs.insert(0, WIFI_OUT / 'YudiWifiPlatform.o')

adsp_c_objs = []
for stem in ('QcomMdt', 'FatVolume', 'QcomQrtr', 'ShengQrtr', 'QcomSmem', 'QcomSmp2p', 'QcomGlink'):
    obj_c = ADSP_OUT / f'{stem}.o'
    compile_c(KITS / f'{stem}.c', obj_c)
    adsp_c_objs.append(obj_c)
compile_c(ADSP_OUT / 'QcomQmp.c', ADSP_OUT / 'QcomQmp.o', extra=('-I', str(ADSP_OUT), '-I', str(KITS)))
adsp_c_objs.append(ADSP_OUT / 'QcomQmp.o')
compile_c(ADSP_OUT / 'AdspFirmware.c', ADSP_OUT / 'AdspFirmware.o', 'bsd/DEVELOPMENT/kern_exec.o.json', extra=('-I', str(KITS)))
adsp_c_objs.append(ADSP_OUT / 'AdspFirmware.o')
compile_c(KITS / 'ShengScm.c', ADSP_OUT / 'ShengScm.o', 'bsd/DEVELOPMENT/kern_exec.o.json', extra=('-I', str(KITS)))
adsp_c_objs.append(ADSP_OUT / 'ShengScm.o')
scm_size_out = run([llvm / 'llvm-size', '-m', ADSP_OUT / 'ShengScm.o'], text=True)
scm_data_bss = parse_macho_data_bss_bytes(scm_size_out)
require(0 < fp_data_bss + scm_data_bss < 2048,
        f'Track B static .data+.bss={fp_data_bss + scm_data_bss} B (YudiFingerprintProbe={fp_data_bss}, ShengScm={scm_data_bss}) >= 2048 B')

# Track 4 (opt-in bluetooth=1): SM8475 WCN6855 Bluetooth on QUP2 SE5 (hsuart0@0x894000, SPI 587/INTID 619, SID 0x483)
bt_objs = build_bluetooth(
    out_root=OUT,
    kits=KITS,
    qbt_dir=QBT_DIR,
    py_exe=sys.executable,
    run_fn=run,
    require_fn=require,
    compile_c_fn=compile_c,
    compile_cpp_fn=compile_cpp,
)

# Track 5: SM8475 Titan 680 CAMSS (Front Sony IMX596 + Rear Samsung S5KJN1) + pure-kernel Virtual UVC 1.1
cam_objs = build_camera(
    out_root=OUT,
    root_dir=ROOT,
    device_dir=DEVICE,
    kits_dir=KITS,
    cam_src_dir=CAM_DIR,
    abi_sha256=abi['kernelcache_sha256'],
    triple=TRIPLE,
    sdk=sdk,
    llvm_dir=llvm,
    slide=slide,
    py_exe=sys.executable,
    run_fn=run,
    require_fn=require,
    compile_cpp_fn=compile_cpp,
    object_symbols_fn=object_symbols,
    object_vtable_fn=object_vtable,
    discriminator_fn=discriminator,
)

# Track 6: SM8475 Venus/Iris2 VPU 2.0 (vpu20_4v.mbn, HFI Gen2) + AppleVideoToolboxParavirtualizationDriver
IRIS_DIR = Path(os.environ.get('QCOM_IRIS_DIR') or (DEVICE / 'drivers/QcomIris'))
video_objs = build_video_venus(
    out_root=OUT,
    root_dir=ROOT,
    device_dir=DEVICE,
    kits_dir=KITS,
    iris_dir=IRIS_DIR,
    llvm_dir=llvm,
    run_fn=run,
    require_fn=require,
    compile_c_fn=compile_c,
    compile_cpp_fn=compile_cpp,
)

print('Seven-track build: ADSP+CDSP NPU (PAS 1+18) + Battery + Audio + Wi-Fi + BT + Camera (UVC 1.1) + Venus/Iris2 VideoToolbox')

# 4. Archive everything into libNativeLegacyDisplay.late.a
archive = OUT / 'libNativeLegacyDisplay.late.a'
archive.unlink(missing_ok=True)
run(['xcrun', 'ar', 'rcs', archive,
     late, ext_late, OUT / 'ShengDp.o', OUT / 'original-bindings.o', OUT / 'original-addresses.o',
     OUT / 'LegacyDisplayProbe.o', OUT / 'LegacyDisplaySupport27.o', gop_late,
     OUT / 'KeyStoreProbe.o', keyevents_late,
     aes_late, AES_OUT / 'aes-bindings.o', AES_OUT / 'aes-addresses.o', AES_OUT / 'SoftwareAesProbe.o', AES_OUT / 'FairPlayIdentity.o',
     eth_late, ETH_OUT / 'eth-bindings.o', ETH_OUT / 'eth-addresses.o',
     *([awdl_late] if awdl_late is not None else []),
     GPU_OUT / 'GpuMemoryPool.o', GPU_OUT / 'GpuPowerProbe.o', *turnip_objs,
     hid_late, kbd_late, HID_OUT / 'hid-bindings.o', HID_OUT / 'hid-addresses.o',
     hid_sensors_late, HID_OUT / 'hid-event-bindings.o', HID_OUT / 'hid-event-addresses.o',
     HID_OUT / 'HidInputProbe.o', HID_OUT / 'YudiTouchProbe.o', HID_OUT / 'YudiFingerprintProbe.o', HID_OUT / 'ButtonProbe.o', SLEEP_OUT / 'ShengSleep.o', HID_OUT / 'NvtFirmware.o',
     KBD_OUT / 'Wn8030.o', KBD_OUT / 'YudiTrackpadMtFrame.o', KBD_OUT / 'KeyboardProbe.o',
     BL_OUT / 'GeniI2c.o', BL_OUT / 'BacklightProbe.o', BL_OUT / 'YudiPanelEsd.o', bl_late,
     USB_OUT / 'QcomRpmh.o', usb_late, USB_OUT / 'usb-bindings.o', USB_OUT / 'usb-addresses.o', USB_OUT / 'YudiUsbCdc.o', USB_OUT / 'UsbProbe.o',
     CF_OUT / 'CpuFreqProbe.o', CF_OUT / 'ThermalProbe.o', CF_OUT / 'DisplayTimingProbe.o', CF_OUT / 'YudiDpuVblank.o', CF_OUT / 'YudiDpu81Backend.o',
     ADSP_OUT / 'AdspProbe.o', ADSP_OUT / 'YudiHwProbe.o', cdsp_svc_late, *adsp_c_objs,
     *batt_objs,
     AUDIO_OUT / 'YudiSpeakerRoute.o', AUDIO_OUT / 'YudiCs35l43.o', AUDIO_OUT / 'YudiAudioReach.o', AUDIO_OUT / 'ShengGpr.o', AUDIO_OUT / 'YudiAudioProbe.o', audio_late,
     *wifi_objs, *bt_objs, *cam_objs, *video_objs])

sources = [
    ROOT / 'drivers/GopFramebuffer/NativeLegacyDisplay.cpp',
    ROOT / 'drivers/GopFramebuffer/NativeGOPPresenter.cpp',
    KITS / 'LegacyDisplayProbe.cpp',
    KITS / 'KeyStoreProbe.cpp',
    ROOT / 'drivers/AppleKeyStoreState/NativeKeyStoreEvents.cpp',
    ROOT / 'drivers/SoftwareAES/NativeAES.cpp',
    KITS / 'SoftwareAesProbe.cpp',
    ROOT / 'scripts' / ABI_PATH.name,
    ROOT / 'scripts' / f'software-aes-{BUILD}.json',
]
(OUT / 'build-report.json').write_text(json.dumps(dict(
    source_sha256={str(p.relative_to(ROOT)): sha(p) for p in sources if p.is_file()},
    generated_abi_sha256=sha(OUT / 'OriginalLegacyFramebufferABI.h'),
    kernelcache_sha256=abi['kernelcache_sha256'],
    compiled_object_sha256=sha(obj),
    archive_sha256=sha(archive),
    bindings={n: hex(v) for n, v in bindings.items()},
    virtual_entries=len(slots),
    owned_entries=owned,
    inherited_native_entries=native,
    original_bindings='fixed-collection-addresses',
    original_instructions_modified=False,
), indent=2) + '\n')

print(f'Built yudi LegacyDisplay+KeyStore+SoftwareAES archive: {archive} ({len(owned)} owned, {len(native)} native, {len(bindings)} bindings)')
