"""Safe APK installation and allowlisted file push operations."""

from __future__ import annotations

import posixpath
from pathlib import Path

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.harness.ref_cache import RefCache
from tailscale_adb_mcp.models import InstallResult, PushResult
from tailscale_adb_mcp.safety.apk import extract_apk_package_name
from tailscale_adb_mcp.safety.policy import (
    check_package_allowed,
    validate_canonical_push_parent,
    validate_push_path,
)
from tailscale_adb_mcp.transport.runner import AdbRunner


async def install_apk(
    runner: AdbRunner,
    settings: Settings,
    ref_cache: RefCache,
    *,
    apk_path: str,
    grant_permissions: bool = False,
) -> InstallResult:
    """Verify APK packageName via pure-Python AXML parser before running `adb install -r`."""
    resolved_local = str(Path(apk_path).expanduser())
    package_name = extract_apk_package_name(resolved_local)
    check_package_allowed(package_name, settings.allowlist_packages)

    argv = ["install", "-r"]
    if grant_permissions:
        argv.append("-g")
    argv.append(resolved_local)

    res = await runner.run(argv, timeout=60.0)
    ref_cache.invalidate()

    combined = f"{res.stdout}\n{res.stderr}".strip()
    if res.returncode != 0 or "failure" in combined.lower():
        if "offline" in combined.lower() or "device not found" in combined.lower():
            raise McpToolError(
                ErrorCode.DEVICE_OFFLINE,
                f"Device offline during APK install: {combined}",
                hint="Reconnect using android_connect(port=<port>).",
            )
        raise McpToolError(
            ErrorCode.ADB_COMMAND_FAILED,
            f"adb install failed for '{package_name}': {combined or f'rc={res.returncode}'}",
            details={"package": package_name},
        )

    return InstallResult(
        ok=True,
        package_name=package_name,
        apk_path=resolved_local,
        output=combined[:240],
    )


async def push_file(
    runner: AdbRunner,
    settings: Settings,
    *,
    local_path: str,
    remote_path: str,
) -> PushResult:
    """Push a local file to a strictly allowlisted remote directory on the device."""
    src = Path(local_path).expanduser()
    if src.is_symlink():
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            f"Local symlink is not allowed for android_push: {local_path}",
            details={"local_path": local_path},
        )
    if not src.is_file():
        raise McpToolError(
            ErrorCode.INVALID_INPUT,
            f"Local file does not exist: {local_path}",
        )

    normalized_remote = validate_push_path(remote_path, settings.allowlist_push_dirs)

    symlink_res = await runner.run(["shell", "test", "-L", normalized_remote], timeout=5.0)
    if symlink_res.returncode == 0:
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            f"Remote path '{normalized_remote}' is a symlink and cannot be overwritten.",
            details={"remote_path": normalized_remote},
        )
    symlink_err = f"{symlink_res.stdout}\n{symlink_res.stderr}".strip().lower()
    if "offline" in symlink_err or "device not found" in symlink_err:
        raise McpToolError(
            ErrorCode.DEVICE_OFFLINE,
            f"Device offline during symlink check: {symlink_res.stderr or symlink_res.stdout}",
            hint="Reconnect using android_connect(port=<port>).",
        )

    remote_parent = posixpath.dirname(normalized_remote)
    realpath_res = await runner.run(["shell", "realpath", remote_parent], timeout=5.0)
    if realpath_res.returncode != 0:
        rp_err = f"{realpath_res.stdout}\n{realpath_res.stderr}".strip().lower()
        if "offline" in rp_err or "device not found" in rp_err:
            err_detail = realpath_res.stderr or realpath_res.stdout
            raise McpToolError(
                ErrorCode.DEVICE_OFFLINE,
                f"Device offline during remote path check: {err_detail}",
                hint="Reconnect using android_connect(port=<port>).",
            )
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            f"Remote parent directory '{remote_parent}' does not exist or could not be resolved.",
            details={"remote_parent": remote_parent},
        )

    resolved_lines = [line.strip() for line in realpath_res.stdout.splitlines() if line.strip()]
    if not resolved_lines:
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            f"Remote parent directory '{remote_parent}' does not exist or could not be resolved.",
            details={"remote_parent": remote_parent},
        )
    validate_canonical_push_parent(resolved_lines[0], settings.allowlist_push_dirs)

    res = await runner.run(["push", str(src), normalized_remote], timeout=30.0)
    combined = f"{res.stdout}\n{res.stderr}".strip()
    if res.returncode != 0:
        if "offline" in combined.lower() or "device not found" in combined.lower():
            raise McpToolError(
                ErrorCode.DEVICE_OFFLINE,
                f"Device offline during adb push: {combined}",
                hint="Reconnect using android_connect(port=<port>).",
            )
        raise McpToolError(
            ErrorCode.ADB_COMMAND_FAILED,
            f"adb push failed: {combined or f'rc={res.returncode}'}",
            details={"remote_path": normalized_remote},
        )

    return PushResult(
        ok=True,
        local_path=str(src),
        remote_path=normalized_remote,
        bytes_transferred=src.stat().st_size,
    )
