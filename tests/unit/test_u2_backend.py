"""Unit tests for Phase 3 UiAutomator2Backend and create_ui_backend factory."""

from __future__ import annotations

import builtins
import time
from typing import Any

import pytest

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.harness.actions import AndroidHarness
from tailscale_adb_mcp.harness.backend import (
    AdbUiAutomatorBackend,
    UiBackend,
    create_ui_backend,
)
from tailscale_adb_mcp.harness.ref_cache import RefCache
from tailscale_adb_mcp.harness.u2_backend import UiAutomator2Backend
from tailscale_adb_mcp.transport.runner import AdbResult
from tailscale_adb_mcp.transport.tailscale import disconnect_device
from tests.conftest import FakeAdbRunner, load_fixture, make_test_png

_GCAM_FOCUS_DUMP = """WINDOW MANAGER DISPLAY CONTENTS (dumpsys window displays)
  Display: mDisplayId=0 (organized)
    mCurrentFocus=Window{1234abcd u0 com.example.gcam/com.example.gcam.CameraActivity}
    mFocusedApp=ActivityRecord{5678ef01 u0 com.example.gcam/.CameraActivity t9}
"""


class FakeU2Device:
    """Offline stand-in for `uiautomator2.Device`."""

    def __init__(
        self,
        serial: str,
        *,
        xml: str = "",
        screenshot_bytes: bytes | None = None,
        dump_side_effect: Exception | None = None,
        dump_delay_sec: float = 0.0,
        click_side_effect: Exception | None = None,
    ) -> None:
        self.serial = serial
        self.xml = xml
        self.screenshot_bytes = screenshot_bytes
        self.dump_side_effect = dump_side_effect
        self.dump_delay_sec = dump_delay_sec
        self.click_side_effect = click_side_effect
        self.actions: list[tuple[Any, ...]] = []

    def dump_hierarchy(self) -> str:
        self.actions.append(("dump_hierarchy",))
        if self.dump_delay_sec > 0:
            time.sleep(self.dump_delay_sec)
        if self.dump_side_effect is not None:
            raise self.dump_side_effect
        return self.xml

    def click(self, x: int, y: int) -> None:
        self.actions.append(("click", x, y))
        if self.click_side_effect is not None:
            raise self.click_side_effect

    def send_keys(self, text: str) -> None:
        self.actions.append(("send_keys", text))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: float = 0.3) -> None:
        self.actions.append(("swipe", x1, y1, x2, y2, duration))

    def press(self, key: str) -> None:
        self.actions.append(("press", key))

    def app_start(self, package: str) -> None:
        self.actions.append(("app_start", package))

    def app_stop(self, package: str) -> None:
        self.actions.append(("app_stop", package))

    def screenshot(self, format: str = "raw") -> bytes:
        self.actions.append(("screenshot", format))
        return self.screenshot_bytes if self.screenshot_bytes is not None else make_test_png()


def test_u2_backend_conforms_to_ui_backend_protocol(fake_runner: FakeAdbRunner) -> None:
    backend = UiAutomator2Backend(fake_runner, connect_fn=lambda s: FakeU2Device(s))
    assert isinstance(backend, UiBackend)


