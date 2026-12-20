"""Lightweight pystray system tray controller for CONTROL ROOM."""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Callable

import pystray
from PIL import Image

from src.core.config_loader import AppConfig
from src.core.power_plan import list_plans, set_plan
from src.core.thermal_watcher import AlertLevel, ThermalWatcher
from src.telemetry.logger import TelemetryCSVLogger
from src.telemetry.sensors import SensorCollector, TelemetrySnapshot
from src.ui.icon_assets import load_tray_icon
from src.ui.notify_win11 import send_thermal_notification

logger = logging.getLogger(__name__)


def format_status_line(snapshot: TelemetrySnapshot | None) -> str:
    """Format a compact status string suitable for tray tooltip and disabled label."""
    if snapshot is None:
        return "GPU: -- | CPU: -- | RAM: -- | BAT: --"

    gpu = f"{snapshot.gpu_temp_c:.0f}°C" if snapshot.gpu_temp_c is not None else "N/A"
    cpu = f"{snapshot.cpu_percent:.0f}%"
    if snapshot.cpu_temp_c is not None:
        cpu = f"{snapshot.cpu_temp_c:.0f}°C/{cpu}"
    ram = f"{snapshot.ram_percent:.0f}%"

    if snapshot.battery_percent is None:
        bat = "N/A"
    else:
        pwr = "AC" if snapshot.on_ac_power else ("BAT" if snapshot.on_ac_power is False else "?")
        bat = f"{snapshot.battery_percent}% ({pwr})"

    # Windows tray tooltip limit is 127 characters.
    return f"GPU: {gpu} | CPU: {cpu} | RAM: {ram} | BAT: {bat}"[:127]


