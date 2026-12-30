# NativeTouchID

Native Touch ID (Mesa BiometricKit) support for the sheng board on macOS.

## Architecture

- `sheng_biometricd.m` — Mesa BiometricKit XPC server daemon. It implements the
  BiometricKit XPC protocol through `BiometricSupport`'s
  `BiometricKitXPCServer` and is installed as `/usr/libexec/biometrickitd`, so
  the stock `com.apple.biometrickitd` launchd job starts it with its original
  arguments and launch events.
- `sheng_fpc_bridge.c` / `sheng_fpc_bridge.h` — FPC1020 TA control-channel
  bridge used by the daemon for enrollment, identification, database updates,
  BIO unlock and ACM matching.
- `sheng_auth_alignment.h`, `sheng_auth_policy.h`, `sheng_auth_private.h` —
  private BiometricKit/BiometricSupport declarations and authorization policy
  helpers used by the daemon.
- `FingerprintDb.h`, `FingerprintBio.h`, `FingerprintPolicy.h` — shared TA
  database transfer, per-boot BIO_INIT receipt, owner and operation-lock
  helpers used by the bridge.
- `stubs/` — BiometricKit and BiometricSupport framework stubs used at build
  time.

The sources are copied into `UniXNU-sheng/scripts/fp` and compiled into
`sheng-biometricd`. The packaged binary is staged as `libexec/biometrickitd`
in the owner addon and mounted over `/usr/libexec`; no standalone application,
user installer, PAM module, SecurityAgent plug-in or custom LaunchDaemon is
part of this architecture.

The kernel-side FPC1020 probe, TA firmware staging and `ShengFingerprint.h`
control interface live in `UniXNU-sheng`. Proprietary firmware blobs are never
committed to this repository.
