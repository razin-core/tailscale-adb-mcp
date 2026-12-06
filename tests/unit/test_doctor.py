"""Offline unit tests for Phase 2 read-only `adb-doctor` diagnostics."""

from __future__ import annotations

import pytest

from tailscale_adb_mcp.doctor import (
    get_battery_report,
    get_radio_report,
    get_system_report,
)
from tailscale_adb_mcp.doctor.battery import parse_battery_dumpsys
from tailscale_adb_mcp.doctor.radio import parse_telephony_radio
from tailscale_adb_mcp.doctor.system import (
    parse_df_data,
    parse_proc_meminfo,
    parse_thermalservice,
    parse_top_processes_meminfo,
    parse_uptime,
)
from tailscale_adb_mcp.errors import ErrorCode, McpToolError
from tailscale_adb_mcp.transport.runner import AdbResult
from tests.conftest import FakeAdbRunner, load_fixture


async def test_battery_report_full_fixture(fake_runner: FakeAdbRunner) -> None:
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "battery"),
        AdbResult(returncode=0, stdout=load_fixture("dumpsys_battery.txt"), stderr=""),
    )
    report = await get_battery_report(fake_runner)

    assert report.ok is True
    assert report.error is None
    assert report.level_percent == 84
    assert report.state_of_health_percent == 97
    assert report.cycle_count == 142
    assert report.temperature_c == 31.6
    assert report.voltage_mv == 4215
    assert report.status == "charging"
    assert report.plugged == "ac"
    assert report.health == "good"
    assert report.full_capacity_mah == 4860
    assert report.design_capacity_mah == 5000
    assert report.present is True
    assert fake_runner.calls == [("run", ("shell", "dumpsys", "battery"))]


def test_battery_parser_resilient_to_partial_and_malformed_fields() -> None:
    partial = """
    Current Battery Service state:
      AC powered: false
      USB powered: false
      level: not-a-number
      temperature: bad
      voltage: -5
      status: 3
      Full capacity: 4750
    """
    report = parse_battery_dumpsys(partial)
    assert report.ok is True
    assert report.level_percent is None
    assert report.temperature_c is None
    assert report.voltage_mv is None
    assert report.state_of_health_percent is None
    assert report.cycle_count is None
    assert report.status == "discharging"
    assert report.plugged == "none"
    assert report.health is None
    assert report.full_capacity_mah == 4750
    assert report.design_capacity_mah is None


def test_battery_parser_empty_output() -> None:
    report = parse_battery_dumpsys("")
    assert report.ok is True
    assert report.level_percent is None
    assert report.plugged is None


async def test_battery_report_device_offline(fake_runner: FakeAdbRunner) -> None:
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "battery"),
        AdbResult(returncode=1, stdout="", stderr="adb: error: device offline"),
    )
    with pytest.raises(McpToolError) as exc_info:
        await get_battery_report(fake_runner)
    assert exc_info.value.error.code == ErrorCode.DEVICE_OFFLINE


async def test_radio_report_full_lte_fixture_and_opsec(fake_runner: FakeAdbRunner) -> None:
    fixture = load_fixture("dumpsys_telephony_radio.txt")
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "telephony.registry"),
        AdbResult(returncode=0, stdout=fixture, stderr=""),
    )
    report = await get_radio_report(fake_runner)

    assert report.ok is True
    assert report.registered is True
    assert report.network_type == "LTE"
    assert report.bands == [3, 7]
    assert report.earfcn == 1850
    assert report.bandwidth_khz == 20000
    assert report.rsrp_dbm == -91
    assert report.rsrq_db == -9
    assert report.sinr_db == 16
    assert report.signal_level == 4
    assert report.carrier_aggregation is True

    # Strict OPSEC: none of the sensitive identifiers in the fixture may appear in the response.
    serialized = report.model_dump_json()
    for forbidden in (
        "000000000000001",
        "001010000000001",
        "+000000000000",
        "89000000000000000000",
        "999991",
        "45678",
        "TEST_CARRIER",
    ):
        assert forbidden not in serialized


