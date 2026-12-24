"""Python <-> JS API bridge and WebView2 desktop host for CONTROL ROOM."""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import io
import logging
import os
import sys
import threading
import time
from collections import deque
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil
import webview
from PIL import Image

from src.core.config_loader import AppConfig, ThermalAlertConfig, UIConfig, save_config
from src.core.hw_identity import get_system_info
from src.core.power_plan import (
    PERFORMANCE_PRESETS,
    PowerPlan,
    apply_preset,
    get_active_preset_estimate,
    list_plans,
    set_plan,
)
from src.core.thermal_watcher import ThermalWatcher
from src.ec.base import relaunch_as_admin_detailed
from src.ec.registry import create_adapter
from src.telemetry.logger import TelemetryCSVLogger
from src.telemetry.sensors import SensorCollector, TelemetrySnapshot
from src.ui.hero_art import find_hero_image_path, save_user_hero_artwork
from src.ui.icon_assets import get_assets_dir, get_ico_path, get_logo_png_path
from src.ui.notify_win11 import send_thermal_notification
from src.ui.theme_extractor import AdaptiveTheme, extract_theme_from_image
from src.ui.tray_app import TrayController

logger = logging.getLogger(__name__)

APP_USER_MODEL_ID = "ControlRoom.MS1585.WebView2"


def _set_windows_app_id() -> None:
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _resolve_web_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / "src" / "ui" / "web"  # type: ignore[attr-defined]
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent / "web"


