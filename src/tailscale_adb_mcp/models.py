"""Pydantic v2 input/output contracts for Phase 1 & Phase 2 MCP tools."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, model_serializer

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

    @model_serializer(mode="wrap")
    def _serialize_compact(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Omit empty strings and False flags to keep snapshot payloads compact for LLMs."""
        data = handler(self)
        return {
            key: val
            for key, val in data.items()
            if key in {"ref", "role", "bounds", "center"} or (val != "" and val is not False)
        }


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


class BatteryReport(BaseModel):
    ok: bool
    level_percent: int | None = None
    state_of_health_percent: int | None = None
    cycle_count: int | None = None
    temperature_c: float | None = None
    voltage_mv: int | None = None
    status: str | None = None
    plugged: str | None = None
    health: str | None = None
    full_capacity_mah: int | None = None
    design_capacity_mah: int | None = None
    present: bool | None = None
    error: ToolError | None = None


class RadioReport(BaseModel):
    ok: bool
    registered: bool | None = None
    network_type: str | None = None
    bands: list[int] = Field(default_factory=list)
    earfcn: int | None = None
    bandwidth_khz: int | None = None
    rsrp_dbm: int | None = None
    rsrq_db: int | None = None
    sinr_db: int | None = None
    signal_level: int | None = None
    carrier_aggregation: bool | None = None
    error: ToolError | None = None


class ProcessMemoryEntry(BaseModel):
    name: str
    pid: int | None = None
    pss_mb: float


class ThermalZoneEntry(BaseModel):
    name: str
    type: str | None = None
    value_c: float
    status: int | None = None


class StorageInfo(BaseModel):
    mount_point: str = "/data"
    total_gb: float | None = None
    used_gb: float | None = None
    available_gb: float | None = None
    use_percent: int | None = None


class SystemReport(BaseModel):
    ok: bool
    uptime: str | None = None
    ram_total_mb: float | None = None
    ram_available_mb: float | None = None
    ram_used_mb: float | None = None
    zram_total_mb: float | None = None
    zram_used_mb: float | None = None
    top_processes: list[ProcessMemoryEntry] = Field(default_factory=list)
    thermal_zones: list[ThermalZoneEntry] = Field(default_factory=list)
    data_storage: StorageInfo | None = None
    error: ToolError | None = None
