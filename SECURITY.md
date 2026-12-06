# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `0.1.x` | Yes |

## Trust Model & Security Boundaries

### Trusted Perimeter
The local host machine, your Tailscale Tailnet ACLs, and an authorized local ADB Wireless Debugging session are treated as the trusted perimeter. `tailscale-adb-mcp` does not replace OS-level host hardening or Tailnet access controls.

### What `tailscale-adb-mcp` Protects Against
The server is engineered to protect a personal, unrooted Android device from LLM agent mistakes, hallucinations, and untrusted-UI prompt injection:

- **Fail-closed package policy:** hardcoded, non-overridable `DENYLIST_PACKAGES` (system UI, Play Services, Settings, Phone, Package Installer, Keychain, CertInstaller) plus mandatory `TAILSCALE_ADB_ALLOWLIST_PACKAGES` (empty = all UI/lifecycle/install actions blocked).
- **No raw `adb shell` exposure:** every subprocess call uses `asyncio.create_subprocess_exec` with explicit argument arrays (`shell=False`) and strict typed tool contracts.
- **Display #0 focus & heads-up guards:** `FOREGROUND_MISMATCH` inspects `Display #0` via `dumpsys window displays`, restricts `permissioncontroller` and IME exceptions to allowlisted backing apps, and enforces `TAILSCALE_ADB_TOP_BAR_GUARD_PX` on both tap and swipe endpoints.
- **Anti-TOCTOU ref handling:** `@eN` UI references are bound to `focus_package`, expire after `20s`, and invalidate immediately after every `act()`; `action="type"` re-verifies foreground focus after tapping an input field, and `snapshot()`/`act()` are serialized under a dedicated `_action_lock`.
- **Safe APK & file push:** pure-Python binary `AndroidManifest.xml` parser enforces a `10 MiB` zip-bomb limit (both header and stream-bounded) before `adb install -r`; `android_push` rejects local symlinks, checks remote `test -L`, and fails closed if remote `realpath` fails or escapes `TAILSCALE_ADB_ALLOWLIST_PUSH_DIRS` (handling `/sdcard` ↔ `/storage/emulated/0`).
- **Context privacy:** screenshots are written locally (`0o600`, max `720px` JPEG, rotated to `<= 20` files, never base64), radio diagnostics omit IMEI/IMSI/CellID, and `logcat` lines undergo best-effort redaction (`Bearer`/`Basic`, JWT, and common KV/JSON secret keys).

### Known Limitations
- **Physical ADB TOCTOU window (~20–50 ms):** between `dumpsys window` verification and `adb shell input tap`, an OS-level focus change cannot be prevented at the ADB protocol layer.
- **Best-effort log redaction:** regex-based redaction covers common auth headers, JWTs, and KV/JSON secret fields, but cannot guarantee detection of arbitrary opaque tokens.

## Reporting a Vulnerability

Please report suspected vulnerabilities privately via **GitHub Security Advisories** (Private Vulnerability Reporting) on this repository. Do not open public issues for unpatched security vulnerabilities.
