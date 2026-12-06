"""MCP stdio server entrypoint and Android tool registration."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from tailscale_adb_mcp.config import Settings
from tailscale_adb_mcp.doctor import (
    get_battery_report,
    get_radio_report,
    get_system_report,
)
from tailscale_adb_mcp.errors import McpToolError
from tailscale_adb_mcp.harness.actions import AndroidHarness
from tailscale_adb_mcp.harness.backend import UiBackend, create_ui_backend
from tailscale_adb_mcp.harness.files import install_apk, push_file
from tailscale_adb_mcp.harness.ref_cache import RefCache
from tailscale_adb_mcp.models import (
    ActionType,
    ActResult,
    AssertResult,
    BatteryReport,
    ConnectResult,
    DisconnectResult,
    InstallResult,
    LogLevel,
    LogsResult,
    PushResult,
    RadioReport,
    ScreenshotResult,
    SnapshotResult,
    SystemReport,
)
from tailscale_adb_mcp.transport.runner import AdbRunner, SubprocessAdbRunner
from tailscale_adb_mcp.transport.tailscale import connect_device, disconnect_device


def create_server(
    *,
    settings: Settings | None = None,
    runner: AdbRunner | None = None,
    backend: UiBackend | None = None,
    ref_cache: RefCache | None = None,
) -> MCPServer:
    """Create and configure the MCP server with all Android automation and doctor tools."""
    cfg = settings or Settings()
    adb_runner = runner or SubprocessAdbRunner(adb_binary=cfg.adb_binary)
    ui_backend = backend or create_ui_backend(cfg, adb_runner)
    cache = ref_cache or RefCache()
    harness = AndroidHarness(adb_runner, ui_backend, cfg, cache)

    mcp = MCPServer("tailscale-adb-mcp")

    @mcp.tool()
    async def android_connect(port: int, host: str | None = None) -> ConnectResult:
        """Connect to the Android device over Tailscale ADB Wireless Debugging."""
        try:
            return await connect_device(adb_runner, cfg, port=port, host=host)
        except McpToolError as exc:
            return ConnectResult(ok=False, error=exc.error)

    @mcp.tool()
    async def android_disconnect(serial: str | None = None) -> DisconnectResult:
        """Disconnect the active or specified ADB serial and clear cached UI refs."""
        try:
            return await disconnect_device(
                adb_runner,
                cache,
                serial=serial,
                on_disconnect=getattr(ui_backend, "reset", None),
            )
        except McpToolError as exc:
            return DisconnectResult(ok=False, error=exc.error)

    @mcp.tool()
    async def android_snapshot(
        max_nodes: int = 60,
        include_non_interactive: bool = False,
    ) -> SnapshotResult:
        """Capture a compact UI node tree (@e1..@eN, max 60 nodes) with focus metadata."""
        try:
            return await harness.snapshot(
                max_nodes=max_nodes,
                include_non_interactive=include_non_interactive,
            )
        except McpToolError as exc:
            return SnapshotResult(ok=False, error=exc.error)

    @mcp.tool()
    async def android_act(
        action: ActionType,
        ref: str | None = None,
        text: str | None = None,
        package: str | None = None,
        swipe_coords: tuple[int, int, int, int] | None = None,
        allow_system_dialog: bool = False,
        allow_top_bar: bool = False,
    ) -> ActResult:
        """Execute a safety-checked UI or lifecycle action and invalidate @eN refs."""
        try:
            return await harness.act(
                action=action,
                ref=ref,
                text=text,
                package=package,
                swipe_coords=swipe_coords,
                allow_system_dialog=allow_system_dialog,
                allow_top_bar=allow_top_bar,
            )
        except McpToolError as exc:
            return ActResult(ok=False, error=exc.error)

    @mcp.tool()
    async def android_assert(
        text: str | None = None,
        resource_id: str | None = None,
        package: str | None = None,
        timeout_sec: float = 5.0,
        poll_interval_sec: float = 0.8,
    ) -> AssertResult:
        """Poll UI hierarchy for a target element while watching logcat for crashes/ANRs."""
        try:
            return await harness.assert_ui(
                text=text,
                resource_id=resource_id,
                package=package,
                timeout_sec=timeout_sec,
                poll_interval_sec=poll_interval_sec,
            )
        except McpToolError as exc:
            return AssertResult(ok=False, error=exc.error)

    @mcp.tool()
    async def android_logs(
        package: str,
        max_lines: int = 80,
        level: LogLevel = "W",
        since_seconds: int = 60,
    ) -> LogsResult:
        """Fetch capped logcat output for a package (with post-crash fallback if exited)."""
        try:
            return await harness.logs(
                package=package,
                max_lines=max_lines,
                level=level,
                since_seconds=since_seconds,
            )
        except McpToolError as exc:
            return LogsResult(ok=False, error=exc.error)

    @mcp.tool()
    async def android_screenshot(
        max_width: int = 720,
        quality: int = 75,
    ) -> ScreenshotResult:
        """Capture a resized JPEG screenshot to disk (max width 720px, no base64)."""
        try:
            return await harness.screenshot(max_width=max_width, quality=quality)
        except McpToolError as exc:
            return ScreenshotResult(ok=False, error=exc.error)

    @mcp.tool()
    async def android_install(
        apk_path: str,
        grant_permissions: bool = False,
    ) -> InstallResult:
        """Verify APK packageName against Safety Layer and install with `adb install -r`."""
        try:
            return await install_apk(
                adb_runner,
                cfg,
                cache,
                apk_path=apk_path,
                grant_permissions=grant_permissions,
            )
        except McpToolError as exc:
            return InstallResult(ok=False, error=exc.error)

    @mcp.tool()
    async def android_push(
        local_path: str,
        remote_path: str,
    ) -> PushResult:
        """Push a local file into a strictly allowlisted remote Android directory."""
        try:
            return await push_file(
                adb_runner,
                cfg,
                local_path=local_path,
                remote_path=remote_path,
            )
        except McpToolError as exc:
            return PushResult(ok=False, error=exc.error)

    @mcp.tool()
    async def android_doctor_battery() -> BatteryReport:
        """Read-only battery diagnostics (level, SOH, cycles, temp, voltage, charging state)."""
        try:
            return await get_battery_report(adb_runner)
        except McpToolError as exc:
            return BatteryReport(ok=False, error=exc.error)

    @mcp.tool()
    async def android_doctor_radio() -> RadioReport:
        """Read-only anonymized cellular radio diagnostics (bands, RSRP/RSRQ/SINR, CA)."""
        try:
            return await get_radio_report(adb_runner)
        except McpToolError as exc:
            return RadioReport(ok=False, error=exc.error)

    @mcp.tool()
    async def android_doctor_system(top_n: int = 10) -> SystemReport:
        """Read-only system health report (RAM/ZRAM, top <=10 PSS processes, thermals, /data)."""
        try:
            return await get_system_report(adb_runner, top_n=top_n)
        except McpToolError as exc:
            return SystemReport(ok=False, error=exc.error)

    return mcp


def main() -> None:
    """Run the tailscale-adb-mcp server over stdio."""
    server = create_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