class TrayController:
    """Lightweight tray host usable standalone or paired with the desktop GUI."""

    def __init__(
        self,
        config: AppConfig,
        watcher: ThermalWatcher,
        on_show: Callable[[], None] | None = None,
        on_exit: Callable[[], None] | None = None,
        on_event: Callable[[str], None] | None = None,
        on_plan_changed: Callable[[str], None] | None = None,
    ) -> None:
        self.config = config
        self.watcher = watcher
        self._on_show = on_show
        self._on_exit_cb = on_exit
        self._on_event = on_event
        self._on_plan_changed = on_plan_changed
        self._logs_dir: Path = config.logging.csv_path.parent
        self._lock = threading.Lock()
        self._latest_snapshot: TelemetrySnapshot | None = None
        self._last_level: AlertLevel = "normal"
        self._icon_cache: dict[AlertLevel, Image.Image] = {
            lvl: load_tray_icon(lvl, size=64) for lvl in ("normal", "warn", "crit")
        }
        self._icon = pystray.Icon(
            name=config.app_name,
            icon=self._icon_cache["normal"],
            title=f"{config.app_name} — Starting...",
            menu=self._build_menu(),
        )
        self._thread: threading.Thread | None = None

    def _emit_event(self, text: str) -> None:
        if self._on_event is not None:
            self._on_event(text)

    def _get_status_label(self, _item: pystray.MenuItem) -> str:
        with self._lock:
            return format_status_line(self._latest_snapshot)

    def _is_snoozed(self, _item: pystray.MenuItem) -> bool:
        return self.watcher.is_snoozed()

    def _power_plan_items(self) -> list[pystray.MenuItem]:
        plans = list_plans()
        if not plans:
            return [pystray.MenuItem("No power plans detected", None, enabled=False)]

        def make_handler(guid: str, name: str) -> Callable[[pystray.Icon, pystray.MenuItem], None]:
            def _handler(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
                if set_plan(guid):
                    self._emit_event(f"Power plan switched to {name}")
                    if self._on_plan_changed is not None:
                        self._on_plan_changed(name)
                self._icon.update_menu()

            return _handler

        return [
            pystray.MenuItem(
                plan.name,
                make_handler(plan.guid, plan.name),
                checked=lambda _item, active=plan.active: active,
                radio=True,
            )
            for plan in plans
        ]

    def _handle_open(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        if self._on_show is not None:
            self._on_show()

    def _on_snooze(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        self.watcher.snooze_for(15)
        self._emit_event("Alerts snoozed for 15 min (tray)")
        self._icon.update_menu()

    def _on_resume(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        self.watcher.clear_snooze()
        self._emit_event("Alerts resumed (tray)")
        self._icon.update_menu()

    def _on_test_warning(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        send_thermal_notification(
            sensor="gpu",
            level="warn",
            temp_c=self.config.thermal_alerts.gpu_warn_c,
            threshold_c=self.config.thermal_alerts.gpu_warn_c,
            is_test=True,
        )
        self._emit_event("Sent test warning toast (tray)")

    def _on_open_logs(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        try:
            self._logs_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(str(self._logs_dir))  # type: ignore[attr-defined]
        except OSError as exc:
            logger.warning("Failed to open logs folder %s: %s", self._logs_dir, exc)

    def _on_exit(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        if self._on_exit_cb is not None:
            self._on_exit_cb()
        else:
            self.stop()

    def _build_menu(self) -> pystray.Menu:
        items: list[pystray.MenuItem] = []
        if self._on_show is not None:
            items.append(pystray.MenuItem("Open CONTROL ROOM", self._handle_open, default=True))
        items.extend(
            [
                pystray.MenuItem(self._get_status_label, None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Power Plan", pystray.Menu(lambda: self._power_plan_items())),
                pystray.MenuItem(
                    "Snooze Alerts (15 min)",
                    self._on_snooze,
                    visible=lambda item: not self._is_snoozed(item),
                ),
                pystray.MenuItem(
                    "Resume Alerts",
                    self._on_resume,
                    visible=self._is_snoozed,
                ),
                pystray.MenuItem("Test Warning Notification", self._on_test_warning),
                pystray.MenuItem("Open Logs Folder", self._on_open_logs),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit", self._on_exit),
            ]
        )
        return pystray.Menu(*items)

    def update(self, snapshot: TelemetrySnapshot, level: AlertLevel) -> None:
        """Refresh tray tooltip and status dot badge."""
        with self._lock:
            self._latest_snapshot = snapshot
        try:
            self._icon.title = format_status_line(snapshot)
            if level != self._last_level:
                self._icon.icon = self._icon_cache[level]
                self._last_level = level
        except Exception as exc:
            logger.debug("Tray update error: %s", exc)

    def refresh_menu(self) -> None:
        """Trigger a dynamic menu refresh."""
        try:
            self._icon.update_menu()
        except Exception:
            pass

    def start_background(self) -> None:
        """Run the tray event loop on a daemon thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._icon.run, name="ControlRoomTray", daemon=True)
        self._thread.start()

    def run_blocking(self) -> None:
        """Run the tray event loop on the calling thread."""
        self._icon.run()

    def stop(self) -> None:
        """Stop the system tray icon cleanly."""
        try:
            self._icon.stop()
        except Exception:
            pass


class ControlRoomTrayApp:
    """Standalone tray-only application mode (used with --tray-only)."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.collector = SensorCollector()
        self.csv_logger = TelemetryCSVLogger(
            config.logging.csv_path,
            config.logging.enabled,
            max_bytes=config.logging.max_bytes,
        )
        self.watcher = ThermalWatcher(
            cpu_warn_c=config.thermal_alerts.cpu_warn_c,
            cpu_crit_c=config.thermal_alerts.cpu_crit_c,
            gpu_warn_c=config.thermal_alerts.gpu_warn_c,
            gpu_crit_c=config.thermal_alerts.gpu_crit_c,
            reset_delta_c=config.thermal_alerts.reset_delta_c,
            hold_seconds=config.thermal_alerts.hold_seconds,
            cooldown_seconds=config.thermal_alerts.cooldown_seconds,
        )
        self._stop_event = threading.Event()
        self.tray = TrayController(config=config, watcher=self.watcher, on_exit=self.stop)
        self._poll_thread = threading.Thread(
            target=self._poll_loop,
            name="ControlRoomPoller",
            daemon=True,
        )

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            snapshot = self.collector.collect()
            self.csv_logger.write(snapshot)
            events = self.watcher.evaluate(snapshot.cpu_temp_c, snapshot.gpu_temp_c)
            for event in events:
                send_thermal_notification(
                    sensor=event.sensor,
                    level=event.level,
                    temp_c=event.temp_c,
                    threshold_c=event.threshold_c,
                )
            self.tray.update(snapshot, self.watcher.current_level())
            interval = (
                self.config.poll_interval_battery_sec
                if snapshot.on_ac_power is False
                else self.config.poll_interval_ac_sec
            )
            self._stop_event.wait(interval)

    def run(self) -> None:
        """Start background polling and block on tray event loop."""
        logger.info("Starting %s tray-only mode...", self.config.app_name)
        self._poll_thread.start()
        try:
            self.tray.run_blocking()
        finally:
            self.stop()

    def stop(self) -> None:
        """Shutdown polling and release resources cleanly."""
        if not self._stop_event.is_set():
            self._stop_event.set()
            self.tray.stop()
            self.collector.close()
