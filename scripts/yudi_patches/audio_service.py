# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure source patcher for UniXNU-sheng package/ShengAudioService.cpp (632d260 and HEAD)."""
from __future__ import annotations

_INCLUDE_ANCHOR = '#include "ShengAudioAbi.h"'
_INCLUDE_PATCHED = (
    '#include <libkern/c++/OSDictionary.h>\n'
    '#include <libkern/c++/OSNumber.h>\n'
    '#include <sys/kauth.h>\n'
    '#include "ShengAudioAbi.h"\n'
    'extern "C" int yudi_audio_set_rotation(uint32_t degrees);\n'
    'extern "C" uint32_t yudi_audio_get_rotation(void);'
)

_START_AUDIO_ANCHOR = (
    '        setProperty("IOUserClientClass", "ShengAudioUserClient");\n'
    '        registerService();\n'
    '        return true;\n'
    '    }'
)

_START_AUDIO_PATCHED = (
    '        const uint32_t initRot = yudi_audio_get_rotation();\n'
    '        setProperty("YudiSpeakerRotation", initRot, 32);\n'
    '        if (IOPlatformExpert *plat = IOService::getPlatform()) {\n'
    '            plat->setProperty("YudiSpeakerRotation", initRot, 32);\n'
    '        }\n'
    '        setProperty("IOUserClientClass", "ShengAudioUserClient");\n'
    '        registerService();\n'
    '        return true;\n'
    '    }\n'
    '    IOReturn setProperties(OSObject *properties) override {\n'
    '        if (OSDictionary *dict = OSDynamicCast(OSDictionary, properties)) {\n'
    '            if (OSObject *rotObj = dict->getObject("YudiSpeakerRotation")) {\n'
    '                if (dict->getCount() != 1) return kIOReturnBadArgument;\n'
    '                OSNumber *num = OSDynamicCast(OSNumber, rotObj);\n'
    '                if (!num) return kIOReturnBadArgument;\n'
    '                const kauth_cred_t cred = kauth_cred_get();\n'
    '                const uid_t uid = cred ? kauth_cred_getuid(cred) : 65534u;\n'
    '                if (!(uid == 0 || (uid >= 500u && uid < 65530u))) return kIOReturnNotPrivileged;\n'
    '                const uint64_t deg = num->unsigned64BitValue();\n'
    '                if (deg > 270ULL || yudi_audio_set_rotation(static_cast<uint32_t>(deg)) != 0) {\n'
    '                    return kIOReturnBadArgument;\n'
    '                }\n'
    '                lockForArbitration();\n'
    '                setProperty("YudiSpeakerRotation", deg, 32);\n'
    '                if (IOPlatformExpert *plat = IOService::getPlatform()) {\n'
    '                    plat->setProperty("YudiSpeakerRotation", deg, 32);\n'
    '                }\n'
    '                unlockForArbitration();\n'
    '                return kIOReturnSuccess;\n'
    '            }\n'
    '        }\n'
    '        return IOService::setProperties(properties);\n'
    '    }'
)


def patch_sheng_audio_service_source(src: str) -> str:
    """Inject YudiSpeakerRotation publication & setProperties() into ShengAudioService.cpp.

    CRLF-safe, idempotent, and compatible with both pinned UniXNU-sheng@632d260
    (no ShengAudioClient.h) and newer UniXNU-sheng HEAD.
    """
    text = src.replace("\r\n", "\n")
    if (
        'extern "C" int yudi_audio_set_rotation(uint32_t degrees);' in text
        and 'IOReturn setProperties(OSObject *properties) override' in text
        and 'YudiSpeakerRotation' in text
    ):
        return text

    if _INCLUDE_ANCHOR not in text:
        raise RuntimeError('ShengAudioService.cpp missing #include "ShengAudioAbi.h" anchor')
    text = text.replace(_INCLUDE_ANCHOR, _INCLUDE_PATCHED, 1)

    if _START_AUDIO_ANCHOR not in text:
        raise RuntimeError("ShengAudioService.cpp missing startAudio anchor")
    text = text.replace(_START_AUDIO_ANCHOR, _START_AUDIO_PATCHED, 1)

    return text
