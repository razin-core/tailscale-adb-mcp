"""UiBackend Protocol and Phase 1 AdbUiAutomatorBackend implementation."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.harness.xml_tree import clean_uiautomator_xml
from tailscale_adb_mcp.transport.runner import AdbRunner

if TYPE_CHECKING:
    from tailscale_adb_mcp.config import Settings

_TMP_DUMP_PATH = "/data/local/tmp/uidump.xml"
_IDLE_ERROR_MARKER = "could not get idle state"


@runtime_checkable
class UiBackend(Protocol):
    """Abstract UI automation backend (Phase 1: uiautomator CLI; Phase 3: uiautomator2)."""

    async def dump_hierarchy(self) -> str: ...

    async def tap(self, x: int, y: int) -> None: ...

    async def type_text(self, escaped_text: str) -> None: ...

    async def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int = 300,
    ) -> None: ...

    async def press_back(self) -> None: ...

    async def launch_package(self, package: str) -> None: ...

    async def force_stop_package(self, package: str) -> None: ...

    async def capture_screenshot_png(self) -> bytes: ...


class AdbUiAutomatorBackend:
    """Phase 1 UI backend built on stock `adb` + `uiautomator dump` serialized via ui_lock."""

    def __init__(self, runner: AdbRunner) -> None:
        self._runner = runner

    def _raise_if_idle_error(self, text: str) -> None:
        if _IDLE_ERROR_MARKER in text.lower():
            raise McpToolError(
                ErrorCode.UI_DUMP_TIMEOUT,
                "uiautomator could not get idle state on device.",
                hint=(
                    "Screen has continuous animation or live camera viewfinder. "
                    "Use android_screenshot() or upgrade to the Phase 3 uiautomator2 backend."
                ),
            )

    def _check_adb_rc(self, rc: int, stdout: str, stderr: str, action_desc: str) -> None:
        if rc == 0:
            return
        err_text = (stderr or stdout).strip()
        if "offline" in err_text.lower() or "device not found" in err_text.lower():
            raise McpToolError(
                ErrorCode.DEVICE_OFFLINE,
                f"Device offline during {action_desc}: {err_text}",
                hint="Reconnect using android_connect(port=<port>).",
            )
        raise McpToolError(
            ErrorCode.ADB_COMMAND_FAILED,
            f"ADB command failed during {action_desc} (rc={rc}): {err_text}",
        )

    @staticmethod
    def _is_timeout_error(exc: McpToolError) -> bool:
        return exc.error.code == ErrorCode.ADB_COMMAND_FAILED and (
            "timeout_sec" in exc.error.details or "timed out" in exc.error.message.lower()
        )

    async def dump_hierarchy(self) -> str:
        async with self._runner.ui_lock:
            # Primary fast path: stream compressed dump directly via /dev/tty.
            try:
                primary_bytes = await self._runner.exec_out(
                    ["uiautomator", "dump", "--compressed", "/dev/tty"],
                    timeout=8.0,
                )
            except McpToolError as exc:
                if not self._is_timeout_error(exc):
                    raise
                primary_bytes = b""

            if primary_bytes:
                primary_text = primary_bytes.decode("utf-8", errors="replace")
                self._raise_if_idle_error(primary_text)
                cleaned = clean_uiautomator_xml(primary_text)
                if cleaned:
                    return cleaned

            # Fallback path: write to /data/local/tmp/uidump.xml, read via exec-out, then remove.
            try:
                dump_res = await self._runner.run(
                    ["shell", "uiautomator", "dump", "--compressed", _TMP_DUMP_PATH],
                    timeout=8.0,
                )
                combined = f"{dump_res.stdout}\n{dump_res.stderr}"
                self._raise_if_idle_error(combined)
                self._check_adb_rc(
                    dump_res.returncode,
                    dump_res.stdout,
                    dump_res.stderr,
                    "uiautomator fallback dump",
                )
                cat_bytes = await self._runner.exec_out(["cat", _TMP_DUMP_PATH], timeout=8.0)
                fallback_text = cat_bytes.decode("utf-8", errors="replace")
                cleaned_fallback = clean_uiautomator_xml(fallback_text)
                if cleaned_fallback:
                    return cleaned_fallback
            except McpToolError as exc:
                if self._is_timeout_error(exc):
                    raise McpToolError(
                        ErrorCode.UI_DUMP_TIMEOUT,
                        "uiautomator dump timed out on both /dev/tty and fallback paths.",
                        hint=(
                            "Use android_screenshot() or switch to "
                            "TAILSCALE_ADB_UI_BACKEND=uiautomator2."
                        ),
                    ) from exc
                raise
            finally:
                await self._runner.run(["shell", "rm", "-f", _TMP_DUMP_PATH], timeout=5.0)

            raise McpToolError(
                ErrorCode.UI_DUMP_TIMEOUT,
                "uiautomator dump returned empty or invalid XML on both /dev/tty and fallback.",
                hint="Use android_screenshot() to inspect the screen visually.",
            )

    async def tap(self, x: int, y: int) -> None:
        async with self._runner.ui_lock:
            res = await self._runner.run(["shell", "input", "tap", str(x), str(y)], timeout=8.0)
            self._check_adb_rc(res.returncode, res.stdout, res.stderr, "tap")

    async def type_text(self, escaped_text: str) -> None:
        async with self._runner.ui_lock:
            res = await self._runner.run(["shell", "input", "text", escaped_text], timeout=8.0)
            self._check_adb_rc(res.returncode, res.stdout, res.stderr, "type")

    async def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int = 300,
    ) -> None:
        async with self._runner.ui_lock:
            res = await self._runner.run(
                [
                    "shell",
                    "input",
                    "swipe",
                    str(x1),
                    str(y1),
                    str(x2),
                    str(y2),
                    str(duration_ms),
                ],
                timeout=8.0,
            )
            self._check_adb_rc(res.returncode, res.stdout, res.stderr, "swipe")

    async def press_back(self) -> None:
        async with self._runner.ui_lock:
            res = await self._runner.run(
                ["shell", "input", "keyevent", "KEYCODE_BACK"],
                timeout=8.0,
            )
            self._check_adb_rc(res.returncode, res.stdout, res.stderr, "back")

    async def launch_package(self, package: str) -> None:
        async with self._runner.ui_lock:
            res = await self._runner.run(
                ["shell", "monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1"],
                timeout=10.0,
            )
            self._check_adb_rc(res.returncode, res.stdout, res.stderr, f"launch {package}")

    async def force_stop_package(self, package: str) -> None:
        async with self._runner.ui_lock:
            res = await self._runner.run(["shell", "am", "force-stop", package], timeout=8.0)
            self._check_adb_rc(res.returncode, res.stdout, res.stderr, f"force_stop {package}")

    async def capture_screenshot_png(self) -> bytes:
        async with self._runner.ui_lock:
            data = await self._runner.exec_out(["screencap", "-p"], timeout=10.0)
            if not data:
                raise McpToolError(
                    ErrorCode.ADB_COMMAND_FAILED,
                    "adb exec-out screencap -p returned empty image data.",
                )
            return data


def create_ui_backend(
    settings: Settings,
    runner: AdbRunner,
    *,
    u2_connect_fn: Callable[[str], Any] | None = None,
) -> UiBackend:
    """Create the configured UiBackend ('adb' or 'uiautomator2')."""
    if settings.ui_backend == "uiautomator2":
        from tailscale_adb_mcp.harness.u2_backend import UiAutomator2Backend

        return UiAutomator2Backend(runner, connect_fn=u2_connect_fn)
    return AdbUiAutomatorBackend(runner)