def test_create_ui_backend_selects_configured_backend(
    fake_runner: FakeAdbRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adb_cfg = Settings()
    assert adb_cfg.ui_backend == "adb"
    assert isinstance(create_ui_backend(adb_cfg, fake_runner), AdbUiAutomatorBackend)

    monkeypatch.setenv("TAILSCALE_ADB_UI_BACKEND", "uiautomator2")
    u2_cfg = Settings()
    assert u2_cfg.ui_backend == "uiautomator2"
    backend = create_ui_backend(u2_cfg, fake_runner, u2_connect_fn=lambda s: FakeU2Device(s))
    assert isinstance(backend, UiAutomator2Backend)


async def test_u2_backend_full_harness_workflow_gcam_viewfinder(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    gcam_xml = load_fixture("uiautomator_gcam_viewfinder.xml")
    fake_dev = FakeU2Device("100.64.0.42:5555", xml=gcam_xml)
    connected_serials: list[str] = []

    def _connect(serial: str) -> FakeU2Device:
        connected_serials.append(serial)
        return fake_dev

    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "window", "displays"),
        AdbResult(0, _GCAM_FOCUS_DUMP, ""),
    )
    fake_runner.on_run(
        lambda args: len(args) >= 2 and args[0] == "shell" and args[1] == "logcat",
        AdbResult(0, load_fixture("logcat_normal.txt"), ""),
    )

    backend = UiAutomator2Backend(fake_runner, connect_fn=_connect)
    harness = AndroidHarness(fake_runner, backend, default_settings, RefCache())

    # 1. Snapshot live GCam viewfinder
    snap = await harness.snapshot()
    assert snap.ok is True
    assert snap.current_focus_package == "com.example.gcam"
    assert snap.screen_size == (1080, 2400)
    assert len(snap.nodes) == 3  # toggle_hdr, config_input, shutter_button
    shutter = next(n for n in snap.nodes if n.content_desc == "Take photo")
    assert shutter.center == (540, 2020)

    # 2. Tap shutter button
    tap_res = await harness.act(action="tap", ref=shutter.ref)
    assert tap_res.ok is True
    assert ("click", 540, 2020) in fake_dev.actions

    # 3. Type into config field (uses direct ADB input text to preserve user's Gboard)
    snap2 = await harness.snapshot()
    cfg_input = next(n for n in snap2.nodes if n.editable)
    type_res = await harness.act(action="type", ref=cfg_input.ref, text="Night Mode v2")
    assert type_res.ok is True
    assert ("run", ("shell", "input", "text", "Night%sMode%sv2")) in fake_runner.calls
    assert not any(a[0] == "send_keys" for a in fake_dev.actions)

    # 4. Swipe, back, launch, force_stop
    swipe_res = await harness.act(action="swipe", swipe_coords=(200, 1200, 800, 1200))
    assert swipe_res.ok is True
    assert ("swipe", 200, 1200, 800, 1200, 0.3) in fake_dev.actions

    back_res = await harness.act(action="back")
    assert back_res.ok is True
    assert ("press", "back") in fake_dev.actions

    launch_res = await harness.act(action="launch", package="com.example.gcam")
    assert launch_res.ok is True
    assert ("app_start", "com.example.gcam") in fake_dev.actions

    stop_res = await harness.act(action="force_stop", package="com.example.gcam")
    assert stop_res.ok is True
    assert ("app_stop", "com.example.gcam") in fake_dev.actions

    # 5. Assert non-interactive status text ("Saved") via u2 hierarchy dump
    assert_res = await harness.assert_ui(text="Saved", package="com.example.gcam", timeout_sec=1.0)
    assert assert_res.ok is True
    assert assert_res.matched is True

    # 6. Screenshot via u2 backend
    shot = await harness.screenshot(max_width=640, quality=75)
    assert shot.ok is True
    assert shot.width == 640
    assert ("screenshot", "raw") in fake_dev.actions

    # Handle was reused across all calls on the same serial.
    assert connected_serials == ["100.64.0.42:5555"]


async def test_u2_backend_overlay_snapshot_warns_and_safety_blocks_blind_tap(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    overlay_xml = load_fixture("uiautomator_overlay.xml")
    fake_dev = FakeU2Device("100.64.0.42:5555", xml=overlay_xml)

    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "window", "displays"),
        AdbResult(0, load_fixture("dumpsys_window_overlay.txt"), ""),
    )

    backend = UiAutomator2Backend(fake_runner, connect_fn=lambda _: fake_dev)
    harness = AndroidHarness(fake_runner, backend, default_settings, RefCache())

    snap = await harness.snapshot()
    assert snap.ok is True
    assert snap.warning is not None
    assert "focus_package != expected_package" in snap.warning
    assert len(snap.nodes) == 1
    assert snap.nodes[0].text == "ANC: Adaptive"

    # Safety Layer still blocks blind tap when launcher holds mCurrentFocus.
    with pytest.raises(McpToolError) as exc_info:
        await harness.act(action="tap", ref=snap.nodes[0].ref)
    assert exc_info.value.error.code == ErrorCode.FOREGROUND_MISMATCH
    assert ("click", 540, 580) not in fake_dev.actions


