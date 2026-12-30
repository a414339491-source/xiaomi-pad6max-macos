"""Keep failed IOSurface copies out of VideoToolbox's successful output."""

# A Dbuf UUID belongs to the guest's pool. A successful Demt consumes it.
# On a failed copy give it back with Dfub, then complete the frame exactly
# once with an error and no pixel buffer. The worker requeues the VPU slot.
VTHOST_DELIVERY_REPLS = [
    (
        'void copyFrame(Session *s, const Mapped &from, const SurfaceView &to) {',
        'bool copyFrame(Session *s, const Mapped &from, const SurfaceView &to) {',
    ),
    (
        'OSSafeReleaseNULL(memory); failed(60, 0); return; }',
        'OSSafeReleaseNULL(memory); failed(60, 0); return false; }',
    ),
    (
        '    if (!surface) failed(61, 0);',
        '    const bool copied = surface != nullptr;\n'
        '    if (!surface) failed(61, 0);',
    ),
    (
        '    memory->release();\n'
        '}\n\n'
        'void handOverDropped(Session *s, int64_t frame, bool wait = true);',
        '    memory->release();\n'
        '    return copied;\n'
        '}\n\n'
        'void handOverDropped(Session *s, int64_t frame, bool wait = true, int32_t error = 0);',
    ),
    (
        '    const SurfaceView surface = s->replySurface;\n'
        '    if (bytesused) {',
        '    const SurfaceView surface = s->replySurface;\n'
        '    bool copied = false;\n'
        '    if (bytesused) {',
    ),
    (
        '        copyFrame(s, buffer, surface);\n'
        '    }',
        '        copied = copyFrame(s, buffer, surface);\n'
        '    }\n'
        '    if (!copied) {\n'
        '        forgetSurfaces(s, &pixelBuffer, 1);\n'
        '        handOverDropped(s, frame, true, -12911);  // kVTVideoDecoderMalfunctionErr\n'
        '        return false;\n'
        '    }',
    ),
    (
        '    e.s32(cc(",err"), bytesused ? 0 : -12911);',
        '    e.s32(cc(",err"), 0);',
    ),
    (
        'void handOverDropped(Session *s, int64_t frame, bool wait) {',
        'void handOverDropped(Session *s, int64_t frame, bool wait, int32_t error) {',
    ),
    (
        '    e.s32(cc(",err"), 0);\n'
        '    e.u32(cc(",inf"), (sync ? 0 : 1) | 2);',
        '    e.s32(cc(",err"), error);\n'
        '    e.u32(cc(",inf"), (sync ? 0 : 1) | 2);',
    ),
    # Both direct and copy deliveries count only a successful send. Preserve
    # emitFrame's return value, which controls replacement of the direct slot.
    (
        '        if (sendDemt(s, e, message, request, frame, sync)) vt_host_frames_out = vt_host_frames_out + 1;\n'
        '        ++s->statOut;\n'
        '        s->lastOutAt = mach_absolute_time();',
        '        if (sendDemt(s, e, message, request, frame, sync)) {\n'
        '            vt_host_frames_out = vt_host_frames_out + 1;\n'
        '            ++s->statOut;\n'
        '            s->lastOutAt = mach_absolute_time();\n'
        '        }',
    ),
    (
        '    if (sendDemt(s, e, message, emit, frame, sync)) vt_host_frames_out = vt_host_frames_out + 1;\n'
        '    ++s->statOut;\n'
        '    s->lastOutAt = mach_absolute_time();',
        '    if (sendDemt(s, e, message, emit, frame, sync)) {\n'
        '        vt_host_frames_out = vt_host_frames_out + 1;\n'
        '        ++s->statOut;\n'
        '        s->lastOutAt = mach_absolute_time();\n'
        '    }',
    ),
]
