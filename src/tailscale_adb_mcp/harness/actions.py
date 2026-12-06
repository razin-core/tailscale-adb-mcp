"""Android UI harness operations: snapshot, act, assert, logs, screenshot."""

from __future__ import annotations

import asyncio
import io
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.errors import ErrorCode, McpToolError, ToolError
from tailscale_adb_mcp.harness.backend import UiBackend
from tailscale_adb_mcp.harness.ref_cache import RefCache
from tailscale_adb_mcp.harness.xml_tree import parse_ui_tree
from tailscale_adb_mcp.models import (
    ActionType,
    ActResult,
    AssertResult,
    LogLevel,
    LogsResult,
    ScreenshotResult,
    SnapshotResult,
)
from tailscale_adb_mcp.safety.foreground import (
    get_foreground_state,
    verify_foreground_for_action,
    verify_top_bar_guard,
)
from tailscale_adb_mcp.safety.policy import (
    check_package_allowed,
    validate_and_escape_input_text,
    validate_package_name,
)
from tailscale_adb_mcp.transport.runner import AdbRunner

_MAX_LOG_LINES = 80
_MAX_LOG_LINE_CHARS = 240
_MAX_CRASH_TRACE_LINES = 25
_MAX_SCREENSHOT_WIDTH = 720
_MIN_SCREENSHOT_WIDTH = 64
_MIN_JPEG_QUALITY = 30
_MAX_JPEG_QUALITY = 90
_MAX_SAVED_SCREENSHOTS = 20
_CRASH_MARKERS = ("FATAL EXCEPTION", "ANR in ")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BEARER_SECRET_RE = re.compile(r"(?i)\b((?:Bearer|Basic)\s+)[A-Za-z0-9._\-~+/]+=*")
_JWT_SECRET_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
_SENSITIVE_FIELDS_PATTERN = (
    r"api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token"
    r"|client[_-]?secret|password|passwd|secret"
)
_QUOTED_KV_SECRET_RE = re.compile(
    rf'(?i)(["\']?\b(?:{_SENSITIVE_FIELDS_PATTERN})\b["\']?\s*[:=]\s*)(["\'])([^"\']+)\2'
)
_KV_SECRET_RE = re.compile(
    rf'(?i)(\b(?:{_SENSITIVE_FIELDS_PATTERN})\b\s*[:=]\s*)([^\s,;\"\'&}}\]]+)'
)


def _redact_log_secrets(text: str) -> str:
    redacted = _BEARER_SECRET_RE.sub(r"\1[REDACTED]", text)
    redacted = _JWT_SECRET_RE.sub("[REDACTED_JWT]", redacted)
    redacted = _QUOTED_KV_SECRET_RE.sub(r"\1\2[REDACTED]\2", redacted)
    return _KV_SECRET_RE.sub(r"\1[REDACTED]", redacted)


def _truncate_log_line(line: str) -> str:
    cleaned = _CTRL_RE.sub("", _ANSI_RE.sub("", line.rstrip("\r\n")))
    cleaned = _redact_log_secrets(cleaned)
    if len(cleaned) <= _MAX_LOG_LINE_CHARS:
        return cleaned
    return cleaned[: _MAX_LOG_LINE_CHARS - 3] + "..."


def _extract_crash_snippet(log_output: str, target_package: str | None = None) -> list[str] | None:
    """Return up to 25 lines of a crash/ANR trace if present in logcat output."""
    lines = log_output.splitlines()
    for idx, line in enumerate(lines):
        if any(marker in line for marker in _CRASH_MARKERS):
            snippet = lines[idx : idx + _MAX_CRASH_TRACE_LINES]
            if target_package is not None:
                joined = "\n".join(snippet)
                if target_package not in joined:
                    continue
            return [_truncate_log_line(item) for item in snippet]
    return None