async def test_u2_backend_missing_dependency_raises_clean_install_hint(
    fake_runner: FakeAdbRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_import = builtins.__import__

    def _missing_u2(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "uiautomator2":
            raise ModuleNotFoundError("No module named 'uiautomator2'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _missing_u2)
    backend = UiAutomator2Backend(fake_runner)

    with pytest.raises(McpToolError) as exc_info:
        await backend.dump_hierarchy()

    assert exc_info.value.error.code == ErrorCode.ADB_COMMAND_FAILED
    assert exc_info.value.error.hint is not None
    assert "uv sync --extra u2" in exc_info.value.error.hint


async def test_u2_backend_no_active_serial_raises_device_offline() -> None:
    runner = FakeAdbRunner(serial=None)
    backend = UiAutomator2Backend(runner, connect_fn=lambda s: FakeU2Device(s))

    with pytest.raises(McpToolError) as exc_info:
        await backend.dump_hierarchy()
    assert exc_info.value.error.code == ErrorCode.DEVICE_OFFLINE


async def test_u2_backend_dump_timeout_raises_ui_dump_timeout_and_resets_handle(
    fake_runner: FakeAdbRunner,
) -> None:
    calls = 0
    sample_xml = load_fixture("uiautomator_gcam_viewfinder.xml")

    def _connect(serial: str) -> FakeU2Device:
        nonlocal calls
        calls += 1
        if calls == 1:
            return FakeU2Device(serial, dump_delay_sec=0.35)
        return FakeU2Device(serial, xml=sample_xml)

    backend = UiAutomator2Backend(fake_runner, connect_fn=_connect, dump_timeout_sec=0.1)

    with pytest.raises(McpToolError) as exc_info:
        await backend.dump_hierarchy()
    assert exc_info.value.error.code == ErrorCode.UI_DUMP_TIMEOUT

    # Next dump reconnects cleanly because timeout dropped the wedged handle.
    xml = await backend.dump_hierarchy()
    assert xml.endswith("</hierarchy>")
    assert calls == 2


async def test_u2_backend_offline_error_maps_to_device_offline_and_resets(
    fake_runner: FakeAdbRunner,
) -> None:
    calls = 0

    def _connect(serial: str) -> FakeU2Device:
        nonlocal calls
        calls += 1
        return FakeU2Device(
            serial,
            click_side_effect=ConnectionResetError("device offline: connection reset by peer"),
        )

    backend = UiAutomator2Backend(fake_runner, connect_fn=_connect)
    with pytest.raises(McpToolError) as exc_info:
        await backend.tap(500, 500)
    assert exc_info.value.error.code == ErrorCode.DEVICE_OFFLINE

    # Second call attempts fresh connect because cached handle was dropped.
    with pytest.raises(McpToolError):
        await backend.tap(500, 500)
    assert calls == 2


async def test_u2_backend_resets_handle_on_serial_switch_and_disconnect(
    fake_runner: FakeAdbRunner,
) -> None:
    connected_serials: list[str] = []
    sample_xml = load_fixture("uiautomator_gcam_viewfinder.xml")

    def _connect(serial: str) -> FakeU2Device:
        connected_serials.append(serial)
        return FakeU2Device(serial, xml=sample_xml)

    backend = UiAutomator2Backend(fake_runner, connect_fn=_connect)
    await backend.dump_hierarchy()
    assert connected_serials == ["100.64.0.42:5555"]

    # Switching active serial drops old handle and connects to the new serial.
    fake_runner.set_active_serial("100.64.0.99:41234")
    await backend.dump_hierarchy()
    assert connected_serials == ["100.64.0.42:5555", "100.64.0.99:41234"]

    # Disconnecting via disconnect_device(..., on_disconnect=backend.reset) drops handle.
    fake_runner.on_run(
        lambda args: args == ("devices",),
        AdbResult(0, "List of devices attached\n\n", ""),
    )
    res = await disconnect_device(fake_runner, RefCache(), on_disconnect=backend.reset)
    assert res.ok is True
    assert fake_runner.active_serial is None

    # After reconnecting to the same serial, a fresh handle is created.
    fake_runner.set_active_serial("100.64.0.99:41234")
    await backend.dump_hierarchy()
    assert connected_serials == [
        "100.64.0.42:5555",
        "100.64.0.99:41234",
        "100.64.0.99:41234",
    ]


async def test_u2_backend_runs_in_dedicated_bounded_executor(
    fake_runner: FakeAdbRunner,
) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    observed_threads: list[str] = []
    sample_xml = load_fixture("uiautomator_gcam_viewfinder.xml")

    class _ThreadRecordingDevice(FakeU2Device):
        def dump_hierarchy(self) -> str:
            observed_threads.append(threading.current_thread().name)
            return super().dump_hierarchy()

    backend = UiAutomator2Backend(
        fake_runner,
        connect_fn=lambda s: _ThreadRecordingDevice(s, xml=sample_xml),
    )
    assert isinstance(backend._executor, ThreadPoolExecutor)
    assert backend._executor._max_workers == 2

    await backend.dump_hierarchy()
    assert len(observed_threads) == 1
    assert observed_threads[0].startswith("u2-worker")
