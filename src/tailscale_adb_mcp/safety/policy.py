"""Package allowlist/denylist, push path validation, and safe ASCII input escaping."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection

from tailscale_adb_mcp.errors import ErrorCode, McpToolError

# Hardcoded protected system/vendor packages; cannot be overridden via environment variables.
DENYLIST_PACKAGES: frozenset[str] = frozenset(
    {
        "com.motorola.ccc.ota",
        "com.motorola.ccc.devicemanagement",
        "com.motorola.gamemode",
        "com.motorola.systemui.desk",
        "com.motorola.aiservices",
        "com.android.systemui",
        "com.google.android.gms",
        "com.android.vending",
        "com.android.phone",
        "com.android.settings",
        "com.android.providers.telephony",
        "com.android.packageinstaller",
        "com.google.android.packageinstaller",
        "com.android.keychain",
        "com.android.certinstaller",
    }
)

SYSTEM_DIALOG_PACKAGES: frozenset[str] = frozenset(
    {
        "com.google.android.permissioncontroller",
        "com.android.permissioncontroller",
    }
)

PACKAGE_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$")

# Characters unsafe for `/system/bin/sh` or `adb push` remote paths.
_REMOTE_PATH_FORBIDDEN_RE = re.compile(r"[\x00-\x1f\x7f;|&$`()<>\\\"'*?\[\]{}~#!]")

# Safe printable ASCII subset for `adb shell input text` (spaces are escaped to `%s`).
_SAFE_INPUT_TEXT_RE = re.compile(r"^[A-Za-z0-9 .,_\-:/@+=]+$")

# Standard Android external storage symlink alias (/sdcard -> /storage/emulated/0).
_ANDROID_STORAGE_ALIASES: tuple[tuple[str, str], ...] = (
    ("/sdcard", "/storage/emulated/0"),
)


def _expand_android_storage_aliases(path: str) -> tuple[str, ...]:
    """Return normalized path plus its /sdcard <-> /storage/emulated/0 alias if applicable."""
    norm = posixpath.normpath(path).rstrip("/")
    if not norm:
        return ()
    variants = [norm]
    for alias, canonical in _ANDROID_STORAGE_ALIASES:
        if norm == alias or norm.startswith(alias + "/"):
            variants.append(canonical + norm[len(alias) :])
        elif norm == canonical or norm.startswith(canonical + "/"):
            variants.append(alias + norm[len(canonical) :])
    return tuple(dict.fromkeys(variants))


def validate_package_name(package: str) -> str:
    """Strictly validate an Android package name."""
    if not isinstance(package, str) or not PACKAGE_NAME_RE.match(package):
        raise McpToolError(
            ErrorCode.INVALID_INPUT,
            f"Invalid Android package name: {package!r}",
            hint="Package name must match ^[a-zA-Z][a-zA-Z0-9_]*(\\.[a-zA-Z][a-zA-Z0-9_]*)+$.",
        )
    return package


def check_package_allowed(package: str, allowlist: Collection[str]) -> str:
    """Enforce two-tier package protection: hardcoded DENYLIST, then mandatory ALLOWLIST."""
    valid_pkg = validate_package_name(package)
    if valid_pkg in DENYLIST_PACKAGES:
        raise McpToolError(
            ErrorCode.PACKAGE_PROTECTED,
            f"Package '{valid_pkg}' is permanently protected by DENYLIST_PACKAGES.",
            details={"package": valid_pkg},
        )
    if valid_pkg not in allowlist:
        raise McpToolError(
            ErrorCode.PACKAGE_NOT_ALLOWED,
            f"Package '{valid_pkg}' is not in TAILSCALE_ADB_ALLOWLIST_PACKAGES.",
            hint="Add the target test package to TAILSCALE_ADB_ALLOWLIST_PACKAGES.",
            details={"package": valid_pkg},
        )
    return valid_pkg


def validate_push_path(remote_path: str, allowlist_dirs: Collection[str]) -> str:
    """Validate and normalize a remote Android path against TAILSCALE_ADB_ALLOWLIST_PUSH_DIRS."""
    if not isinstance(remote_path, str) or not remote_path.strip():
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            "Remote push path cannot be empty.",
        )

    if _REMOTE_PATH_FORBIDDEN_RE.search(remote_path):
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            f"Remote push path contains forbidden control or shell characters: {remote_path!r}",
        )

    if not remote_path.startswith("/"):
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            f"Remote push path must be absolute: {remote_path!r}",
        )

    # Reject any '..' traversal segment before normalization.
    raw_segments = remote_path.split("/")
    if ".." in raw_segments:
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            f"Path traversal ('..') is forbidden in remote push path: {remote_path!r}",
        )

    if not allowlist_dirs:
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            "TAILSCALE_ADB_ALLOWLIST_PUSH_DIRS is empty; all android_push operations are blocked.",
            hint="Configure TAILSCALE_ADB_ALLOWLIST_PUSH_DIRS with allowed remote directories.",
        )

    normalized_target = posixpath.normpath(remote_path)
    if normalized_target == "/" or normalized_target.endswith("/"):
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            f"Remote push path must point to a file inside an allowed directory: {remote_path!r}",
        )

    for allowed_dir in allowlist_dirs:
        if not allowed_dir or not allowed_dir.startswith("/") or ".." in allowed_dir.split("/"):
            continue
        norm_dir = posixpath.normpath(allowed_dir).rstrip("/")
        if not norm_dir:
            continue
        if normalized_target.startswith(norm_dir + "/"):
            return normalized_target

    raise McpToolError(
        ErrorCode.PATH_NOT_ALLOWED,
        f"Remote path '{normalized_target}' is outside TAILSCALE_ADB_ALLOWLIST_PUSH_DIRS.",
        details={"remote_path": normalized_target},
    )


def validate_canonical_push_parent(
    canonical_parent: str,
    allowlist_dirs: Collection[str],
) -> str:
    """Verify a resolved remote parent directory stays within allowlist_dirs."""
    if not isinstance(canonical_parent, str) or not canonical_parent.strip():
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            "Resolved remote parent directory cannot be empty.",
        )

    if _REMOTE_PATH_FORBIDDEN_RE.search(canonical_parent) or not canonical_parent.startswith("/"):
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            f"Resolved remote parent path is invalid: {canonical_parent!r}",
        )

    if ".." in canonical_parent.split("/"):
        raise McpToolError(
            ErrorCode.PATH_NOT_ALLOWED,
            f"Resolved remote parent contains path traversal: {canonical_parent!r}",
        )

    norm_parent = posixpath.normpath(canonical_parent).rstrip("/") or "/"
    parent_variants = _expand_android_storage_aliases(norm_parent)

    allowed_variants: set[str] = set()
    for allowed_dir in allowlist_dirs:
        if not allowed_dir or not allowed_dir.startswith("/") or ".." in allowed_dir.split("/"):
            continue
        allowed_variants.update(_expand_android_storage_aliases(allowed_dir))

    for parent_variant in parent_variants:
        for allowed_variant in allowed_variants:
            if parent_variant == allowed_variant or parent_variant.startswith(
                allowed_variant + "/"
            ):
                return norm_parent

    raise McpToolError(
        ErrorCode.PATH_NOT_ALLOWED,
        (
            f"Resolved remote parent '{norm_parent}' escapes "
            "TAILSCALE_ADB_ALLOWLIST_PUSH_DIRS (possible symlink)."
        ),
        details={"canonical_parent": norm_parent},
    )


def validate_and_escape_input_text(text: str) -> str:
    """Validate text for `adb shell input text` (strict printable ASCII, no shell metachars)."""
    if not isinstance(text, str) or not text:
        raise McpToolError(
            ErrorCode.INVALID_INPUT,
            "Input text cannot be empty.",
        )

    if not _SAFE_INPUT_TEXT_RE.match(text):
        raise McpToolError(
            ErrorCode.INVALID_INPUT,
            "Input text contains unsupported non-ASCII, control, or shell metacharacters.",
            hint="Only printable ASCII letters, digits, spaces, and .,_:/@+=- are allowed.",
        )

    return text.replace(" ", "%s")
