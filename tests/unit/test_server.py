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
