"""UiBackend implementation backed by `uiautomator2 >= 3.2.0`."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from PIL import Image

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.harness.xml_tree import clean_uiautomator_xml
from tailscale_adb_mcp.transport.runner import AdbRunner

_OFFLINE_ERROR_MARKERS = (
    "offline",
    "device not found",
    "no devices",
    "connection refused",
    "cannot connect",
    "unable to connect",
    "unauthorized",
    "broken pipe",
    "reset by peer",
    "not connected",
    "closed",
)

_TIMEOUT_ERROR_MARKERS = (
    "timed out",
    "timeout",
    "could not get idle state",
)


def _default_u2_connect(serial: str) -> Any:
    """Lazy-import `uiautomator2` and connect to the given ADB serial."""
    try:
        import uiautomator2 as u2  # type: ignore[import-not-found]
    except ModuleNotFoundError as exc:
        raise McpToolError(
            ErrorCode.ADB_COMMAND_FAILED,
            "Optional dependency 'uiautomator2' is not installed.",
            hint="Install it with `uv sync --extra u2` or set TAILSCALE_ADB_UI_BACKEND=adb.",
        ) from exc
    return u2.connect(serial)


def _is_offline_exception(exc: Exception) -> bool:
    if isinstance(exc, ConnectionError):
        return True
    name = type(exc).__name__.lower()
    if "offline" in name or "devicenotfound" in name or "notconnected" in name:
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in _OFFLINE_ERROR_MARKERS)


def _is_timeout_exception(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in _TIMEOUT_ERROR_MARKERS)


class UiAutomator2Backend:
    """UI backend using `uiautomator2` (v3.x, no atx-agent) over ADB.

    All synchronous `uiautomator2` calls are serialized via `runner.ui_lock`,
    offloaded to a dedicated bounded `ThreadPoolExecutor`, and bounded with
    `asyncio.wait_for` so they never starve the MCP asyncio event loop.
    """

    def __init__(
        self,
        runner: AdbRunner,
        *,
        connect_fn: Callable[[str], Any] | None = None,
        dump_timeout_sec: float = 10.0,
        action_timeout_sec: float = 10.0,
    ) -> None:
        self._runner = runner
        self._connect_fn = connect_fn or _default_u2_connect
        self._dump_timeout_sec = dump_timeout_sec
        self._action_timeout_sec = action_timeout_sec
        self._device: Any | None = None
        self._device_serial: str | None = None
        self._generation: int = 0
        self._executor = ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix="u2-worker",
        )

    def reset(self) -> None:
        """Drop any cached `uiautomator2` device handle."""
        self._generation += 1
        self._device = None
        self._device_serial = None

    def _require_serial(self) -> str:
        serial = self._runner.active_serial
        if not serial:
            self.reset()
            raise McpToolError(
                ErrorCode.DEVICE_OFFLINE,
                "No active ADB device serial is connected.",
                hint="Connect first using android_connect(port=<port>).",
            )
        return serial

    def _get_device_sync(self, serial: str, generation: int) -> Any:
        if self._device is not None and self._device_serial != serial:
            self.reset()
            generation = self._generation
        if self._device is None:
            dev = self._connect_fn(serial)
            if self._generation == generation:
                self._device = dev
                self._device_serial = serial
            return dev
        return self._device

    async def _call_u2(
        self,
        action_desc: str,
        fn: Callable[[Any], Any],
        *,
        timeout: float,
        is_dump: bool = False,
    ) -> Any:
        async with self._runner.ui_lock:
            serial = self._require_serial()
            generation = self._generation

            def _run_sync() -> Any:
                device = self._get_device_sync(serial, generation)
                return fn(device)

            loop = asyncio.get_running_loop()
            try:
                return await asyncio.wait_for(
                    loop.run_in_executor(self._executor, _run_sync),
                    timeout=timeout,
                )
            except McpToolError:
                raise
            except TimeoutError as exc:
                self.reset()
                if is_dump:
                    raise McpToolError(
                        ErrorCode.UI_DUMP_TIMEOUT,
                        f"uiautomator2 {action_desc} timed out after {timeout:.1f}s.",
                        hint="Use android_screenshot() or check device responsiveness.",
                        details={"timeout_sec": int(timeout)},
                    ) from exc
                raise McpToolError(
                    ErrorCode.ADB_COMMAND_FAILED,
                    f"uiautomator2 {action_desc} timed out after {timeout:.1f}s.",
                    details={"timeout_sec": int(timeout)},
                ) from exc
            except Exception as exc:
                if _is_offline_exception(exc):
                    self.reset()
                    raise McpToolError(
                        ErrorCode.DEVICE_OFFLINE,
                        f"Device offline during uiautomator2 {action_desc}: {exc}",
                        hint="Reconnect using android_connect(port=<port>).",
                    ) from exc
                if is_dump and _is_timeout_exception(exc):
                    self.reset()
                    raise McpToolError(
                        ErrorCode.UI_DUMP_TIMEOUT,
                        f"uiautomator2 {action_desc} timed out: {exc}",
                        hint="Use android_screenshot() to inspect the screen visually.",
                    ) from exc
                raise McpToolError(
                    ErrorCode.ADB_COMMAND_FAILED,
                    f"uiautomator2 {action_desc} failed: {exc}",
                ) from exc

    async def dump_hierarchy(self) -> str:
        raw_xml = await self._call_u2(
            "dump_hierarchy",
            lambda dev: dev.dump_hierarchy(),
            timeout=self._dump_timeout_sec,
            is_dump=True,
        )
        if not isinstance(raw_xml, str):
            raise McpToolError(
                ErrorCode.UI_DUMP_TIMEOUT,
                "uiautomator2 dump_hierarchy returned non-string output.",
                hint="Use android_screenshot() to inspect the screen visually.",
            )
        cleaned = clean_uiautomator_xml(raw_xml)
        if not cleaned:
            raise McpToolError(
                ErrorCode.UI_DUMP_TIMEOUT,
                "uiautomator2 dump_hierarchy returned empty or invalid XML.",
                hint="Use android_screenshot() to inspect the screen visually.",
            )
        return cleaned

    async def tap(self, x: int, y: int) -> None:
        await self._call_u2(
            "tap",
            lambda dev: dev.click(x, y),
            timeout=self._action_timeout_sec,
        )

    async def type_text(self, escaped_text: str) -> None:
        # Use direct ADB `input text` under ui_lock so uiautomator2 never switches
        # the user's system keyboard (e.g. Gboard) to AdbKeyboard on Android 16.
        async with self._runner.ui_lock:
            self._require_serial()
            res = await self._runner.run(
                ["shell", "input", "text", escaped_text],
                timeout=self._action_timeout_sec,
            )
            if res.returncode != 0:
                err_text = (res.stderr or res.stdout).strip()
                if "offline" in err_text.lower() or "device not found" in err_text.lower():
                    self.reset()
                    raise McpToolError(
                        ErrorCode.DEVICE_OFFLINE,
                        f"Device offline during type: {err_text}",
                        hint="Reconnect using android_connect(port=<port>).",
                    )
                raise McpToolError(
                    ErrorCode.ADB_COMMAND_FAILED,
                    f"ADB command failed during type (rc={res.returncode}): {err_text}",
                )

    async def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int = 300,
    ) -> None:
        duration_sec = max(duration_ms, 1) / 1000.0
        await self._call_u2(
            "swipe",
            lambda dev: dev.swipe(x1, y1, x2, y2, duration=duration_sec),
            timeout=self._action_timeout_sec,
        )

    async def press_back(self) -> None:
        await self._call_u2(
            "back",
            lambda dev: dev.press("back"),
            timeout=self._action_timeout_sec,
        )

    async def launch_package(self, package: str) -> None:
        await self._call_u2(
            f"launch {package}",
            lambda dev: dev.app_start(package),
            timeout=self._action_timeout_sec,
        )

    async def force_stop_package(self, package: str) -> None:
        await self._call_u2(
            f"force_stop {package}",
            lambda dev: dev.app_stop(package),
            timeout=self._action_timeout_sec,
        )

    async def capture_screenshot_png(self) -> bytes:
        raw = await self._call_u2(
            "screenshot",
            lambda dev: dev.screenshot(format="raw"),
            timeout=self._action_timeout_sec,
        )
        if isinstance(raw, Image.Image):
            buf = io.BytesIO()
            raw.save(buf, format="PNG")
            data = buf.getvalue()
        elif isinstance(raw, (bytes, bytearray)):
            data = bytes(raw)
        else:
            data = b""

        if not data:
            raise McpToolError(
                ErrorCode.ADB_COMMAND_FAILED,
                "uiautomator2 screenshot returned empty image data.",
            )
        return data
