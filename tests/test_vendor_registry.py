"""Unit tests for multi-brand vendor detection, capability gating, and CSV rotation."""

from pathlib import Path

from src.core.config_loader import AppConfig, LoggingConfig, ThermalAlertConfig, UIConfig
from src.ec.registry import create_adapter, detect_vendor
from src.telemetry.logger import TelemetryCSVLogger
from src.telemetry.sensors import TelemetrySnapshot


def _make_config(tmp_path: Path, *, enable_direct_ec: bool = False) -> AppConfig:
    return AppConfig(
        app_name="CONTROL ROOM",
        expected_board_match="MS-1585",
        msi_board_prefixes=("MS-",),
        poll_interval_ac_sec=2.5,
        poll_interval_battery_sec=8.0,
        poll_interval_tray_sec=10.0,
        thermal_alerts=ThermalAlertConfig(),
        logging=LoggingConfig(enabled=True, csv_path=tmp_path / "telemetry.csv", max_bytes=1024),
        dry_run_ec=False,
        enable_optional_direct_ec=enable_direct_ec,
        ui=UIConfig(transitions_enabled=True),
        root_dir=tmp_path,
        config_path=tmp_path / "settings.json",
    )


def test_detect_vendor_msi_by_board_and_manufacturer() -> None:
    assert detect_vendor({"baseboard_product": "MS-1585", "baseboard_manufacturer": "Micro-Star International Co., Ltd."}) == "MSI"
    assert detect_vendor({"baseboard_product": "MS-17K4", "baseboard_manufacturer": "Unknown"}) == "MSI"


def test_detect_vendor_asus_by_mfg_and_model() -> None:
    assert detect_vendor({"baseboard_manufacturer": "ASUSTeK COMPUTER INC.", "baseboard_product": "GU604VI"}) == "ASUS"
    assert detect_vendor({"baseboard_manufacturer": "", "system_model": "ROG Zephyrus G16"}) == "ASUS"


def test_detect_vendor_universal_fallback() -> None:
    assert detect_vendor({"baseboard_manufacturer": "Dell Inc.", "baseboard_product": "0ABC12"}) == "Universal"
    assert detect_vendor({"baseboard_manufacturer": "HP", "system_model": "Victus 15"}) == "Universal"
    assert detect_vendor({}) == "Universal"


def test_universal_adapter_capabilities_gate_ec_controls(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    adapter = create_adapter(
        cfg,
        system_info={"baseboard_manufacturer": "Lenovo", "baseboard_product": "LNVNB161216"},
        probe_hardware=False,
    )
    caps = adapter.get_capabilities()
    assert caps.vendor == "Universal"
    assert caps.supports_power_presets is True
    assert caps.supports_battery_limit is False
    assert caps.supports_fan_mode is False
    assert caps.supports_cooler_boost is False
    assert adapter.set_battery_limit(80) is False
    assert adapter.set_cooler_boost(True) is False
    assert adapter.set_fan_mode("performance") is False


def test_msi_adapter_disables_optional_direct_ec_by_default(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, enable_direct_ec=False)
    adapter = create_adapter(
        cfg,
        system_info={"baseboard_manufacturer": "Micro-Star International Co., Ltd.", "baseboard_product": "MS-1585"},
        probe_hardware=False,
    )
    caps = adapter.get_capabilities()
    assert caps.vendor == "MSI"
    assert caps.board_id == "MS-1585"
    assert caps.supports_power_presets is True
    assert caps.supports_battery_limit is False
    assert adapter.enable_optional_direct_ec is False  # type: ignore[attr-defined]


def test_asus_adapter_degrades_safely_without_atk(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    adapter = create_adapter(
        cfg,
        system_info={"baseboard_manufacturer": "ASUSTeK COMPUTER INC.", "baseboard_product": "FX507ZI"},
        probe_hardware=False,
    )
    caps = adapter.get_capabilities()
    assert caps.vendor == "ASUS"
    assert caps.supports_power_presets is True
    assert caps.supports_cooler_boost is False
    assert caps.supports_battery_limit is False
    assert adapter.set_battery_limit(80) is False


def test_csv_logger_rotates_when_exceeding_max_bytes(tmp_path: Path) -> None:
    csv_file = tmp_path / "telemetry.csv"
    logger = TelemetryCSVLogger(csv_file, enabled=True, max_bytes=1024)
    snap = TelemetrySnapshot(
        timestamp="2026-12-20T12:00:00+05:30",
        cpu_percent=12.5,
        cpu_temp_c=None,
        gpu_temp_c=47.0,
        gpu_power_w=15.0,
        ram_percent=50.0,
        battery_percent=80,
        on_ac_power=True,
    )
    for _ in range(30):
        logger.write(snap)

    backup = tmp_path / "telemetry.1.csv"
    assert csv_file.exists()
    assert backup.exists()
    assert backup.stat().st_size >= 1024


def test_sensor_collector_uses_ec_temp_reader_and_reports_source() -> None:
    from src.telemetry.sensors import SensorCollector

    collector = SensorCollector(ec_temp_reader=lambda: 58.0)
    try:
        # Force LHM backoff so we test the EC temp reader deterministically without PowerShell.
        collector._lhm_next_probe_ts = float("inf")
        temp = collector._read_cpu_temp()
        assert temp == 58.0
        assert collector.get_diagnostics()["cpu_temp_source"] == "EC 0x68"
    finally:
        collector.close()


def test_msi_adapter_reports_direct_ec_disabled_hint(tmp_path: Path) -> None:
    from src.ec.vendors.msi_adapter import MSIControlAdapter

    adapter = MSIControlAdapter(
        dry_run=False,
        expected_board_match="MS-1585",
        board_id="MS-1585",
        enable_optional_direct_ec=False,
        probe_hardware=False,
    )
    adapter._admin = True
    # Simulate BIOS without MSI_ACPI so diagnostic hint is verified deterministically.
    adapter._run_ps_json = lambda *_a, **_kw: ({"found": False}, None)  # type: ignore[method-assign]
    adapter._probe_backend()
    status = adapter.get_backend_status()
    assert status["backend"] == "Read-Only (Direct EC Disabled)"
    assert status["direct_ec_enabled"] is False
    assert "enable_optional_direct_ec" in (status["diagnostic_hint"] or "")


def test_pe_architecture_check_rejects_invalid_and_detects_x64() -> None:
    from pathlib import Path
    from src.ec.direct_ec import _check_pe_architecture

    dll = Path(r"C:\GAMES\CONTROL ROOM\drivers\InpOutx64.dll")
    if dll.exists():
        assert _check_pe_architecture(dll) == "x64"
    assert _check_pe_architecture(Path(r"C:\GAMES\CONTROL ROOM\config\settings.json")) == "invalid-pe"
