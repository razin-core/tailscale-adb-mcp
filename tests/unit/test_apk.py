"""Unit tests for pure-Python Android Binary XML APK packageName extractor."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.safety.apk import extract_apk_package_name
from tests.conftest import build_synthetic_apk


def test_extract_package_name_utf8_axml(tmp_path: Path) -> None:
    apk = build_synthetic_apk(tmp_path / "app_utf8.apk", "com.example.testapp", utf8=True)
    assert extract_apk_package_name(apk) == "com.example.testapp"


def test_extract_package_name_utf16_axml(tmp_path: Path) -> None:
    apk = build_synthetic_apk(tmp_path / "app_utf16.apk", "com.example.overlay_v2", utf8=False)
    assert extract_apk_package_name(apk) == "com.example.overlay_v2"


def test_missing_apk_file_raises_invalid_input(tmp_path: Path) -> None:
    with pytest.raises(McpToolError) as exc_info:
        extract_apk_package_name(tmp_path / "missing.apk")
    assert exc_info.value.error.code == ErrorCode.INVALID_INPUT


def test_non_zip_file_raises_invalid_input(tmp_path: Path) -> None:
    bad = tmp_path / "not_an_apk.apk"
    bad.write_bytes(b"not a zip archive at all")
    with pytest.raises(McpToolError) as exc_info:
        extract_apk_package_name(bad)
    assert exc_info.value.error.code == ErrorCode.INVALID_INPUT


def test_zip_missing_manifest_raises_invalid_input(tmp_path: Path) -> None:
    apk = tmp_path / "no_manifest.apk"
    with zipfile.ZipFile(apk, "w") as zf:
        zf.writestr("classes.dex", b"dex\n035\x00")
    with pytest.raises(McpToolError) as exc_info:
        extract_apk_package_name(apk)
    assert exc_info.value.error.code == ErrorCode.INVALID_INPUT


def test_corrupt_binary_manifest_raises_invalid_input(tmp_path: Path) -> None:
    apk = tmp_path / "corrupt.apk"
    with zipfile.ZipFile(apk, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\xff\x00\x00\x00bad")
    with pytest.raises(McpToolError) as exc_info:
        extract_apk_package_name(apk)
    assert exc_info.value.error.code == ErrorCode.INVALID_INPUT


def test_invalid_package_name_in_manifest_rejected(tmp_path: Path) -> None:
    apk = build_synthetic_apk(tmp_path / "bad_pkg.apk", "bad;pkg", utf8=True)
    with pytest.raises(McpToolError) as exc_info:
        extract_apk_package_name(apk)
    assert exc_info.value.error.code == ErrorCode.INVALID_INPUT


def test_oversized_manifest_rejected_as_zip_bomb(tmp_path: Path) -> None:
    apk = tmp_path / "zipbomb.apk"
    oversized = b"\x00" * (10 * 1024 * 1024 + 1)
    with zipfile.ZipFile(apk, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("AndroidManifest.xml", oversized)
    with pytest.raises(McpToolError) as exc_info:
        extract_apk_package_name(apk)
    assert exc_info.value.error.code == ErrorCode.INVALID_INPUT
    assert "exceeds maximum allowed size" in exc_info.value.error.message
