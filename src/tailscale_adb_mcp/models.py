"""Pydantic v2 input/output contracts for all Phase 1 MCP tools."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from tailscale_adb_mcp.errors import ToolError

ActionType = Literal["tap", "type", "swipe", "back", "launch", "force_stop"]
LogLevel = Literal["V", "D", "I", "W", "E"]


class UiNode(BaseModel):
    ref: str
    role: str
    text: str = ""
    content_desc: str = ""
    resource_id: str = ""
    bounds: tuple[int, int, int, int]
    center: tuple[int, int]
    clickable: bool = False
    editable: bool = False
    checked: bool = False


class ConnectResult(BaseModel):
    ok: bool
    serial: str | None = None
    android_version: str | None = None
    connected: bool = False
    error: ToolError | None = None


class DisconnectResult(BaseModel):
    ok: bool
    disconnected: str | None = None
    remaining_devices: list[str] = Field(default_factory=list)
    error: ToolError | None = None


class SnapshotResult(BaseModel):
    ok: bool
    snapshot_id: str | None = None
    expires_at: float | None = None
    current_focus_package: str | None = None
    focused_app_package: str | None = None
    screen_size: tuple[int, int] | None = None
    nodes: list[UiNode] = Field(default_factory=list)
    warning: str | None = None
    error: ToolError | None = None


class ActResult(BaseModel):
    ok: bool
    executed_action: str | None = None
    current_focus_package: str | None = None
    error: ToolError | None = None


class AssertResult(BaseModel):
    ok: bool
    matched: bool = False
    matched_ref: str | None = None
    elapsed_sec: float = 0.0
    error: ToolError | None = None


class LogsResult(BaseModel):
    ok: bool
    package: str | None = None
    pid: int | None = None
    process_running: bool = False
    lines: list[str] = Field(default_factory=list)
    truncated: bool = False
    error: ToolError | None = None


class ScreenshotResult(BaseModel):
    ok: bool
    file_path: str | None = None
    width: int | None = None
    height: int | None = None
    bytes: int | None = None
    original_width: int | None = None
    original_height: int | None = None
    error: ToolError | None = None


class InstallResult(BaseModel):
    ok: bool
    package_name: str | None = None
    apk_path: str | None = None
    output: str | None = None
    error: ToolError | None = None


class PushResult(BaseModel):
    ok: bool
    local_path: str | None = None
    remote_path: str | None = None
    bytes_transferred: int | None = None
    error: ToolError | None = None