def _encode_image_data_uri(path: Path | None, max_size: tuple[int, int] = (1920, 1080)) -> str | None:
    if path is None or not path.exists():
        return None
    try:
        with Image.open(path) as img:
            rgb = img.convert("RGB")
            if rgb.width > max_size[0] or rgb.height > max_size[1]:
                rgb.thumbnail(max_size, Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=88, optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    except Exception as exc:
        logger.warning("Failed to encode image %s: %s", path, exc)
        return None


def _encode_logo_data_uri() -> str | None:
    path = get_logo_png_path()
    if not path.exists():
        return None
    try:
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:image/png;base64,{b64}"
    except Exception:
        return None


class ControlRoomWebApi:
    """Thread-safe API methods exposed directly to JavaScript via window.pywebview.api."""

    def __init__(self, host: ControlRoomWebApp) -> None:
        self._host = host

    def get_state(self) -> dict[str, Any]:
        return self._host.build_state_payload()

    def get_hero_image(self) -> dict[str, Any]:
        return self._host.get_hero_payload()

    def get_logo(self) -> str | None:
        return self._host.logo_data_uri

    def set_preset(self, name: str) -> dict[str, Any]:
        return self._host.action_set_preset(name)

    def set_cooler_boost(self, enabled: bool) -> dict[str, Any]:
        return self._host.action_set_cooler_boost(bool(enabled))

    def set_battery_limit(self, pct: int) -> dict[str, Any]:
        return self._host.action_set_battery_limit(int(pct))

    def set_fan_mode(self, mode: str) -> dict[str, Any]:
        return self._host.action_set_fan_mode(str(mode))

    def set_power_plan(self, guid: str) -> dict[str, Any]:
        return self._host.action_set_power_plan(str(guid))

    def save_thresholds(self, cfg: dict[str, Any]) -> dict[str, Any]:
        return self._host.action_save_thresholds(cfg)

    def set_reduce_motion(self, reduced: bool) -> dict[str, Any]:
        return self._host.action_set_reduce_motion(bool(reduced))

    def change_artwork(self) -> dict[str, Any]:
        return self._host.action_change_artwork()

    def enable_admin(self) -> dict[str, Any]:
        return self._host.action_enable_admin()

    def snooze_alerts(self) -> dict[str, Any]:
        return self._host.action_toggle_snooze()

    def test_toast(self) -> dict[str, Any]:
        return self._host.action_test_toast()

    def get_logs(self) -> dict[str, Any]:
        return self._host.action_get_logs()

    def open_logs_folder(self) -> dict[str, Any]:
        return self._host.action_open_logs_folder()

    def minimize_to_tray(self) -> dict[str, Any]:
        self._host.hide_to_tray()
        return {"ok": True}

    def quit_app(self) -> dict[str, Any]:
        threading.Thread(target=self._host.quit_app, daemon=True).start()
        return {"ok": True}


class ControlRoomWebApp:
    """Coordinates WebView2 window, pystray icon, telemetry poller, and EC adapter."""

    def __init__(
        self,
        config: AppConfig,
        *,
        start_minimized: bool = False,
        force_dry_run: bool = False,
    ) -> None:
        _set_windows_app_id()
        self.config = config
        self._force_dry_run = force_dry_run
        self._start_minimized = start_minimized
        # Cache SMBIOS identity once at startup (zero repeated PowerShell calls per tick).
        self._sys_info: dict[str, Any] = get_system_info()
        self.ec_adapter = create_adapter(
            config,
            system_info=self._sys_info,
            dry_run=force_dry_run,
        )
        self.collector = SensorCollector(
            ec_temp_reader=getattr(self.ec_adapter, "read_cpu_temp", None)
        )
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

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._quitting = False
        self._window_visible = not start_minimized
        self._ram_total_gb = round(psutil.virtual_memory().total / (1024**3), 1)
        self._event_log: deque[str] = deque(maxlen=120)
        self._snapshot: TelemetrySnapshot = self.collector.collect(cpu_sample_interval=None)
        self._plans: list[PowerPlan] = []
        self._active_preset = "balanced"
        self._battery_limit_pct = 60
        self._cooler_boost = False
        self._fan_mode = "auto"

        self._hero_path = find_hero_image_path()
        self._hero_version = 1
        self._hero_data_uri = _encode_image_data_uri(self._hero_path)
        self._theme: AdaptiveTheme = extract_theme_from_image(self._hero_path)
        self.logo_data_uri = _encode_logo_data_uri()

        caps = self.ec_adapter.get_capabilities()
        ec_diag = self.ec_adapter.get_backend_status()
        self._record_event(
            f"CONTROL ROOM v1.0.0 ready — {caps.vendor} · {caps.board_id} · {caps.backend_name}"
        )
        if not ec_diag.get("live_ec_writes"):
            if ec_diag.get("last_error"):
                self._record_event(f"EC DIAG: {ec_diag['last_error']}")
            if ec_diag.get("diagnostic_hint"):
                self._record_event(f"EC FIX: {ec_diag['diagnostic_hint']}")
        temp_diag = self.collector.get_diagnostics()
        if temp_diag.get("cpu_temp_source"):
            self._record_event(f"CPU temp source: {temp_diag['cpu_temp_source']}")
        elif temp_diag.get("cpu_temp_error"):
            self._record_event(f"CPU temp DIAG: {temp_diag['cpu_temp_error']}")

        self.tray = TrayController(
            config=config,
            watcher=self.watcher,
            on_show=self.show_window,
            on_exit=self.quit_app,
            on_event=self._record_event,
        )
        self._api = ControlRoomWebApi(self)
        self._window: webview.Window | None = None
        self._poll_thread = threading.Thread(
            target=self._poll_loop,
            name="ControlRoomPoller",
            daemon=True,
        )

    def _record_event(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._event_log.appendleft(f"[{ts}] {message}")

    def _load_initial_metadata(self) -> None:
        plans = list_plans()
        preset = get_active_preset_estimate()
        ec_state = self.ec_adapter.read_state()
        with self._lock:
            self._plans = plans
            self._active_preset = preset
            if ec_state.battery_limit_percent in (60, 80, 100):
                self._battery_limit_pct = ec_state.battery_limit_percent
            if ec_state.cooler_boost_enabled is not None:
                self._cooler_boost = ec_state.cooler_boost_enabled
            if ec_state.fan_mode in ("auto", "silent", "performance"):
                self._fan_mode = ec_state.fan_mode
        if ec_state.firmware_version:
            self._record_event(f"EC firmware detected: {ec_state.firmware_version}")

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            snap = self.collector.collect()
            self.csv_logger.write(snap)
            events = self.watcher.evaluate(snap.cpu_temp_c, snap.gpu_temp_c)
            for evt in events:
                send_thermal_notification(
                    sensor=evt.sensor,
                    level=evt.level,
                    temp_c=evt.temp_c,
                    threshold_c=evt.threshold_c,
                )
                self._record_event(
                    f"ALERT [{evt.level.upper()}] {evt.sensor.upper()} {evt.temp_c:.1f}°C (thr {evt.threshold_c:.1f}°C)"
                )
            with self._lock:
                self._snapshot = snap
            self.tray.update(snap, self.watcher.current_level())
            if not self._window_visible:
                interval = self.config.poll_interval_tray_sec
            elif snap.on_ac_power is False:
                interval = self.config.poll_interval_battery_sec
            else:
                interval = self.config.poll_interval_ac_sec
            self._stop_event.wait(interval)

    def get_hero_payload(self) -> dict[str, Any]:
        with self._lock:
            return {
                "version": self._hero_version,
                "data_uri": self._hero_data_uri,
                "filename": self._hero_path.name if self._hero_path else None,
                "theme": self._theme.to_dict(),
            }

    def build_state_payload(self) -> dict[str, Any]:
        t = self.config.thermal_alerts
        caps = self.ec_adapter.get_capabilities()
        temp_diag = self.collector.get_diagnostics()
        with self._lock:
            snap = self._snapshot
            ram_used = round(self._ram_total_gb * (snap.ram_percent / 100.0), 1)
            plans_list = [
                {"guid": p.guid, "name": p.name, "active": p.active} for p in self._plans
            ]
            return {
                "app_name": self.config.app_name,
                "version": "1.0.0",
                "vendor": caps.vendor,
                "board": caps.board_id,
                "is_ms1585": bool(self._sys_info.get("is_ms1585", False)),
                "capabilities": caps.to_dict(),
                "window_hidden": not self._window_visible,
                "snapshot": {
                    **snap.to_dict(),
                    "ram_used_gb": ram_used,
                    "ram_total_gb": self._ram_total_gb,
                    "cpu_temp_source": temp_diag.get("cpu_temp_source"),
                    "cpu_temp_error": temp_diag.get("cpu_temp_error"),
                },
                "alert_level": self.watcher.current_level(),
                "snoozed": self.watcher.is_snoozed(),
                "preset": self._active_preset,
                "preset_desc": PERFORMANCE_PRESETS.get(
                    self._active_preset, PERFORMANCE_PRESETS["balanced"]
                ).description,
                "cooler_boost": self._cooler_boost,
                "battery_limit": self._battery_limit_pct,
                "fan_mode": self._fan_mode,
                "power_plans": plans_list,
                "ec": self.ec_adapter.get_backend_status(),
                "thresholds": {
                    "cpu_warn_c": t.cpu_warn_c,
                    "cpu_crit_c": t.cpu_crit_c,
                    "gpu_warn_c": t.gpu_warn_c,
                    "gpu_crit_c": t.gpu_crit_c,
                    "hold_seconds": t.hold_seconds,
                    "reset_delta_c": t.reset_delta_c,
                    "cooldown_seconds": t.cooldown_seconds,
                },
                "ui": {
                    "reduce_motion": not self.config.ui.transitions_enabled,
                },
                "theme": self._theme.to_dict(),
                "hero_version": self._hero_version,
            }

    # ------------------------------------------------------------------ Actions
    def action_set_preset(self, name: str) -> dict[str, Any]:
        key = name.strip().lower()
        ok, msg = apply_preset(key)
        ec_suffix = ""
        if self.ec_adapter.live_writes_enabled:
            ec_ok = self.ec_adapter.set_shift_mode(key)
            fan_target = "auto" if key == "balanced" else key
            self.ec_adapter.set_fan_mode(fan_target)
            with self._lock:
                self._fan_mode = fan_target
            ec_suffix = " + EC shift/fan" if ec_ok else " (EC write failed)"
        elif not self.ec_adapter.dry_run:
            ec_suffix = " (powercfg applied)"
        if ok:
            with self._lock:
                self._active_preset = key
        self._record_event(f"{msg}{ec_suffix}")
        return {"ok": ok, "message": f"{msg}{ec_suffix}", "preset": self._active_preset}

    def _ec_failure_message(self, control_label: str) -> str:
        status = self.ec_adapter.get_backend_status()
        err = status.get("last_error") or status.get("backend") or "EC backend unavailable."
        return f"{control_label} unavailable: {err}"

    def action_set_cooler_boost(self, enabled: bool) -> dict[str, Any]:
        state_lbl = "ON" if enabled else "OFF"
        ok = self.ec_adapter.set_cooler_boost(enabled)
        if ok:
            with self._lock:
                self._cooler_boost = enabled
            tag = "[DRY-RUN] " if self.ec_adapter.dry_run else ""
            msg = f"{tag}Cooler Boost {state_lbl}"
            self._record_event(msg)
            return {"ok": True, "message": msg, "cooler_boost": enabled}
        msg = self._ec_failure_message("Cooler Boost (0x98)")
        self._record_event(msg)
        return {"ok": False, "message": msg, "cooler_boost": self._cooler_boost}

    def action_set_battery_limit(self, pct: int) -> dict[str, Any]:
        ok = self.ec_adapter.set_battery_limit(pct)
        if ok:
            with self._lock:
                self._battery_limit_pct = pct
            tag = "[DRY-RUN] " if self.ec_adapter.dry_run else ""
            msg = f"{tag}Battery limit set to {pct}%"
            self._record_event(msg)
            return {"ok": True, "message": msg, "battery_limit": pct}
        msg = self._ec_failure_message("Battery Limit (0xD7)")
        self._record_event(msg)
        return {"ok": False, "message": msg, "battery_limit": self._battery_limit_pct}

    def action_set_fan_mode(self, mode: str) -> dict[str, Any]:
        normalized = mode.strip().lower()
        ok = self.ec_adapter.set_fan_mode(normalized)
        if ok:
            with self._lock:
                self._fan_mode = normalized
            tag = "[DRY-RUN] " if self.ec_adapter.dry_run else ""
            msg = f"{tag}Fan mode set to {normalized.title()}"
            self._record_event(msg)
            return {"ok": True, "message": msg, "fan_mode": normalized}
        msg = self._ec_failure_message("Fan Mode (0xD4)")
        self._record_event(msg)
        return {"ok": False, "message": msg, "fan_mode": self._fan_mode}

    def action_set_power_plan(self, guid: str) -> dict[str, Any]:
        ok = set_plan(guid)
        if ok:
            plans = list_plans()
            with self._lock:
                self._plans = plans
            name = next((p.name for p in plans if p.guid == guid.lower()), guid)
            self.tray.refresh_menu()
            self._record_event(f"Power plan switched → {name}")
            return {"ok": True, "message": f"Power plan: {name}"}
        return {"ok": False, "message": "Failed to switch Windows power plan."}

    def action_save_thresholds(self, cfg: dict[str, Any]) -> dict[str, Any]:
        try:
            cpu_warn = float(cfg["cpu_warn_c"])
            cpu_crit = float(cfg["cpu_crit_c"])
            gpu_warn = float(cfg["gpu_warn_c"])
            gpu_crit = float(cfg["gpu_crit_c"])
            cooldown = float(cfg["cooldown_seconds"])
            if cpu_crit <= cpu_warn or gpu_crit <= gpu_warn or cooldown < 0:
                raise ValueError("Critical must exceed Warning and Cooldown must be ≥ 0.")
            new_thermal = ThermalAlertConfig(
                cpu_warn_c=cpu_warn,
                cpu_crit_c=cpu_crit,
                gpu_warn_c=gpu_warn,
                gpu_crit_c=gpu_crit,
                reset_delta_c=self.config.thermal_alerts.reset_delta_c,
                hold_seconds=self.config.thermal_alerts.hold_seconds,
                cooldown_seconds=cooldown,
            )
            self.config = replace(self.config, thermal_alerts=new_thermal)
            save_config(self.config)
            self.watcher.thresholds["cpu"] = (cpu_warn, cpu_crit)
            self.watcher.thresholds["gpu"] = (gpu_warn, gpu_crit)
            self.watcher.cooldown_seconds = cooldown
            msg = "Thresholds saved to settings.json"
            self._record_event(
                f"Saved thresholds (CPU {cpu_warn:g}/{cpu_crit:g}°C, GPU {gpu_warn:g}/{gpu_crit:g}°C, CD {cooldown:g}s)"
            )
            return {"ok": True, "message": msg}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def action_set_reduce_motion(self, reduced: bool) -> dict[str, Any]:
        self.config = replace(self.config, ui=UIConfig(transitions_enabled=not reduced))
        try:
            save_config(self.config)
            msg = "Motion reduced" if reduced else "Glass animations enabled"
            self._record_event(msg)
            return {"ok": True, "message": msg, "reduce_motion": reduced}
        except OSError as exc:
            return {"ok": False, "message": str(exc)}

    def action_change_artwork(self) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False, "message": "Window not ready."}
        try:
            result = self._window.create_file_dialog(
                webview.FileDialog.OPEN,
                allow_multiple=False,
                file_types=("Image Files (*.png;*.jpg;*.jpeg;*.webp)", "All files (*.*)"),
            )
        except Exception as exc:
            return {"ok": False, "message": f"Dialog error: {exc}"}

        if not result:
            return {"ok": False, "cancelled": True, "message": "Cancelled"}

        selected = result[0]
        try:
            dest = save_user_hero_artwork(selected)
            new_uri = _encode_image_data_uri(dest)
            new_theme = extract_theme_from_image(dest)
            with self._lock:
                self._hero_path = dest
                self._hero_data_uri = new_uri
                self._theme = new_theme
                self._hero_version += 1
            self._record_event(f"Artwork updated → {dest.name} (accent {new_theme.accent})")
            return {
                "ok": True,
                "message": f"Artwork updated · Accent {new_theme.accent}",
                "hero": self.get_hero_payload(),
            }
        except Exception as exc:
            return {"ok": False, "message": f"Artwork error: {exc}"}

    def _find_window_hwnd(self) -> int | None:
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=False)
            find_win = user32.FindWindowW
            find_win.argtypes = [ctypes.wintypes.LPCWSTR, ctypes.wintypes.LPCWSTR]
            find_win.restype = ctypes.wintypes.HWND
            hwnd = find_win(None, f"{self.config.app_name}  —  MS-1585")
            return int(hwnd) if hwnd else None
        except Exception:
            return None

    def action_enable_admin(self) -> dict[str, Any]:
        if self.ec_adapter.get_backend_status().get("is_admin"):
            return {"ok": True, "message": "Already running as Administrator."}
        self._record_event("Requesting UAC elevation for standalone EC control...")
        hwnd = self._find_window_hwnd()
        ok, message = relaunch_as_admin_detailed(hwnd=hwnd)
        if ok:
            # Delay shutdown briefly so pywebview finishes returning the JS response cleanly.
            timer = threading.Timer(0.45, self.quit_app)
            timer.daemon = True
            timer.start()
            return {"ok": True, "message": message}
        self._record_event(message)
        return {"ok": False, "message": message}

    def action_toggle_snooze(self) -> dict[str, Any]:
        if self.watcher.is_snoozed():
            self.watcher.clear_snooze()
            self._record_event("Alerts resumed.")
            self.tray.refresh_menu()
            return {"ok": True, "snoozed": False, "message": "Alerts resumed"}
        self.watcher.snooze_for(15)
        self._record_event("Alerts snoozed for 15 minutes.")
        self.tray.refresh_menu()
        return {"ok": True, "snoozed": True, "message": "Alerts snoozed (15m)"}

    def action_test_toast(self) -> dict[str, Any]:
        threading.Thread(
            target=lambda: send_thermal_notification(
                sensor="gpu",
                level="warn",
                temp_c=self.config.thermal_alerts.gpu_warn_c,
                threshold_c=self.config.thermal_alerts.gpu_warn_c,
                is_test=True,
            ),
            daemon=True,
        ).start()
        self._record_event("Fired test Windows 11 toast notification.")
        return {"ok": True, "message": "Test notification sent"}

    def action_get_logs(self) -> dict[str, Any]:
        with self._lock:
            events = list(self._event_log)
        csv_path = self.config.logging.csv_path
        if not csv_path.exists():
            csv_lines = ["No telemetry.csv recorded yet."]
        else:
            try:
                all_lines = csv_path.read_text(encoding="utf-8").splitlines()
                csv_lines = all_lines[:1] + all_lines[-28:] if len(all_lines) > 29 else all_lines
            except OSError as exc:
                csv_lines = [f"Error reading CSV: {exc}"]
        return {"events": events, "csv_lines": csv_lines, "csv_name": csv_path.name}

    def action_open_logs_folder(self) -> dict[str, Any]:
        try:
            folder = self.config.logging.csv_path.parent
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))  # type: ignore[attr-defined]
            return {"ok": True, "message": "Opened logs folder"}
        except OSError as exc:
            return {"ok": False, "message": str(exc)}

    # ------------------------------------------------------------------ Window lifecycle
    def _on_closing(self) -> bool:
        if self._quitting:
            return True
        self.hide_to_tray()
        return False

    def hide_to_tray(self) -> None:
        self._window_visible = False
        if self._window is not None:
            try:
                self._window.hide()
                self._record_event("Minimized to system tray (low-overhead polling active).")
            except Exception:
                pass

    def show_window(self) -> None:
        self._window_visible = True
        if self._window is not None:
            try:
                self._window.show()
                self._window.restore()
            except Exception:
                pass

    def quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._stop_event.set()
        self.tray.stop()
        self.ec_adapter.close()
        self.collector.close()
        if self._window is not None:
            try:
                self._window.destroy()
            except Exception:
                pass

    def _on_loaded(self) -> None:
        if self._start_minimized:
            self.hide_to_tray()
        # Apply custom Windows titlebar/taskbar icon via 64-bit safe Win32 WM_SETICON.
        ico_path = get_ico_path()
        if ico_path.exists():
            try:
                hwnd = self._find_window_hwnd()
                if hwnd:
                    user32 = ctypes.WinDLL("user32", use_last_error=False)
                    load_img = user32.LoadImageW
                    load_img.argtypes = [
                        ctypes.wintypes.HINSTANCE,
                        ctypes.wintypes.LPCWSTR,
                        ctypes.wintypes.UINT,
                        ctypes.c_int,
                        ctypes.c_int,
                        ctypes.wintypes.UINT,
                    ]
                    load_img.restype = ctypes.wintypes.HANDLE
                    send_msg = user32.SendMessageW
                    send_msg.argtypes = [
                        ctypes.wintypes.HWND,
                        ctypes.wintypes.UINT,
                        ctypes.wintypes.WPARAM,
                        ctypes.wintypes.LPARAM,
                    ]
                    send_msg.restype = ctypes.c_ssize_t

                    IMAGE_ICON = 1
                    LR_LOADFROMFILE = 0x0010
                    WM_SETICON = 0x0080
                    hicon_big = load_img(None, str(ico_path), IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
                    hicon_sm = load_img(None, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
                    if hicon_big:
                        send_msg(hwnd, WM_SETICON, 1, hicon_big)
                    if hicon_sm:
                        send_msg(hwnd, WM_SETICON, 0, hicon_sm)
            except Exception as exc:
                logger.debug("WM_SETICON skipped: %s", exc)

    def run(self) -> None:
        web_dir = _resolve_web_dir()
        index_html = web_dir / "index.html"
        if not index_html.exists():
            raise FileNotFoundError(f"Web UI entry point missing: {index_html}")

        self._poll_thread.start()
        self.tray.start_background()
        threading.Thread(target=self._load_initial_metadata, daemon=True).start()

        self._window = webview.create_window(
            title=f"{self.config.app_name}  —  MS-1585",
            url=index_html.as_uri(),
            js_api=self._api,
            width=1160,
            height=800,
            min_size=(960, 680),
            background_color=self._theme.bg_tint,
            text_select=False,
        )
        self._window.events.closing += self._on_closing
        self._window.events.loaded += self._on_loaded

        # Isolate elevated vs non-elevated WebView2 profiles strictly inside logs/ so UAC handoffs never lock.
        is_elevated = bool(self.ec_adapter.get_backend_status().get("is_admin"))
        wv_profile = self.config.root_dir / "logs" / ("wv2_admin" if is_elevated else "wv2_user")
        wv_profile.mkdir(parents=True, exist_ok=True)
        logger.info("Starting WebView2 (elevated=%s, profile=%s)", is_elevated, wv_profile)

        # Force Edge Chromium (WebView2) backend with zero dev console popups.
        webview.start(
            gui="edgechromium",
            debug=False,
            private_mode=False,
            storage_path=str(wv_profile),
        )
        # Ensure clean shutdown once webview loop exits.
        self._quitting = True
        self._stop_event.set()
        self.tray.stop()
        self.ec_adapter.close()
        self.collector.close()
        time.sleep(0.05)
