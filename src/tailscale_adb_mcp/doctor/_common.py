"""Shared read-only ADB shell execution and output sanitization helpers for adb-doctor."""

from __future__ import annotations

import re
from collections.abc import Sequence

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.transport.runner import AdbRunner

_ANSI_RE = re.compile(r"\x1b(?:\[[0-9;?]*[A-Za-z]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_OFFLINE_MARKERS = (
    "device offline",
    "offline",
    "device not found",
    "no devices/emulators found",
    "connection refused",
)


def sanitize_text(value: str, *, max_len: int = 128) -> str:
    """Strip ANSI escape codes and control chars from untrusted device strings."""
    cleaned = _CTRL_RE.sub(" ", _ANSI_RE.sub("", value))
    collapsed = " ".join(cleaned.split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 3] + "..."


def is_offline_error(text: str) -> bool:
    """Return True if ADB stderr/stdout indicates the device is offline or unreachable."""
    lower = text.lower()
    return any(marker in lower for marker in _OFFLINE_MARKERS)


async def run_readonly_shell(
    runner: AdbRunner,
    shell_args: Sequence[str],
    *,
    context: str,
    timeout: float = 10.0,
) -> str:
    """Run a read-only `adb shell <args>` command and map transport failures cleanly."""
    res = await runner.run(["shell", *shell_args], timeout=timeout)
    if res.returncode != 0:
        err_raw = (res.stderr or res.stdout).strip()
        err_safe = sanitize_text(err_raw, max_len=200) if err_raw else "unknown error"
        if is_offline_error(err_raw):
            raise McpToolError(
                ErrorCode.DEVICE_OFFLINE,
                f"Device unavailable during {context}: {err_safe}",
                hint="Reconnect using android_connect(port=<port>).",
            )
        raise McpToolError(
            ErrorCode.ADB_COMMAND_FAILED,
            f"ADB read-only command failed during {context} (rc={res.returncode}): {err_safe}",
        )
    return res.stdout
