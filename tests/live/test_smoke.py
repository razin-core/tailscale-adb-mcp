"""Live device smoke test over Tailscale ADB (excluded from CI via @pytest.mark.live).

Usage:
    TAILSCALE_ADB_ALLOWLIST_PACKAGES="com.example.yourapp" \
    TAILSCALE_ADB_DEVICE_HINT="your-phone-hostname" \
    TAILSCALE_ADB_LIVE_PORT="5555" \
    uv run pytest -m live -v
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.harness.actions import AndroidHarness
from tailscale_adb_mcp.harness.backend import AdbUiAutomatorBackend
from tailscale_adb_mcp.harness.ref_cache import RefCache
from tailscale_adb_mcp.transport.runner import SubprocessAdbRunner
from tailscale_adb_mcp.transport.tailscale import connect_device, disconnect_device


@pytest.mark.live
async def test_live_tailscale_adb_smoke() -> None:
    port_env = os.environ.get("TAILSCALE_ADB_LIVE_PORT")
    if not port_env:
        pytest.skip("Set TAILSCALE_ADB_LIVE_PORT to run live device smoke test.")

    settings = Settings()
    if not settings.allowlist_packages:
        pytest.skip("Set TAILSCALE_ADB_ALLOWLIST_PACKAGES to run live device smoke test.")

    runner = SubprocessAdbRunner(adb_binary=settings.adb_binary)
    cache = RefCache()
    harness = AndroidHarness(runner, AdbUiAutomatorBackend(runner), settings, cache)

    conn = await connect_device(runner, settings, port=int(port_env))
    assert conn.ok is True
    assert conn.connected is True

    try:
        target_pkg = settings.allowlist_packages[0]
        launch_res = await harness.act(action="launch", package=target_pkg)
        assert launch_res.ok is True

        snap = await harness.snapshot(max_nodes=60)
        assert snap.ok is True
        assert len(snap.nodes) <= 60

        logs = await harness.logs(package=target_pkg, max_lines=80)
        assert logs.ok is True
        assert len(logs.lines) <= 80

        shot = await harness.screenshot(max_width=720, quality=75)
        assert shot.ok is True
        assert shot.file_path is not None
        assert shot.width is not None and shot.width <= 720
        assert Path(shot.file_path).is_file()
    finally:
        await disconnect_device(runner, cache)