def test_radio_parser_nr_and_sentinel_unavailable_values() -> None:
    nr_dump = (
        "mServiceState={isUsingCarrierAggregation=false}\n"
        "mCellInfo=[CellInfoNr:{mRegistered=YES "
        "CellIdentityNr:{ mNrarfcn=632628 mBands=[78] mBandwidth=2147483647 } "
        "CellSignalStrengthNr:{ ssRsrp=-86 ssRsrq=-8 ssSinr=2147483647 level=4 }}]"
    )
    report = parse_telephony_radio(nr_dump)
    assert report.ok is True
    assert report.registered is True
    assert report.network_type == "NR"
    assert report.bands == [78]
    assert report.earfcn == 632628
    assert report.bandwidth_khz is None
    assert report.rsrp_dbm == -86
    assert report.rsrq_db == -8
    assert report.sinr_db is None
    assert report.signal_level == 4
    assert report.carrier_aggregation is False


def test_radio_parser_android16_empty_cellinfo_fallback() -> None:
    android16_dump = (
        "mServiceState={mVoiceRegState=1(OUT_OF_SERVICE), mDataRegState=1(OUT_OF_SERVICE), "
        "mChannelNumber=-1, mCellBandwidths=[]}\n"
        "mCellInfo=[]\n"
        "mServiceState={mVoiceRegState=0(IN_SERVICE), mDataRegState=0(IN_SERVICE), "
        "mChannelNumber=3025, mCellBandwidths=[15000, 20000, 20000]}\n"
        "mSignalStrength=SignalStrength:{mLte=CellSignalStrengthLte: rssi=-65 rsrp=-95 "
        "rsrq=-11 rssnr=14 cqiTableIndex=2147483647 level=4,mNr=CellSignalStrengthNr: "
        "ssRsrp=2147483647 ssRsrq=2147483647 ssSinr=2147483647 level=0}"
    )
    report = parse_telephony_radio(android16_dump)
    assert report.ok is True
    assert report.registered is True
    assert report.network_type == "LTE"
    assert report.earfcn == 3025
    assert report.bandwidth_khz == 15000
    assert report.rsrp_dbm == -95
    assert report.rsrq_db == -11
    assert report.sinr_db == 14
    assert report.signal_level == 4
    assert report.carrier_aggregation is True


def test_radio_parser_unregistered_and_empty() -> None:
    unreg = "mCellInfo=[CellInfoLte:{mRegistered=NO CellIdentityLte:{ mEarfcn=1850 mBands=[3] }}]"
    report = parse_telephony_radio(unreg)
    assert report.ok is True
    assert report.registered is False
    assert report.network_type is None
    assert report.bands == []

    empty_report = parse_telephony_radio("")
    assert empty_report.ok is True
    assert empty_report.registered is None


async def test_radio_report_command_failed(fake_runner: FakeAdbRunner) -> None:
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "telephony.registry"),
        AdbResult(returncode=255, stdout="", stderr="Can't find service: telephony.registry"),
    )
    with pytest.raises(McpToolError) as exc_info:
        await get_radio_report(fake_runner)
    assert exc_info.value.error.code == ErrorCode.ADB_COMMAND_FAILED


