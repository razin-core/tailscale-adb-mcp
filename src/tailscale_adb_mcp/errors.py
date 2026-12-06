"""Unified error codes and structured tool error models."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class ErrorCode(StrEnum):
    DEVICE_OFFLINE = "DEVICE_OFFLINE"
    FOREGROUND_MISMATCH = "FOREGROUND_MISMATCH"
    PACKAGE_PROTECTED = "PACKAGE_PROTECTED"
    PACKAGE_NOT_ALLOWED = "PACKAGE_NOT_ALLOWED"
    PATH_NOT_ALLOWED = "PATH_NOT_ALLOWED"
    STALE_REF = "STALE_REF"
    UI_DUMP_TIMEOUT = "UI_DUMP_TIMEOUT"
    CRASH_DETECTED = "CRASH_DETECTED"
    INVALID_INPUT = "INVALID_INPUT"
    ADB_COMMAND_FAILED = "ADB_COMMAND_FAILED"


class ToolError(BaseModel):
    code: ErrorCode
    message: str
    hint: str | None = None
    details: dict[str, str | int | bool] = Field(default_factory=dict)


class McpToolError(Exception):
    """Internal exception wrapping a structured ToolError."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        hint: str | None = None,
        details: dict[str, str | int | bool] | None = None,
    ) -> None:
        self.error = ToolError(
            code=code,
            message=message,
            hint=hint,
            details=details or {},
        )
        super().__init__(message)
