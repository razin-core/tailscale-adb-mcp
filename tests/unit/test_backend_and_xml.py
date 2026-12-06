"""Unit tests for xml_tree parser and AdbUiAutomatorBackend dump fallback/errors."""

from __future__ import annotations

import pytest

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.harness.backend import AdbUiAutomatorBackend
from tailscale_adb_mcp.harness.xml_tree import clean_uiautomator_xml, parse_ui_tree
from tailscale_adb_mcp.transport.runner import AdbResult
from tests.conftest import FakeAdbRunner, load_fixture


def test_clean_and_parse_sample_xml() -> None:
    raw = load_fixture("uiautomator_sample.xml")
    cleaned = clean_uiautomator_xml(raw)
    assert cleaned.endswith("</hierarchy>")
    assert "UI hierchary dumped" not in cleaned

    nodes, screen_size = parse_ui_tree(raw, max_nodes=60, include_non_interactive=False)
    assert screen_size == (1080, 2400)
    # 4 interactive nodes: top_banner, input_query, btn_connect, switch_anc
    assert len(nodes) == 4
    assert [n.ref for n in nodes] == ["@e1", "@e2", "@e3", "@e4"]
    assert nodes[1].editable is True
    assert nodes[2].text == "Connect"
    assert nodes[2].center == (540, 570)
    assert nodes[3].checked is True


def test_parse_ui_tree_enforces_60_node_cap() -> None:
    items = "".join(
        f'<node index="{i}" text="Btn {i}" class="android.widget.Button" clickable="true" '
        f'bounds="[0,{i * 20}][100,{(i + 1) * 20}]" />'
        for i in range(80)
    )
    xml = f"<hierarchy>{items}</hierarchy>"
    nodes, _ = parse_ui_tree(xml, max_nodes=100, enforce_cap=True)
    assert len(nodes) == 60


async def test_backend_dump_hierarchy_fallback_to_tmp_file_and_cleanup(
    fake_runner: FakeAdbRunner,
) -> None:
    sample_xml = load_fixture("uiautomator_sample.xml").encode("utf-8")
    fake_runner.on_exec_out(
        lambda args: args == ("uiautomator", "dump", "--compressed", "/dev/tty"),
        b"",
    )
    fake_runner.on_run(
        lambda args: args
        == ("shell", "uiautomator", "dump", "--compressed", "/data/local/tmp/uidump.xml"),
        AdbResult(0, "UI hierchary dumped to: /data/local/tmp/uidump.xml\n", ""),
    )
    fake_runner.on_exec_out(
        lambda args: args == ("cat", "/data/local/tmp/uidump.xml"),
        sample_xml,
    )

    backend = AdbUiAutomatorBackend(fake_runner)
    xml = await backend.dump_hierarchy()
    assert xml.startswith("<?xml")
    assert ("run", ("shell", "rm", "-f", "/data/local/tmp/uidump.xml")) in fake_runner.calls


async def test_backend_dump_hierarchy_idle_state_error_raises_ui_dump_timeout(
    fake_runner: FakeAdbRunner,
) -> None:
    fake_runner.on_exec_out(
        lambda args: args == ("uiautomator", "dump", "--compressed", "/dev/tty"),
        b"ERROR: could not get idle state.\n",
    )

    backend = AdbUiAutomatorBackend(fake_runner)
    with pytest.raises(McpToolError) as exc_info:
        await backend.dump_hierarchy()
    assert exc_info.value.error.code == ErrorCode.UI_DUMP_TIMEOUT


async def test_backend_dump_hierarchy_primary_timeout_falls_back_cleanly(
    fake_runner: FakeAdbRunner,
) -> None:
    sample_xml = load_fixture("uiautomator_sample.xml").encode("utf-8")

    def _timeout_primary(_args: tuple[str, ...]) -> bytes:
        raise McpToolError(
            ErrorCode.ADB_COMMAND_FAILED,
            "ADB exec-out timed out after 8.0s",
            details={"timeout_sec": 8},
        )

    fake_runner.on_exec_out(
        lambda args: args == ("uiautomator", "dump", "--compressed", "/dev/tty"),
        _timeout_primary,
    )
    fake_runner.on_run(
        lambda args: args
        == ("shell", "uiautomator", "dump", "--compressed", "/data/local/tmp/uidump.xml"),
        AdbResult(0, "UI hierchary dumped to: /data/local/tmp/uidump.xml\n", ""),
    )
    fake_runner.on_exec_out(
        lambda args: args == ("cat", "/data/local/tmp/uidump.xml"),
        sample_xml,
    )

    backend = AdbUiAutomatorBackend(fake_runner)
    xml = await backend.dump_hierarchy()
    assert xml.startswith("<?xml")
    assert ("run", ("shell", "rm", "-f", "/data/local/tmp/uidump.xml")) in fake_runner.calls


async def test_backend_dump_hierarchy_double_timeout_raises_ui_dump_timeout(
    fake_runner: FakeAdbRunner,
) -> None:
    def _timeout(_args: tuple[str, ...]) -> AdbResult:
        raise McpToolError(
            ErrorCode.ADB_COMMAND_FAILED,
            "ADB command timed out after 8.0s",
            details={"timeout_sec": 8},
        )

    fake_runner.on_exec_out(
        lambda args: args == ("uiautomator", "dump", "--compressed", "/dev/tty"),
        lambda _args: (_ for _ in ()).throw(
            McpToolError(
                ErrorCode.ADB_COMMAND_FAILED,
                "ADB exec-out timed out after 8.0s",
                details={"timeout_sec": 8},
            )
        ),
    )
    fake_runner.on_run(
        lambda args: args
        == ("shell", "uiautomator", "dump", "--compressed", "/data/local/tmp/uidump.xml"),
        _timeout,
    )

    backend = AdbUiAutomatorBackend(fake_runner)
    with pytest.raises(McpToolError) as exc_info:
        await backend.dump_hierarchy()
    assert exc_info.value.error.code == ErrorCode.UI_DUMP_TIMEOUT
    assert ("run", ("shell", "rm", "-f", "/data/local/tmp/uidump.xml")) in fake_runner.calls
