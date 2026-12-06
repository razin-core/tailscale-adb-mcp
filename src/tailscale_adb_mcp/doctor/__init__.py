"""Phase 2 read-only Android diagnostics (`adb-doctor`)."""

from tailscale_adb_mcp.doctor.battery import get_battery_report
from tailscale_adb_mcp.doctor.radio import get_radio_report
from tailscale_adb_mcp.doctor.system import get_system_report

__all__ = [
    "get_battery_report",
    "get_radio_report",
    "get_system_report",
]
