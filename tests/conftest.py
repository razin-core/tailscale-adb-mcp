"""Shared offline test fixtures, FakeAdbRunner, and synthetic APK builder."""

from __future__ import annotations

import asyncio
import io
import struct
import zipfile
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from PIL import Image

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.transport.runner import AdbResult

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def make_test_png(width: int = 1080, height: int = 2400) -> bytes:
    img = Image.new("RGBA", (width, height), (30, 120, 200, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_axml_manifest(package_name: str, *, utf8: bool = True) -> bytes:
    """Construct a valid minimal Android Binary XML (AXML) AndroidManifest.xml."""
    strings = ["manifest", "package", package_name]
    pool_data = bytearray()
    offsets: list[int] = []

    for s in strings:
        offsets.append(len(pool_data))
        if utf8:
            raw = s.encode("utf-8")
            pool_data.append(len(s))
            pool_data.append(len(raw))
            pool_data.extend(raw)
            pool_data.append(0)
        else:
            raw = s.encode("utf-16-le")
            pool_data.extend(struct.pack("<H", len(s)))
            pool_data.extend(raw)
            pool_data.extend(b"\x00\x00")

    while len(pool_data) % 4 != 0:
        pool_data.append(0)

    strings_start = 28 + len(strings) * 4
    sp_chunk_size = strings_start + len(pool_data)
    flags = (1 << 8) if utf8 else 0
    string_pool = bytearray()
    string_pool.extend(struct.pack("<HHI", 0x0001, 28, sp_chunk_size))
    string_pool.extend(struct.pack("<IIIII", len(strings), 0, flags, strings_start, 0))
    for off in offsets:
        string_pool.extend(struct.pack("<I", off))
    string_pool.extend(pool_data)

    # Start element <manifest package="...">
    # Header: 16B (type=0x0102, header=16, size=56, line=1, comment=-1)
    # Body: 20B (ns=-1, name=0, attr_start=20, attr_size=20, count=1, id/cls/style=0)
    # Attr: 20B (ns=-1, name=1, raw_val=2, tv_size=8, res0=0, data_type=3, data=2)
    start_elem = struct.pack(
        "<HHIii" + "iiHHHHHH" + "iiiHBBi",
        0x0102,
        16,
        56,
        1,
        -1,
        -1,
        0,
        20,
        20,
        1,
        0,
        0,
        0,
        -1,
        1,
        2,
        8,
        0,
        0x03,
        2,
    )

    total_size = 8 + len(string_pool) + len(start_elem)
    header = struct.pack("<HHI", 0x0003, 8, total_size)
    return header + bytes(string_pool) + start_elem


def build_synthetic_apk(path: Path, package_name: str, *, utf8: bool = True) -> Path:
    """Create a synthetic APK ZIP containing a valid binary AndroidManifest.xml."""
    manifest = build_axml_manifest(package_name, utf8=utf8)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AndroidManifest.xml", manifest)
    return path


class FakeAdbRunner:
    """100% offline mock implementing the AdbRunner Protocol."""

    def __init__(self, serial: str | None = "100.64.0.42:5555") -> None:
        self._active_serial = serial
        self._ui_lock = asyncio.Lock()
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self._run_handlers: list[
            tuple[
                Callable[[tuple[str, ...]], bool],
                deque[AdbResult] | Callable[[tuple[str, ...]], AdbResult],
            ]
        ] = []
        self._exec_out_handlers: list[
            tuple[
                Callable[[tuple[str, ...]], bool],
                deque[bytes] | Callable[[tuple[str, ...]], bytes],
            ]
        ] = []
        self._cmd_handlers: list[
            tuple[
                Callable[[tuple[str, ...]], bool],
                deque[AdbResult] | Callable[[tuple[str, ...]], AdbResult],
            ]
        ] = []

    @property
    def ui_lock(self) -> asyncio.Lock:
        return self._ui_lock

    @property
    def active_serial(self) -> str | None:
        return self._active_serial

    def set_active_serial(self, serial: str | None) -> None:
        self._active_serial = serial

    def on_run(
        self,
        matcher: Callable[[tuple[str, ...]], bool],
        response: AdbResult | Sequence[AdbResult] | Callable[[tuple[str, ...]], AdbResult],
    ) -> None:
        if callable(response):
            self._run_handlers.append((matcher, response))
        elif isinstance(response, AdbResult):
            self._run_handlers.append((matcher, deque([response])))
        else:
            self._run_handlers.append((matcher, deque(response)))

    def on_exec_out(
        self,
        matcher: Callable[[tuple[str, ...]], bool],
        response: bytes | Sequence[bytes] | Callable[[tuple[str, ...]], bytes],
    ) -> None:
        if callable(response):
            self._exec_out_handlers.append((matcher, response))
        elif isinstance(response, bytes):
            self._exec_out_handlers.append((matcher, deque([response])))
        else:
            self._exec_out_handlers.append((matcher, deque(response)))

    def on_command(
        self,
        matcher: Callable[[tuple[str, ...]], bool],
        response: AdbResult | Sequence[AdbResult] | Callable[[tuple[str, ...]], AdbResult],
    ) -> None:
        if callable(response):
            self._cmd_handlers.append((matcher, response))
        elif isinstance(response, AdbResult):
            self._cmd_handlers.append((matcher, deque([response])))
        else:
            self._cmd_handlers.append((matcher, deque(response)))

    async def run(self, args: Sequence[str], timeout: float = 10.0) -> AdbResult:
        key = tuple(args)
        self.calls.append(("run", key))
        for matcher, handler in reversed(self._run_handlers):
            if matcher(key):
                if callable(handler):
                    return handler(key)
                if len(handler) > 1:
                    return handler.popleft()
                return handler[0]
        return AdbResult(returncode=0, stdout="", stderr="")

    async def exec_out(self, args: Sequence[str], timeout: float = 10.0) -> bytes:
        key = tuple(args)
        self.calls.append(("exec_out", key))
        for matcher, handler in reversed(self._exec_out_handlers):
            if matcher(key):
                if callable(handler):
                    return handler(key)
                if len(handler) > 1:
                    return handler.popleft()
                return handler[0]
        return b""

    async def run_command(self, argv: Sequence[str], timeout: float = 10.0) -> AdbResult:
        key = tuple(argv)
        self.calls.append(("run_command", key))
        for matcher, handler in reversed(self._cmd_handlers):
            if matcher(key):
                if callable(handler):
                    return handler(key)
                if len(handler) > 1:
                    return handler.popleft()
                return handler[0]
        return AdbResult(returncode=0, stdout="", stderr="")


@pytest.fixture
def fake_runner() -> FakeAdbRunner:
    return FakeAdbRunner()


@pytest.fixture
def default_settings(tmp_path: Path) -> Settings:
    return Settings(
        allowlist_packages=("com.example.testapp", "com.example.gcam"),
        allowlist_push_dirs=("/sdcard/Download/GCam", "/sdcard/GCam/Configs"),
        device_hint="test-android-phone",
        snapshot_ttl_sec=20.0,
        top_bar_guard_px=140,
        screenshot_dir=str(tmp_path / "screens"),
    )
