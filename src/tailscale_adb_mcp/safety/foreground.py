"""Foreground window inspection and FOREGROUND_MISMATCH / top-bar guards."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.safety.policy import (
    DENYLIST_PACKAGES,
    PACKAGE_NAME_RE,
    SYSTEM_DIALOG_PACKAGES,
)
from tailscale_adb_mcp.transport.runner import AdbRunner

_CURRENT_FOCUS_RE = re.compile(r"mCurrentFocus=Window\{[^\}]*\s+([^\s\}]+)\}")
_FOCUSED_APP_RE = re.compile(
    r"mFocusedApp=(?:ActivityRecord|AppWindowToken)\{[^\}]*\s+([a-zA-Z0-9_.]+)/[^\s\}]+"
)
_DISPLAY_0_RE = re.compile(r"(?:^|\n)\s*Display\s+(?:#0\b|:\s*mDisplayId=0\b)")
_NEXT_DISPLAY_RE = re.compile(r"(?:^|\n)\s*Display\s+(?:#\d+\b|:\s*mDisplayId=\d+\b)")
_IME_MARKERS = ("inputmethod", "gboard", "swiftkey", "latinime")


@dataclass(frozen=True, slots=True)
class ForegroundState:
    current_focus_package: str | None
    current_focus_window: str | None
    focused_app_package: str | None
    is_ime_window: bool = False
    has_overlay_window: bool = False


def _extract_package_from_window_token(token: str) -> str | None:
    candidate = token.split("/", 1)[0].strip()
    if PACKAGE_NAME_RE.match(candidate):
        return candidate
    return None


def _is_ime_window_token(token: str) -> bool:
    lower = token.lower()
    return any(marker in lower for marker in _IME_MARKERS)


def _slice_display_zero(output: str) -> str:
    """Scope multi-display dumpsys output to Display #0 when present."""
    start_match = _DISPLAY_0_RE.search(output)
    if not start_match:
        return output
    next_match = _NEXT_DISPLAY_RE.search(output, pos=start_match.end())
    if next_match:
        return output[start_match.start() : next_match.start()]
    return output[start_match.start() :]


def parse_dumpsys_window(output: str) -> ForegroundState:
    """Parse mCurrentFocus, mFocusedApp, IME, and overlay hints from dumpsys window output."""
    scoped = _slice_display_zero(output)
    current_focus_window: str | None = None
    current_focus_package: str | None = None
    is_ime = False

    focus_match = _CURRENT_FOCUS_RE.search(scoped)
    if focus_match:
        current_focus_window = focus_match.group(1)
        current_focus_package = _extract_package_from_window_token(current_focus_window)
        is_ime = _is_ime_window_token(current_focus_window)

    focused_app_package: str | None = None
    app_match = _FOCUSED_APP_RE.search(scoped)
    if app_match:
        candidate = app_match.group(1)
        if PACKAGE_NAME_RE.match(candidate):
            focused_app_package = candidate

    has_overlay = "TYPE_APPLICATION_OVERLAY" in scoped or "ty=APPLICATION_OVERLAY" in scoped

    return ForegroundState(
        current_focus_package=current_focus_package,
        current_focus_window=current_focus_window,
        focused_app_package=focused_app_package,
        is_ime_window=is_ime,
        has_overlay_window=has_overlay,
    )


async def get_foreground_state(runner: AdbRunner) -> ForegroundState:
    """Query foreground focus using lightweight `dumpsys window displays` with fallback."""
    res = await runner.run(["shell", "dumpsys", "window", "displays"], timeout=8.0)
    state = (
        parse_dumpsys_window(res.stdout)
        if res.returncode == 0
        else ForegroundState(None, None, None)
    )

    if state.current_focus_window is None and state.focused_app_package is None:
        fallback = await runner.run(["shell", "dumpsys", "window", "windows"], timeout=8.0)
        if fallback.returncode == 0:
            state = parse_dumpsys_window(fallback.stdout)
        elif res.returncode != 0:
            err = (fallback.stderr or res.stderr).strip()
            if "offline" in err.lower() or "device not found" in err.lower():
                raise McpToolError(
                    ErrorCode.DEVICE_OFFLINE,
                    f"Device unavailable while checking foreground window: {err}",
                    hint="Reconnect using android_connect(port=<port>).",
                )
            raise McpToolError(
                ErrorCode.ADB_COMMAND_FAILED,
                f"Failed to query foreground window: {err or 'unknown error'}",
            )

    return state


