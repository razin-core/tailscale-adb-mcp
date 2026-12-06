"""Unit tests for FastMCP server tool registration and error wrapping."""

from __future__ import annotations

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.server import create_server
from tests.conftest import FakeAdbRunner


async def test_server_registers_all_phase1_and_phase2_tools(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    server = create_server(settings=default_settings, runner=fake_runner)
    tools = await server.list_tools()
    names = {tool.name for tool in tools}
    assert names == {
        "android_connect",
        "android_disconnect",
        "android_snapshot",
        "android_act",
        "android_assert",
        "android_logs",
        "android_screenshot",
        "android_install",
        "android_push",
        "android_doctor_battery",
        "android_doctor_radio",
        "android_doctor_system",
    }


async def test_server_tool_wraps_safety_error_cleanly(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    server = create_server(settings=default_settings, runner=fake_runner)
    result = await server.call_tool(
        "android_act",
        {"action": "force_stop", "package": "com.android.settings"},
    )
    # FastMCP returns (content_blocks, structured_dict) or content blocks depending on version.
    text = str(result)
    assert "PACKAGE_PROTECTED" in text


async def test_server_doctor_tool_wraps_offline_error_cleanly(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    from tailscale_adb_mcp.transport.runner import AdbResult

    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "battery"),
        AdbResult(returncode=1, stdout="", stderr="error: device offline"),
    )
    server = create_server(settings=default_settings, runner=fake_runner)
    result = await server.call_tool("android_doctor_battery", {})
    text = str(result)
    assert "DEVICE_OFFLINE" in text


async def test_server_with_u2_backend_keeps_exact_tool_set_and_resets_on_disconnect(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    from tailscale_adb_mcp.harness.u2_backend import UiAutomator2Backend
    from tailscale_adb_mcp.transport.runner import AdbResult
    from tests.unit.test_u2_backend import FakeU2Device

    u2_settings = default_settings.model_copy(update={"ui_backend": "uiautomator2"})
    connect_calls: list[str] = []

    def _connect(serial: str) -> FakeU2Device:
        connect_calls.append(serial)
        return FakeU2Device(serial, xml="<hierarchy><node bounds='[0,0][100,100]' /></hierarchy>")

    u2_backend = UiAutomator2Backend(fake_runner, connect_fn=_connect)
    server = create_server(settings=u2_settings, runner=fake_runner, backend=u2_backend)

    # Exact same 12 MCP tools (zero schema changes in Phase 3).
    tools = await server.list_tools()
    assert len(tools) == 12

    # Warm cached handle, then disconnect via MCP tool.
    await u2_backend.dump_hierarchy()
    assert connect_calls == ["100.64.0.42:5555"]

    fake_runner.on_run(
        lambda args: args == ("devices",),
        AdbResult(0, "List of devices attached\n\n", ""),
    )
    disc_result = await server.call_tool("android_disconnect", {})
    assert "100.64.0.42:5555" in str(disc_result)

    # Re-assign serial and verify handle was reset by android_disconnect.
    fake_runner.set_active_serial("100.64.0.42:5555")
    await u2_backend.dump_hierarchy()
    assert connect_calls == ["100.64.0.42:5555", "100.64.0.42:5555"]
