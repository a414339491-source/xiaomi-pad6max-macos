#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# AirDrop pairing codes stay off unless the user already set PINPairingAirDrop.
# Same-account discovery on macOS 27 otherwise waits for Apple device
# registration that this tablet cannot complete. User choice is preserved.
set -u
airdrop=/Library/Preferences/com.apple.Sharing
/usr/bin/defaults read "$airdrop" PINPairingAirDrop >/dev/null 2>&1 && exit 0
/usr/bin/defaults write "$airdrop" PINPairingAirDrop -bool false || exit 1