def verify_foreground_for_action(
    state: ForegroundState,
    allowlist: Collection[str],
    *,
    action: str,
    allow_system_dialog: bool = False,
) -> None:
    """Verify foreground focus allows the requested UI action."""
    if not allowlist:
        raise McpToolError(
            ErrorCode.PACKAGE_NOT_ALLOWED,
            "TAILSCALE_ADB_ALLOWLIST_PACKAGES is empty; all UI actions are blocked.",
            hint="Configure TAILSCALE_ADB_ALLOWLIST_PACKAGES with allowed test packages.",
        )

    focus_pkg = state.current_focus_package
    app_pkg = state.focused_app_package
    app_allowed = app_pkg is not None and app_pkg in allowlist and app_pkg not in DENYLIST_PACKAGES

    # IME exception: allowed ONLY for `type` when underlying focused app is in allowlist.
    if state.is_ime_window:
        if action == "type" and app_allowed:
            return
        raise McpToolError(
            ErrorCode.FOREGROUND_MISMATCH,
            f"IME window is focused; action '{action}' is blocked (focused_app={app_pkg}).",
            hint="IME focus is only permitted for action='type' over an allowlisted app.",
            details={
                "action": action,
                "focused_app_package": app_pkg or "",
                "is_ime_window": True,
            },
        )

    if focus_pkg is None:
        raise McpToolError(
            ErrorCode.FOREGROUND_MISMATCH,
            "Unable to determine current foreground focus package.",
            hint="Ensure the target allowlisted app is visible and unlocked on screen.",
            details={"current_focus_window": state.current_focus_window or ""},
        )

    # Hardcoded denylist always takes precedence.
    if focus_pkg in DENYLIST_PACKAGES:
        raise McpToolError(
            ErrorCode.FOREGROUND_MISMATCH,
            f"Foreground package '{focus_pkg}' is a protected system package.",
            hint="Switch focus back to an allowlisted application before acting.",
            details={"current_focus_package": focus_pkg},
        )

    # Direct allowlist match.
    if focus_pkg in allowlist:
        return

    # System permission dialog exception.
    if focus_pkg in SYSTEM_DIALOG_PACKAGES:
        if allow_system_dialog and app_allowed:
            return
        raise McpToolError(
            ErrorCode.FOREGROUND_MISMATCH,
            f"System permission dialog '{focus_pkg}' is focused (focused_app={app_pkg}).",
            hint=(
                "Pass allow_system_dialog=True when interacting with permission prompts "
                "over an allowlisted app."
            ),
            details={
                "current_focus_package": focus_pkg,
                "focused_app_package": app_pkg or "",
                "allow_system_dialog": allow_system_dialog,
            },
        )

    raise McpToolError(
        ErrorCode.FOREGROUND_MISMATCH,
        f"Foreground package '{focus_pkg}' is not in TAILSCALE_ADB_ALLOWLIST_PACKAGES.",
        hint="Bring an allowlisted app to the foreground before performing UI actions.",
        details={
            "current_focus_package": focus_pkg,
            "focused_app_package": app_pkg or "",
        },
    )


def verify_top_bar_guard(y: int, guard_px: int, *, allow_top_bar: bool = False) -> None:
    """Block taps/swipes inside the top-bar heads-up notification zone unless explicitly allowed."""
    if y < guard_px and not allow_top_bar:
        raise McpToolError(
            ErrorCode.FOREGROUND_MISMATCH,
            f"Coordinate y={y} is inside top-bar guard zone (< {guard_px}px).",
            hint="Pass allow_top_bar=True if you intentionally need to interact with the top bar.",
            details={"y": y, "top_bar_guard_px": guard_px},
        )
