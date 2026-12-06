"""Tailscale peer IP resolution and ADB Wireless Debugging connection management."""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.models import ConnectResult, DisconnectResult
from tailscale_adb_mcp.transport.runner import AdbRunner

if TYPE_CHECKING:
    from tailscale_adb_mcp.harness.ref_cache import RefCache

_HOST_RE = re.compile(r"^[a-zA-Z0-9._:-]+$")
_CONNECTION_FAILURE_MARKERS = (
    "connection refused",
    "failed to connect",
    "cannot connect",
    "unable to connect",
    "no route to host",
    "network is unreachable",
    "failed to resolve",
)


def _validate_host(host: str) -> str:
    cleaned = host.strip()
    if not cleaned or not _HOST_RE.match(cleaned) or cleaned.startswith("-"):
        raise McpToolError(
            ErrorCode.INVALID_INPUT,
            f"Invalid host value: {host!r}",
            hint="Provide a valid IPv4/IPv6 address or Tailscale hostname.",
        )
    return cleaned


def _validate_port(port: int) -> int:
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        raise McpToolError(
            ErrorCode.INVALID_INPUT,
            f"Invalid TCP port: {port!r}",
            hint="Port must be an integer between 1 and 65535.",
        )
    return port


def _pick_ipv4(ips: list[Any]) -> str | None:
    for item in ips:
        if not isinstance(item, str):
            continue
        try:
            addr = ipaddress.ip_address(item)
        except ValueError:
            continue
        if isinstance(addr, ipaddress.IPv4Address):
            return item
    return None


class TailscaleResolver:
    """Dynamically resolves a phone's Tailscale IPv4 address from `tailscale status --json`."""

    def __init__(self, runner: AdbRunner, tailscale_binary: str = "tailscale") -> None:
        self._runner = runner
        self._tailscale_binary = tailscale_binary

    async def resolve_ip(self, device_hint: str) -> str:
        hint_norm = device_hint.strip().lower().rstrip(".")
        if not hint_norm:
            raise McpToolError(
                ErrorCode.INVALID_INPUT,
                "TAILSCALE_ADB_DEVICE_HINT is empty and no host was provided.",
                hint="Set TAILSCALE_ADB_DEVICE_HINT or pass host explicitly to android_connect.",
            )

        res = await self._runner.run_command(
            [self._tailscale_binary, "status", "--json"],
            timeout=10.0,
        )
        if res.returncode != 0:
            raise McpToolError(
                ErrorCode.DEVICE_OFFLINE,
                f"Failed to query Tailscale status: {res.stderr.strip() or res.stdout.strip()}",
                hint="Ensure tailscaled is running and authenticated.",
            )

        try:
            payload = json.loads(res.stdout)
        except json.JSONDecodeError as exc:
            raise McpToolError(
                ErrorCode.DEVICE_OFFLINE,
                f"Invalid JSON from tailscale status: {exc}",
            ) from exc

        peers = payload.get("Peer")
        if not isinstance(peers, dict):
            raise McpToolError(
                ErrorCode.DEVICE_OFFLINE,
                "No Tailscale peers found in tailscale status output.",
            )

        for peer in peers.values():
            if not isinstance(peer, dict):
                continue
            hostname = str(peer.get("HostName", "")).strip().lower()
            dns_name = str(peer.get("DNSName", "")).strip().lower().rstrip(".")
            dns_short = dns_name.split(".", 1)[0] if dns_name else ""
            if hint_norm in {hostname, dns_name, dns_short}:
                if peer.get("Online") is False:
                    raise McpToolError(
                        ErrorCode.DEVICE_OFFLINE,
                        f"Tailscale peer '{device_hint}' is currently offline.",
                        hint="Verify Tailscale is active on the Android device.",
                    )
                ips = peer.get("TailscaleIPs")
                ip = _pick_ipv4(ips) if isinstance(ips, list) else None
                if not ip:
                    raise McpToolError(
                        ErrorCode.DEVICE_OFFLINE,
                        f"Tailscale peer '{device_hint}' has no IPv4 address.",
                    )
                return ip

        raise McpToolError(
            ErrorCode.DEVICE_OFFLINE,
            f"Tailscale peer matching '{device_hint}' not found.",
            hint="Check TAILSCALE_ADB_DEVICE_HINT against `tailscale status`.",
        )


async def list_adb_devices(runner: AdbRunner) -> list[tuple[str, str]]:
    """Parse `adb devices` into a list of (serial, state) pairs."""
    res = await runner.run(["devices"], timeout=8.0)
    if res.returncode != 0:
        raise McpToolError(
            ErrorCode.ADB_COMMAND_FAILED,
            f"adb devices failed: {res.stderr.strip() or res.stdout.strip()}",
        )
    devices: list[tuple[str, str]] = []
    for raw_line in res.stdout.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1]))
    return devices


