"""Async ADB runner Protocol and subprocess implementation."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from tailscale_adb_mcp.errors import ErrorCode, McpToolError

_GLOBAL_ADB_SUBCOMMANDS = frozenset(
    {
        "connect",
        "disconnect",
        "devices",
        "version",
        "start-server",
        "kill-server",
        "help",
    }
)


_MAX_TEXT_OUTPUT_BYTES = 4 * 1024 * 1024
_MAX_BINARY_OUTPUT_BYTES = 20 * 1024 * 1024
_READ_CHUNK_BYTES = 65536


async def _read_bounded(stream: asyncio.StreamReader | None, max_bytes: int) -> tuple[bytes, bool]:
    if stream is None:
        return b"", False
    chunks: list[bytes] = []
    total = 0
    truncated = False
    while True:
        chunk = await stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        remaining = max_bytes - total
        if remaining <= 0:
            truncated = True
            continue
        if len(chunk) > remaining:
            chunks.append(chunk[:remaining])
            total += remaining
            truncated = True
        else:
            chunks.append(chunk)
            total += len(chunk)
    return b"".join(chunks), truncated


@dataclass(frozen=True, slots=True)
class AdbResult:
    returncode: int
    stdout: str
    stderr: str


@runtime_checkable
class AdbRunner(Protocol):
    """Protocol for executing ADB and companion CLI commands asynchronously."""

    @property
    def ui_lock(self) -> asyncio.Lock: ...

    @property
    def active_serial(self) -> str | None: ...

    def set_active_serial(self, serial: str | None) -> None: ...

    async def run(self, args: Sequence[str], timeout: float = 10.0) -> AdbResult: ...

    async def exec_out(self, args: Sequence[str], timeout: float = 10.0) -> bytes: ...

    async def run_command(self, argv: Sequence[str], timeout: float = 10.0) -> AdbResult: ...


class SubprocessAdbRunner:
    """Subprocess-backed AdbRunner using asyncio.create_subprocess_exec (no shell=True)."""

    def __init__(self, adb_binary: str = "adb", serial: str | None = None) -> None:
        self._adb_binary = adb_binary
        self._active_serial = serial
        self._ui_lock = asyncio.Lock()

    @property
    def ui_lock(self) -> asyncio.Lock:
        return self._ui_lock

    @property
    def active_serial(self) -> str | None:
        return self._active_serial

    def set_active_serial(self, serial: str | None) -> None:
        self._active_serial = serial

    def _build_adb_argv(self, args: Sequence[str]) -> list[str]:
        argv = [self._adb_binary]
        arg_list = list(args)
        needs_serial = (
            self._active_serial is not None
            and "-s" not in arg_list
            and (not arg_list or arg_list[0] not in _GLOBAL_ADB_SUBCOMMANDS)
        )
        if needs_serial and self._active_serial is not None:
            argv.extend(["-s", self._active_serial])
        argv.extend(arg_list)
        return argv

    async def _exec_raw(
        self,
        argv: Sequence[str],
        timeout: float,
        *,
        max_stdout_bytes: int = _MAX_TEXT_OUTPUT_BYTES,
    ) -> tuple[int, bytes, bytes]:
        if not argv:
            raise McpToolError(ErrorCode.INVALID_INPUT, "Command argv cannot be empty")
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise McpToolError(
                ErrorCode.ADB_COMMAND_FAILED,
                f"Executable not found: {argv[0]}",
                hint=f"Ensure '{argv[0]}' is installed and available on PATH.",
            ) from exc
        except OSError as exc:
            raise McpToolError(
                ErrorCode.ADB_COMMAND_FAILED,
                f"Failed to start command '{argv[0]}': {exc}",
            ) from exc

        try:
            (stdout_bytes, stdout_trunc), (stderr_bytes, _), returncode = await asyncio.wait_for(
                asyncio.gather(
                    _read_bounded(proc.stdout, max_stdout_bytes),
                    _read_bounded(proc.stderr, _MAX_TEXT_OUTPUT_BYTES),
                    proc.wait(),
                ),
                timeout=timeout,
            )
        except TimeoutError as exc:
            proc.kill()
            await proc.communicate()
            raise McpToolError(
                ErrorCode.ADB_COMMAND_FAILED,
                f"Command timed out after {timeout:.1f}s: {argv[0]}",
                details={"timeout_sec": int(timeout)},
            ) from exc

        if stdout_trunc and max_stdout_bytes == _MAX_BINARY_OUTPUT_BYTES:
            raise McpToolError(
                ErrorCode.ADB_COMMAND_FAILED,
                f"Binary output from '{argv[0]}' exceeded {max_stdout_bytes} bytes limit.",
            )

        return returncode, stdout_bytes, stderr_bytes

    async def run(self, args: Sequence[str], timeout: float = 10.0) -> AdbResult:
        argv = self._build_adb_argv(args)
        rc, stdout_b, stderr_b = await self._exec_raw(
            argv,
            timeout=timeout,
            max_stdout_bytes=_MAX_TEXT_OUTPUT_BYTES,
        )
        return AdbResult(
            returncode=rc,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
        )

    async def exec_out(self, args: Sequence[str], timeout: float = 10.0) -> bytes:
        argv = self._build_adb_argv(["exec-out", *args])
        rc, stdout_b, stderr_b = await self._exec_raw(
            argv,
            timeout=timeout,
            max_stdout_bytes=_MAX_BINARY_OUTPUT_BYTES,
        )
        if rc != 0 and not stdout_b:
            err_text = stderr_b.decode("utf-8", errors="replace").strip()
            if "offline" in err_text.lower() or "device not found" in err_text.lower():
                raise McpToolError(
                    ErrorCode.DEVICE_OFFLINE,
                    f"ADB device unavailable during exec-out: {err_text or 'unknown error'}",
                    hint="Reconnect using android_connect(port=<port>).",
                )
            raise McpToolError(
                ErrorCode.ADB_COMMAND_FAILED,
                f"adb exec-out failed (rc={rc}): {err_text or 'empty output'}",
            )
        return stdout_b

    async def run_command(self, argv: Sequence[str], timeout: float = 10.0) -> AdbResult:
        rc, stdout_b, stderr_b = await self._exec_raw(argv, timeout=timeout)
        return AdbResult(
            returncode=rc,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
        )
