"""Generated C++ support shim for NativeLegacyDisplay on Xiaomi Pad 6 Max 14 (yudi, macOS 27.3)."""
from __future__ import annotations

LEGACY_DISPLAY_SUPPORT_CPP = '''// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <IOKit/IOMemoryDescriptor.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
extern "C" IOMemoryDescriptor *native_legacy_surface_descriptor(OSObject *);
extern "C" OSObject *native_legacy_surface_create(OSObject *,void *,OSDictionary *);
extern "C" IOReturn native_legacy_surface_allocate(OSObject *);
extern "C" uint64_t native_legacy_surface_width(OSObject *),native_legacy_surface_height(OSObject *);
extern "C" uint64_t native_legacy_surface_stride(OSObject *);
extern "C" uint32_t native_legacy_surface_format(OSObject *),native_legacy_surface_planes(OSObject *);
extern "C" OSObject *native_legacy_default_surface_create(OSObject *root,uint32_t width,uint32_t height) {
    if(!root || !width || !height || width>16384 || height>16384)return nullptr;
    const uint64_t stride=(uint64_t(width)*4+127)&~uint64_t(127);
    const uint64_t bytes=(stride*height+4095)&~uint64_t(4095);
    OSDictionary *properties=OSDictionary::withCapacity(6);
    if(!properties)return nullptr;
    const char *keys[]={"IOSurfaceWidth","IOSurfaceHeight","IOSurfaceBytesPerRow",
                        "IOSurfaceBytesPerElement","IOSurfacePixelFormat","IOSurfaceAllocSize"};
    const uint64_t values[]={width,height,stride,4,0x42475241,bytes};
    bool valid=true;
    for(unsigned i=0;i<6 && valid;++i) {
        OSNumber *number=OSNumber::withNumber(values[i],64);
        valid=number && properties->setObject(keys[i],number);
        if(number)number->release();
    }
    OSObject *surface=valid?native_legacy_surface_create(root,nullptr,properties):nullptr;
    properties->release();
    if(!surface){printf("yudi-fb: default surface factory failed\\n");return nullptr;}
    IOReturn status=native_legacy_surface_allocate(surface);
    IOMemoryDescriptor *memory=native_legacy_surface_descriptor(surface);
    valid=status==kIOReturnSuccess && memory && memory->getLength()>=bytes &&
          native_legacy_surface_width(surface)==width && native_legacy_surface_height(surface)==height &&
          native_legacy_surface_stride(surface)==stride && native_legacy_surface_format(surface)==0x42475241 &&
          native_legacy_surface_planes(surface)==0;
    printf("yudi-fb: default surface %p status 0x%x valid %u %ux%u stride %llu bytes %llu\\n",
           surface,status,valid,width,height,stride,bytes);
    if(!valid){surface->release();return nullptr;}
    return surface;
}
extern "C" uint64_t native_legacy_surface_allocation(OSObject *surface) {
    IOMemoryDescriptor *memory=native_legacy_surface_descriptor(surface);return memory?memory->getLength():0;
}
extern "C" {char boot_progress_ext[8][48];}
extern "C" int boot_progress_prepare_scanout(void) {return 1;}
extern "C" void boot_progress_cancel_scanout(void) {}
extern "C" void boot_progress_stage(const char *) {}
extern "C" int boot_progress_pulse_anchor(uintptr_t,uint64_t,unsigned,unsigned,unsigned) {return 0;}
/* Compatibility shims for UniXNU main (strong definitions so LC_DYLD_CHAINED_FIXUPS has 0 imports).
 * Note: sheng_system_sleeping is owned by ShengSleep.cpp; sheng_display_standby_* are owned by YudiPanelEsd.cpp;
 * sheng_dpu_vblank_* are owned by YudiDpuVblank.cpp; native_dpu_ubwc_* / native_dpu_set_scanout_slot are owned
 * by YudiDpu81Backend.cpp; native_external_display_active is owned by ShengExternalDisplay.cpp. */
/* arm64_platform_idle_enter_hook / arm64_platform_idle_resume_hook are provided by patches/xnu-12377/sheng-psci-idle.patch in osfmk/arm64/cpu.c. */
extern "C" void sheng_gpu_note_display_wait(void) {}
'''

PLANAR_IOSURFACE_STUBS_CPP = r'''/* Optional planar IOSurface stubs when ABI does not bind real IOSurface plane accessors. */
extern "C" uint64_t native_legacy_surface_plane_offset(OSObject *, uint32_t) { return 0; }
extern "C" uint64_t native_legacy_surface_plane_stride(OSObject *, uint32_t) { return 0; }
extern "C" uint64_t native_legacy_surface_plane_width(OSObject *, uint32_t) { return 0; }
extern "C" uint64_t native_legacy_surface_plane_height(OSObject *, uint32_t) { return 0; }
extern "C" uint64_t native_legacy_surface_plane_element(OSObject *, uint32_t) { return 0; }
extern "C" uint64_t native_legacy_surface_plane_size(OSObject *, uint32_t) { return 0; }
extern "C" OSObject *native_legacy_surface_copy_value(OSObject *, const char *, uint32_t *) { return nullptr; }
'''

BACKLIGHT_STUBS_CPP = r'''/* DSI backlight fallback hooks referenced by GopFramebuffer. */
extern "C" IOReturn qcom_dsi_backlight_set_level(int32_t) { return kIOReturnUnsupported; }
extern "C" IOReturn sheng_backlight_set_level(int32_t) { return kIOReturnUnsupported; }
extern "C" IOReturn qcom_dsi_backlight_set_nits(int32_t) { return kIOReturnUnsupported; }
'''


def display_support_source(has_planar_iosurface: bool = False) -> str:
    """Return LegacyDisplaySupport27.cpp source, omitting planar C stubs when ABI binds them."""
    if has_planar_iosurface:
        return LEGACY_DISPLAY_SUPPORT_HEAD + BACKLIGHT_STUBS_CPP
    return LEGACY_DISPLAY_SUPPORT_HEAD + PLANAR_IOSURFACE_STUBS_CPP + BACKLIGHT_STUBS_CPP


LEGACY_DISPLAY_SUPPORT_HEAD = LEGACY_DISPLAY_SUPPORT_CPP
LEGACY_DISPLAY_SUPPORT_CPP = display_support_source(has_planar_iosurface=False)
