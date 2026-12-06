"""Unit tests for Settings configuration and Safety Layer policy checks."""

from __future__ import annotations

import pytest

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.safety.policy import (
    DENYLIST_PACKAGES,
    check_package_allowed,
    validate_and_escape_input_text,
    validate_package_name,
    validate_push_path,
)


def test_settings_env_csv_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAILSCALE_ADB_ALLOWLIST_PACKAGES", "com.example.one, com.example.two ")
    monkeypatch.setenv(
        "TAILSCALE_ADB_ALLOWLIST_PUSH_DIRS",
        "/sdcard/Download/GCam,/sdcard/GCam/Configs",
    )
    monkeypatch.setenv("TAILSCALE_ADB_DEVICE_HINT", "test-android-phone")
    monkeypatch.setenv("TAILSCALE_ADB_SNAPSHOT_TTL_SEC", "15")
    monkeypatch.setenv("TAILSCALE_ADB_TOP_BAR_GUARD_PX", "160")

    cfg = Settings()
    assert cfg.allowlist_packages == ("com.example.one", "com.example.two")
    assert cfg.allowlist_push_dirs == ("/sdcard/Download/GCam", "/sdcard/GCam/Configs")
    assert cfg.device_hint == "test-android-phone"
    assert cfg.snapshot_ttl_sec == 15.0
    assert cfg.top_bar_guard_px == 160


def test_settings_defaults_are_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAILSCALE_ADB_ALLOWLIST_PACKAGES", raising=False)
    monkeypatch.delenv("TAILSCALE_ADB_ALLOWLIST_PUSH_DIRS", raising=False)
    monkeypatch.delenv("TAILSCALE_ADB_DEVICE_HINT", raising=False)

    cfg = Settings()
    assert cfg.allowlist_packages == ()
    assert cfg.allowlist_push_dirs == ()
    assert cfg.device_hint is None
    assert cfg.snapshot_ttl_sec == 20.0
    assert cfg.top_bar_guard_px == 140


@pytest.mark.parametrize("pkg", sorted(DENYLIST_PACKAGES))
def test_denylist_always_blocks_even_if_in_allowlist(pkg: str) -> None:
    with pytest.raises(McpToolError) as exc_info:
        check_package_allowed(pkg, allowlist=(pkg,))
    assert exc_info.value.error.code == ErrorCode.PACKAGE_PROTECTED


@pytest.mark.parametrize(
    "pkg",
    [
        "com.android.packageinstaller",
        "com.google.android.packageinstaller",
        "com.android.keychain",
        "com.android.certinstaller",
    ],
)
def test_critical_installer_and_keychain_packages_are_denylisted(pkg: str) -> None:
    assert pkg in DENYLIST_PACKAGES
    with pytest.raises(McpToolError) as exc_info:
        check_package_allowed(pkg, allowlist=(pkg,))
    assert exc_info.value.error.code == ErrorCode.PACKAGE_PROTECTED


def test_package_not_in_allowlist_blocked() -> None:
    with pytest.raises(McpToolError) as exc_info:
        check_package_allowed("com.example.unknown", allowlist=("com.example.testapp",))
    assert exc_info.value.error.code == ErrorCode.PACKAGE_NOT_ALLOWED


def test_empty_allowlist_blocks_valid_package() -> None:
    with pytest.raises(McpToolError) as exc_info:
        check_package_allowed("com.example.testapp", allowlist=())
    assert exc_info.value.error.code == ErrorCode.PACKAGE_NOT_ALLOWED


@pytest.mark.parametrize(
    "bad_pkg",
    [
        "",
        "singleword",
        "123.invalid.start",
        "com.example.app;rm -rf /",
        "com.example..double",
        "com.example.app\nid",
    ],
)
def test_invalid_package_name_rejected(bad_pkg: str) -> None:
    with pytest.raises(McpToolError) as exc_info:
        validate_package_name(bad_pkg)
    assert exc_info.value.error.code == ErrorCode.INVALID_INPUT


def test_push_path_allowed() -> None:
    norm = validate_push_path(
        "/sdcard/Download/GCam/custom_config.xml",
        ("/sdcard/Download/GCam", "/sdcard/GCam/Configs"),
    )
    assert norm == "/sdcard/Download/GCam/custom_config.xml"


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "relative/path.xml",
        "/sdcard/Download/GCam/../secret.xml",
        "/sdcard/Download/GCam/sub/../../etc/hosts",
        "/sdcard/Download/GCam/file\x00.xml",
        "/sdcard/Download/GCam/file;id.xml",
        "/sdcard/Download/GCam/$(whoami).xml",
        "/sdcard/OtherDir/file.xml",
        "/sdcard/Download/GCam",
        "/sdcard/Download/GCamEvil/file.xml",
    ],
)
def test_push_path_blocked(bad_path: str) -> None:
    with pytest.raises(McpToolError) as exc_info:
        validate_push_path(bad_path, ("/sdcard/Download/GCam", "/sdcard/GCam/Configs"))
    assert exc_info.value.error.code == ErrorCode.PATH_NOT_ALLOWED


def test_push_path_blocked_when_allowlist_empty() -> None:
    with pytest.raises(McpToolError) as exc_info:
        validate_push_path("/sdcard/Download/GCam/cfg.xml", ())
    assert exc_info.value.error.code == ErrorCode.PATH_NOT_ALLOWED


def test_input_text_valid_ascii_and_space_escaping() -> None:
    assert validate_and_escape_input_text("hello world 123") == "hello%sworld%s123"
    sample = "user@example.com:8080/a-b_c"
    assert validate_and_escape_input_text(sample) == sample


@pytest.mark.parametrize(
    "bad_text",
    [
        "",
        "привіт",
        "hello; rm -rf /",
        "hello $(id)",
        "hello `id`",
        "hello | cat",
        "hello && id",
        "line1\nline2",
        "quote'test",
        'double"quote',
        "percent%s",
        "glob*",
    ],
)
def test_input_text_invalid_rejected(bad_text: str) -> None:
    with pytest.raises(McpToolError) as exc_info:
        validate_and_escape_input_text(bad_text)
    assert exc_info.value.error.code == ErrorCode.INVALID_INPUT
