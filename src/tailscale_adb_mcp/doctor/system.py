"""Read-only system diagnostics parser (RAM/ZRAM, top PSS processes, thermals, /data, uptime)."""

from __future__ import annotations

import re

from tailscale_adb_mcp.doctor._common import run_readonly_shell, sanitize_text
from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.models import (
    ProcessMemoryEntry,
    StorageInfo,
    SystemReport,
    ThermalZoneEntry,
)
from tailscale_adb_mcp.transport.runner import AdbRunner

_MAX_TOP_PROCESSES = 10
_MAX_THERMAL_ZONES = 12

_MEMINFO_KV_RE = re.compile(r"^([A-Za-z0-9_()]+):\s+(\d+)\s*kB", re.MULTILINE)
_PSS_LINE_RE = re.compile(r"^\s*([\d,]+)\s*K:\s+(.+?)(?:\s+\(pid\s+(\d+)[^)]*\))?\s*$")
_THERMAL_RE = re.compile(
    r"Temperature\{mValue=(-?\d+(?:\.\d+)?),\s*mType=(-?\d+),\s*mName=([^,}]+),\s*mStatus=(-?\d+)\}"
)

_THERMAL_TYPE_MAP = {
    0: "cpu",
    1: "gpu",
    2: "battery",
    3: "skin",
    4: "power_amplifier",
    5: "bcl_voltage",
    6: "bcl_current",
    7: "bcl_percentage",
    8: "npu",
    9: "tpu",
    10: "display",
    11: "modem",
    12: "soc",
    13: "wifi",
    14: "camera",
    15: "flashlight",
    16: "speaker",
    17: "ambient",
    18: "usb_port",
}


def parse_uptime(output: str) -> str | None:
    """Return a sanitized single-line uptime summary or None."""
    for line in output.splitlines():
        cleaned = sanitize_text(line, max_len=128)
        if cleaned:
            return cleaned
    return None


def parse_proc_meminfo(
    output: str,
) -> tuple[float | None, float | None, float | None, float | None, float | None]:
    """Parse `/proc/meminfo` into (ram_total, ram_avail, ram_used, zram_total, zram_used) in MB."""
    values_kb: dict[str, int] = {}
    for match in _MEMINFO_KV_RE.finditer(output):
        values_kb[match.group(1)] = int(match.group(2))

    mem_total = values_kb.get("MemTotal")
    mem_avail = values_kb.get("MemAvailable")
    if mem_avail is None and "MemFree" in values_kb:
        mem_avail = (
            values_kb["MemFree"]
            + values_kb.get("Buffers", 0)
            + values_kb.get("Cached", 0)
        )

    ram_total_mb = round(mem_total / 1024.0, 1) if mem_total is not None else None
    ram_avail_mb = round(mem_avail / 1024.0, 1) if mem_avail is not None else None
    ram_used_mb = (
        round(max(mem_total - mem_avail, 0) / 1024.0, 1)
        if mem_total is not None and mem_avail is not None
        else None
    )

    swap_total = values_kb.get("SwapTotal")
    swap_free = values_kb.get("SwapFree")
    zram_total_mb = round(swap_total / 1024.0, 1) if swap_total is not None else None
    zram_used_mb = (
        round(max(swap_total - swap_free, 0) / 1024.0, 1)
        if swap_total is not None and swap_free is not None
        else None
    )

    return ram_total_mb, ram_avail_mb, ram_used_mb, zram_total_mb, zram_used_mb


def parse_top_processes_meminfo(output: str, *, top_n: int = 10) -> list[ProcessMemoryEntry]:
    """Parse top processes by PSS from `dumpsys meminfo`, strictly capped to <= 10."""
    limit = min(max(top_n, 1), _MAX_TOP_PROCESSES)
    entries: list[ProcessMemoryEntry] = []
    in_section = False

    for line in output.splitlines():
        stripped = line.strip()
        if not in_section:
            if stripped.startswith("Total PSS by process:"):
                in_section = True
            continue

        if not stripped or stripped.startswith("Total PSS by "):
            break

        match = _PSS_LINE_RE.match(line)
        if not match:
            continue

        kb_str, raw_name, pid_str = match.group(1), match.group(2), match.group(3)
        name = sanitize_text(raw_name, max_len=96)
        if not name:
            continue

        try:
            pss_kb = int(kb_str.replace(",", ""))
        except ValueError:
            continue

        pid = int(pid_str) if pid_str is not None else None
        entries.append(
            ProcessMemoryEntry(
                name=name,
                pid=pid,
                pss_mb=round(pss_kb / 1024.0, 1),
            )
        )
        if len(entries) >= limit:
            break

    return entries


