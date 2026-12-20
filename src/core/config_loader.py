"""Configuration loader, persistence, and schema validation for CONTROL ROOM."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _detect_project_root() -> Path:
    """Resolve the writable project root for both source runs and PyInstaller builds."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        # Repo layout: C:\GAMES\CONTROL ROOM\dist\ControlRoom\ControlRoom.exe
        candidate_root = exe_dir.parent.parent
        if (candidate_root / "config" / "settings.json").exists():
            return candidate_root
        # Installed layout: C:\Program Files\CONTROL ROOM\ControlRoom.exe
        return exe_dir
    return Path(__file__).resolve().parents[2]


PROJECT_ROOT = _detect_project_root()
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "settings.json"


@dataclass(frozen=True)
class ThermalAlertConfig:
    """Validated thermal alert thresholds and anti-spam timing settings."""

    cpu_warn_c: float = 88.0
    cpu_crit_c: float = 95.0
    gpu_warn_c: float = 83.0
    gpu_crit_c: float = 88.0
    reset_delta_c: float = 6.0
    hold_seconds: float = 6.0
    cooldown_seconds: float = 120.0


@dataclass(frozen=True)
class LoggingConfig:
    """CSV telemetry logging configuration with size cap."""

    enabled: bool = True
    csv_path: Path = PROJECT_ROOT / "logs" / "telemetry.csv"
    max_bytes: int = 2 * 1024 * 1024  # 2 MB cap


@dataclass(frozen=True)
class UIConfig:
    """Visual and motion preferences for the desktop dashboard."""

    transitions_enabled: bool = True


@dataclass(frozen=True)
class AppConfig:
    """Top-level validated application configuration."""

    app_name: str
    expected_board_match: str
    poll_interval_ac_sec: float
    poll_interval_battery_sec: float
    thermal_alerts: ThermalAlertConfig
    logging: LoggingConfig
    dry_run_ec: bool
    msi_board_prefixes: tuple[str, ...] = ("MS-",)
    poll_interval_tray_sec: float = 10.0
    enable_optional_direct_ec: bool = False
    ui: UIConfig = field(default_factory=UIConfig)
    root_dir: Path = PROJECT_ROOT
    config_path: Path = DEFAULT_CONFIG_PATH


def _require_positive(value: Any, name: str) -> float:
    num = float(value)
    if num <= 0:
        raise ValueError(f"{name} must be > 0, got {num}")
    return num


def _require_non_negative(value: Any, name: str) -> float:
    num = float(value)
    if num < 0:
        raise ValueError(f"{name} must be >= 0, got {num}")
    return num


def _resolve_csv_path(raw_path: str) -> Path:
    path = Path(raw_path)
    resolved = path if path.is_absolute() else (PROJECT_ROOT / path)
    resolved = resolved.resolve()
    root_resolved = PROJECT_ROOT.resolve()
    if root_resolved not in resolved.parents and resolved != root_resolved:
        raise ValueError(f"logging.csv_path must remain inside {root_resolved}")
    return resolved


