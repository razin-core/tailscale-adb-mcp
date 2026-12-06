"""Unit tests for AndroidHarness: snapshot, act, assert_ui, logs, screenshot."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from PIL import Image

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.harness.actions import AndroidHarness
from tailscale_adb_mcp.harness.backend import AdbUiAutomatorBackend
from tailscale_adb_mcp.harness.ref_cache import RefCache
from tailscale_adb_mcp.transport.runner import AdbResult
from tests.conftest import FakeAdbRunner, load_fixture, make_test_png


def _wire_standard_screen(
    fake_runner: FakeAdbRunner,
    *,
    window_fixture: str = "dumpsys_window_allowed.txt",
) -> None:
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "window", "displays"),
        AdbResult(0, load_fixture(window_fixture), ""),
    )
    fake_runner.on_exec_out(
        lambda args: args == ("uiautomator", "dump", "--compressed", "/dev/tty"),
        load_fixture("uiautomator_sample.xml").encode("utf-8"),
    )


async def test_snapshot_overlay_returns_focus_warning(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    _wire_standard_screen(fake_runner, window_fixture="dumpsys_window_overlay.txt")
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    snap = await harness.snapshot()
    assert snap.ok is True
    assert snap.current_focus_package == "com.android.launcher3"
    assert snap.focused_app_package == "com.example.testapp"
    assert snap.warning is not None
    assert "focus_package != expected_package" in snap.warning


async def test_act_tap_succeeds_and_invalidates_ref_cache(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    _wire_standard_screen(fake_runner)
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    snap = await harness.snapshot()
    assert snap.ok is True
    # @e3 is btn_connect at center (540, 570)
    res = await harness.act(action="tap", ref="@e3")
    assert res.ok is True
    assert ("run", ("shell", "input", "tap", "540", "570")) in fake_runner.calls

    # Reusing the same ref immediately after act must raise STALE_REF.
    with pytest.raises(McpToolError) as exc_info:
        await harness.act(action="tap", ref="@e3")
    assert exc_info.value.error.code == ErrorCode.STALE_REF


async def test_act_top_bar_guard_blocks_unless_allowed(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    _wire_standard_screen(fake_runner)
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    # @e1 is top_banner at bounds [40,20][1040,120] -> cy=70 < 140
    await harness.snapshot()
    with pytest.raises(McpToolError) as exc_info:
        await harness.act(action="tap", ref="@e1")
    assert exc_info.value.error.code == ErrorCode.FOREGROUND_MISMATCH

    # With allow_top_bar=True, tap succeeds.
    res = await harness.act(action="tap", ref="@e1", allow_top_bar=True)
    assert res.ok is True
    assert ("run", ("shell", "input", "tap", "540", "70")) in fake_runner.calls


async def test_act_type_over_ime_and_invalid_text(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    _wire_standard_screen(fake_runner, window_fixture="dumpsys_window_ime.txt")
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.act(action="type", text="hello world")
    assert res.ok is True
    assert ("run", ("shell", "input", "text", "hello%sworld")) in fake_runner.calls

    with pytest.raises(McpToolError) as exc_info:
        await harness.act(action="type", text="bad;cmd")
    assert exc_info.value.error.code == ErrorCode.INVALID_INPUT


async def test_act_permission_dialog_requires_allow_system_dialog(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    _wire_standard_screen(fake_runner, window_fixture="dumpsys_window_permission.txt")
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )
    await harness.snapshot()

    with pytest.raises(McpToolError) as exc_info:
        await harness.act(action="tap", ref="@e3", allow_system_dialog=False)
    assert exc_info.value.error.code == ErrorCode.FOREGROUND_MISMATCH

    res = await harness.act(action="tap", ref="@e3", allow_system_dialog=True)
    assert res.ok is True


async def test_act_launch_and_force_stop_enforce_denylist_and_allowlist(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    with pytest.raises(McpToolError) as exc_prot:
        await harness.act(action="force_stop", package="com.android.settings")
    assert exc_prot.value.error.code == ErrorCode.PACKAGE_PROTECTED

    with pytest.raises(McpToolError) as exc_not_allowed:
        await harness.act(action="launch", package="com.example.notlisted")
    assert exc_not_allowed.value.error.code == ErrorCode.PACKAGE_NOT_ALLOWED

    ok_res = await harness.act(action="launch", package="com.example.testapp")
    assert ok_res.ok is True


async def test_assert_ui_detects_crash_in_logcat(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d"),
        AdbResult(0, load_fixture("logcat_crash.txt"), ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.assert_ui(text="Ready", package="com.example.testapp", timeout_sec=1.0)
    assert res.ok is False
    assert res.matched is False
    assert res.error is not None
    assert res.error.code == ErrorCode.CRASH_DETECTED
    assert int(res.error.details["trace_lines"]) <= 25


async def test_assert_ui_matches_non_interactive_text(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    _wire_standard_screen(fake_runner)
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d"),
        AdbResult(0, load_fixture("logcat_normal.txt"), ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.assert_ui(text="Ready", resource_id="status_text", timeout_sec=1.0)
    assert res.ok is True
    assert res.matched is True
    assert res.matched_ref is not None


async def test_logs_running_process_and_caps(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    long_line = "12-06 12:00:00.000 4321 4321 W TestApp : " + ("A" * 300)
    many_lines = "\n".join(f"{long_line} #{i}" for i in range(120))
    fake_runner.on_run(
        lambda args: args == ("shell", "pidof", "-s", "com.example.testapp"),
        AdbResult(0, "4321\n", ""),
    )
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d") and "--pid=4321" in args,
        AdbResult(0, many_lines, ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.logs(package="com.example.testapp", max_lines=500)
    assert res.ok is True
    assert res.process_running is True
    assert res.pid == 4321
    assert len(res.lines) == 80
    assert res.truncated is True
    assert all(len(line) <= 240 for line in res.lines)


async def test_logs_post_crash_fallback_when_pidof_empty(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    fake_runner.on_run(
        lambda args: args == ("shell", "pidof", "-s", "com.example.testapp"),
        AdbResult(1, "", ""),
    )
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d"),
        AdbResult(0, load_fixture("logcat_crash.txt"), ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.logs(package="com.example.testapp", max_lines=80)
    assert res.ok is True
    assert res.process_running is False
    assert res.pid is None
    assert any("FATAL EXCEPTION" in line for line in res.lines)
    assert all("OtherApp" not in line for line in res.lines)


async def test_screenshot_saves_resized_jpeg_without_base64(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    fake_runner.on_exec_out(
        lambda args: args == ("screencap", "-p"),
        make_test_png(1080, 2400),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.screenshot(max_width=1080, quality=80)
    assert res.ok is True
    assert res.file_path is not None
    assert res.width == 720
    assert res.height == 1600
    assert res.original_width == 1080
    assert res.original_height == 2400
    assert res.bytes is not None and res.bytes > 0

    out_path = Path(res.file_path)
    assert out_path.is_file()
    assert out_path.suffix == ".jpg"
    dir_mode = stat.S_IMODE(os.stat(out_path.parent).st_mode)
    file_mode = stat.S_IMODE(os.stat(out_path).st_mode)
    assert dir_mode == 0o700
    assert file_mode == 0o600

    with Image.open(out_path) as saved:
        assert saved.format == "JPEG"
        assert saved.size == (720, 1600)

    # Confirm no base64 field exists on ScreenshotResult.
    assert "base64" not in res.model_dump()


async def test_logs_strips_ansi_and_control_sequences(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    fake_runner.on_run(
        lambda args: args == ("shell", "pidof", "-s", "com.example.testapp"),
        AdbResult(0, "4321\n", ""),
    )
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d") and "--pid=4321" in args,
        AdbResult(0, "12-06 12:00:00 W Tag: \x1b[31mRED\x1b[0m\x07 bell\n", ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.logs(package="com.example.testapp", max_lines=10)
    assert res.ok is True
    assert res.lines == ["12-06 12:00:00 W Tag: RED bell"]


async def test_logs_passes_since_seconds_timestamp_to_logcat(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    fake_runner.on_run(
        lambda args: args == ("shell", "date", "+%s"),
        AdbResult(0, "1700000100\n", ""),
    )
    fake_runner.on_run(
        lambda args: args == ("shell", "pidof", "-s", "com.example.testapp"),
        AdbResult(0, "4321\n", ""),
    )
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d"),
        AdbResult(0, "12-06 12:00:00 W Tag: ok\n", ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.logs(package="com.example.testapp", since_seconds=60)
    assert res.ok is True
    logcat_calls = [
        c[1] for c in fake_runner.calls if c[0] == "run" and c[1][:2] == ("shell", "logcat")
    ]
    assert len(logcat_calls) == 1
    assert "-T" in logcat_calls[0]
    assert "1700000040.000" in logcat_calls[0]


async def test_swipe_rejects_negative_coords_and_top_bar_y2(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    _wire_standard_screen(fake_runner)
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    with pytest.raises(McpToolError) as exc_neg:
        await harness.act(action="swipe", swipe_coords=(-10, 500, 500, 500))
    assert exc_neg.value.error.code == ErrorCode.INVALID_INPUT

    with pytest.raises(McpToolError) as exc_top_y2:
        await harness.act(action="swipe", swipe_coords=(500, 800, 500, 50))
    assert exc_top_y2.value.error.code == ErrorCode.FOREGROUND_MISMATCH


async def test_type_with_ref_sleeps_between_tap_and_input(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    _wire_standard_screen(fake_runner)
    sleeps: list[float] = []

    async def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    harness = AndroidHarness(
        fake_runner,
        AdbUiAutomatorBackend(fake_runner),
        default_settings,
        RefCache(),
        sleep_fn=_fake_sleep,
    )
    snap = await harness.snapshot()
    editable = next(n for n in snap.nodes if n.editable)
    res = await harness.act(action="type", ref=editable.ref, text="hello")
    assert res.ok is True
    assert sleeps == [0.2]


async def test_assert_ui_passes_since_timestamp_to_logcat(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    _wire_standard_screen(fake_runner)
    fake_runner.on_run(
        lambda args: args == ("shell", "date", "+%s"),
        AdbResult(0, "1700000100\n", ""),
    )
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d"),
        AdbResult(0, load_fixture("logcat_normal.txt"), ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.assert_ui(text="Ready", package="com.example.testapp", timeout_sec=1.0)
    assert res.ok is True
    assert res.matched is True
    logcat_calls = [
        c[1] for c in fake_runner.calls if c[0] == "run" and c[1][:2] == ("shell", "logcat")
    ]
    assert len(logcat_calls) >= 1
    assert "-T" in logcat_calls[0]
    assert "1700000100.000" in logcat_calls[0]


async def test_assert_ui_ignores_foreign_package_crash_when_package_set(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    _wire_standard_screen(fake_runner)
    foreign_crash = (
        "12-06 12:01:11.123  9999  9999 E AndroidRuntime: FATAL EXCEPTION: main\n"
        "12-06 12:01:11.124  9999  9999 E AndroidRuntime: Process: com.other.unrelated, PID: 9999\n"
        "12-06 12:01:11.125  9999  9999 E AndroidRuntime: java.lang.RuntimeException: boom\n"
    )
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d"),
        AdbResult(0, foreign_crash, ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.assert_ui(text="Ready", package="com.example.testapp", timeout_sec=1.0)
    assert res.ok is True
    assert res.matched is True
    assert res.error is None


async def test_act_tap_raises_stale_ref_when_focus_switches_between_allowed_apps(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    gcam_window = (
        "WINDOW MANAGER DISPLAY CONTENTS (dumpsys window displays)\n"
        "  Display: mDisplayId=0 (organized)\n"
        "    mCurrentFocus=Window{1234abcd u0 com.example.gcam/com.example.gcam.MainActivity}\n"
        "    mFocusedApp=ActivityRecord{5678ef01 u0 com.example.gcam/.MainActivity t9}\n"
    )
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "window", "displays"),
        [
            AdbResult(0, load_fixture("dumpsys_window_allowed.txt"), ""),
            AdbResult(0, gcam_window, ""),
        ],
    )
    fake_runner.on_exec_out(
        lambda args: args == ("uiautomator", "dump", "--compressed", "/dev/tty"),
        load_fixture("uiautomator_sample.xml").encode("utf-8"),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    await harness.snapshot()
    with pytest.raises(McpToolError) as exc_info:
        await harness.act(action="tap", ref="@e3")
    assert exc_info.value.error.code == ErrorCode.STALE_REF
    assert not any(c[1][:3] == ("shell", "input", "tap") for c in fake_runner.calls)


async def test_act_type_with_ref_rechecks_focus_after_tap_and_blocks_foreign(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "window", "displays"),
        [
            AdbResult(0, load_fixture("dumpsys_window_allowed.txt"), ""),
            AdbResult(0, load_fixture("dumpsys_window_allowed.txt"), ""),
            AdbResult(0, load_fixture("dumpsys_window_foreign.txt"), ""),
        ],
    )
    fake_runner.on_exec_out(
        lambda args: args == ("uiautomator", "dump", "--compressed", "/dev/tty"),
        load_fixture("uiautomator_sample.xml").encode("utf-8"),
    )

    async def _no_sleep(_sec: float) -> None:
        return None

    harness = AndroidHarness(
        fake_runner,
        AdbUiAutomatorBackend(fake_runner),
        default_settings,
        RefCache(),
        sleep_fn=_no_sleep,
    )
    snap = await harness.snapshot()
    editable = next(n for n in snap.nodes if n.editable)

    with pytest.raises(McpToolError) as exc_info:
        await harness.act(action="type", ref=editable.ref, text="secret123")
    assert exc_info.value.error.code == ErrorCode.FOREGROUND_MISMATCH
    assert not any(c[1][:3] == ("shell", "input", "text") for c in fake_runner.calls)


async def test_concurrent_snapshot_and_act_do_not_deadlock(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    import asyncio

    _wire_standard_screen(fake_runner)
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )
    snap_res, act_res = await asyncio.wait_for(
        asyncio.gather(harness.snapshot(), harness.act(action="back")),
        timeout=2.0,
    )
    assert snap_res.ok is True
    assert act_res.ok is True


async def test_screenshot_rotates_old_files_keeping_newest_20(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    out_dir = Path(default_settings.screenshot_dir)
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    for idx in range(25):
        old_file = out_dir / f"screen_{1000 + idx}.jpg"
        old_file.write_bytes(b"old")
        os.utime(old_file, ns=(1_000_000_000 + idx, 1_000_000_000 + idx))

    fake_runner.on_exec_out(
        lambda args: args == ("screencap", "-p"),
        make_test_png(320, 480),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.screenshot()
    assert res.ok is True
    assert res.file_path is not None
    remaining = sorted(out_dir.glob("screen_*.jpg"))
    assert len(remaining) == 20
    assert Path(res.file_path) in remaining
    assert (out_dir / "screen_1000.jpg") not in remaining
    assert (out_dir / "screen_1005.jpg") not in remaining


async def test_logs_redacts_bearer_jwt_and_kv_secrets(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6y"
    sample_logs = "\n".join(
        [
            "12-06 12:00:00 W Http: Authorization: Bearer super_secret_token_123==",
            f"12-06 12:00:01 W Auth: jwt={fake_jwt}",
            "12-06 12:00:02 W Cfg: api_key=sk_live_999&password=myPass123&mode=prod",
            "12-06 12:00:03 W App: normal log line without secrets",
        ]
    )
    fake_runner.on_run(
        lambda args: args == ("shell", "pidof", "-s", "com.example.testapp"),
        AdbResult(0, "4321\n", ""),
    )
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d") and "--pid=4321" in args,
        AdbResult(0, sample_logs, ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.logs(package="com.example.testapp", max_lines=10)
    assert res.ok is True
    joined = "\n".join(res.lines)
    assert "super_secret_token_123" not in joined
    assert fake_jwt not in joined
    assert "sk_live_999" not in joined
    assert "myPass123" not in joined
    assert "Bearer [REDACTED]" in joined
    assert "[REDACTED_JWT]" in joined
    assert "api_key=[REDACTED]" in joined
    assert "password=[REDACTED]" in joined
    assert "mode=prod" in joined
    assert "normal log line without secrets" in joined


async def test_assert_ui_crash_excerpt_redacts_secrets(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    crash_log = (
        "12-06 12:00:05 E AndroidRuntime: FATAL EXCEPTION: main\n"
        "12-06 12:00:05 E AndroidRuntime: Process: com.example.testapp, PID: 4321\n"
        "12-06 12:00:05 E AndroidRuntime: RuntimeException: "
        "Authorization: Bearer crash_token_xyz access_token=tok_abc999\n"
    )
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d"),
        AdbResult(0, crash_log, ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.assert_ui(text="Ready", package="com.example.testapp", timeout_sec=1.0)
    assert res.ok is False
    assert res.error is not None
    assert res.error.code == ErrorCode.CRASH_DETECTED
    excerpt = str(res.error.details["trace_excerpt"])
    assert "crash_token_xyz" not in excerpt
    assert "tok_abc999" not in excerpt
    assert "Bearer [REDACTED]" in excerpt
    assert "access_token=[REDACTED]" in excerpt


async def test_logs_redacts_json_camelcase_and_basic_auth(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    sample_logs = "\n".join(
        [
            '12-06 12:00:00 W Auth: {"password": "my_secret_value"}',
            '12-06 12:00:01 W Auth: {"credentials": {"password": "nested_secret"}}',
            '12-06 12:00:02 W Auth: {"access_token": "abc123", "apiKey": "key_xyz"}',
            "12-06 12:00:03 W Http: Authorization: Basic dXNlcjpwYXNz",
            "12-06 12:00:04 W OAuth: client_secret=xyz123&ok=1 refreshToken=tok_999",
        ]
    )
    fake_runner.on_run(
        lambda args: args == ("shell", "pidof", "-s", "com.example.testapp"),
        AdbResult(0, "4321\n", ""),
    )
    fake_runner.on_run(
        lambda args: args[:3] == ("shell", "logcat", "-d") and "--pid=4321" in args,
        AdbResult(0, sample_logs, ""),
    )
    harness = AndroidHarness(
        fake_runner, AdbUiAutomatorBackend(fake_runner), default_settings, RefCache()
    )

    res = await harness.logs(package="com.example.testapp", max_lines=10)
    assert res.ok is True
    joined = "\n".join(res.lines)
    leaked_values = (
        "my_secret_value",
        "nested_secret",
        "abc123",
        "key_xyz",
        "dXNlcjpwYXNz",
        "xyz123",
        "tok_999",
    )
    for leaked in leaked_values:
        assert leaked not in joined
    assert '{"password": "[REDACTED]"}' in joined
    assert '{"credentials": {"password": "[REDACTED]"}}' in joined
    assert '"access_token": "[REDACTED]"' in joined
    assert '"apiKey": "[REDACTED]"' in joined
    assert "Basic [REDACTED]" in joined
    assert "client_secret=[REDACTED]&ok=1" in joined
    assert "refreshToken=[REDACTED]" in joined