def _rotate_screenshots(out_dir: Path, keep: int = _MAX_SAVED_SCREENSHOTS) -> None:
    """Keep at most `keep` newest `screen_*.jpg` files in `out_dir`."""
    files = list(out_dir.glob("screen_*.jpg"))
    if len(files) <= keep:
        return

    def _sort_key(path: Path) -> tuple[int, str]:
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        return (mtime_ns, path.name)

    files.sort(key=_sort_key, reverse=True)
    for old_path in files[keep:]:
        try:
            old_path.unlink(missing_ok=True)
        except OSError:
            continue


def _filter_post_crash_lines(raw_lines: list[str], package: str) -> list[str]:
    """Filter logcat lines after a process exit to AndroidRuntime errors and package mentions."""
    matched: list[str] = []
    in_crash_block = False
    for line in raw_lines:
        if "AndroidRuntime" in line or package in line:
            matched.append(line)
            if "FATAL EXCEPTION" in line or "AndroidRuntime" in line:
                in_crash_block = True
        elif in_crash_block and (line.startswith(("\t", "    ")) or "at " in line):
            matched.append(line)
        else:
            in_crash_block = False
    return matched


class AndroidHarness:
    """Coordinates UiBackend, Safety Layer, and RefCache for Android UI MCP tools."""

    def __init__(
        self,
        runner: AdbRunner,
        backend: UiBackend,
        settings: Settings,
        ref_cache: RefCache,
        *,
        sleep_fn: Callable[[float], asyncio.Future[None] | object] | None = None,
    ) -> None:
        self._runner = runner
        self._backend = backend
        self._settings = settings
        self._ref_cache = ref_cache
        self._sleep = sleep_fn or asyncio.sleep
        self._action_lock = asyncio.Lock()

    async def snapshot(
        self,
        *,
        max_nodes: int = 60,
        include_non_interactive: bool = False,
    ) -> SnapshotResult:
        async with self._action_lock:
            fg = await get_foreground_state(self._runner)
            raw_xml = await self._backend.dump_hierarchy()
            nodes, screen_size = parse_ui_tree(
                raw_xml,
                max_nodes=max_nodes,
                include_non_interactive=include_non_interactive,
                enforce_cap=True,
            )
            snapshot_id, expires_at = self._ref_cache.store(
                nodes,
                ttl_sec=self._settings.snapshot_ttl_sec,
                focus_package=fg.current_focus_package,
            )

            warning: str | None = None
            if fg.current_focus_package != fg.focused_app_package and (
                fg.has_overlay_window
                or (
                    fg.focused_app_package is not None
                    and fg.focused_app_package in self._settings.allowlist_packages
                )
            ):
                warning = (
                    f"focus_package != expected_package "
                    f"({fg.current_focus_package} != {fg.focused_app_package}); "
                    "overlay or system window may be active."
                )
            elif (
                fg.current_focus_package is None
                or fg.current_focus_package not in self._settings.allowlist_packages
            ):
                warning = (
                    f"focus_package != expected_package: current focus "
                    f"'{fg.current_focus_package}' is not in allowlist; UI actions will be blocked."
                )

            return SnapshotResult(
                ok=True,
                snapshot_id=snapshot_id,
                expires_at=expires_at,
                current_focus_package=fg.current_focus_package,
                focused_app_package=fg.focused_app_package,
                screen_size=screen_size,
                nodes=nodes,
                warning=warning,
            )

    async def act(
        self,
        *,
        action: ActionType,
        ref: str | None = None,
        text: str | None = None,
        package: str | None = None,
        swipe_coords: tuple[int, int, int, int] | None = None,
        allow_system_dialog: bool = False,
        allow_top_bar: bool = False,
    ) -> ActResult:
        async with self._action_lock:
            if action in ("launch", "force_stop"):
                if not package:
                    raise McpToolError(
                        ErrorCode.INVALID_INPUT,
                        f"Action '{action}' requires a 'package' argument.",
                    )
                valid_pkg = check_package_allowed(package, self._settings.allowlist_packages)
                if action == "launch":
                    await self._backend.launch_package(valid_pkg)
                else:
                    await self._backend.force_stop_package(valid_pkg)
                self._ref_cache.invalidate()
                return ActResult(
                    ok=True,
                    executed_action=f"{action}:{valid_pkg}",
                    current_focus_package=valid_pkg if action == "launch" else None,
                )

            fg = await get_foreground_state(self._runner)
            verify_foreground_for_action(
                fg,
                self._settings.allowlist_packages,
                action=action,
                allow_system_dialog=allow_system_dialog,
            )

            if action == "tap":
                if not ref:
                    raise McpToolError(
                        ErrorCode.INVALID_INPUT,
                        "Action 'tap' requires a 'ref' (e.g. '@e1').",
                    )
                node = self._ref_cache.resolve(
                    ref,
                    expected_focus_package=fg.current_focus_package,
                )
                cx, cy = node.center
                verify_top_bar_guard(
                    cy,
                    self._settings.top_bar_guard_px,
                    allow_top_bar=allow_top_bar,
                )
                await self._backend.tap(cx, cy)
                self._ref_cache.invalidate()
                return ActResult(
                    ok=True,
                    executed_action=f"tap:{ref}({cx},{cy})",
                    current_focus_package=fg.current_focus_package,
                )

            if action == "type":
                if text is None:
                    raise McpToolError(
                        ErrorCode.INVALID_INPUT,
                        "Action 'type' requires a 'text' argument.",
                    )
                escaped = validate_and_escape_input_text(text)
                if ref is not None:
                    expected_pkg = (
                        fg.focused_app_package if fg.is_ime_window else fg.current_focus_package
                    )
                    node = self._ref_cache.resolve(
                        ref,
                        expected_focus_package=expected_pkg,
                    )
                    cx, cy = node.center
                    verify_top_bar_guard(
                        cy,
                        self._settings.top_bar_guard_px,
                        allow_top_bar=allow_top_bar,
                    )
                    await self._backend.tap(cx, cy)
                    self._ref_cache.invalidate()
                    await self._sleep(0.2)
                    fg_after = await get_foreground_state(self._runner)
                    verify_foreground_for_action(
                        fg_after,
                        self._settings.allowlist_packages,
                        action="type",
                        allow_system_dialog=allow_system_dialog,
                    )
                    fg = fg_after
                await self._backend.type_text(escaped)
                self._ref_cache.invalidate()
                return ActResult(
                    ok=True,
                    executed_action=f"type:{ref or 'focused'}",
                    current_focus_package=fg.current_focus_package,
                )

            if action == "swipe":
                if swipe_coords is None or len(swipe_coords) != 4:
                    raise McpToolError(
                        ErrorCode.INVALID_INPUT,
                        "Action 'swipe' requires swipe_coords=(x1, y1, x2, y2).",
                    )
                x1, y1, x2, y2 = swipe_coords
                if x1 < 0 or y1 < 0 or x2 < 0 or y2 < 0:
                    raise McpToolError(
                        ErrorCode.INVALID_INPUT,
                        f"Swipe coordinates must be non-negative: {swipe_coords}",
                    )
                verify_top_bar_guard(
                    y1,
                    self._settings.top_bar_guard_px,
                    allow_top_bar=allow_top_bar,
                )
                verify_top_bar_guard(
                    y2,
                    self._settings.top_bar_guard_px,
                    allow_top_bar=allow_top_bar,
                )
                await self._backend.swipe(x1, y1, x2, y2)
                self._ref_cache.invalidate()
                return ActResult(
                    ok=True,
                    executed_action=f"swipe:({x1},{y1})->({x2},{y2})",
                    current_focus_package=fg.current_focus_package,
                )

            if action == "back":
                await self._backend.press_back()
                self._ref_cache.invalidate()
                return ActResult(
                    ok=True,
                    executed_action="back",
                    current_focus_package=fg.current_focus_package,
                )

            raise McpToolError(
                ErrorCode.INVALID_INPUT,
                f"Unsupported action: {action!r}",
            )

    async def assert_ui(
        self,
        *,
        text: str | None = None,
        resource_id: str | None = None,
        package: str | None = None,
        timeout_sec: float = 5.0,
        poll_interval_sec: float = 0.8,
    ) -> AssertResult:
        if text is None and resource_id is None and package is None:
            raise McpToolError(
                ErrorCode.INVALID_INPUT,
                "android_assert requires at least one of: text, resource_id, or package.",
            )
        if package is not None:
            validate_package_name(package)
        if timeout_sec <= 0 or poll_interval_sec <= 0:
            raise McpToolError(
                ErrorCode.INVALID_INPUT,
                "timeout_sec and poll_interval_sec must be positive numbers.",
            )

        since_args: list[str] = []
        date_res = await self._runner.run(["shell", "date", "+%s"], timeout=4.0)
        date_str = date_res.stdout.strip() if date_res.returncode == 0 else ""
        if date_str.isdigit():
            since_args = ["-T", f"{int(date_str)}.000"]

        start = time.monotonic()
        while True:
            # Parallel crash check via logcat (scoped to assert start timestamp when available).
            crash_res = await self._runner.run(
                [
                    "shell",
                    "logcat",
                    "-d",
                    *since_args,
                    "-t",
                    "50",
                    "AndroidRuntime:E",
                    "ActivityManager:E",
                    "*:S",
                ],
                timeout=6.0,
            )
            if crash_res.returncode == 0:
                snippet = _extract_crash_snippet(crash_res.stdout, target_package=package)
                if snippet:
                    elapsed = round(time.monotonic() - start, 3)
                    return AssertResult(
                        ok=False,
                        matched=False,
                        elapsed_sec=elapsed,
                        error=ToolError(
                            code=ErrorCode.CRASH_DETECTED,
                            message="Application crash or ANR detected in logcat during assert.",
                            hint="Inspect android_logs(package=...) for full crash context.",
                            details={
                                "trace_lines": len(snippet),
                                "trace_excerpt": "\n".join(snippet),
                            },
                        ),
                    )

            package_ok = True
            if package is not None:
                fg = await get_foreground_state(self._runner)
                package_ok = (
                    fg.current_focus_package == package or fg.focused_app_package == package
                )

            if package_ok:
                if text is None and resource_id is None:
                    return AssertResult(
                        ok=True,
                        matched=True,
                        elapsed_sec=round(time.monotonic() - start, 3),
                    )
                raw_xml = await self._backend.dump_hierarchy()
                nodes, _ = parse_ui_tree(
                    raw_xml,
                    max_nodes=500,
                    include_non_interactive=True,
                    enforce_cap=False,
                )
                for node in nodes:
                    text_ok = text is None or text in node.text or text in node.content_desc
                    rid_ok = resource_id is None or (
                        node.resource_id == resource_id
                        or node.resource_id.endswith(f"/{resource_id}")
                    )
                    if text_ok and rid_ok:
                        return AssertResult(
                            ok=True,
                            matched=True,
                            matched_ref=node.ref,
                            elapsed_sec=round(time.monotonic() - start, 3),
                        )

            elapsed = time.monotonic() - start
            remaining = timeout_sec - elapsed
            if remaining <= 0:
                return AssertResult(
                    ok=True,
                    matched=False,
                    elapsed_sec=round(elapsed, 3),
                )
            await self._sleep(min(poll_interval_sec, remaining))

    async def logs(
        self,
        *,
        package: str,
        max_lines: int = _MAX_LOG_LINES,
        level: LogLevel = "W",
        since_seconds: int = 60,
    ) -> LogsResult:
        valid_pkg = validate_package_name(package)
        limit = min(max(max_lines, 1), _MAX_LOG_LINES)
        if since_seconds <= 0:
            raise McpToolError(
                ErrorCode.INVALID_INPUT,
                "since_seconds must be a positive integer.",
            )

        since_args: list[str] = []
        date_res = await self._runner.run(["shell", "date", "+%s"], timeout=4.0)
        date_str = date_res.stdout.strip() if date_res.returncode == 0 else ""
        if date_str.isdigit():
            since_epoch = max(0, int(date_str) - since_seconds)
            since_args = ["-T", f"{since_epoch}.000"]

        pid_res = await self._runner.run(["shell", "pidof", "-s", valid_pkg], timeout=6.0)
        pid_str = pid_res.stdout.strip() if pid_res.returncode == 0 else ""

        if pid_str.isdigit():
            pid = int(pid_str)
            process_running = True
            log_res = await self._runner.run(
                [
                    "shell",
                    "logcat",
                    "-d",
                    *since_args,
                    f"--pid={pid}",
                    f"*:{level}",
                    "AndroidRuntime:E",
                ],
                timeout=10.0,
            )
            if log_res.returncode != 0:
                err_msg = log_res.stderr.strip() or log_res.stdout.strip()
                raise McpToolError(
                    ErrorCode.ADB_COMMAND_FAILED,
                    f"logcat failed for pid {pid}: {err_msg}",
                )
            raw_lines = [line for line in log_res.stdout.splitlines() if line.strip()]
        else:
            # Post-crash fallback when the process already exited.
            pid = None
            process_running = False
            log_res = await self._runner.run(
                [
                    "shell",
                    "logcat",
                    "-d",
                    *since_args,
                    "-t",
                    "200",
                    "AndroidRuntime:E",
                    f"*:{level}",
                ],
                timeout=10.0,
            )
            if log_res.returncode != 0:
                raise McpToolError(
                    ErrorCode.ADB_COMMAND_FAILED,
                    f"post-crash logcat failed: {log_res.stderr.strip() or log_res.stdout.strip()}",
                )
            all_lines = [line for line in log_res.stdout.splitlines() if line.strip()]
            raw_lines = _filter_post_crash_lines(all_lines, valid_pkg)

        truncated = len(raw_lines) > limit
        capped = raw_lines[-limit:] if truncated else raw_lines
        formatted = [_truncate_log_line(line) for line in capped]

        return LogsResult(
            ok=True,
            package=valid_pkg,
            pid=pid,
            process_running=process_running,
            lines=formatted,
            truncated=truncated,
        )

    async def screenshot(
        self,
        *,
        max_width: int = _MAX_SCREENSHOT_WIDTH,
        quality: int = 75,
    ) -> ScreenshotResult:
        target_width = min(max(max_width, _MIN_SCREENSHOT_WIDTH), _MAX_SCREENSHOT_WIDTH)
        target_quality = min(max(quality, _MIN_JPEG_QUALITY), _MAX_JPEG_QUALITY)

        png_bytes = await self._backend.capture_screenshot_png()
        try:
            with Image.open(io.BytesIO(png_bytes)) as img:
                orig_w, orig_h = img.size
                rgb = img.convert("RGB")
                if orig_w > target_width:
                    scale = target_width / orig_w
                    new_w = target_width
                    new_h = max(1, round(orig_h * scale))
                    rgb = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
                else:
                    new_w, new_h = orig_w, orig_h

                out_dir = Path(self._settings.screenshot_dir)
                out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.chmod(out_dir, 0o700)

                jpeg_buf = io.BytesIO()
                rgb.save(jpeg_buf, format="JPEG", quality=target_quality, optimize=True)
                jpeg_bytes = jpeg_buf.getvalue()

                timestamp_ms = int(time.time() * 1000)
                out_path: Path | None = None
                for offset in range(100):
                    candidate = out_dir / f"screen_{timestamp_ms + offset}.jpg"
                    try:
                        fd = os.open(
                            candidate,
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                            0o600,
                        )
                    except FileExistsError:
                        continue
                    try:
                        with os.fdopen(fd, "wb") as handle:
                            handle.write(jpeg_bytes)
                    except Exception:
                        candidate.unlink(missing_ok=True)
                        raise
                    out_path = candidate
                    break
                if out_path is None:
                    raise OSError("Failed to allocate unique screenshot filename")
                _rotate_screenshots(out_dir)
        except (UnidentifiedImageError, OSError) as exc:
            raise McpToolError(
                ErrorCode.ADB_COMMAND_FAILED,
                f"Failed to decode or save screenshot image: {exc}",
            ) from exc

        file_size = out_path.stat().st_size
        return ScreenshotResult(
            ok=True,
            file_path=str(out_path),
            width=new_w,
            height=new_h,
            bytes=file_size,
            original_width=orig_w,
            original_height=orig_h,
        )
