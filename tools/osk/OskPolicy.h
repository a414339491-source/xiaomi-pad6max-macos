// SPDX-License-Identifier: BSD-2-Clause-Patent
// From yzddmr6/onepluspad-2pro-macos userland/osk (0.16.0, 99d7077).
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

static inline bool osk_streq(const char *a, const char *b) {
    return a && b && strcmp(a, b) == 0;
}

// USB HID Usage Tables 1.4: Generic Desktop Page (0x01), Keyboard (0x06).
#define OSK_HID_PAGE_GENERIC_DESKTOP 0x01u
#define OSK_HID_USAGE_GD_KEYBOARD 0x06u

// Classify an IOHIDDevice as an external physical keyboard. The keyboard of the tablet's own cover stays published while the
// cover is off (package/KeyboardCover.cpp) and does not say Built-In, so its class tells it apart; whether the cover is on is its
// property OSK_COVER_KEY instead. Software keyboards must not hide the on-screen keyboard, and composite non-keyboard HID devices
// (BLE styluses, mice, gamepads or consumer remotes, whose PrimaryUsage is not Generic Desktop / Keyboard) must not either just
// because they carry a secondary keyboard collection in DeviceUsagePairs.
#define OSK_COVER_CLASS "ShengKeyboardCover"
#define OSK_COVER_KEY "keyboard-cover-attached"
#define OSK_PLATFORM_COVER_KEY "YudiKeyboardAttached"
static inline bool osk_is_external_keyboard(bool builtIn,
                                            const char *ioClass,
                                            const char *transport,
                                            uint32_t primaryUsagePage,
                                            uint32_t primaryUsage) {
    if (builtIn || osk_streq(ioClass, OSK_COVER_CLASS)) return false;
    if (primaryUsagePage != OSK_HID_PAGE_GENERIC_DESKTOP || primaryUsage != OSK_HID_USAGE_GD_KEYBOARD) return false;
    return !osk_streq(transport, "Virtual");
}

// The touch keyboard's HID device says by this property whether the keyboard can be seen on the lock screen.
#define OSK_TOUCH_ON_LOCK_KEY "UnixNUOnLockScreen"
// By the state of this notification the daemon tells it to be there. notify(3) keeps names of that beginning to the user's processes.
static inline void osk_lock_screen_name(char *out, size_t size, unsigned user) {
    snprintf(out, size, "user.uid.%u.org.unixnu.osk.lock-screen", user);
}

// The touch keyboard's application, as far as it has been heard of.
enum OskTouchKeyboard {
    OSK_TOUCH_ABSENT,    // the system starts it only when a text first has the focus, so the daemon does
    OSK_TOUCH_STARTING,
    OSK_TOUCH_THERE,     // its HID device is
    OSK_TOUCH_FAILED,    // until its device is there after all
};

static inline bool osk_starts_touch(enum OskTouchKeyboard *touch, bool wanted) {
    if (!wanted || *touch != OSK_TOUCH_ABSENT) return false;
    *touch = OSK_TOUCH_STARTING;
    return true;
}

// What failed on the lock screen may work on the desktop. DEVICE: its HID device is there.
static inline void osk_unlocked(enum OskTouchKeyboard *touch, bool device) {
    if (*touch == OSK_TOUCH_FAILED) *touch = device ? OSK_TOUCH_THERE : OSK_TOUCH_ABSENT;
}

typedef struct {
    bool switchControl;  // it draws a keyboard of its own
    bool keyboard;       // the cover's or an external one
    bool coverUnknown;   // keyboard driver has not yet reported whether the cover is attached
    bool loginWindow;    // no user is logged in, so only the system's keyboard runs
    bool locked;
    enum OskTouchKeyboard touchKeyboard;
    bool touchOnLock;    // the touch keyboard can be seen on the lock screen
} OskFacts;

// The menu bar icon still raises or hides UnixNUTouchKeyboard while a physical keyboard is present.
static inline bool osk_wants_touch_app(OskFacts now) {
    return !now.switchControl && !now.loginWindow && !now.locked;
}

enum OskState { OSK_LEAVE, OSK_ON, OSK_OFF };

typedef struct {
    enum OskState touch;   // TouchKeyboard.m as the user's input method
    bool lockScreen;       // it stands on the lock screen
    enum OskState system;  // the Accessibility Keyboard
} OskTarget;

static inline OskTarget osk_target(OskFacts now) {
    OskTarget target = {OSK_LEAVE, false, OSK_LEAVE};
    if (now.switchControl || (now.coverUnknown && !now.keyboard)) return target;
    if (now.keyboard) {
        target.touch = target.system = OSK_OFF;
    } else if (now.loginWindow) {
        target.system = OSK_ON;
    } else if (now.locked) {
        // A password can always be typed: the system's stays until ours is there.
        target.lockScreen = now.touchKeyboard == OSK_TOUCH_THERE && now.touchOnLock;
        target.touch = now.touchKeyboard == OSK_TOUCH_THERE ? OSK_LEAVE : OSK_ON;
        target.system = target.lockScreen ? OSK_OFF : OSK_ON;
    } else {
        target.touch = OSK_ON;
        // Not while ours is starting: the system's would stand on the desktop after every login.
        target.system = now.touchKeyboard == OSK_TOUCH_FAILED ? OSK_ON : OSK_OFF;
    }
    return target;
}

// Whether the system's keyboard has to be switched. ENABLED is the setting, RUNNING its process:
// one can be there without the other (erhai eb92e70). Where it is the only way to type it comes back
// whenever it is closed; otherwise it is closed once and is then the user's to open. LAST is what was wanted before.
static inline bool osk_switches(enum OskState *last, enum OskState wanted, bool enabled, bool running) {
    const bool changed = wanted != *last;
    *last = wanted;
    return wanted == OSK_ON ? !(enabled && running) : wanted == OSK_OFF && (enabled || running) && changed;
}

#ifdef __cplusplus
}
#endif
