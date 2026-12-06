"""Unit tests for RefCache TTL expiration and invalidation."""

from __future__ import annotations

import pytest

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.harness.ref_cache import RefCache
from tailscale_adb_mcp.models import UiNode


def _sample_node(ref: str = "@e1") -> UiNode:
    return UiNode(
        ref=ref,
        role="Button",
        text="Connect",
        bounds=(100, 500, 980, 640),
        center=(540, 570),
        clickable=True,
    )


def test_ref_cache_resolve_and_invalidate() -> None:
    now = 100.0
    cache = RefCache(monotonic_clock=lambda: now, wall_clock=lambda: 1700000000.0)
    snap_id, expires_at = cache.store([_sample_node("@e1")], ttl_sec=20.0)
    assert snap_id
    assert expires_at == 1700000020.0
    assert cache.resolve("@e1").text == "Connect"

    cache.invalidate()
    with pytest.raises(McpToolError) as exc_info:
        cache.resolve("@e1")
    assert exc_info.value.error.code == ErrorCode.STALE_REF


def test_ref_cache_ttl_expiry() -> None:
    now = [100.0]
    cache = RefCache(monotonic_clock=lambda: now[0], wall_clock=lambda: 1700000000.0)
    cache.store([_sample_node("@e1")], ttl_sec=20.0)

    now[0] = 119.9
    assert cache.resolve("@e1").ref == "@e1"

    now[0] = 120.1
    with pytest.raises(McpToolError) as exc_info:
        cache.resolve("@e1")
    assert exc_info.value.error.code == ErrorCode.STALE_REF


def test_ref_cache_unknown_ref_raises_stale_ref() -> None:
    cache = RefCache()
    cache.store([_sample_node("@e1")], ttl_sec=20.0)
    with pytest.raises(McpToolError) as exc_info:
        cache.resolve("@e99")
    assert exc_info.value.error.code == ErrorCode.STALE_REF


def test_ref_cache_focus_package_mismatch_raises_stale_ref_and_invalidates() -> None:
    cache = RefCache()
    cache.store(
        [_sample_node("@e1")],
        ttl_sec=20.0,
        focus_package="com.example.testapp",
    )
    assert cache.focus_package == "com.example.testapp"
    assert cache.resolve("@e1", expected_focus_package="com.example.testapp").ref == "@e1"

    with pytest.raises(McpToolError) as exc_info:
        cache.resolve("@e1", expected_focus_package="com.example.otherapp")
    assert exc_info.value.error.code == ErrorCode.STALE_REF
    assert cache.snapshot_id is None
    assert cache.focus_package is None
