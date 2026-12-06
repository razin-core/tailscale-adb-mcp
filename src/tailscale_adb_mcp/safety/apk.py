"""Pure-Python Android Binary XML (AXML) parser for extracting packageName from APK files."""

from __future__ import annotations

import struct
import zipfile
from pathlib import Path

from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.safety.policy import validate_package_name

_RES_STRING_POOL_TYPE = 0x0001
_RES_XML_TYPE = 0x0003
_RES_XML_START_ELEMENT_TYPE = 0x0102
_UTF8_FLAG = 1 << 8
_TYPE_STRING = 0x03
_MAX_MANIFEST_BYTES = 10 * 1024 * 1024  # 10 MiB zip-bomb guard


def _read_utf8_len(data: bytes, offset: int) -> tuple[int, int]:
    if offset >= len(data):
        raise ValueError("Truncated UTF-8 length in string pool")
    first = data[offset]
    if first & 0x80:
        if offset + 1 >= len(data):
            raise ValueError("Truncated 2-byte UTF-8 length in string pool")
        second = data[offset + 1]
        return ((first & 0x7F) << 8) | second, offset + 2
    return first, offset + 1


def _read_utf16_len(data: bytes, offset: int) -> tuple[int, int]:
    if offset + 2 > len(data):
        raise ValueError("Truncated UTF-16 length in string pool")
    (first,) = struct.unpack_from("<H", data, offset)
    if first & 0x8000:
        if offset + 4 > len(data):
            raise ValueError("Truncated 4-byte UTF-16 length in string pool")
        (second,) = struct.unpack_from("<H", data, offset + 2)
        return ((first & 0x7FFF) << 16) | second, offset + 4
    return first, offset + 2


def _parse_string_pool(data: bytes, chunk_start: int, chunk_size: int) -> list[str]:
    if chunk_size < 28 or chunk_start + chunk_size > len(data):
        raise ValueError("Truncated string pool header")

    string_count, _style_count, flags, strings_start, _styles_start = struct.unpack_from(
        "<IIIII", data, chunk_start + 8
    )
    offsets_pos = chunk_start + 28
    offsets_end = offsets_pos + string_count * 4
    pool_end = chunk_start + chunk_size
    if offsets_end > pool_end:
        raise ValueError("String pool offset table exceeds chunk size")

    is_utf8 = bool(flags & _UTF8_FLAG)
    strings_base = chunk_start + strings_start
    if strings_base > pool_end:
        raise ValueError("String pool data start exceeds chunk size")

    result: list[str] = []
    for idx in range(string_count):
        (rel_off,) = struct.unpack_from("<I", data, offsets_pos + idx * 4)
        pos = strings_base + rel_off
        if pos >= pool_end:
            raise ValueError("String offset out of bounds")
        if is_utf8:
            # UTF-8 entries store UTF-16 char length, then UTF-8 byte length.
            _, pos = _read_utf8_len(data, pos)
            byte_len, pos = _read_utf8_len(data, pos)
            if pos + byte_len > pool_end:
                raise ValueError("UTF-8 string exceeds chunk bounds")
            result.append(data[pos : pos + byte_len].decode("utf-8", errors="replace"))
        else:
            char_len, pos = _read_utf16_len(data, pos)
            byte_len = char_len * 2
            if pos + byte_len > pool_end:
                raise ValueError("UTF-16 string exceeds chunk bounds")
            result.append(data[pos : pos + byte_len].decode("utf-16-le", errors="replace"))
    return result