async def test_system_report_full_fixtures(fake_runner: FakeAdbRunner) -> None:
    uptime_out = " 15:10:02 up 2 days,  3:12,  0 users,  load average: 1.20, 1.05, 0.98\n"
    fake_runner.on_run(
        lambda args: args == ("shell", "uptime"),
        AdbResult(returncode=0, stdout=uptime_out, stderr=""),
    )
    fake_runner.on_run(
        lambda args: args == ("shell", "cat", "/proc/meminfo"),
        AdbResult(returncode=0, stdout=load_fixture("proc_meminfo.txt"), stderr=""),
    )
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "meminfo"),
        AdbResult(returncode=0, stdout=load_fixture("dumpsys_meminfo.txt"), stderr=""),
    )
    fake_runner.on_run(
        lambda args: args == ("shell", "dumpsys", "thermalservice"),
        AdbResult(returncode=0, stdout=load_fixture("dumpsys_thermalservice.txt"), stderr=""),
    )
    fake_runner.on_run(
        lambda args: args == ("shell", "df", "-k", "/data"),
        AdbResult(returncode=0, stdout=load_fixture("df_data.txt"), stderr=""),
    )

    report = await get_system_report(fake_runner, top_n=10)

    assert report.ok is True
    assert report.uptime is not None and "up 2 days" in report.uptime
    assert report.ram_total_mb == 11200.0
    assert report.ram_available_mb == 4600.0
    assert report.ram_used_mb == 6600.0
    assert report.zram_total_mb == 4096.0
    assert report.zram_used_mb == 1536.0
    assert len(report.top_processes) == 10
    assert report.top_processes[0].name == "system"
    assert report.top_processes[0].pid == 1812
    assert report.top_processes[0].pss_mb == 305.2
    assert report.top_processes[2].name == "com.example.gcam"
    # Fixture has 14 sensors; must be strictly capped at <= 12.
    assert len(report.thermal_zones) == 12
    assert report.thermal_zones[0].name == "cpu-0-0"
    assert report.thermal_zones[0].type == "cpu"
    assert report.thermal_zones[0].value_c == 34.2
    assert report.data_storage is not None
    assert report.data_storage.mount_point == "/data"
    assert report.data_storage.total_gb == 230.0
    assert report.data_storage.used_gb == 104.0
    assert report.data_storage.available_gb == 126.0
    assert report.data_storage.use_percent == 46


@pytest.mark.parametrize(
    ("requested_top_n", "expected_len"),
    [
        (50, 10),
        (10, 10),
        (3, 3),
        (0, 1),
        (-5, 1),
    ],
)
def test_system_top_n_clamping(requested_top_n: int, expected_len: int) -> None:
    entries = parse_top_processes_meminfo(
        load_fixture("dumpsys_meminfo.txt"),
        top_n=requested_top_n,
    )
    assert len(entries) == expected_len


def test_ansi_and_control_char_stripping() -> None:
    dirty_meminfo = (
        "Total PSS by process:\n"
        "    102,400K: \x1b[31mcom.evil\x07.app\x1b[0m (pid 555)\n"
    )
    procs = parse_top_processes_meminfo(dirty_meminfo, top_n=5)
    assert len(procs) == 1
    assert procs[0].name == "com.evil .app"
    assert "\x1b" not in procs[0].name
    assert "\x07" not in procs[0].name

    dirty_thermal = (
        "Current temperatures from HAL:\n"
        "  Temperature{mValue=41.5, mType=0, mName=\x1b[33mcpu\x00-hot\x1b[0m, mStatus=1}\n"
    )
    zones = parse_thermalservice(dirty_thermal)
    assert len(zones) == 1
    assert zones[0].name == "cpu -hot"
    assert "\x1b" not in zones[0].name
    assert "\x00" not in zones[0].name

    dirty_uptime = "\x1b[1m 10:00:00 up 1 day\x07\x1b[0m\n"
    uptime = parse_uptime(dirty_uptime)
    assert uptime == "10:00:00 up 1 day"


def test_system_parsers_handle_empty_and_malformed() -> None:
    assert parse_proc_meminfo("") == (None, None, None, None, None)
    assert parse_top_processes_meminfo("garbage") == []
    assert parse_thermalservice("garbage") == []
    assert parse_df_data("Filesystem 1K-blocks\nbad line") is None


async def test_system_report_device_offline(fake_runner: FakeAdbRunner) -> None:
    fake_runner.on_run(
        lambda args: args == ("shell", "uptime"),
        AdbResult(returncode=1, stdout="", stderr="error: device not found"),
    )
    with pytest.raises(McpToolError) as exc_info:
        await get_system_report(fake_runner)
    assert exc_info.value.error.code == ErrorCode.DEVICE_OFFLINE
