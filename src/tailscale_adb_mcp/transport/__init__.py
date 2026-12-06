"""ADB and Tailscale transport abstractions."""

from tailscale_adb_mcp.transport.runner import AdbResult, AdbRunner, SubprocessAdbRunner
from tailscale_adb_mcp.transport.tailscale import (
    TailscaleResolver,
    connect_device,
    disconnect_device,
    list_adb_devices,
)

__all__ = [
    "AdbResult",
    "AdbRunner",
    "SubprocessAdbRunner",
    "TailscaleResolver",
    "connect_device",
    "disconnect_device",
    "list_adb_devices",
]