def load_config(config_path: Path | str | None = None) -> AppConfig:
    """Load and validate settings JSON from disk."""
    path = Path(config_path).resolve() if config_path else DEFAULT_CONFIG_PATH
    with path.open("r", encoding="utf-8") as handle:
        raw: dict[str, Any] = json.load(handle)

    thermal_raw: dict[str, Any] = raw.get("thermal_alerts", {})
    cpu_warn_c = _require_positive(thermal_raw.get("cpu_warn_c", 88.0), "cpu_warn_c")
    cpu_crit_c = _require_positive(thermal_raw.get("cpu_crit_c", 95.0), "cpu_crit_c")
    gpu_warn_c = _require_positive(thermal_raw.get("gpu_warn_c", 83.0), "gpu_warn_c")
    gpu_crit_c = _require_positive(thermal_raw.get("gpu_crit_c", 88.0), "gpu_crit_c")

    if cpu_crit_c <= cpu_warn_c:
        raise ValueError(f"cpu_crit_c ({cpu_crit_c}) must be > cpu_warn_c ({cpu_warn_c})")
    if gpu_crit_c <= gpu_warn_c:
        raise ValueError(f"gpu_crit_c ({gpu_crit_c}) must be > gpu_warn_c ({gpu_warn_c})")

    thermal_alerts = ThermalAlertConfig(
        cpu_warn_c=cpu_warn_c,
        cpu_crit_c=cpu_crit_c,
        gpu_warn_c=gpu_warn_c,
        gpu_crit_c=gpu_crit_c,
        reset_delta_c=_require_non_negative(
            thermal_raw.get("reset_delta_c", 6.0), "reset_delta_c"
        ),
        hold_seconds=_require_non_negative(
            thermal_raw.get("hold_seconds", 6.0), "hold_seconds"
        ),
        cooldown_seconds=_require_non_negative(
            thermal_raw.get("cooldown_seconds", 120.0), "cooldown_seconds"
        ),
    )

    log_raw: dict[str, Any] = raw.get("logging", {})
    max_bytes = max(65536, int(log_raw.get("max_bytes", 2 * 1024 * 1024)))
    logging_cfg = LoggingConfig(
        enabled=bool(log_raw.get("enabled", True)),
        csv_path=_resolve_csv_path(str(log_raw.get("csv_path", "logs/telemetry.csv"))),
        max_bytes=max_bytes,
    )

    ui_raw: dict[str, Any] = raw.get("ui", {})
    ui_cfg = UIConfig(
        transitions_enabled=bool(ui_raw.get("transitions_enabled", True)),
    )

    raw_prefixes = raw.get("msi_board_prefixes", ["MS-"])
    prefixes = tuple(str(p).strip().upper() for p in raw_prefixes if str(p).strip()) or ("MS-",)

    return AppConfig(
        app_name=str(raw.get("app_name", "CONTROL ROOM")).strip() or "CONTROL ROOM",
        expected_board_match=str(raw.get("expected_board_match", "MS-1585")).strip(),
        msi_board_prefixes=prefixes,
        poll_interval_ac_sec=_require_positive(
            raw.get("poll_interval_ac_sec", 2.5), "poll_interval_ac_sec"
        ),
        poll_interval_battery_sec=_require_positive(
            raw.get("poll_interval_battery_sec", 8.0), "poll_interval_battery_sec"
        ),
        poll_interval_tray_sec=_require_positive(
            raw.get("poll_interval_tray_sec", 10.0), "poll_interval_tray_sec"
        ),
        thermal_alerts=thermal_alerts,
        logging=logging_cfg,
        dry_run_ec=bool(raw.get("dry_run_ec", False)),
        enable_optional_direct_ec=bool(raw.get("enable_optional_direct_ec", False)),
        ui=ui_cfg,
        root_dir=PROJECT_ROOT,
        config_path=path,
    )


def save_config(config: AppConfig, config_path: Path | str | None = None) -> Path:
    """Persist validated AppConfig back to settings.json cleanly."""
    path = Path(config_path).resolve() if config_path else config.config_path
    path.parent.mkdir(parents=True, exist_ok=True)

    try:
        rel_csv = config.logging.csv_path.resolve().relative_to(PROJECT_ROOT.resolve())
        csv_value = rel_csv.as_posix()
    except ValueError:
        csv_value = str(config.logging.csv_path)

    payload: dict[str, Any] = {
        "app_name": config.app_name,
        "expected_board_match": config.expected_board_match,
        "msi_board_prefixes": list(config.msi_board_prefixes),
        "poll_interval_ac_sec": config.poll_interval_ac_sec,
        "poll_interval_battery_sec": config.poll_interval_battery_sec,
        "poll_interval_tray_sec": config.poll_interval_tray_sec,
        "thermal_alerts": {
            "cpu_warn_c": round(config.thermal_alerts.cpu_warn_c, 1),
            "cpu_crit_c": round(config.thermal_alerts.cpu_crit_c, 1),
            "gpu_warn_c": round(config.thermal_alerts.gpu_warn_c, 1),
            "gpu_crit_c": round(config.thermal_alerts.gpu_crit_c, 1),
            "reset_delta_c": round(config.thermal_alerts.reset_delta_c, 1),
            "hold_seconds": round(config.thermal_alerts.hold_seconds, 1),
            "cooldown_seconds": round(config.thermal_alerts.cooldown_seconds, 1),
        },
        "logging": {
            "enabled": config.logging.enabled,
            "csv_path": csv_value,
            "max_bytes": config.logging.max_bytes,
        },
        "ui": {
            "transitions_enabled": config.ui.transitions_enabled,
        },
        "dry_run_ec": config.dry_run_ec,
        "enable_optional_direct_ec": config.enable_optional_direct_ec,
    }
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    return path
