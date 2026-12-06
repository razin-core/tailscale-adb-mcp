# tailscale-adb-mcp

Local Python MCP server (`FastMCP` / stdio, Pydantic v2) for safe Android UI automation over Tailscale Wireless Debugging without root or Appium.

## Features (Phase 1 — Core + `android-harness` MVP)

- **Deterministic Safety Layer:**
  - Hardcoded protected system package `DENYLIST_PACKAGES` (cannot be overridden by env).
  - Mandatory `TAILSCALE_ADB_ALLOWLIST_PACKAGES` (fail-closed when empty).
  - Foreground window guard (`dumpsys window displays`) with controlled exceptions for `permissioncontroller` (`allow_system_dialog=True`) and IME during `type`.
  - Top-bar heads-up notification guard (`TAILSCALE_ADB_TOP_BAR_GUARD_PX`, default `140px`).
  - Pure-Python Android Binary XML (`AndroidManifest.xml`) parser to verify APK package names before `adb install -r` (no `aapt2` dependency).
  - Strict `adb push` path allowlisting (`TAILSCALE_ADB_ALLOWLIST_PUSH_DIRS`) and printable ASCII input validation for `input text`.
- **MCP Tools:**
  - `android_connect`, `android_disconnect`
  - `android_snapshot`, `android_act`, `android_assert`
  - `android_logs` (with post-crash fallback when process has exited)
  - `android_screenshot` (Pillow JPEG saved to `/tmp/tailscale_adb_mcp/`, max width `720px`, no base64)
  - `android_install`, `android_push`
  - **Phase 2 (`adb-doctor`, read-only):** `android_doctor_battery`, `android_doctor_radio`, `android_doctor_system`

- **Optional Phase 3 (`uiautomator2`) Backend:**
  - Install with `uv sync --extra u2` and set `TAILSCALE_ADB_UI_BACKEND=uiautomator2` to dump live viewfinders (e.g. GCam) and non-focusable overlays without changing MCP tool schemas or the Safety Layer.

## Configuration

All configuration is provided via environment variables (no hardcoded IPs or serials):

- `TAILSCALE_ADB_ALLOWLIST_PACKAGES`: comma-separated allowed package names (default: empty)
- `TAILSCALE_ADB_ALLOWLIST_PUSH_DIRS`: comma-separated allowed remote directories for `android_push`
- `TAILSCALE_ADB_DEVICE_HINT`: Tailscale hostname/DNS hint for dynamic IP resolution
- `TAILSCALE_ADB_SNAPSHOT_TTL_SEC`: `@eN` reference TTL in seconds (default: `20`)
- `TAILSCALE_ADB_TOP_BAR_GUARD_PX`: top-bar tap guard height in pixels (default: `140`)
- `TAILSCALE_ADB_UI_BACKEND`: UI automation backend, `adb` (default) or `uiautomator2`

## Development

```bash
uv sync --extra dev          # base + dev tools (uiautomator2 not required)
uv sync --extra dev --extra u2  # optional Phase 3 uiautomator2 backend
uv run ruff check .
uv run pytest -m "not live" -v
```