def parse_thermalservice(
    output: str,
    *,
    max_zones: int = _MAX_THERMAL_ZONES,
) -> list[ThermalZoneEntry]:
    """Parse thermal sensors from `dumpsys thermalservice`, strictly capped to <= 12."""
    limit = min(max(max_zones, 1), _MAX_THERMAL_ZONES)

    # Prefer `Current temperatures from HAL:` when present to avoid stale/threshold entries.
    lines_to_scan: list[str] = []
    in_hal_section = False
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("Current temperatures from HAL:"):
            in_hal_section = True
            continue
        if in_hal_section:
            if stripped and not line.startswith((" ", "\t")) and stripped.endswith(":"):
                break
            lines_to_scan.append(line)

    source_text = "\n".join(lines_to_scan) if lines_to_scan else output

    zones: list[ThermalZoneEntry] = []
    seen: set[tuple[str, str | None]] = set()
    for match in _THERMAL_RE.finditer(source_text):
        raw_val, raw_type, raw_name, raw_status = match.groups()
        name = sanitize_text(raw_name, max_len=64)
        if not name:
            continue
        try:
            value_c = round(float(raw_val), 1)
            type_code = int(raw_type)
            status = int(raw_status)
        except ValueError:
            continue

        type_label = _THERMAL_TYPE_MAP.get(type_code, f"type_{type_code}")
        key = (name, type_label)
        if key in seen:
            continue
        seen.add(key)

        zones.append(
            ThermalZoneEntry(
                name=name,
                type=type_label,
                value_c=value_c,
                status=status,
            )
        )
        if len(zones) >= limit:
            break

    return zones


def parse_df_data(output: str) -> StorageInfo | None:
    """Parse `df -k /data` output into a compact StorageInfo model."""
    tokens_after_header: list[str] = []
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in lines:
        if line.lower().startswith("filesystem"):
            continue
        parts = line.split()
        if len(parts) >= 6:
            tokens_after_header = parts
            break
        tokens_after_header.extend(parts)

    if len(tokens_after_header) < 6:
        return None

    try:
        total_kb = int(tokens_after_header[1])
        used_kb = int(tokens_after_header[2])
        avail_kb = int(tokens_after_header[3])
    except ValueError:
        return None

    pct_raw = tokens_after_header[4].rstrip("%")
    try:
        use_percent = int(pct_raw)
    except ValueError:
        use_percent = None

    mount_point = sanitize_text(tokens_after_header[5], max_len=64) or "/data"
    kb_per_gb = 1024.0 * 1024.0

    return StorageInfo(
        mount_point=mount_point,
        total_gb=round(total_kb / kb_per_gb, 2),
        used_gb=round(used_kb / kb_per_gb, 2),
        available_gb=round(avail_kb / kb_per_gb, 2),
        use_percent=use_percent,
    )


async def get_system_report(runner: AdbRunner, top_n: int = 10) -> SystemReport:
    """Collect read-only RAM/ZRAM, top PSS processes, thermals, /data storage, and uptime."""
    clamped_top_n = min(max(top_n, 1), _MAX_TOP_PROCESSES)

    commands: list[tuple[str, list[str], float]] = [
        ("uptime", ["uptime"], 6.0),
        ("meminfo_proc", ["cat", "/proc/meminfo"], 6.0),
        ("meminfo_dumpsys", ["dumpsys", "meminfo"], 12.0),
        ("thermalservice", ["dumpsys", "thermalservice"], 8.0),
        ("df_data", ["df", "-k", "/data"], 6.0),
    ]

    outputs: dict[str, str] = {}
    first_error: McpToolError | None = None

    for key, shell_args, timeout in commands:
        try:
            outputs[key] = await run_readonly_shell(
                runner,
                shell_args,
                context=f"system diagnostics ({key})",
                timeout=timeout,
            )
        except McpToolError as exc:
            if exc.error.code == ErrorCode.DEVICE_OFFLINE:
                raise
            if first_error is None:
                first_error = exc
            outputs[key] = ""

    if not any(outputs.values()) and first_error is not None:
        raise first_error

    ram_total, ram_avail, ram_used, zram_total, zram_used = parse_proc_meminfo(
        outputs.get("meminfo_proc", "")
    )

    return SystemReport(
        ok=True,
        uptime=parse_uptime(outputs.get("uptime", "")),
        ram_total_mb=ram_total,
        ram_available_mb=ram_avail,
        ram_used_mb=ram_used,
        zram_total_mb=zram_total,
        zram_used_mb=zram_used,
        top_processes=parse_top_processes_meminfo(
            outputs.get("meminfo_dumpsys", ""),
            top_n=clamped_top_n,
        ),
        thermal_zones=parse_thermalservice(
            outputs.get("thermalservice", ""),
            max_zones=_MAX_THERMAL_ZONES,
        ),
        data_storage=parse_df_data(outputs.get("df_data", "")),
    )