def _connect_output_failed(output: str) -> bool:
    lower = output.lower()
    return any(marker in lower for marker in _CONNECTION_FAILURE_MARKERS)


async def connect_device(
    runner: AdbRunner,
    settings: Settings,
    port: int,
    host: str | None = None,
) -> ConnectResult:
    """Connect to an Android device over Tailscale ADB, recovering from stale offline state."""
    valid_port = _validate_port(port)

    if host is not None:
        resolved_host = _validate_host(host)
    else:
        if not settings.device_hint:
            raise McpToolError(
                ErrorCode.INVALID_INPUT,
                "No host provided and TAILSCALE_ADB_DEVICE_HINT is not configured.",
                hint="Pass host explicitly or set TAILSCALE_ADB_DEVICE_HINT.",
            )
        resolver = TailscaleResolver(runner, tailscale_binary=settings.tailscale_binary)
        resolved_host = await resolver.resolve_ip(settings.device_hint)

    serial = f"{resolved_host}:{valid_port}"

    # Clean up pre-existing offline entry for this serial (never call adb kill-server).
    existing = dict(await list_adb_devices(runner))
    if existing.get(serial) == "offline":
        await runner.run(["disconnect", serial], timeout=8.0)

    connect_res = await runner.run(["connect", serial], timeout=10.0)
    combined = f"{connect_res.stdout}\n{connect_res.stderr}".strip()
    if connect_res.returncode != 0 or _connect_output_failed(combined):
        raise McpToolError(
            ErrorCode.DEVICE_OFFLINE,
            f"Could not connect to {serial}: {combined or 'connection failed'}",
            hint=(
                "Wireless Debugging port may have changed. Check the phone and call "
                "android_connect(port=<new_port>), or use port 5555 if adb tcpip 5555 is active."
            ),
            details={"serial": serial},
        )

    # Verify device state; if offline, perform exactly one disconnect + reconnect recovery.
    devices = dict(await list_adb_devices(runner))
    if devices.get(serial) == "offline":
        await runner.run(["disconnect", serial], timeout=8.0)
        retry_res = await runner.run(["connect", serial], timeout=10.0)
        retry_combined = f"{retry_res.stdout}\n{retry_res.stderr}".strip()
        if retry_res.returncode != 0 or _connect_output_failed(retry_combined):
            raise McpToolError(
                ErrorCode.DEVICE_OFFLINE,
                f"Reconnect to {serial} failed after offline recovery: {retry_combined}",
                hint="Re-enable Wireless Debugging and call android_connect(port=<new_port>).",
                details={"serial": serial},
            )
        devices = dict(await list_adb_devices(runner))

    state = devices.get(serial)
    if state != "device":
        raise McpToolError(
            ErrorCode.DEVICE_OFFLINE,
            f"Device {serial} is not ready (state={state or 'missing'}).",
            hint=(
                "Authorize debugging on the device or reconnect with "
                "android_connect(port=<port>)."
            ),
            details={"serial": serial, "state": state or "missing"},
        )

    runner.set_active_serial(serial)
    ver_res = await runner.run(["shell", "getprop", "ro.build.version.release"], timeout=8.0)
    android_version = ver_res.stdout.strip() if ver_res.returncode == 0 else None

    return ConnectResult(
        ok=True,
        serial=serial,
        android_version=android_version or None,
        connected=True,
    )


async def disconnect_device(
    runner: AdbRunner,
    ref_cache: RefCache,
    serial: str | None = None,
    *,
    on_disconnect: Callable[[], None] | None = None,
) -> DisconnectResult:
    """Disconnect the active or specified ADB serial and invalidate the UI ref cache."""
    target = serial.strip() if serial is not None else runner.active_serial
    if serial is not None and not target:
        raise McpToolError(ErrorCode.INVALID_INPUT, "Serial cannot be an empty string.")
    if target is not None and (not _HOST_RE.match(target) or target.startswith("-")):
        raise McpToolError(ErrorCode.INVALID_INPUT, f"Invalid ADB serial: {target!r}")

    disconnected: str | None = None
    if target is not None:
        res = await runner.run(["disconnect", target], timeout=8.0)
        if res.returncode != 0:
            raise McpToolError(
                ErrorCode.ADB_COMMAND_FAILED,
                f"adb disconnect {target} failed: {res.stderr.strip() or res.stdout.strip()}",
            )
        disconnected = target
        if runner.active_serial == target:
            runner.set_active_serial(None)

    ref_cache.invalidate()
    if on_disconnect is not None:
        on_disconnect()
    remaining = [
        dev_serial
        for dev_serial, state in await list_adb_devices(runner)
        if state == "device"
    ]
    return DisconnectResult(
        ok=True,
        disconnected=disconnected,
        remaining_devices=remaining,
    )
