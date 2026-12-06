"""Android UI automation harness (Phase 1 MVP)."""

from tailscale_adb_mcp.harness.actions import AndroidHarness
from tailscale_adb_mcp.harness.backend import (
    AdbUiAutomatorBackend,
    UiBackend,
    create_ui_backend,
)
from tailscale_adb_mcp.harness.files import install_apk, push_file
from tailscale_adb_mcp.harness.ref_cache import RefCache
from tailscale_adb_mcp.harness.u2_backend import UiAutomator2Backend
from tailscale_adb_mcp.harness.xml_tree import clean_uiautomator_xml, parse_ui_tree

__all__ = [
    "AdbUiAutomatorBackend",
    "AndroidHarness",
    "RefCache",
    "UiAutomator2Backend",
    "UiBackend",
    "clean_uiautomator_xml",
    "create_ui_backend",
    "install_apk",
    "parse_ui_tree",
    "push_file",
]
