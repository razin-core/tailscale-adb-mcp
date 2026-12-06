"""Unit tests for foreground window parsing and FOREGROUND_MISMATCH / top-bar guards."""

from __future__ import annotations

import pytest

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.safety.foreground import (
    get_foreground_state,
    parse_dumpsys_window,
    verify_foreground_for_action,
    verify_top_bar_guard,
)
from tailscale_adb_mcp.transport.runner import AdbResult
from tests.conftest import FakeAdbRunner, load_fixture


def test_parse_allowed_window() -> None:
    state = parse_dumpsys_window(load_fixture("dumpsys_window_allowed.txt"))
    assert state.current_focus_package == "com.example.testapp"
    assert state.focused_app_package == "com.example.testapp"
    assert state.is_ime_window is False
    assert state.has_overlay_window is False


def test_parse_overlay_window() -> None:
    state = parse_dumpsys_window(load_fixture("dumpsys_window_overlay.txt"))
    assert state.current_focus_package == "com.android.launcher3"
    assert state.focused_app_package == "com.example.testapp"
    assert state.has_overlay_window is True


def test_foreign_focus_blocked() -> None:
    state = parse_dumpsys_window(load_fixture("dumpsys_window_foreign.txt"))
    with pytest.raises(McpToolError) as exc_info:
        verify_foreground_for_action(state, ("com.example.testapp",), action="tap")
    assert exc_info.value.error.code == ErrorCode.FOREGROUND_MISMATCH


def test_permission_dialog_requires_flag_and_allowlisted_backing_app() -> None:
    state = parse_dumpsys_window(load_fixture("dumpsys_window_permission.txt"))

    with pytest.raises(McpToolError) as exc_info:
        verify_foreground_for_action(
            state,
            ("com.example.testapp",),
            action="tap",
            allow_system_dialog=False,
        )
    assert exc_info.value.error.code == ErrorCode.FOREGROUND_MISMATCH

    # Allowed when allow_system_dialog=True and focused_app is in allowlist.
    verify_foreground_for_action(
        state,
        ("com.example.testapp",),
        action="tap",
        allow_system_dialog=True,
    )

    # Blocked if backing app is not in allowlist even with allow_system_dialog=True.
    with pytest.raises(McpToolError) as exc_info2:
        verify_foreground_for_action(
            state,
            ("com.example.other",),
            action="tap",
            allow_system_dialog=True,
        )
    assert exc_info2.value.error.code == ErrorCode.FOREGROUND_MISMATCH


def test_ime_window_allowed_only_for_type_over_allowlisted_app() -> None:
    state = parse_dumpsys_window(load_fixture("dumpsys_window_ime.txt"))
    assert state.is_ime_window is True

    # Allowed for type over allowlisted app.
    verify_foreground_for_action(state, ("com.example.testapp",), action="type")

    # Blocked for tap even when app is allowlisted.
    with pytest.raises(McpToolError) as exc_info:
        verify_foreground_for_action(state, ("com.example.testapp",), action="tap")
    assert exc_info.value.error.code == ErrorCode.FOREGROUND_MISMATCH


def test_top_bar_guard_blocks_and_allows_override() -> None:
    with pytest.raises(McpToolError) as exc_info:
        verify_top_bar_guard(70, 140, allow_top_bar=False)
    assert exc_info.value.error.code == ErrorCode.FOREGROUND_MISMATCH

    verify_top_bar_guard(70, 140, allow_top_bar=True)
    verify_top_bar_guard(140, 140, allow_top_bar=False)


async def test_get_foreground_state_falls_back_to_window_windows(
    fake_runner: FakeAdbRunner,
) -> None:
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "window", "displays"),
        AdbResult(returncode=0, stdout="Display: mDisplayId=0\n", stderr=""),
    )
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "window", "windows"),
        AdbResult(returncode=0, stdout=load_fixture("dumpsys_window_allowed.txt"), stderr=""),
    )

    state = await get_foreground_state(fake_runner)
    assert state.current_focus_package == "com.example.testapp"
    assert ("run", ("shell", "dumpsys", "window", "windows")) in fake_runner.calls


def test_parse_dumpsys_window_multi_display_prefers_display_zero() -> None:
    multi_display = (
        "Display #2 (virtual):\n"
        "  mCurrentFocus=Window{999 u0 com.example.virtualapp/com.example.virtualapp.Main}\n"
        "  mFocusedApp=ActivityRecord{888 u0 com.example.virtualapp/.Main t99}\n"
        "Display #0 (default):\n"
        "  mCurrentFocus=Window{111 u0 com.example.testapp/com.example.testapp.MainActivity}\n"
        "  mFocusedApp=ActivityRecord{222 u0 com.example.testapp/.MainActivity t1}\n"
        "Display #3 (secondary):\n"
        "  mCurrentFocus=Window{333 u0 com.motorola.systemui.desk/.DeskActivity}\n"
    )
    state = parse_dumpsys_window(multi_display)
    assert state.current_focus_package == "com.example.testapp"
    assert state.focused_app_package == "com.example.testapp"
