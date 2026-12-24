"""Entry point for CONTROL ROOM v1.0.0 (Multi-Brand WebView2 Desktop Utility)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from logging.handlers import RotatingFileHandler

from src import __version__
from src.core.config_loader import PROJECT_ROOT, load_config
from src.core.hw_identity import get_system_info
from src.ec.base import is_admin
from src.ec.registry import create_adapter
from src.telemetry.sensors import SensorCollector


def _configure_logging() -> None:
    log_dir = PROJECT_ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "app.log"

    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            log_file,
            maxBytes=512 * 1024,
            backupCount=1,
            encoding="utf-8",
        )
    ]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )

    def _log_uncaught(exc_type: type[BaseException], exc_val: BaseException, exc_tb: object) -> None:
        logging.critical("Uncaught exception", exc_info=(exc_type, exc_val, exc_tb))  # type: ignore[arg-type]

    sys.excepthook = _log_uncaught


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="control-room",
        description=f"CONTROL ROOM v{__version__} — Lightweight Multi-Brand Windows 10/11 Utility.",
    )
    parser.add_argument(
        "--test-once",
        action="store_true",
        help="Print one TelemetrySnapshot, detected vendor, capabilities, and exit.",
    )
    parser.add_argument(
        "--tray-only",
        action="store_true",
        help="Launch lightweight system tray mode without opening the dashboard window.",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Launch the GUI app minimized to the system tray.",
    )
    parser.add_argument(
        "--no-elevate",
        action="store_true",
        default=False,
        help="Run gracefully in read-only fallback mode without requiring elevation (for tests).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Force dry-run mode (overrides config dry_run_ec).",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Optional path to settings.json.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run CLI snapshot, tray-only mode, or the WebView2 desktop GUI."""
    args = _parse_args(argv)
    _configure_logging()

    config = load_config(args.config)
    force_dry_run = bool(args.dry_run or config.dry_run_ec)

    if args.test_once:
        sys_info = get_system_info()
        adapter = create_adapter(config, system_info=sys_info, dry_run=force_dry_run)
        caps = adapter.get_capabilities()
        ec_state = adapter.read_state()
        collector = SensorCollector(
            ec_temp_reader=getattr(adapter, "read_cpu_temp", None)
        )
        try:
            snapshot = collector.collect(cpu_sample_interval=0.2)
            payload = {
                "app_name": config.app_name,
                "version": __version__,
                "is_admin": is_admin(),
                "no_elevate": bool(args.no_elevate),
                "vendor": caps.vendor,
                "board_id": caps.board_id,
                "capabilities": caps.to_dict(),
                "ec_status": adapter.get_backend_status(),
                "cpu_temp_diagnostics": collector.get_diagnostics(),
                "battery_limit_percent": ec_state.battery_limit_percent,
                "cooler_boost_enabled": ec_state.cooler_boost_enabled,
                "fan_mode": ec_state.fan_mode,
                "system_info": sys_info,
                "snapshot": snapshot.to_dict(),
            }
            print(json.dumps(payload, indent=2))
            return 0
        finally:
            adapter.close()
            collector.close()

    if args.tray_only:
        from src.ui.tray_app import ControlRoomTrayApp

        tray_app = ControlRoomTrayApp(config)
        tray_app.run()
        return 0

    from src.ui.web_bridge import ControlRoomWebApp

    app = ControlRoomWebApp(config, start_minimized=args.minimized, force_dry_run=force_dry_run)
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
