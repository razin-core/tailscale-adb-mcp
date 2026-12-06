"""TTL-backed cache for @eN UI node references with immediate invalidation on act."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.models import UiNode


class RefCache:
    """Stores @e1..@eN nodes from the latest snapshot and invalidates on expiry or mutation."""

    def __init__(
        self,
        *,
        monotonic_clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._monotonic = monotonic_clock
        self._wall = wall_clock
        self._snapshot_id: str | None = None
        self._expires_monotonic: float = 0.0
        self._expires_wall: float = 0.0
        self._nodes: dict[str, UiNode] = {}

    @property
    def snapshot_id(self) -> str | None:
        return self._snapshot_id

    def store(self, nodes: list[UiNode], ttl_sec: float) -> tuple[str, float]:
        """Replace cached nodes with a fresh snapshot and return (snapshot_id, expires_at_epoch)."""
        now_mono = self._monotonic()
        now_wall = self._wall()
        snapshot_id = uuid.uuid4().hex[:12]
        self._snapshot_id = snapshot_id
        self._expires_monotonic = now_mono + ttl_sec
        self._expires_wall = round(now_wall + ttl_sec, 3)
        self._nodes = {node.ref: node for node in nodes}
        return snapshot_id, self._expires_wall

    def resolve(self, ref: str) -> UiNode:
        """Resolve an @eN reference, raising STALE_REF if invalidated, expired, or unknown."""
        if not self._nodes or self._snapshot_id is None:
            raise McpToolError(
                ErrorCode.STALE_REF,
                f"Reference '{ref}' is stale because no active snapshot exists.",
                hint="Call android_snapshot() to refresh UI references.",
                details={"ref": ref},
            )

        if self._monotonic() >= self._expires_monotonic:
            self.invalidate()
            raise McpToolError(
                ErrorCode.STALE_REF,
                f"Reference '{ref}' has expired (snapshot TTL exceeded).",
                hint="Call android_snapshot() to obtain fresh UI references.",
                details={"ref": ref},
            )

        node = self._nodes.get(ref)
        if node is None:
            raise McpToolError(
                ErrorCode.STALE_REF,
                f"Reference '{ref}' not found in current snapshot '{self._snapshot_id}'.",
                hint="Call android_snapshot() and use one of the returned @eN references.",
                details={"ref": ref, "snapshot_id": self._snapshot_id},
            )
        return node

    def invalidate(self) -> None:
        """Clear all cached references immediately."""
        self._snapshot_id = None
        self._expires_monotonic = 0.0
        self._expires_wall = 0.0
        self._nodes.clear()
