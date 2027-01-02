// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host tests for the choice of the on-screen keyboard and HID keyboard classification.
#include "../OskPolicy.h"
#include <cassert>
#include <cstdio>
#include <initializer_list>

static void testDeviceClassification() {
    const char *const usb = "AppleUserHIDDevice";
    // Non-keyboard HID devices and boundary usages are ignored.
    assert(!osk_is_external_keyboard(false, usb, "USB", 1u, 2u));
    assert(!osk_is_external_keyboard(false, usb, "USB", 0u, 0u));
    assert(!osk_is_external_keyboard(false, usb, "USB", 0u, 6u));
    assert(!osk_is_external_keyboard(false, usb, "USB", 1u, 0u));
    assert(!osk_is_external_keyboard(false, usb, "USB", 1u, 7u));   // Keypad (not Keyboard)
    assert(!osk_is_external_keyboard(false, usb, "USB", 2u, 6u));   // Non-Generic-Desktop page
    assert(!osk_is_external_keyboard(false, usb, "USB", 6u, 1u));   // Swapped page/usage

    // The tablet's own cover, published whether it is on or off and without Built-In, never counts as external.
    assert(!osk_is_external_keyboard(false, "ShengKeyboardCover", "I2C", 1u, 6u));
    assert(!osk_is_external_keyboard(false, "ShengKeyboardCover", "", 1u, 6u));
    // Built-In wins over transport.
    assert(!osk_is_external_keyboard(true, usb, "SPI", 1u, 6u));
    assert(!osk_is_external_keyboard(true, usb, "Bluetooth", 1u, 6u));
    // Software/virtual keyboards never suppress OSK.
    assert(!osk_is_external_keyboard(false, usb, "Virtual", 1u, 6u));

    // Mice, pointers, gamepads, consumer remotes, digitizers.
    assert(!osk_is_external_keyboard(false, usb, "Bluetooth Low Energy", 1u, 2u));
    assert(!osk_is_external_keyboard(false, usb, "Bluetooth Low Energy", 1u, 1u));
    assert(!osk_is_external_keyboard(false, usb, "Bluetooth", 1u, 5u));
    assert(!osk_is_external_keyboard(false, usb, "Bluetooth Low Energy", 12u, 1u));
    assert(!osk_is_external_keyboard(false, usb, "USB", 13u, 2u));

    // Real external USB and Bluetooth keyboards count; a missing class name or transport does not hide them.
    assert(osk_is_external_keyboard(false, usb, "USB", 1u, 6u));
    assert(osk_is_external_keyboard(false, usb, "Bluetooth Low Energy", 1u, 6u));
    assert(osk_is_external_keyboard(false, "", "", 1u, 6u));
}

static void testRules() {
    // Exhaustive 256-state truth table (6 booleans x 4 touchKeyboard states).
    for (unsigned bits = 0; bits < 64; ++bits) {
        for (const auto touchKeyboard : {OSK_TOUCH_ABSENT, OSK_TOUCH_STARTING, OSK_TOUCH_THERE, OSK_TOUCH_FAILED}) {
            const bool switchControl = bits & 1, keyboard = bits & 2, coverUnknown = bits & 4;
            const bool loginWindow = bits & 8, locked = bits & 16, touchOnLock = bits & 32;
            OskTarget want;
            if (switchControl || (coverUnknown && !keyboard)) want = {OSK_LEAVE, false, OSK_LEAVE};
            else if (keyboard) want = {OSK_OFF, false, OSK_OFF};
            else if (loginWindow) want = {OSK_LEAVE, false, OSK_ON};
            else if (locked && touchKeyboard != OSK_TOUCH_THERE) want = {OSK_ON, false, OSK_ON};
            else if (locked && touchOnLock) want = {OSK_LEAVE, true, OSK_OFF};
            else if (locked) want = {OSK_LEAVE, false, OSK_ON};
            else if (touchKeyboard == OSK_TOUCH_FAILED) want = {OSK_ON, false, OSK_ON};
            else want = {OSK_ON, false, OSK_OFF};
            const OskFacts now = {switchControl, keyboard, coverUnknown, loginWindow, locked, touchKeyboard, touchOnLock};
            const OskTarget target = osk_target(now);
            assert(target.touch == want.touch && target.lockScreen == want.lockScreen && target.system == want.system);
            // Without a keyboard and once cover state is known, there is always one OSK on login/lock, never both.
            if (!switchControl && !keyboard && !coverUnknown && (loginWindow || locked))
                assert(target.lockScreen != (target.system == OSK_ON));
            // Touch app starts on every unlocked desktop with Switch Control off (even with keyboard attached or coverUnknown).
            const bool wantApp = !switchControl && !loginWindow && !locked;
            assert(osk_wants_touch_app(now) == wantApp);
            OskTouchKeyboard st = OSK_TOUCH_ABSENT;
            assert(osk_starts_touch(&st, osk_wants_touch_app(now)) == wantApp);
            assert(st == (wantApp ? OSK_TOUCH_STARTING : OSK_TOUCH_ABSENT));
        }
    }
    // Physical keyboard attached on unlocked desktop: start app for menu-bar icon, keep auto-raise and system OSK off.
    for (const auto state : {OSK_TOUCH_ABSENT, OSK_TOUCH_STARTING, OSK_TOUCH_THERE, OSK_TOUCH_FAILED}) {
        const OskFacts now = {false, true, false, false, false, state, false};
        const OskTarget target = osk_target(now);
        assert(osk_wants_touch_app(now));
        assert(target.touch == OSK_OFF && !target.lockScreen && target.system == OSK_OFF);
    }
    // External keyboard overrides coverUnknown immediately (turns OSK off without waiting 5 s).
    const OskFacts extWhileUnknown = {false, true, true, true, false, OSK_TOUCH_ABSENT, false};
    const OskTarget extTarget = osk_target(extWhileUnknown);
    assert(extTarget.touch == OSK_OFF && extTarget.system == OSK_OFF);
}

