"""Read-only `dumpsys telephony.registry` radio/LTE/NR diagnostics parser."""

from __future__ import annotations

import re

from tailscale_adb_mcp.doctor._common import run_readonly_shell
from tailscale_adb_mcp.models import RadioReport
from tailscale_adb_mcp.transport.runner import AdbRunner

_ANDROID_UNAVAILABLE = {2147483647, -2147483647, -2147483648}

_CELL_START_RE = re.compile(r"CellInfo(Lte|Nr|Wcdma|Gsm):\{")
_BANDS_RE = re.compile(r"\bmBands=\[([^\]]*)\]")
_EARFCN_RE = re.compile(r"\b(?:mEarfcn|mNrarfcn)=(-?\d+)")
_BANDWIDTH_RE = re.compile(r"\bmBandwidth=(-?\d+)")
_CELL_BANDWIDTHS_RE = re.compile(r"\bmCellBandwidths=\[([^\]]*)\]")
_CHANNEL_NUM_RE = re.compile(r"\bmChannelNumber=(-?\d+)")
_RSRP_RE = re.compile(r"\b(?:ssRsrp|rsrp)=(-?\d+)")
_RSRQ_RE = re.compile(r"\b(?:ssRsrq|rsrq)=(-?\d+)")
_SINR_RE = re.compile(r"\b(?:ssSinr|rssnr)=(-?\d+)")
_LEVEL_RE = re.compile(r"\blevel=(-?\d+)")
_CA_RE = re.compile(r"\bisUsingCarrierAggregation=(true|false)\b", re.IGNORECASE)
_SIGNAL_BLOCK_RE = re.compile(r"CellSignalStrength(Lte|Nr):([^,}]*)")


def _valid_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    if value in _ANDROID_UNAVAILABLE:
        return None
    return value


def _extract_cell_blocks(output: str) -> list[tuple[str, str]]:
    """Extract balanced `CellInfo<Tech>:{...}` blocks without leaking identifiers."""
    blocks: list[tuple[str, str]] = []
    for match in _CELL_START_RE.finditer(output):
        tech = match.group(1).upper()
        brace_start = match.end() - 1
        depth = 0
        end_idx = brace_start
        for idx in range(brace_start, len(output)):
            ch = output[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end_idx = idx + 1
                    break
        if end_idx > brace_start:
            blocks.append((tech, output[brace_start:end_idx]))
    return blocks


def _parse_int_list(raw: str) -> list[int]:
    values: list[int] = []
    for token in raw.split(","):
        parsed = _valid_int(token.strip())
        if parsed is not None and parsed > 0:
            values.append(parsed)
    return values


def _first_match_int(pattern: re.Pattern[str], text: str) -> int | None:
    match = pattern.search(text)
    return _valid_int(match.group(1)) if match else None


def parse_telephony_radio(output: str) -> RadioReport:
    """Parse `dumpsys telephony.registry` for anonymized cellular radio metrics."""
    blocks = _extract_cell_blocks(output)
    registered_blocks = [(tech, blk) for tech, blk in blocks if "mRegistered=YES" in blk]

    registered: bool | None = None
    if registered_blocks:
        registered = True
    elif blocks or "mRegistered=NO" in output:
        registered = False

    network_type: str | None = None
    bands: list[int] = []
    seen_bands: set[int] = set()
    earfcn: int | None = None
    bandwidth_khz: int | None = None
    rsrp_dbm: int | None = None
    rsrq_db: int | None = None
    sinr_db: int | None = None
    signal_level: int | None = None

    if registered_blocks:
        primary_tech, primary_block = registered_blocks[0]
        network_type = primary_tech

        for _tech, blk in registered_blocks:
            bands_match = _BANDS_RE.search(blk)
            if bands_match:
                for band in _parse_int_list(bands_match.group(1)):
                    if band not in seen_bands:
                        seen_bands.add(band)
                        bands.append(band)

        earfcn = _first_match_int(_EARFCN_RE, primary_block)
        bw = _first_match_int(_BANDWIDTH_RE, primary_block)
        if bw is not None and bw > 0:
            bandwidth_khz = bw
        rsrp_dbm = _first_match_int(_RSRP_RE, primary_block)
        rsrq_db = _first_match_int(_RSRQ_RE, primary_block)
        sinr_db = _first_match_int(_SINR_RE, primary_block)
        lvl = _first_match_int(_LEVEL_RE, primary_block)
        if lvl is not None and 0 <= lvl <= 5:
            signal_level = lvl

    # Fallback for Android 16+ where mCellInfo=[] but mServiceState/mSignalStrength are populated.
    in_service_lines = [
        line
        for line in output.splitlines()
        if "mServiceState=" in line and "IN_SERVICE" in line
    ]
    if registered is None:
        if in_service_lines:
            registered = True
        elif "OUT_OF_SERVICE" in output:
            registered = False

    if not registered_blocks:
        if in_service_lines and earfcn is None:
            for line in in_service_lines:
                ch = _first_match_int(_CHANNEL_NUM_RE, line)
                if ch is not None and ch > 0:
                    earfcn = ch
                    break

        for sig_match in _SIGNAL_BLOCK_RE.finditer(output):
            sig_tech = sig_match.group(1).upper()
            sig_body = sig_match.group(2)
            cand_rsrp = _first_match_int(_RSRP_RE, sig_body)
            if cand_rsrp is None:
                continue
            network_type = sig_tech
            rsrp_dbm = cand_rsrp
            rsrq_db = _first_match_int(_RSRQ_RE, sig_body)
            sinr_db = _first_match_int(_SINR_RE, sig_body)
            lvl = _first_match_int(_LEVEL_RE, sig_body)
            if lvl is not None and 0 <= lvl <= 5:
                signal_level = lvl
            break

    # Fallback bandwidth from mServiceState mCellBandwidths (prefer longest non-empty list).
    bw_list: list[int] = []
    for cbw_match in _CELL_BANDWIDTHS_RE.finditer(output):
        parsed_bw = _parse_int_list(cbw_match.group(1))
        if len(parsed_bw) > len(bw_list):
            bw_list = parsed_bw
    if bandwidth_khz is None and bw_list:
        bandwidth_khz = bw_list[0]

    carrier_aggregation: bool | None = None
    ca_matches = _CA_RE.findall(output)
    if (
        any(m.lower() == "true" for m in ca_matches)
        or len(bands) > 1
        or len(registered_blocks) > 1
        or len(bw_list) > 1
    ):
        carrier_aggregation = True
    elif ca_matches or registered is True:
        carrier_aggregation = False

    return RadioReport(
        ok=True,
        registered=registered,
        network_type=network_type,
        bands=bands,
        earfcn=earfcn,
        bandwidth_khz=bandwidth_khz,
        rsrp_dbm=rsrp_dbm,
        rsrq_db=rsrq_db,
        sinr_db=sinr_db,
        signal_level=signal_level,
        carrier_aggregation=carrier_aggregation,
    )


async def get_radio_report(runner: AdbRunner) -> RadioReport:
    """Collect anonymized cellular radio diagnostics from `dumpsys telephony.registry`."""
    output = await run_readonly_shell(
        runner,
        ["dumpsys", "telephony.registry"],
        context="radio diagnostics",
        timeout=10.0,
    )
    return parse_telephony_radio(output)
