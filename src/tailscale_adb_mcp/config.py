"""Environment-driven configuration via Pydantic Settings."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _parse_csv_tuple(value: Any) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",")]
        return tuple(item for item in items if item)
    if isinstance(value, Iterable):
        items = [str(part).strip() for part in value]
        return tuple(item for item in items if item)
    msg = f"Expected comma-separated string or iterable, got {type(value).__name__}"
    raise TypeError(msg)


class Settings(BaseSettings):
    """Runtime settings for tailscale-adb-mcp.

    All sensitive or device-specific values are supplied exclusively via environment variables.
    """

    model_config = SettingsConfigDict(
        env_prefix="TAILSCALE_ADB_",
        extra="ignore",
        frozen=True,
    )

    allowlist_packages: Annotated[tuple[str, ...], NoDecode] = ()
    allowlist_push_dirs: Annotated[tuple[str, ...], NoDecode] = ()
    device_hint: str | None = None
    snapshot_ttl_sec: float = Field(default=20.0, gt=0.0)
    top_bar_guard_px: int = Field(default=140, ge=0)
    adb_binary: str = "adb"
    tailscale_binary: str = "tailscale"
    screenshot_dir: str = "/tmp/tailscale_adb_mcp"
    ui_backend: Literal["adb", "uiautomator2"] = "adb"

    @field_validator("allowlist_packages", "allowlist_push_dirs", mode="before")
    @classmethod
    def _coerce_csv(cls, value: Any) -> tuple[str, ...]:
        return _parse_csv_tuple(value)