def parse_axml_package_name(data: bytes) -> str:
    """Parse Android binary XML (`AndroidManifest.xml`) and return `<manifest package="...">`."""
    if len(data) < 8:
        raise ValueError("Binary XML is too short")

    file_type, file_header_size, file_size = struct.unpack_from("<HHI", data, 0)
    if file_type != _RES_XML_TYPE or file_header_size < 8 or file_size > len(data):
        raise ValueError("Invalid Android Binary XML header")

    strings: list[str] = []
    offset = file_header_size
    limit = file_size

    while offset + 8 <= limit:
        chunk_type, header_size, chunk_size = struct.unpack_from("<HHI", data, offset)
        if chunk_size < 8 or header_size < 8 or offset + chunk_size > limit:
            raise ValueError("Corrupt AXML chunk bounds")

        if chunk_type == _RES_STRING_POOL_TYPE:
            strings = _parse_string_pool(data, offset, chunk_size)
        elif chunk_type == _RES_XML_START_ELEMENT_TYPE:
            body_start = offset + header_size
            if body_start + 20 > offset + chunk_size:
                raise ValueError("Truncated XML start element chunk")

            _ns, name_idx, attr_start, attr_size, attr_count = struct.unpack_from(
                "<iiHHH", data, body_start
            )
            tag_name = strings[name_idx] if 0 <= name_idx < len(strings) else ""
            if tag_name == "manifest":
                if attr_size < 20:
                    raise ValueError("Invalid XML attribute size")
                attrs_base = body_start + attr_start
                for i in range(attr_count):
                    attr_pos = attrs_base + i * attr_size
                    if attr_pos + 20 > offset + chunk_size:
                        raise ValueError("Truncated XML attribute entry")
                    (
                        _attr_ns,
                        attr_name_idx,
                        raw_value_idx,
                        _tv_size,
                        _tv_res0,
                        tv_data_type,
                        tv_data,
                    ) = struct.unpack_from("<iiiHBBi", data, attr_pos)
                    attr_name = strings[attr_name_idx] if 0 <= attr_name_idx < len(strings) else ""
                    if attr_name == "package":
                        pkg: str | None = None
                        if 0 <= raw_value_idx < len(strings):
                            pkg = strings[raw_value_idx]
                        elif tv_data_type == _TYPE_STRING and 0 <= tv_data < len(strings):
                            pkg = strings[tv_data]
                        if pkg:
                            return pkg
                raise ValueError("Manifest element has no valid package attribute")

        offset += chunk_size

    raise ValueError("No <manifest> element found in AndroidManifest.xml")


def extract_apk_package_name(apk_path: str | Path) -> str:
    """Read AndroidManifest.xml from a local APK archive and return its validated packageName."""
    path = Path(apk_path)
    if not path.is_file():
        raise McpToolError(
            ErrorCode.INVALID_INPUT,
            f"APK file does not exist: {apk_path}",
        )

    try:
        with zipfile.ZipFile(path, "r") as zf:
            try:
                info = zf.getinfo("AndroidManifest.xml")
            except KeyError as exc:
                raise McpToolError(
                    ErrorCode.INVALID_INPUT,
                    f"Archive '{apk_path}' does not contain AndroidManifest.xml.",
                ) from exc
            if info.file_size > _MAX_MANIFEST_BYTES:
                raise McpToolError(
                    ErrorCode.INVALID_INPUT,
                    (
                        f"AndroidManifest.xml in '{apk_path}' exceeds maximum allowed size "
                        f"({info.file_size} > {_MAX_MANIFEST_BYTES} bytes)."
                    ),
                )
            with zf.open(info, "r") as manifest_stream:
                manifest_bytes = manifest_stream.read(_MAX_MANIFEST_BYTES + 1)
            if len(manifest_bytes) > _MAX_MANIFEST_BYTES:
                raise McpToolError(
                    ErrorCode.INVALID_INPUT,
                    (
                        f"AndroidManifest.xml in '{apk_path}' exceeds maximum allowed size "
                        f"({_MAX_MANIFEST_BYTES} bytes)."
                    ),
                )
    except zipfile.BadZipFile as exc:
        raise McpToolError(
            ErrorCode.INVALID_INPUT,
            f"File '{apk_path}' is not a valid APK/ZIP archive.",
        ) from exc
    except OSError as exc:
        raise McpToolError(
            ErrorCode.INVALID_INPUT,
            f"Failed to read APK '{apk_path}': {exc}",
        ) from exc

    try:
        package_name = parse_axml_package_name(manifest_bytes)
    except ValueError as exc:
        raise McpToolError(
            ErrorCode.INVALID_INPUT,
            f"Failed to parse AndroidManifest.xml in '{apk_path}': {exc}",
        ) from exc

    return validate_package_name(package_name)
