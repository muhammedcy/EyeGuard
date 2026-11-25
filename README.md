# Eye Guard

Eye protection for Android and Windows: blue light filter that follows sunset, extra dimming,
flicker protection, dark-screen breaks (Android: Pomodoro 25 + 5, 25 + 15; Windows: 1 minute every 20 minutes),
a daily screen-time limit,
a bedtime screen, a usage counter and eye exercises during breaks.
Nothing leaves the device: neither app uses the internet.

## Download

- **Android:** [EyeGuard.apk](../../releases/latest/download/EyeGuard.apk) (latest release)
- **Windows:** [EyeGuard.exe](../../releases/download/windows/EyeGuard.exe) (no installation, no Python needed)

## How it is built

- `EyeGuard.zip` holds the Android project. Uploading a newer zip triggers `eyeguard-build.yml`,
  which picks the zip with the highest `versionCode`, builds the APK and publishes a release.
- `desktop/` holds the Windows app. Changes there trigger `desktop-build.yml`, which runs a self-test
  on a Windows machine (screenshots go to the `ci-selftest` branch), builds `EyeGuard.exe` with
  PyInstaller and updates the `windows` release.

## Sharing publicly

The Android signing key is currently inside the project zip, which is fine while this repository is
private. Before making the repository public:

1. Create a new signing key (Claude can generate one) and add two repository secrets under
   **Settings → Secrets and variables → Actions**:
   - `ANDROID_KEYSTORE_B64`: the key file, base64 encoded
   - `ANDROID_KEYSTORE_PASSWORD`: its password
2. Remove `app/signing.jks` from the project zip. The build then signs with the secret key.
3. Make the repository public under **Settings → General → Danger Zone**.

A new key changes the app's signature, so phones with the old version must uninstall it once
before installing the new one.
