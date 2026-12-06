"""Read-only `dumpsys battery` diagnostics parser."""

from __future__ import annotations

import re

from tailscale_adb_mcp.doctor._common import run_readonly_shell, sanitize_text
from tailscale_adb_mcp.models import BatteryReport
from tailscale_adb_mcp.transport.runner import AdbRunner

_STATUS_MAP = {
    1: "unknown",
    2: "charging",
    3: "discharging",
    4: "not_charging",
    5: "full",
}

_HEALTH_MAP = {
    1: "unknown",
    2: "good",
    3: "overheat",
    4: "dead",
    5: "over_voltage",
    6: "unspecified_failure",
    7: "cold",
}

_INT_RE = re.compile(r"-?\d+")


def _parse_int(raw: str) -> int | None:
    match = _INT_RE.search(raw)
    if not match:
        return None
    try:
        return int(match.group(0))
    except ValueError:
        return None


def _parse_bool(raw: str) -> bool | None:
    lower = raw.strip().lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    return None


def _normalize_capacity_mah(raw_val: int) -> int | None:
    if raw_val <= 0:
        return None
    # Android HALs report full/design capacity either in uAh (e.g. 5000000) or mAh (e.g. 5000).
    if raw_val >= 100_000:
        return round(raw_val / 1000)
    return raw_val


def _normalize_voltage_mv(raw_val: int) -> int | None:
    if raw_val <= 0:
        return None
    if raw_val >= 100_000:
        return round(raw_val / 1000)
    return raw_val


def parse_battery_dumpsys(output: str) -> BatteryReport:
    """Parse `dumpsys battery` output into a compact, resilient BatteryReport."""
    level_percent: int | None = None
    soh_percent: int | None = None
    cycle_count: int | None = None
    temperature_c: float | None = None
    voltage_mv: int | None = None
    status: str | None = None
    health: str | None = None
    full_capacity_mah: int | None = None
    design_capacity_mah: int | None = None
    present: bool | None = None

    plugged_sources: list[str] = []
    saw_powered_field = False

    for line in output.splitlines():
        if ":" not in line:
            continue
        raw_key, raw_val = line.split(":", 1)
        key = raw_key.strip().lower()
        val = raw_val.strip()
        if not val:
            continue

        if key == "ac powered":
            saw_powered_field = True
            if _parse_bool(val) is True:
                plugged_sources.append("ac")
        elif key == "usb powered":
            saw_powered_field = True
            if _parse_bool(val) is True:
                plugged_sources.append("usb")
        elif key == "wireless powered":
            saw_powered_field = True
            if _parse_bool(val) is True:
                plugged_sources.append("wireless")
        elif key == "dock powered":
            saw_powered_field = True
            if _parse_bool(val) is True:
                plugged_sources.append("dock")
        elif key == "present":
            present = _parse_bool(val)
        elif key == "level":
            parsed = _parse_int(val)
            if parsed is not None and 0 <= parsed <= 100:
                level_percent = parsed
        elif key == "temperature":
            parsed = _parse_int(val)
            if parsed is not None:
                temperature_c = round(parsed / 10.0, 1)
        elif key == "voltage":
            parsed = _parse_int(val)
            if parsed is not None:
                voltage_mv = _normalize_voltage_mv(parsed)
        elif key == "status":
            parsed = _parse_int(val)
            if parsed is not None:
                status = _STATUS_MAP.get(parsed, f"code_{parsed}")
            else:
                status = sanitize_text(val.lower(), max_len=32) or None
        elif key == "health":
            parsed = _parse_int(val)
            if parsed is not None:
                health = _HEALTH_MAP.get(parsed, f"code_{parsed}")
            else:
                health = sanitize_text(val.lower(), max_len=32) or None
        elif key in {"cycle count", "battery cycle count", "mcyclecount"}:
            parsed = _parse_int(val)
            if parsed is not None and parsed >= 0:
                cycle_count = parsed
        elif key in {"state of health", "battery state of health", "soh"}:
            parsed = _parse_int(val)
            if parsed is not None and 0 <= parsed <= 100:
                soh_percent = parsed
        elif key in {"full capacity", "full charge capacity", "battery full capacity"}:
            parsed = _parse_int(val)
            if parsed is not None:
                full_capacity_mah = _normalize_capacity_mah(parsed)
        elif key in {"full design", "design capacity", "full design capacity"}:
            parsed = _parse_int(val)
            if parsed is not None:
                design_capacity_mah = _normalize_capacity_mah(parsed)

    plugged: str | None = None
    if plugged_sources:
        plugged = "+".join(plugged_sources)
    elif saw_powered_field:
        plugged = "none"

    return BatteryReport(
        ok=True,
        level_percent=level_percent,
        state_of_health_percent=soh_percent,
        cycle_count=cycle_count,
        temperature_c=temperature_c,
        voltage_mv=voltage_mv,
        status=status,
        plugged=plugged,
        health=health,
        full_capacity_mah=full_capacity_mah,
        design_capacity_mah=design_capacity_mah,
        present=present,
    )


async def get_battery_report(runner: AdbRunner) -> BatteryReport:
    """Collect read-only battery diagnostics from `dumpsys battery`."""
    output = await run_readonly_shell(
        runner,
        ["dumpsys", "battery"],
        context="battery diagnostics",
        timeout=8.0,
    )
    return parse_battery_dumpsys(output)