// The daemon starts the touch keyboard once, and only where it is wanted: after a failure the system does.
static void testStart() {
    OskTouchKeyboard touch = OSK_TOUCH_ABSENT;
    assert(!osk_starts_touch(&touch, false) && touch == OSK_TOUCH_ABSENT);
    assert(osk_starts_touch(&touch, true) && touch == OSK_TOUCH_STARTING);
    for (const auto state : {OSK_TOUCH_STARTING, OSK_TOUCH_THERE, OSK_TOUCH_FAILED}) {
        touch = state;
        assert(!osk_starts_touch(&touch, true) && touch == state);
    }
    // Unlocking gives a failed one another start, and leaves the others alone.
    for (const auto state : {OSK_TOUCH_ABSENT, OSK_TOUCH_STARTING, OSK_TOUCH_THERE, OSK_TOUCH_FAILED}) {
        touch = state;
        osk_unlocked(&touch, false);
        assert(touch == (state == OSK_TOUCH_FAILED ? OSK_TOUCH_ABSENT : state));
        touch = state;
        osk_unlocked(&touch, true);
        assert(touch == (state == OSK_TOUCH_FAILED ? OSK_TOUCH_THERE : state));
    }
}

// The system's keyboard through SEQUENCE: what is wanted, whether the setting is enabled,
// whether Assistive Control is running, and whether it has to be switched (erhai eb92e70).
struct Step {
    OskState wanted;
    bool enabled, running, switches;
};

static void testSystemKeyboard() {
    const Step sequence[] = {
        {OSK_OFF, true, true, true},     // at startup with a keyboard attached, still on from the last session
        {OSK_OFF, true, true, false},    // the user opened it
        {OSK_OFF, false, false, false},  // and closed it
        {OSK_ON, false, false, true},    // the only way to type
        {OSK_ON, true, false, true},     // pref is true (seeded!) but Assistive Control is NOT running -> MUST launch!
        {OSK_ON, true, true, false},     // now both pref and process are active
        {OSK_ON, false, true, true},     // pref cleared while process lingered -> re-sync
        {OSK_ON, false, false, true},    // the user closed it: it comes back
        {OSK_OFF, true, true, true},     // the touch keyboard or a real one is there
        {OSK_OFF, false, true, false},   // unchanged wanted stays untouched
        {OSK_LEAVE, false, false, false},// Switch Control is on
        {OSK_LEAVE, true, true, false},
        {OSK_OFF, false, true, true},    // lingering process with pref=false gets stopped on transition
        {OSK_ON, false, false, true},
    };
    OskState last = OSK_LEAVE;
    for (const Step &step : sequence) assert(osk_switches(&last, step.wanted, step.enabled, step.running) == step.switches);
}

int main() {
    testDeviceClassification();
    testRules();
    testStart();
    testSystemKeyboard();
    std::puts("osk policy PASS");
    return 0;
}
