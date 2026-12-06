"""Unit tests for android_install and android_push safety enforcement."""

from __future__ import annotations

from pathlib import Path

import pytest

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.harness.files import install_apk, push_file
from tailscale_adb_mcp.harness.ref_cache import RefCache
from tailscale_adb_mcp.transport.runner import AdbResult
from tests.conftest import FakeAdbRunner, build_synthetic_apk


async def test_install_apk_allowed_succeeds(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
    tmp_path: Path,
) -> None:
    apk = build_synthetic_apk(tmp_path / "allowed.apk", "com.example.testapp")
    fake_runner.on_run(
        lambda args: args[:2] == ("install", "-r"),
        AdbResult(0, "Performing Streamed Install\nSuccess\n", ""),
    )

    res = await install_apk(
        fake_runner,
        default_settings,
        RefCache(),
        apk_path=str(apk),
        grant_permissions=True,
    )
    assert res.ok is True
    assert res.package_name == "com.example.testapp"
    assert ("run", ("install", "-r", "-g", str(apk))) in fake_runner.calls


async def test_install_apk_denylisted_raises_package_protected(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
    tmp_path: Path,
) -> None:
    apk = build_synthetic_apk(tmp_path / "protected.apk", "com.android.systemui")
    with pytest.raises(McpToolError) as exc_info:
        await install_apk(fake_runner, default_settings, RefCache(), apk_path=str(apk))
    assert exc_info.value.error.code == ErrorCode.PACKAGE_PROTECTED
    assert fake_runner.calls == []


async def test_install_apk_non_allowlisted_raises_package_not_allowed(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
    tmp_path: Path,
) -> None:
    apk = build_synthetic_apk(tmp_path / "unknown.apk", "com.example.unlisted")
    with pytest.raises(McpToolError) as exc_info:
        await install_apk(fake_runner, default_settings, RefCache(), apk_path=str(apk))
    assert exc_info.value.error.code == ErrorCode.PACKAGE_NOT_ALLOWED
    assert fake_runner.calls == []


async def test_push_file_allowed_succeeds(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
    tmp_path: Path,
) -> None:
    cfg_file = tmp_path / "gcam.xml"
    cfg_file.write_text("<map/>", encoding="utf-8")
    fake_runner.on_run(
        lambda args: args[0] == "push",
        AdbResult(0, "1 file pushed\n", ""),
    )

    res = await push_file(
        fake_runner,
        default_settings,
        local_path=str(cfg_file),
        remote_path="/sdcard/Download/GCam/gcam.xml",
    )
    assert res.ok is True
    assert res.remote_path == "/sdcard/Download/GCam/gcam.xml"
    assert res.bytes_transferred == 6


async def test_push_file_traversal_blocked(
    fake_runner: FakeAdbRunner,
    default_settings: Settings,
    tmp_path: Path,
) -> None:
    cfg_file = tmp_path / "gcam.xml"
    cfg_file.write_text("<map/>", encoding="utf-8")

    with pytest.raises(McpToolError) as exc_info:
        await push_file(
            fake_runner,
            default_settings,
            local_path=str(cfg_file),
            remote_path="/sdcard/Download/GCam/../evil.xml",
        )
    assert exc_info.value.error.code == ErrorCode.PATH_NOT_ALLOWED
    assert fake_runner.calls == []
