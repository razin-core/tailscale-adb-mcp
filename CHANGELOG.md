# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-06

### Added
- **12 typed MCP tools (`stdio`, Pydantic v2):**
  - Session: `android_connect`, `android_disconnect`.
  - UI Harness: `android_snapshot` (`@e1..@eN` compact tree), `android_act`, `android_assert` (with `logcat -T` crash/ANR watcher), `android_logs` (capped `<= 80` lines with post-crash fallback), `android_screenshot` (`<= 720px` `0o600` JPEG on disk, rotated to `<= 20` files, no base64).
  - Files & APK: `android_install` (pure-Python binary `AndroidManifest.xml` parser with `10 MiB` zip-bomb cap), `android_push` (strict allowlisted directories, local/remote symlink checks, fail-closed `realpath`).
  - Read-Only Doctor: `android_doctor_battery`, `android_doctor_radio` (anonymized LTE/NR metrics with Android 16 `mCellInfo=[]` fallback), `android_doctor_system`.
- **Dual `UiBackend` architecture:** zero-dependency `AdbUiAutomatorBackend` by default plus optional `UiAutomator2Backend` (`--extra u2`, dedicated `ThreadPoolExecutor`, Gboard-preserving ASCII input).
- **Fail-closed Safety Layer:** hardcoded `DENYLIST_PACKAGES`, mandatory `ALLOWLIST_PACKAGES`, `Display #0` `FOREGROUND_MISMATCH` guard, `TOP_BAR_GUARD_PX` on taps and swipes, focus-bound `RefCache` (TTL `20s`), post-tap focus re-verification in `type`, `_action_lock` serialization, and best-effort `logcat` secret redaction (`Bearer`/`Basic`, JWT, KV/JSON).
- **Offline test suite & CI:** `154` offline unit tests (`FakeAdbRunner` + anonymized Android 16 fixtures) verified in GitHub Actions CI, plus `@pytest.mark.live` smoke test verified on Android 16.
