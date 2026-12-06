"""Unit tests for FastMCP server tool registration and error wrapping."""

from __future__ import annotations

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.server import create_server
from tests.conftest import FakeAdbRunner


async def test_server_registers_all_phase1_tools(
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
