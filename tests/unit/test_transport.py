"""Unit tests for TailscaleResolver, connect_device, and disconnect_device."""

from __future__ import annotations

import pytest

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.harness.ref_cache import RefCache
from tailscale_adb_mcp.models import UiNode
from tailscale_adb_mcp.transport.runner import AdbResult
from tailscale_adb_mcp.transport.tailscale import (
    TailscaleResolver,
    connect_device,
    disconnect_device,
)
from tests.conftest import FakeAdbRunner, load_fixture


async def test_tailscale_resolver_finds_ipv4(fake_runner: FakeAdbRunner) -> None:
    fake_runner.on_command(
        lambda argv: argv == ("tailscale", "status", "--json"),
        AdbResult(returncode=0, stdout=load_fixture("tailscale_status.json"), stderr=""),
    )
    resolver = TailscaleResolver(fake_runner)
    ip = await resolver.resolve_ip("test-android-phone")
    assert ip == "100.64.0.42"


async def test_tailscale_resolver_offline_peer_raises_device_offline(
    fake_runner: FakeAdbRunner,
) -> None:
    fake_runner.on_command(
        lambda argv: argv == ("tailscale", "status", "--json"),
        AdbResult(returncode=0, stdout=load_fixture("tailscale_status.json"), stderr=""),
    )
    resolver = TailscaleResolver(fake_runner)
    with pytest.raises(McpToolError) as exc_info:
        await resolver.resolve_ip("offline-tablet")
    assert exc_info.value.error.code == ErrorCode.DEVICE_OFFLINE


async def test_connect_device_resolves_tailscale_and_recovers_offline(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    fake_runner.set_active_serial(None)
    fake_runner.on_command(
        lambda argv: argv == ("tailscale", "status", "--json"),
        AdbResult(returncode=0, stdout=load_fixture("tailscale_status.json"), stderr=""),
    )
    fake_runner.on_run(
        lambda args: args == ("devices",),
        [
            AdbResult(0, "List of devices attached\n100.64.0.42:5555\toffline\n", ""),
            AdbResult(0, "List of devices attached\n100.64.0.42:5555\tdevice\n", ""),
        ],
    )
    fake_runner.on_run(
        lambda args: args == ("connect", "100.64.0.42:5555"),
        AdbResult(0, "connected to 100.64.0.42:5555\n", ""),
    )
    fake_runner.on_run(
        lambda args: args == ("shell", "getprop", "ro.build.version.release"),
        AdbResult(0, "16\n", ""),
    )

    res = await connect_device(fake_runner, default_settings, port=5555)
    assert res.ok is True
    assert res.connected is True
    assert res.serial == "100.64.0.42:5555"
    assert res.android_version == "16"
    assert fake_runner.active_serial == "100.64.0.42:5555"
    assert ("run", ("disconnect", "100.64.0.42:5555")) in fake_runner.calls
    assert all("kill-server" not in args for _, args in fake_runner.calls)


async def test_connect_device_connection_refused_returns_device_offline(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
) -> None:
    fake_runner.on_run(
        lambda args: args == ("devices",),
        AdbResult(0, "List of devices attached\n", ""),
    )
    fake_runner.on_run(
        lambda args: args == ("connect", "100.64.0.42:41234"),
        AdbResult(0, "cannot connect to 100.64.0.42:41234: Connection refused\n", ""),
    )

    with pytest.raises(McpToolError) as exc_info:
        await connect_device(fake_runner, default_settings, port=41234, host="100.64.0.42")
    assert exc_info.value.error.code == ErrorCode.DEVICE_OFFLINE
    assert exc_info.value.error.hint is not None
    assert "android_connect" in exc_info.value.error.hint


async def test_disconnect_device_clears_active_serial_and_ref_cache(
    fake_runner: FakeAdbRunner,
) -> None:
    cache = RefCache()
    cache.store(
        [UiNode(ref="@e1", role="Button", bounds=(0, 200, 100, 300), center=(50, 250))],
        ttl_sec=20.0,
    )
    fake_runner.set_active_serial("100.64.0.42:5555")
    fake_runner.on_run(
        lambda args: args == ("disconnect", "100.64.0.42:5555"),
        AdbResult(0, "disconnected 100.64.0.42:5555\n", ""),
    )
    fake_runner.on_run(
        lambda args: args == ("devices",),
        AdbResult(0, "List of devices attached\n100.64.0.50:5555\tdevice\n", ""),
    )

    res = await disconnect_device(fake_runner, cache)
    assert res.ok is True
    assert res.disconnected == "100.64.0.42:5555"
    assert res.remaining_devices == ["100.64.0.50:5555"]
    assert fake_runner.active_serial is None

    with pytest.raises(McpToolError) as exc_info:
        cache.resolve("@e1")
    assert exc_info.value.error.code == ErrorCode.STALE_REF
