"""Compact uiautomator XML hierarchy parser producing @e1..@eN UiNodes."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.models import UiNode

_BOUNDS_RE = re.compile(r"^\[(\d+),(\d+)\]\[(\d+),(\d+)\]$")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MAX_HARD_NODES = 60


def _sanitize_text(value: str, limit: int = 120) -> str:
    cleaned = _CTRL_RE.sub("", _ANSI_RE.sub("", value)).strip()
    return cleaned[:limit]


def clean_uiautomator_xml(raw: str) -> str:
    """Strip leading/trailing uiautomator banners (e.g. 'UI hierchary dumped to: /dev/tty')."""
    start = raw.find("<?xml")
    if start == -1:
        start = raw.find("<hierarchy")
    end = raw.rfind("</hierarchy>")
    if start == -1 or end == -1 or end < start:
        return ""
    return raw[start : end + len("</hierarchy>")].strip()


def _parse_bounds(raw_bounds: str) -> tuple[int, int, int, int] | None:
    match = _BOUNDS_RE.match(raw_bounds.strip())
    if not match:
        return None
    x1, y1, x2, y2 = (int(match.group(i)) for i in range(1, 5))
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def _short_role(class_name: str) -> str:
    if not class_name:
        return "View"
    return class_name.rsplit(".", 1)[-1]


def _is_true(value: str | None) -> bool:
    return (value or "").lower() == "true"


def parse_ui_tree(
    raw_xml: str,
    *,
    max_nodes: int = _MAX_HARD_NODES,
    include_non_interactive: bool = False,
    enforce_cap: bool = True,
) -> tuple[list[UiNode], tuple[int, int] | None]:
    """Parse uiautomator XML into compact UiNode entries and inferred screen dimensions."""
    cleaned = clean_uiautomator_xml(raw_xml)
    if not cleaned:
        raise McpToolError(
            ErrorCode.UI_DUMP_TIMEOUT,
            "UI hierarchy dump was empty or malformed.",
            hint="Retry android_snapshot() or use android_screenshot().",
        )

    try:
        root = ET.fromstring(cleaned)  # noqa: S314 - local device uiautomator XML, no external entities
    except ET.ParseError as exc:
        raise McpToolError(
            ErrorCode.UI_DUMP_TIMEOUT,
            f"Failed to parse uiautomator XML hierarchy: {exc}",
            hint="Retry android_snapshot() or use android_screenshot().",
        ) from exc

    cap = min(max(max_nodes, 1), _MAX_HARD_NODES) if enforce_cap else max(max_nodes, 1)
    nodes: list[UiNode] = []
    max_x = 0
    max_y = 0

    for elem in root.iter("node"):
        bounds = _parse_bounds(elem.attrib.get("bounds", ""))
        if bounds is None:
            continue

        x1, y1, x2, y2 = bounds
        max_x = max(max_x, x2)
        max_y = max(max_y, y2)

        class_name = elem.attrib.get("class", "")
        role = _short_role(class_name)
        text = _sanitize_text(elem.attrib.get("text", ""))
        content_desc = _sanitize_text(elem.attrib.get("content-desc", ""))
        resource_id = _sanitize_text(elem.attrib.get("resource-id", ""))

        clickable = _is_true(elem.attrib.get("clickable"))
        long_clickable = _is_true(elem.attrib.get("long-clickable"))
        checkable = _is_true(elem.attrib.get("checkable"))
        checked = _is_true(elem.attrib.get("checked"))
        editable = "EditText" in class_name or _is_true(elem.attrib.get("password"))

        is_interactive = clickable or long_clickable or checkable or editable
        has_label = bool(text or content_desc or resource_id)

        if not include_non_interactive and not is_interactive:
            continue
        if include_non_interactive and not is_interactive and not has_label:
            continue

        if len(nodes) >= cap:
            break

        ref = f"@e{len(nodes) + 1}"
        center = ((x1 + x2) // 2, (y1 + y2) // 2)
        nodes.append(
            UiNode(
                ref=ref,
                role=role,
                text=text[:120],
                content_desc=content_desc[:120],
                resource_id=resource_id[:120],
                bounds=bounds,
                center=center,
                clickable=clickable,
                editable=editable,
                checked=checked,
            )
        )

    screen_size = (max_x, max_y) if max_x > 0 and max_y > 0 else None
    return nodes, screen_size
