"""Obsidian & Kintsugi Gold luxury-gamer desktop dashboard for CONTROL ROOM (v0.2)."""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import threading
import tkinter.filedialog as filedialog
from collections import deque
from dataclasses import replace
from datetime import datetime
from typing import Any

import customtkinter as ctk
import psutil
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
from src.core.thermal_watcher import AlertLevel, ThermalWatcher
from src.ec.adapter import MSIControlAdapter, relaunch_as_admin
from src.telemetry.logger import TelemetryCSVLogger
from src.telemetry.sensors import SensorCollector, TelemetrySnapshot
from src.ui.hero_art import get_hero_storage_path, load_blended_hero, save_user_hero_artwork
from src.ui.icon_assets import get_ico_path, get_logo_png_path
from src.ui.notify_win11 import send_thermal_notification
from src.ui.transitions import TransitionManager
from src.ui.tray_app import TrayController

logger = logging.getLogger(__name__)

# Obsidian & Kintsugi Gold palette
BG_CANVAS = "#141413"        # Matte charcoal canvas
BG_CARD = "#1B1A18"          # Elevated obsidian card
BG_SURFACE = "#22201C"       # Subtle inset / control fill
BG_HOVER = "#2A2721"         # Hover charcoal surface
BORDER_GOLD = "#3A3426"      # Hairline muted gold border
BORDER_SUBTLE = "#2A2825"    # Subtle charcoal border
TEXT_IVORY = "#F3EFE6"       # Warm ivory primary text
TEXT_STONE = "#A8A092"       # Stone muted secondary text
GOLD = "#D4AF5A"             # Primary Kintsugi gold accent
GOLD_HOVER = "#E8C97B"       # Bright gold highlight
GOLD_SEL_BG = "#2D2618"      # Warm dark gold active pill
GOLD_DEEP = "#8F7438"        # Restrained deep gold
CRITICAL = "#C94A4A"         # Critical thermal only
CRITICAL_BG = "#2C1818"      # Subtle dark crimson pill
NOMINAL_SAGE = "#84AE76"     # Restrained healthy sage

# Typography (clean system fallbacks)
FONT_DISPLAY = "Georgia"
FONT_BODY = "Segoe UI"
FONT_MONO = "Consolas"

APP_USER_MODEL_ID = "ControlRoom.MS1585.Desktop"
HERO_SIZE = (540, 204)


def _set_windows_app_id() -> None:
    """Assign an explicit AppUserModelID so Windows 11 taskbar uses our custom icon."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _temp_color(temp_c: float | None, warn_c: float, crit_c: float) -> str:
    if temp_c is None:
        return TEXT_STONE
    if temp_c >= crit_c:
        return CRITICAL
    if temp_c >= warn_c:
        return GOLD_HOVER
    return GOLD


class ControlRoomApp(ctk.CTk):
    """Obsidian & Kintsugi Gold scrollable dashboard with presets, EC bridge, and tray host."""

    def __init__(
        self,
        config: AppConfig,
        *,
        start_minimized: bool = False,
        force_dry_run: bool = False,
    ) -> None:
        _set_windows_app_id()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        super().__init__()

        self.config = config
        self._force_dry_run = force_dry_run
        self._transitions_enabled = config.ui.transitions_enabled
        self.transitions = TransitionManager(self, lambda: self._transitions_enabled)

        self.ec_adapter = MSIControlAdapter(
            dry_run=force_dry_run,
            expected_board_match=config.expected_board_match,
        )
        self.collector = SensorCollector()
        self.csv_logger = TelemetryCSVLogger(config.logging.csv_path, config.logging.enabled)
        self.watcher = ThermalWatcher(
            cpu_warn_c=config.thermal_alerts.cpu_warn_c,
            cpu_crit_c=config.thermal_alerts.cpu_crit_c,
            gpu_warn_c=config.thermal_alerts.gpu_warn_c,
            gpu_crit_c=config.thermal_alerts.gpu_crit_c,
            reset_delta_c=config.thermal_alerts.reset_delta_c,
            hold_seconds=config.thermal_alerts.hold_seconds,
            cooldown_seconds=config.thermal_alerts.cooldown_seconds,
        )

        self._ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._event_log: deque[str] = deque(maxlen=100)
        self._stop_event = threading.Event()
        self._plans_by_name: dict[str, PowerPlan] = {}
        self._shutting_down = False
        self._ram_total_gb = round(psutil.virtual_memory().total / (1024**3), 1)
        self._logo_ctk: ctk.CTkImage | None = None
        self._hero_ctk: ctk.CTkImage | None = None
        self._cooler_boost_active = False
        self._active_tab = "OVERVIEW"
        self._last_gpu_badge = "NOMINAL"
        self._last_cpu_badge = "LOW LOAD"

        self.title(f"{config.app_name}  —  MS-1585")
        self.geometry("1080x840")
        self.minsize(940, 700)
        self.configure(fg_color=BG_CANVAS)
        self._apply_window_icon()
        self.after(250, self._apply_window_icon)

        # Closing [X] hides to tray instead of terminating monitoring.
        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

        self.tray = TrayController(
            config=config,
            watcher=self.watcher,
            on_show=lambda: self._ui_queue.put(("show", None)),
            on_exit=lambda: self._ui_queue.put(("exit", None)),
            on_event=lambda msg: self._ui_queue.put(("event", msg)),
            on_plan_changed=lambda name: self._ui_queue.put(("plan_synced", name)),
        )

        self._build_ui()
        self._record_event(f"CONTROL ROOM v0.2 ready — Backend: {self.ec_adapter.backend_name}")

        self._poll_thread = threading.Thread(
            target=self._poll_loop,
            name="ControlRoomPoller",
            daemon=True,
        )
        self._poll_thread.start()
        self.tray.start_background()
        threading.Thread(target=self._load_initial_metadata, daemon=True).start()

        if start_minimized:
            self.withdraw()
            self._record_event("Started minimized to system tray.")

        self.after(200, self._drain_queue)

    def _apply_window_icon(self) -> None:
        ico = get_ico_path()
        if ico.exists():
            try:
                self.iconbitmap(default=str(ico))
            except Exception as exc:
                logger.debug("iconbitmap failed: %s", exc)

    # ------------------------------------------------------------------ UI Build
    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        self._build_top_bar()
        self._build_nav_bar()

        self._content = ctk.CTkFrame(self, fg_color="transparent")
        self._content.grid(row=2, column=0, sticky="nsew", padx=22, pady=(2, 8))
        self._content.grid_columnconfigure(0, weight=1)
        self._content.grid_rowconfigure(0, weight=1)

        self._overview_frame = ctk.CTkScrollableFrame(
            self._content,
            fg_color="transparent",
            scrollbar_button_color=BORDER_GOLD,
            scrollbar_button_hover_color=GOLD,
        )
        self._logs_frame = ctk.CTkFrame(self._content, fg_color="transparent")

        self._build_overview_tab()
        self._build_logs_tab()

        self._overview_frame.grid(row=0, column=0, sticky="nsew")
        self._build_footer()

    def _build_top_bar(self) -> None:
        bar = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_GOLD,
        )
        bar.grid(row=0, column=0, sticky="ew", padx=22, pady=(16, 8))
        bar.grid_columnconfigure(2, weight=1)

        logo_path = get_logo_png_path()
        if logo_path.exists():
            pil_logo = Image.open(logo_path).convert("RGBA")
            self._logo_ctk = ctk.CTkImage(light_image=pil_logo, dark_image=pil_logo, size=(38, 38))
            ctk.CTkLabel(bar, image=self._logo_ctk, text="").grid(
                row=0, column=0, padx=(16, 12), pady=12
            )

        title_wrap = ctk.CTkFrame(bar, fg_color="transparent")
        title_wrap.grid(row=0, column=1, sticky="w", pady=10)
        ctk.CTkLabel(
            title_wrap,
            text=self.config.app_name,
            font=ctk.CTkFont(family=FONT_DISPLAY, size=20, weight="bold"),
            text_color=TEXT_IVORY,
        ).pack(anchor="w")

        self._board_badge = ctk.CTkLabel(
            title_wrap,
            text="MSI SWORD 15  ·  MS-1585",
            font=ctk.CTkFont(family=FONT_MONO, size=10, weight="bold"),
            text_color=GOLD,
        )
        self._board_badge.pack(anchor="w")

        actions = ctk.CTkFrame(bar, fg_color="transparent")
        actions.grid(row=0, column=3, sticky="e", padx=16, pady=12)

        live = self.ec_adapter.live_writes_enabled
        self._mode_pill = ctk.CTkLabel(
            actions,
            text="● LIVE HARDWARE" if live else "● READ-ONLY MODE",
            font=ctk.CTkFont(family=FONT_MONO, size=10, weight="bold"),
            text_color=NOMINAL_SAGE if live else GOLD,
            fg_color="#1D241B" if live else GOLD_SEL_BG,
            corner_radius=7,
            padx=10,
            pady=5,
        )
        self._mode_pill.pack(side="left", padx=(0, 8))

        if not live and not self._force_dry_run:
            self._admin_btn = ctk.CTkButton(
                actions,
                text="Enable Admin / EC Mode",
                width=162,
                height=32,
                corner_radius=7,
                fg_color=GOLD_SEL_BG,
                hover_color="#3A311E",
                border_width=1,
                border_color=GOLD,
                font=ctk.CTkFont(family=FONT_BODY, size=11, weight="bold"),
                text_color=GOLD_HOVER,
                command=self._enable_admin_mode,
            )
            self._admin_btn.pack(side="left", padx=(0, 8))

        self._power_pill = ctk.CTkLabel(
            actions,
            text="AC POWER",
            font=ctk.CTkFont(family=FONT_MONO, size=10, weight="bold"),
            text_color=NOMINAL_SAGE,
            fg_color="#1D241B",
            corner_radius=7,
            padx=10,
            pady=5,
        )
        self._power_pill.pack(side="left", padx=(0, 8))

        self._snooze_btn = ctk.CTkButton(
            actions,
            text="Snooze 15m",
            width=96,
            height=32,
            corner_radius=7,
            fg_color=BG_SURFACE,
            hover_color=BG_HOVER,
            border_width=1,
            border_color=BORDER_GOLD,
            font=ctk.CTkFont(family=FONT_BODY, size=11, weight="bold"),
            text_color=TEXT_IVORY,
            command=self._toggle_snooze,
        )
        self._snooze_btn.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            actions,
            text="Test Toast",
            width=84,
            height=32,
            corner_radius=7,
            fg_color=BG_SURFACE,
            hover_color=BG_HOVER,
            border_width=1,
            border_color=BORDER_GOLD,
            font=ctk.CTkFont(family=FONT_BODY, size=11, weight="bold"),
            text_color=GOLD,
            command=self._send_test_toast,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            actions,
            text="Tray",
            width=54,
            height=32,
            corner_radius=7,
            fg_color=BG_SURFACE,
            hover_color=BG_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            font=ctk.CTkFont(family=FONT_BODY, size=11),
            text_color=TEXT_STONE,
            command=self.hide_to_tray,
        ).pack(side="left")

    def _build_nav_bar(self) -> None:
        nav = ctk.CTkFrame(self, fg_color="transparent", height=40)
        nav.grid(row=1, column=0, sticky="ew", padx=22, pady=(2, 4))
        nav.grid_columnconfigure(2, weight=1)

        # Editorial hairline tabs with animated Kintsugi gold underline
        self._tab_strip = ctk.CTkFrame(nav, fg_color="transparent", width=240, height=36)
        self._tab_strip.grid(row=0, column=0, sticky="w")
        self._tab_strip.grid_propagate(False)

        self._tab_overview_btn = ctk.CTkButton(
            self._tab_strip,
            text="OVERVIEW",
            width=108,
            height=30,
            fg_color="transparent",
            hover_color=BG_SURFACE,
            text_color=GOLD_HOVER,
            font=ctk.CTkFont(family=FONT_MONO, size=11, weight="bold"),
            corner_radius=6,
            command=lambda: self._switch_tab("OVERVIEW"),
        )
        self._tab_overview_btn.place(x=0, y=0)

        self._tab_logs_btn = ctk.CTkButton(
            self._tab_strip,
            text="LIVE LOGS",
            width=108,
            height=30,
            fg_color="transparent",
            hover_color=BG_SURFACE,
            text_color=TEXT_STONE,
            font=ctk.CTkFont(family=FONT_MONO, size=11, weight="bold"),
            corner_radius=6,
            command=lambda: self._switch_tab("LIVE LOGS"),
        )
        self._tab_logs_btn.place(x=118, y=0)

        # Baseline hairline + sliding gold underline
        ctk.CTkFrame(self._tab_strip, fg_color=BORDER_SUBTLE, height=1, width=226).place(x=0, y=33)
        self._tab_underline = ctk.CTkFrame(self._tab_strip, fg_color=GOLD, height=2, width=108)
        self._tab_underline.place(x=0, y=32)

        self._status_toast = ctk.CTkLabel(
            nav,
            text="",
            font=ctk.CTkFont(family=FONT_MONO, size=11),
            text_color=GOLD_HOVER,
        )
        self._status_toast.grid(row=0, column=2, sticky="e", padx=(0, 18))

        self._reduce_motion_switch = ctk.CTkSwitch(
            nav,
            text="Reduce Motion",
            command=self._toggle_reduce_motion,
            progress_color=GOLD,
            button_color=TEXT_IVORY,
            button_hover_color=GOLD_HOVER,
            fg_color=BG_SURFACE,
            text_color=TEXT_STONE,
            font=ctk.CTkFont(family=FONT_BODY, size=11),
            switch_width=36,
            switch_height=18,
        )
        if not self._transitions_enabled:
            self._reduce_motion_switch.select()
        self._reduce_motion_switch.grid(row=0, column=3, sticky="e")

    def _build_hero_banner(self, parent: ctk.CTkBaseClass, *, row: int) -> None:
        hero = ctk.CTkFrame(
            parent,
            fg_color=BG_CARD,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_GOLD,
            height=HERO_SIZE[1] + 2,
        )
        hero.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(4, 10))
        hero.grid_columnconfigure(0, weight=1)
        hero.grid_columnconfigure(1, weight=0)
        hero.grid_propagate(False)
        self.transitions.bind_card_hover(hero, rest_border=BORDER_GOLD, hover_border=GOLD)

        # Right-side dark-blended hero artwork
        blended = load_blended_hero(HERO_SIZE)
        self._hero_ctk = ctk.CTkImage(light_image=blended, dark_image=blended, size=HERO_SIZE)
        self._hero_img_label = ctk.CTkLabel(hero, image=self._hero_ctk, text="")
        self._hero_img_label.place(relx=1.0, rely=0.5, anchor="e", x=-1)

        # Left editorial headline & artwork selector
        copy = ctk.CTkFrame(hero, fg_color="transparent")
        copy.place(x=26, y=22)

        ctk.CTkLabel(
            copy,
            text="CHASSIS TELEMETRY  ·  KINTSUGI EDITION",
            font=ctk.CTkFont(family=FONT_MONO, size=10, weight="bold"),
            text_color=GOLD,
        ).pack(anchor="w")

        ctk.CTkLabel(
            copy,
            text="Silent precision.\nAbsolute control.",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=29, weight="bold"),
            text_color=TEXT_IVORY,
            justify="left",
        ).pack(anchor="w", pady=(6, 6))

        self._hero_subtitle = ctk.CTkLabel(
            copy,
            text="RTX 4060 Laptop · BTY-M492 · Driver-free ACPI-WMI telemetry",
            font=ctk.CTkFont(family=FONT_BODY, size=12),
            text_color=TEXT_STONE,
        )
        self._hero_subtitle.pack(anchor="w", pady=(0, 12))

        ctk.CTkButton(
            copy,
            text="Change Artwork",
            width=126,
            height=29,
            corner_radius=7,
            fg_color=BG_SURFACE,
            hover_color=BG_HOVER,
            border_width=1,
            border_color=BORDER_GOLD,
            font=ctk.CTkFont(family=FONT_BODY, size=11, weight="bold"),
            text_color=GOLD_HOVER,
            command=self._choose_hero_artwork,
        ).pack(anchor="w")

    def _build_overview_tab(self) -> None:
        frame = self._overview_frame
        frame.grid_columnconfigure((0, 1), weight=1, uniform="cols")

        # Editorial Split Hero Panel
        self._build_hero_banner(frame, row=0)

        # 2x2 Telemetry Cards
        self._gpu_card = self._make_metric_card(
            frame, row=1, col=0, title="GPU  ·  RTX 4060 LAPTOP", accent=GOLD
        )
        self._cpu_card = self._make_metric_card(
            frame, row=1, col=1, title="CPU  ·  PROCESSOR", accent=GOLD
        )
        self._ram_card = self._make_metric_card(
            frame, row=2, col=0, title="MEMORY  ·  RAM", accent=GOLD
        )
        self._bat_card = self._make_metric_card(
            frame, row=2, col=1, title="BATTERY  ·  BTY-M492", accent=NOMINAL_SAGE
        )

        # Performance Preset Bar
        self._build_preset_bar(frame, row=3)

        # Controls Row
        controls = ctk.CTkFrame(frame, fg_color="transparent")
        controls.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(10, 10))
        controls.grid_columnconfigure((0, 1), weight=1, uniform="ctrl")

        self._build_hardware_card(controls)
        self._build_thresholds_card(controls)

    def _make_metric_card(
        self, parent: ctk.CTkBaseClass, *, row: int, col: int, title: str, accent: str
    ) -> dict[str, Any]:
        padx = (0, 8) if col == 0 else (8, 0)
        card = ctk.CTkFrame(
            parent,
            fg_color=BG_CARD,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_SUBTLE,
        )
        card.grid(row=row, column=col, sticky="ew", padx=padx, pady=7)
        card.grid_columnconfigure(0, weight=1)
        self.transitions.bind_card_hover(card, rest_border=BORDER_SUBTLE, hover_border=GOLD)

        header = ctk.CTkFrame(card, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 2))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text=title,
            font=ctk.CTkFont(family=FONT_MONO, size=10, weight="bold"),
            text_color=TEXT_STONE,
        ).grid(row=0, column=0, sticky="w")

        badge = ctk.CTkLabel(
            header,
            text="IDLE",
            font=ctk.CTkFont(family=FONT_MONO, size=10, weight="bold"),
            text_color=accent,
            fg_color=BG_SURFACE,
            corner_radius=6,
            padx=8,
            pady=2,
        )
        badge.grid(row=0, column=1, sticky="e")

        val_row = ctk.CTkFrame(card, fg_color="transparent")
        val_row.grid(row=1, column=0, sticky="ew", padx=18, pady=(4, 8))
        val_row.grid_columnconfigure(1, weight=1)

        primary = ctk.CTkLabel(
            val_row,
            text="--",
            font=ctk.CTkFont(family=FONT_MONO, size=32, weight="bold"),
            text_color=TEXT_IVORY,
        )
        primary.grid(row=0, column=0, sticky="w")

        secondary = ctk.CTkLabel(
            val_row,
            text="Waiting for telemetry...",
            font=ctk.CTkFont(family=FONT_MONO, size=11),
            text_color=TEXT_STONE,
            justify="right",
        )
        secondary.grid(row=0, column=1, sticky="e", padx=(10, 0))

        bar = ctk.CTkProgressBar(
            card,
            height=6,
            corner_radius=3,
            fg_color=BG_SURFACE,
            progress_color=accent,
        )
        bar.set(0.0)
        bar.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 7))

        foot = ctk.CTkLabel(
            card,
            text="",
            font=ctk.CTkFont(family=FONT_MONO, size=10),
            text_color=TEXT_STONE,
        )
        foot.grid(row=3, column=0, sticky="w", padx=18, pady=(0, 14))

        return {
            "card": card,
            "badge": badge,
            "primary": primary,
            "secondary": secondary,
            "bar": bar,
            "foot": foot,
        }

    def _build_preset_bar(self, parent: ctk.CTkBaseClass, *, row: int) -> None:
        bar = ctk.CTkFrame(
            parent,
            fg_color=BG_CARD,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_GOLD,
        )
        bar.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(10, 2))
        bar.grid_columnconfigure(1, weight=1)
        self.transitions.bind_card_hover(bar, rest_border=BORDER_GOLD, hover_border=GOLD_HOVER)

        left = ctk.CTkFrame(bar, fg_color="transparent")
        left.grid(row=0, column=0, sticky="w", padx=18, pady=14)
        ctk.CTkLabel(
            left,
            text="Performance Preset",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=16, weight="bold"),
            text_color=TEXT_IVORY,
        ).pack(anchor="w")
        self._preset_desc = ctk.CTkLabel(
            left,
            text="CPU max & boost tuning (powercfg) + EC Shift/Fan",
            font=ctk.CTkFont(family=FONT_MONO, size=10),
            text_color=GOLD,
        )
        self._preset_desc.pack(anchor="w")

        btn_wrap = ctk.CTkFrame(bar, fg_color="transparent")
        btn_wrap.grid(row=0, column=1, sticky="e", padx=18, pady=14)

        self._preset_seg = ctk.CTkSegmentedButton(
            btn_wrap,
            values=["Silent", "Balanced", "Performance"],
            command=self._on_preset_click,
            selected_color=GOLD_DEEP,
            selected_hover_color=GOLD,
            unselected_color=BG_SURFACE,
            unselected_hover_color=BG_HOVER,
            text_color=TEXT_IVORY,
            font=ctk.CTkFont(family=FONT_BODY, size=12, weight="bold"),
            height=36,
            width=360,
        )
        self._preset_seg.set("Balanced")
        self._preset_seg.pack(side="left", padx=(0, 12))

        self._cooler_boost_btn = ctk.CTkButton(
            btn_wrap,
            text="COOLER BOOST: OFF",
            width=172,
            height=36,
            corner_radius=8,
            fg_color=BG_SURFACE,
            hover_color=CRITICAL_BG,
            border_width=1,
            border_color=BORDER_GOLD,
            font=ctk.CTkFont(family=FONT_MONO, size=11, weight="bold"),
            text_color=TEXT_STONE,
            command=self._on_cooler_boost_click,
        )
        self._cooler_boost_btn.pack(side="left")

    def _build_hardware_card(self, parent: ctk.CTkFrame) -> None:
        card = ctk.CTkFrame(
            parent,
            fg_color=BG_CARD,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_SUBTLE,
        )
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        card.grid_columnconfigure(0, weight=1)
        self.transitions.bind_card_hover(card, rest_border=BORDER_SUBTLE, hover_border=GOLD)

        header = ctk.CTkFrame(card, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 8))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Hardware & Fan Controls",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=16, weight="bold"),
            text_color=TEXT_IVORY,
        ).grid(row=0, column=0, sticky="w")

        live = self.ec_adapter.live_writes_enabled
        ctk.CTkLabel(
            header,
            text="EC LIVE" if live else "ADMIN REQUIRED",
            font=ctk.CTkFont(family=FONT_MONO, size=10, weight="bold"),
            text_color=NOMINAL_SAGE if live else GOLD,
            fg_color="#1D241B" if live else GOLD_SEL_BG,
            corner_radius=6,
            padx=8,
            pady=2,
        ).grid(row=0, column=1, sticky="e")

        # Battery Charge Limit
        ctk.CTkLabel(
            card,
            text="Battery Charge Limit (BTY-M492 · EC 0xD7)",
            font=ctk.CTkFont(family=FONT_BODY, size=12, weight="bold"),
            text_color=TEXT_IVORY,
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(6, 4))

        self._bat_limit_seg = ctk.CTkSegmentedButton(
            card,
            values=["60%", "80%", "100%"],
            command=self._on_battery_limit_click,
            selected_color=GOLD_DEEP,
            selected_hover_color=GOLD,
            unselected_color=BG_SURFACE,
            unselected_hover_color=BG_HOVER,
            text_color=TEXT_IVORY,
            font=ctk.CTkFont(family=FONT_MONO, size=12, weight="bold"),
            height=34,
        )
        self._bat_limit_seg.set("60%")
        self._bat_limit_seg.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 12))

        # Fan Mode
        ctk.CTkLabel(
            card,
            text="Fan Mode (EC 0xD4)",
            font=ctk.CTkFont(family=FONT_BODY, size=12, weight="bold"),
            text_color=TEXT_IVORY,
        ).grid(row=3, column=0, sticky="w", padx=18, pady=(2, 4))

        self._fan_mode_seg = ctk.CTkSegmentedButton(
            card,
            values=["Auto", "Silent", "Performance"],
            command=self._on_fan_mode_click,
            selected_color=GOLD_DEEP,
            selected_hover_color=GOLD,
            unselected_color=BG_SURFACE,
            unselected_hover_color=BG_HOVER,
            text_color=TEXT_IVORY,
            font=ctk.CTkFont(family=FONT_BODY, size=12, weight="bold"),
            height=34,
        )
        self._fan_mode_seg.set("Auto")
        self._fan_mode_seg.grid(row=4, column=0, sticky="ew", padx=18, pady=(0, 12))

        # Windows Power Plan
        ctk.CTkLabel(
            card,
            text="Windows Power Plan (powercfg)",
            font=ctk.CTkFont(family=FONT_BODY, size=12, weight="bold"),
            text_color=TEXT_IVORY,
        ).grid(row=5, column=0, sticky="w", padx=18, pady=(2, 4))

        self._plan_container = ctk.CTkFrame(card, fg_color="transparent")
        self._plan_container.grid(row=6, column=0, sticky="ew", padx=18, pady=(0, 10))
        self._plan_container.grid_columnconfigure(0, weight=1)
        self._plan_widget: ctk.CTkSegmentedButton | ctk.CTkOptionMenu | None = None
        self._refresh_power_plan_widget([PowerPlan(guid="", name="Loading...", active=True)])

        self._ec_note = ctk.CTkLabel(
            card,
            text=f"Backend: {self.ec_adapter.backend_name}",
            font=ctk.CTkFont(family=FONT_MONO, size=10),
            text_color=NOMINAL_SAGE if live else TEXT_STONE,
            wraplength=430,
            justify="left",
        )
        self._ec_note.grid(row=7, column=0, sticky="w", padx=18, pady=(2, 16))
        self._hw_card_ref = card

    def _build_thresholds_card(self, parent: ctk.CTkFrame) -> None:
        card = ctk.CTkFrame(
            parent,
            fg_color=BG_CARD,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_SUBTLE,
        )
        card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        card.grid_columnconfigure((0, 1), weight=1)
        self.transitions.bind_card_hover(card, rest_border=BORDER_SUBTLE, hover_border=GOLD)

        ctk.CTkLabel(
            card,
            text="Thermal Thresholds",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=16, weight="bold"),
            text_color=TEXT_IVORY,
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=18, pady=(14, 10))

        t = self.config.thermal_alerts
        self._thr_vars: dict[str, ctk.StringVar] = {
            "cpu_warn_c": ctk.StringVar(value=f"{t.cpu_warn_c:g}"),
            "cpu_crit_c": ctk.StringVar(value=f"{t.cpu_crit_c:g}"),
            "gpu_warn_c": ctk.StringVar(value=f"{t.gpu_warn_c:g}"),
            "gpu_crit_c": ctk.StringVar(value=f"{t.gpu_crit_c:g}"),
            "cooldown_seconds": ctk.StringVar(value=f"{t.cooldown_seconds:g}"),
        }

        fields = [
            ("CPU Warn (°C)", "cpu_warn_c", 1, 0),
            ("CPU Crit (°C)", "cpu_crit_c", 1, 1),
            ("GPU Warn (°C)", "gpu_warn_c", 2, 0),
            ("GPU Crit (°C)", "gpu_crit_c", 2, 1),
            ("Cooldown (sec)", "cooldown_seconds", 3, 0),
        ]
        for label, key, r, c in fields:
            wrap = ctk.CTkFrame(card, fg_color="transparent")
            wrap.grid(
                row=r,
                column=c,
                sticky="ew",
                padx=(18 if c == 0 else 8, 8 if c == 0 else 18),
                pady=6,
            )
            wrap.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                wrap,
                text=label,
                font=ctk.CTkFont(family=FONT_BODY, size=11),
                text_color=TEXT_STONE,
            ).grid(row=0, column=0, sticky="w", pady=(0, 3))
            ctk.CTkEntry(
                wrap,
                textvariable=self._thr_vars[key],
                fg_color=BG_SURFACE,
                border_color=BORDER_GOLD,
                border_width=1,
                text_color=TEXT_IVORY,
                font=ctk.CTkFont(family=FONT_MONO, size=12, weight="bold"),
                height=34,
                corner_radius=7,
            ).grid(row=1, column=0, sticky="ew")

        hint_wrap = ctk.CTkFrame(card, fg_color="transparent")
        hint_wrap.grid(row=3, column=1, sticky="sw", padx=(8, 18), pady=12)
        ctk.CTkLabel(
            hint_wrap,
            text=f"Hold: {t.hold_seconds:g}s · Reset Δ: {t.reset_delta_c:g}°C",
            font=ctk.CTkFont(family=FONT_MONO, size=10),
            text_color=TEXT_STONE,
        ).pack(anchor="w")

        save_row = ctk.CTkFrame(card, fg_color="transparent")
        save_row.grid(row=4, column=0, columnspan=2, sticky="ew", padx=18, pady=(16, 16))
        save_row.grid_columnconfigure(1, weight=1)

        ctk.CTkButton(
            save_row,
            text="Save Thresholds",
            width=152,
            height=36,
            corner_radius=8,
            fg_color=GOLD,
            hover_color=GOLD_HOVER,
            text_color=BG_CANVAS,
            font=ctk.CTkFont(family=FONT_BODY, size=12, weight="bold"),
            command=self._save_thresholds,
        ).grid(row=0, column=0, sticky="w")

        self._save_status = ctk.CTkLabel(
            save_row,
            text="Writes config/settings.json",
            font=ctk.CTkFont(family=FONT_MONO, size=10),
            text_color=TEXT_STONE,
        )
        self._save_status.grid(row=0, column=1, sticky="e")
        self._thr_card_ref = card

    def _build_logs_tab(self) -> None:
        frame = self._logs_frame
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(1, weight=1)
        frame.grid_rowconfigure(3, weight=1)

        hdr1 = ctk.CTkFrame(frame, fg_color="transparent")
        hdr1.grid(row=0, column=0, sticky="ew", pady=(6, 4))
        hdr1.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            hdr1,
            text="Live Event & Alert Feed",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=16, weight="bold"),
            text_color=TEXT_IVORY,
        ).grid(row=0, column=0, sticky="w")

        btn_bar = ctk.CTkFrame(hdr1, fg_color="transparent")
        btn_bar.grid(row=0, column=1, sticky="e")
        ctk.CTkButton(
            btn_bar,
            text="Refresh",
            width=82,
            height=29,
            corner_radius=7,
            fg_color=BG_SURFACE,
            hover_color=BG_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            font=ctk.CTkFont(family=FONT_BODY, size=11),
            text_color=TEXT_IVORY,
            command=self._refresh_csv_tail,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            btn_bar,
            text="Open Logs Folder",
            width=132,
            height=29,
            corner_radius=7,
            fg_color=GOLD_SEL_BG,
            hover_color="#3A311E",
            border_width=1,
            border_color=GOLD,
            text_color=GOLD_HOVER,
            font=ctk.CTkFont(family=FONT_BODY, size=11, weight="bold"),
            command=self._open_logs_folder,
        ).pack(side="left")

        self._events_box = ctk.CTkTextbox(
            frame,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_GOLD,
            corner_radius=10,
            font=ctk.CTkFont(family=FONT_MONO, size=11),
            text_color=TEXT_IVORY,
            wrap="word",
        )
        self._events_box.grid(row=1, column=0, sticky="nsew", pady=(0, 12))
        self._events_box.configure(state="disabled")

        ctk.CTkLabel(
            frame,
            text=f"Telemetry CSV Tail  ({self.config.logging.csv_path.name})",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=16, weight="bold"),
            text_color=TEXT_IVORY,
        ).grid(row=2, column=0, sticky="w", pady=(2, 4))

        self._csv_box = ctk.CTkTextbox(
            frame,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_SUBTLE,
            corner_radius=10,
            font=ctk.CTkFont(family=FONT_MONO, size=11),
            text_color=GOLD,
            wrap="none",
        )
        self._csv_box.grid(row=3, column=0, sticky="nsew")
        self._csv_box.configure(state="disabled")

    def _build_footer(self) -> None:
        ctk.CTkFrame(self, fg_color=BORDER_SUBTLE, height=1).grid(
            row=3, column=0, sticky="ew", padx=22, pady=(0, 0)
        )
        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.grid(row=4, column=0, sticky="ew", padx=22, pady=(6, 12))
        foot.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            foot,
            text=f"CONTROL ROOM v0.2  ·  Obsidian & Kintsugi Gold  ·  {self.ec_adapter.backend_name}",
            font=ctk.CTkFont(family=FONT_MONO, size=10),
            text_color=TEXT_STONE,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            foot,
            text="Quit App",
            width=80,
            height=26,
            corner_radius=6,
            fg_color="transparent",
            hover_color=CRITICAL_BG,
            border_width=1,
            border_color="#4A2727",
            text_color=CRITICAL,
            font=ctk.CTkFont(family=FONT_BODY, size=11, weight="bold"),
            command=self.quit_app,
        ).grid(row=0, column=1, sticky="e")

    # ------------------------------------------------------------------ Actions
    def _choose_hero_artwork(self) -> None:
        selected = filedialog.askopenfilename(
            title="Select Hero Artwork for CONTROL ROOM",
            filetypes=[
                ("Image Files", "*.png *.jpg *.jpeg *.webp"),
                ("All Files", "*.*"),
            ],
        )
        if not selected:
            return
        try:
            dest = save_user_hero_artwork(selected)
            blended = load_blended_hero(HERO_SIZE)
            self._hero_ctk = ctk.CTkImage(light_image=blended, dark_image=blended, size=HERO_SIZE)
            self._hero_img_label.configure(image=self._hero_ctk)
            self._set_status_toast("Hero artwork updated", GOLD_HOVER)
            self._record_event(f"Updated hero artwork → {dest.name}")
        except Exception as exc:
            self._set_status_toast(f"Artwork error: {exc}", CRITICAL)
            self._record_event(f"Failed to import artwork: {exc}")

    def _toggle_reduce_motion(self) -> None:
        reduced = bool(self._reduce_motion_switch.get())
        self._transitions_enabled = not reduced
        self.config = replace(self.config, ui=UIConfig(transitions_enabled=self._transitions_enabled))
        try:
            save_config(self.config)
            label = "Motion reduced" if reduced else "Transitions enabled"
            self._set_status_toast(label, GOLD)
            self._record_event(f"{label} (saved to settings.json).")
        except OSError as exc:
            logger.warning("Failed to save motion preference: %s", exc)

    def _enable_admin_mode(self) -> None:
        self._record_event("Requesting UAC elevation for MSI ACPI-WMI EC writes...")
        ok = relaunch_as_admin()
        if ok:
            self.quit_app()
        else:
            self._set_status_toast("UAC cancelled — Read-Only Mode active", GOLD)
            self._record_event("UAC elevation cancelled by user.")

    def _switch_tab(self, tab_name: str) -> None:
        if tab_name == self._active_tab:
            return
        prev = self._active_tab
        self._active_tab = tab_name

        start_x = 0 if prev == "OVERVIEW" else 118
        end_x = 0 if tab_name == "OVERVIEW" else 118
        self.transitions.animate_underline_glide(
            self._tab_underline, start_x, end_x, width=108, y=32
        )

        if tab_name == "LIVE LOGS":
            self._tab_overview_btn.configure(text_color=TEXT_STONE)
            self._tab_logs_btn.configure(text_color=GOLD_HOVER)
            self._overview_frame.grid_forget()
            self._logs_frame.grid(row=0, column=0, sticky="nsew")
            self._refresh_csv_tail()
            self._render_events()
            self.transitions.animate_content_reveal(self._logs_frame)
        else:
            self._tab_logs_btn.configure(text_color=TEXT_STONE)
            self._tab_overview_btn.configure(text_color=GOLD_HOVER)
            self._logs_frame.grid_forget()
            self._overview_frame.grid(row=0, column=0, sticky="nsew")
            self.transitions.animate_content_reveal(self._overview_frame)

    def _set_status_toast(self, message: str, color: str = GOLD_HOVER) -> None:
        self._status_toast.configure(text=message, text_color=color)
        self.after(
            4500,
            lambda: self._status_toast.configure(text="")
            if self._status_toast.cget("text") == message
            else None,
        )

    def _record_event(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self._event_log.appendleft(f"[{ts}] {message}")
        if self._active_tab == "LIVE LOGS":
            self._render_events()

    def _render_events(self) -> None:
        self._events_box.configure(state="normal")
        self._events_box.delete("1.0", "end")
        self._events_box.insert("1.0", "\n".join(self._event_log))
        self._events_box.configure(state="disabled")

    def _refresh_csv_tail(self) -> None:
        path = self.config.logging.csv_path
        if not path.exists():
            text = "No telemetry.csv recorded yet."
        else:
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
                tail = lines[:1] + lines[-24:] if len(lines) > 25 else lines
                text = "\n".join(tail)
            except OSError as exc:
                text = f"Unable to read {path}: {exc}"
        self._csv_box.configure(state="normal")
        self._csv_box.delete("1.0", "end")
        self._csv_box.insert("1.0", text)
        self._csv_box.configure(state="disabled")

    def _refresh_power_plan_widget(self, plans: list[PowerPlan]) -> None:
        if self._plan_widget is not None:
            self._plan_widget.destroy()
        self._plans_by_name = {p.name: p for p in plans}
        names = [p.name for p in plans] or ["Balanced"]
        active = next((p.name for p in plans if p.active), names[0])

        if len(names) <= 3:
            widget: ctk.CTkSegmentedButton | ctk.CTkOptionMenu = ctk.CTkSegmentedButton(
                self._plan_container,
                values=names,
                command=self._on_power_plan_select,
                selected_color=GOLD_DEEP,
                selected_hover_color=GOLD,
                unselected_color=BG_SURFACE,
                unselected_hover_color=BG_HOVER,
                text_color=TEXT_IVORY,
                font=ctk.CTkFont(family=FONT_BODY, size=11, weight="bold"),
                height=32,
            )
            widget.set(active)
        else:
            widget = ctk.CTkOptionMenu(
                self._plan_container,
                values=names,
                command=self._on_power_plan_select,
                fg_color=BG_SURFACE,
                button_color=GOLD_DEEP,
                button_hover_color=GOLD,
                text_color=TEXT_IVORY,
                font=ctk.CTkFont(family=FONT_BODY, size=11, weight="bold"),
                height=32,
            )
            widget.set(active)

        widget.grid(row=0, column=0, sticky="ew")
        self._plan_widget = widget

    def _on_preset_click(self, label: str) -> None:
        key = label.strip().lower()
        preset = PERFORMANCE_PRESETS.get(key)
        if preset is None:
            return
        self._preset_desc.configure(text=preset.description, text_color=GOLD_HOVER)
        threading.Thread(target=self._apply_preset_worker, args=(key,), daemon=True).start()

    def _apply_preset_worker(self, key: str) -> None:
        ok, msg = apply_preset(key)
        ec_note = ""
        if self.ec_adapter.live_writes_enabled:
            ec_ok = self.ec_adapter.set_shift_mode(key)
            fan_target = "auto" if key == "balanced" else key
            self.ec_adapter.set_fan_mode(fan_target)
            ec_note = " + EC shift/fan updated" if ec_ok else " (EC write failed)"
        elif self.ec_adapter.dry_run:
            ec_note = " (EC dry-run)"
        else:
            ec_note = " (powercfg applied; Admin needed for EC)"

        color = NOMINAL_SAGE if ok else CRITICAL
        self._ui_queue.put(("event", f"{msg}{ec_note}"))
        self._ui_queue.put(("toast", (f"Preset: {key.title()}", color)))

    def _on_cooler_boost_click(self) -> None:
        target = not self._cooler_boost_active
        threading.Thread(target=self._cooler_boost_worker, args=(target,), daemon=True).start()

    def _cooler_boost_worker(self, enabled: bool) -> None:
        state_lbl = "ON" if enabled else "OFF"
        ok = self.ec_adapter.set_cooler_boost(enabled)
        if ok:
            self._cooler_boost_active = enabled
            tag = "[DRY-RUN] " if self.ec_adapter.dry_run else ""
            self._ui_queue.put(("cooler_ui", enabled))
            self._ui_queue.put(("event", f"{tag}Cooler Boost set {state_lbl}."))
            self._ui_queue.put(("toast", (f"{tag}Cooler Boost: {state_lbl}", CRITICAL if enabled else GOLD)))
        else:
            msg = "Enable Admin / EC Mode to control Cooler Boost."
            self._ui_queue.put(("ec_note", (msg, GOLD)))
            self._ui_queue.put(("toast", ("Admin required for Cooler Boost", GOLD)))
            self._ui_queue.put(("event", f"Cooler Boost {state_lbl} blocked: {self.ec_adapter.backend_name}"))

    def _on_battery_limit_click(self, label: str) -> None:
        percent = int(label.replace("%", ""))
        threading.Thread(target=self._battery_limit_worker, args=(percent,), daemon=True).start()

    def _battery_limit_worker(self, percent: int) -> None:
        ok = self.ec_adapter.set_battery_limit(percent)
        if ok:
            tag = "[DRY-RUN] " if self.ec_adapter.dry_run else ""
            msg = f"{tag}BTY-M492 charge limit set to {percent}%."
            self._ui_queue.put(("ec_note", (msg, NOMINAL_SAGE if not self.ec_adapter.dry_run else GOLD)))
            self._ui_queue.put(("event", msg))
            self._ui_queue.put(("toast", (f"{tag}Battery limit: {percent}%", GOLD_HOVER)))
        else:
            msg = "Enable Admin / EC Mode to write Battery Limit (0xD7)."
            self._ui_queue.put(("ec_note", (msg, GOLD)))
            self._ui_queue.put(("toast", ("Admin required for Battery Limit", GOLD)))
            self._ui_queue.put(("event", f"Battery limit {percent}% blocked: {self.ec_adapter.backend_name}"))

    def _on_fan_mode_click(self, label: str) -> None:
        mode = label.strip().lower()
        threading.Thread(target=self._fan_mode_worker, args=(mode,), daemon=True).start()

    def _fan_mode_worker(self, mode: str) -> None:
        ok = self.ec_adapter.set_fan_mode(mode)
        if ok:
            tag = "[DRY-RUN] " if self.ec_adapter.dry_run else ""
            msg = f"{tag}Fan mode set to {mode.title()} (EC 0xD4)."
            self._ui_queue.put(("ec_note", (msg, NOMINAL_SAGE if not self.ec_adapter.dry_run else GOLD)))
            self._ui_queue.put(("event", msg))
            self._ui_queue.put(("toast", (f"{tag}Fan mode: {mode.title()}", GOLD_HOVER)))
        else:
            msg = "Enable Admin / EC Mode to switch Fan Mode (0xD4)."
            self._ui_queue.put(("ec_note", (msg, GOLD)))
            self._ui_queue.put(("toast", ("Admin required for Fan Mode", GOLD)))
            self._ui_queue.put(("event", f"Fan mode {mode} blocked: {self.ec_adapter.backend_name}"))

    def _on_power_plan_select(self, plan_name: str) -> None:
        plan = self._plans_by_name.get(plan_name)
        if plan is None or not plan.guid:
            return
        threading.Thread(
            target=self._apply_power_plan_worker,
            args=(plan.guid, plan.name),
            daemon=True,
        ).start()

    def _apply_power_plan_worker(self, guid: str, name: str) -> None:
        ok = set_plan(guid)
        if ok:
            self._ui_queue.put(("event", f"Power plan switched → {name}"))
            self._ui_queue.put(("toast", (f"Power plan: {name}", NOMINAL_SAGE)))
            self.tray.refresh_menu()
        else:
            self._ui_queue.put(("toast", (f"Failed to switch plan: {name}", CRITICAL)))

    def _save_thresholds(self) -> None:
        try:
            cpu_warn = float(self._thr_vars["cpu_warn_c"].get())
            cpu_crit = float(self._thr_vars["cpu_crit_c"].get())
            gpu_warn = float(self._thr_vars["gpu_warn_c"].get())
            gpu_crit = float(self._thr_vars["gpu_crit_c"].get())
            cooldown = float(self._thr_vars["cooldown_seconds"].get())
            if cpu_crit <= cpu_warn or gpu_crit <= gpu_warn or cooldown < 0:
                raise ValueError("Crit must exceed Warn and Cooldown must be >= 0")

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

            self._save_status.configure(text="Saved to settings.json", text_color=NOMINAL_SAGE)
            self._set_status_toast("Thresholds saved", GOLD_HOVER)
            self.transitions.pulse_border(self._thr_card_ref, GOLD, BORDER_SUBTLE)
            self._record_event(
                f"Saved thresholds (CPU {cpu_warn:g}/{cpu_crit:g}°C, GPU {gpu_warn:g}/{gpu_crit:g}°C, CD {cooldown:g}s)"
            )
        except ValueError as exc:
            self._save_status.configure(text=str(exc), text_color=CRITICAL)
            self._set_status_toast("Invalid threshold value", CRITICAL)

    def _toggle_snooze(self) -> None:
        if self.watcher.is_snoozed():
            self.watcher.clear_snooze()
            self._snooze_btn.configure(text="Snooze 15m", fg_color=BG_SURFACE, text_color=TEXT_IVORY)
            self._set_status_toast("Alerts resumed", NOMINAL_SAGE)
            self._record_event("Thermal alerts resumed.")
        else:
            self.watcher.snooze_for(15)
            self._snooze_btn.configure(text="Snoozed ✓", fg_color=GOLD_SEL_BG, text_color=GOLD_HOVER)
            self._set_status_toast("Alerts snoozed for 15m", GOLD)
            self._record_event("Thermal alerts snoozed for 15 minutes.")
        self.tray.refresh_menu()

    def _send_test_toast(self) -> None:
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
        self._set_status_toast("Test warning toast sent", GOLD_HOVER)
        self._record_event("Fired test Windows 11 toast notification.")

    def _open_logs_folder(self) -> None:
        try:
            folder = self.config.logging.csv_path.parent
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except OSError as exc:
            self._set_status_toast(f"Could not open logs: {exc}", CRITICAL)

    def _update_cooler_button_ui(self, enabled: bool) -> None:
        if enabled:
            self._cooler_boost_btn.configure(
                text="COOLER BOOST: ON",
                fg_color=CRITICAL_BG,
                hover_color="#3D2020",
                border_color=CRITICAL,
                text_color=CRITICAL,
            )
        else:
            self._cooler_boost_btn.configure(
                text="COOLER BOOST: OFF",
                fg_color=BG_SURFACE,
                hover_color=CRITICAL_BG,
                border_color=BORDER_GOLD,
                text_color=TEXT_STONE,
            )

    # ------------------------------------------------------------------ Threads & Updates
    def _load_initial_metadata(self) -> None:
        info = get_system_info()
        plans = list_plans()
        preset_key = get_active_preset_estimate()
        ec_state = self.ec_adapter.read_state()
        self._ui_queue.put(("meta", (info, plans, preset_key, ec_state)))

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
                self._ui_queue.put(
                    (
                        "event",
                        f"ALERT [{event.level.upper()}] {event.sensor.upper()} {event.temp_c:.1f}°C (thr {event.threshold_c:.1f}°C)",
                    )
                )
            level = self.watcher.current_level()
            self.tray.update(snapshot, level)
            self._ui_queue.put(("snapshot", (snapshot, level)))

            interval = (
                self.config.poll_interval_battery_sec
                if snapshot.on_ac_power is False
                else self.config.poll_interval_ac_sec
            )
            self._stop_event.wait(interval)

    def _drain_queue(self) -> None:
        if self._shutting_down:
            return
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "snapshot":
                snapshot, level = payload
                self._update_snapshot_ui(snapshot, level)
            elif kind == "meta":
                info, plans, preset_key, ec_state = payload
                board = info.get("baseboard_product") or "Unknown"
                tag = "MSI SWORD 15" if info.get("is_ms1585") else "MSI SYSTEM"
                self._board_badge.configure(text=f"{tag}  ·  {board}")
                if plans:
                    self._refresh_power_plan_widget(plans)
                if preset_key in PERFORMANCE_PRESETS:
                    self._preset_seg.set(PERFORMANCE_PRESETS[preset_key].label)
                    self._preset_desc.configure(text=PERFORMANCE_PRESETS[preset_key].description)
                if ec_state.battery_limit_percent in (60, 80, 100):
                    self._bat_limit_seg.set(f"{ec_state.battery_limit_percent}%")
                if ec_state.cooler_boost_enabled is not None:
                    self._cooler_boost_active = ec_state.cooler_boost_enabled
                    self._update_cooler_button_ui(ec_state.cooler_boost_enabled)
                if ec_state.fan_mode in ("auto", "silent", "performance"):
                    self._fan_mode_seg.set(ec_state.fan_mode.title())
                if ec_state.firmware_version:
                    self._ec_note.configure(
                        text=f"Backend: {ec_state.backend} · FW: {ec_state.firmware_version}",
                        text_color=NOMINAL_SAGE,
                    )
            elif kind == "cooler_ui":
                self._update_cooler_button_ui(bool(payload))
            elif kind == "ec_note":
                msg, col = payload
                self._ec_note.configure(text=msg, text_color=col)
                self.transitions.pulse_border(self._hw_card_ref, GOLD, BORDER_SUBTLE)
            elif kind == "event":
                self._record_event(payload)
            elif kind == "toast":
                msg, col = payload
                self._set_status_toast(msg, col)
            elif kind == "plan_synced":
                if self._plan_widget is not None and payload in self._plans_by_name:
                    self._plan_widget.set(payload)
            elif kind == "show":
                self.show_window()
            elif kind == "exit":
                self.quit_app()
                return

        self.after(200, self._drain_queue)

    def _update_snapshot_ui(self, snap: TelemetrySnapshot, _level: AlertLevel) -> None:
        t = self.config.thermal_alerts

        if not self.watcher.is_snoozed() and self._snooze_btn.cget("text") != "Snooze 15m":
            self._snooze_btn.configure(text="Snooze 15m", fg_color=BG_SURFACE, text_color=TEXT_IVORY)

        if snap.on_ac_power is True:
            self._power_pill.configure(text="AC POWER", text_color=NOMINAL_SAGE, fg_color="#1D241B")
        elif snap.on_ac_power is False:
            self._power_pill.configure(text="BATTERY", text_color=GOLD, fg_color=GOLD_SEL_BG)
        else:
            self._power_pill.configure(text="POWER ?", text_color=TEXT_STONE, fg_color=BG_SURFACE)

        # Update hero live summary line
        gpu_live = f"{snap.gpu_temp_c:.0f}°C" if snap.gpu_temp_c is not None else "N/A"
        bat_live = f"{snap.battery_percent}%" if snap.battery_percent is not None else "N/A"
        self._hero_subtitle.configure(
            text=f"RTX 4060 {gpu_live}  ·  CPU {snap.cpu_percent:.0f}%  ·  Battery {bat_live}  ·  Drop art in assets/hero/"
        )

        # GPU card + thermal state border pulse
        gpu_col = _temp_color(snap.gpu_temp_c, t.gpu_warn_c, t.gpu_crit_c)
        gpu_text = f"{snap.gpu_temp_c:.0f}°C" if snap.gpu_temp_c is not None else "N/A"
        gpu_pwr = f"{snap.gpu_power_w:.1f} W" if snap.gpu_power_w is not None else "Power: N/A"
        gpu_badge = (
            "CRIT"
            if (snap.gpu_temp_c or 0) >= t.gpu_crit_c
            else ("WARN" if (snap.gpu_temp_c or 0) >= t.gpu_warn_c else "NOMINAL")
        )
        if gpu_badge != self._last_gpu_badge:
            pulse_col = CRITICAL if gpu_badge == "CRIT" else (GOLD_HOVER if gpu_badge == "WARN" else NOMINAL_SAGE)
            self.transitions.pulse_border(self._gpu_card["card"], pulse_col, BORDER_SUBTLE)
            self._last_gpu_badge = gpu_badge

        self._gpu_card["primary"].configure(text=gpu_text, text_color=gpu_col if gpu_badge != "NOMINAL" else TEXT_IVORY)
        self._gpu_card["secondary"].configure(text=f"Draw: {gpu_pwr}\nNVML / nvidia-smi")
        self._gpu_card["bar"].configure(progress_color=gpu_col)
        self._gpu_card["bar"].set(max(0.0, min(1.0, (snap.gpu_temp_c or 0.0) / 100.0)))
        self._gpu_card["badge"].configure(text=gpu_badge, text_color=gpu_col)
        self._gpu_card["foot"].configure(text=f"Warn {t.gpu_warn_c:g}°C  ·  Crit {t.gpu_crit_c:g}°C")

        # CPU card
        cpu_temp_str = f"{snap.cpu_temp_c:.1f}°C" if snap.cpu_temp_c is not None else "N/A (No Driver)"
        cpu_col = _temp_color(snap.cpu_temp_c, t.cpu_warn_c, t.cpu_crit_c) if snap.cpu_temp_c is not None else GOLD
        cpu_badge = (
            "CRIT"
            if (snap.cpu_temp_c or 0) >= t.cpu_crit_c
            else ("WARN" if (snap.cpu_temp_c or 0) >= t.cpu_warn_c else ("ACTIVE" if snap.cpu_percent > 35 else "LOW LOAD"))
        )
        if cpu_badge != self._last_cpu_badge and cpu_badge in ("WARN", "CRIT"):
            pulse_col = CRITICAL if cpu_badge == "CRIT" else GOLD_HOVER
            self.transitions.pulse_border(self._cpu_card["card"], pulse_col, BORDER_SUBTLE)
        self._last_cpu_badge = cpu_badge

        self._cpu_card["primary"].configure(text=f"{snap.cpu_percent:.1f}%", text_color=TEXT_IVORY)
        self._cpu_card["secondary"].configure(text=f"Temp: {cpu_temp_str}\nSafe user-mode")
        self._cpu_card["bar"].configure(progress_color=cpu_col)
        self._cpu_card["bar"].set(max(0.0, min(1.0, snap.cpu_percent / 100.0)))
        self._cpu_card["badge"].configure(text=cpu_badge, text_color=cpu_col)
        self._cpu_card["foot"].configure(text=f"Warn {t.cpu_warn_c:g}°C  ·  Crit {t.cpu_crit_c:g}°C")

        # RAM card
        ram_used_gb = self._ram_total_gb * (snap.ram_percent / 100.0)
        ram_col = CRITICAL if snap.ram_percent >= 92 else (GOLD_HOVER if snap.ram_percent >= 80 else GOLD)
        self._ram_card["primary"].configure(text=f"{snap.ram_percent:.1f}%", text_color=TEXT_IVORY)
        self._ram_card["secondary"].configure(text=f"{ram_used_gb:.1f} / {self._ram_total_gb:.1f} GB\nIn use")
        self._ram_card["bar"].configure(progress_color=ram_col)
        self._ram_card["bar"].set(max(0.0, min(1.0, snap.ram_percent / 100.0)))
        self._ram_card["badge"].configure(text="HIGH" if snap.ram_percent >= 80 else "HEALTHY", text_color=ram_col)
        self._ram_card["foot"].configure(text="Windows physical memory")

        # Battery card
        bat_pct = snap.battery_percent
        bat_col = NOMINAL_SAGE if snap.on_ac_power else (CRITICAL if (bat_pct or 100) < 20 else GOLD)
        bat_text = f"{bat_pct}%" if bat_pct is not None else "N/A"
        if snap.on_ac_power is True:
            bat_state = "Plugged In · AC"
            bat_note = f"Poll interval: {self.config.poll_interval_ac_sec:g}s"
            bat_badge = "AC LINE"
        elif snap.on_ac_power is False:
            bat_state = "Discharging"
            bat_note = f"Eco poll interval: {self.config.poll_interval_battery_sec:g}s"
            bat_badge = "BATTERY"
        else:
            bat_state = "Unknown"
            bat_note = "Battery sensor unavailable"
            bat_badge = "N/A"

        self._bat_card["primary"].configure(text=bat_text, text_color=TEXT_IVORY)
        self._bat_card["secondary"].configure(text=f"{bat_state}\nBTY-M492")
        self._bat_card["bar"].configure(progress_color=bat_col)
        self._bat_card["bar"].set(max(0.0, min(1.0, (bat_pct or 0) / 100.0)))
        self._bat_card["badge"].configure(text=bat_badge, text_color=bat_col)
        self._bat_card["foot"].configure(text=bat_note)

    # ------------------------------------------------------------------ Window lifecycle
    def hide_to_tray(self) -> None:
        """Hide dashboard window to system tray while keeping monitoring active."""
        self.withdraw()
        self._record_event("Window minimized to system tray.")

    def show_window(self) -> None:
        """Restore and focus the dashboard window from system tray."""
        self.deiconify()
        self.lift()
        self.focus_force()
        self._apply_window_icon()

    def quit_app(self) -> None:
        """Gracefully stop transitions, polling, tray icon, and exit process."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self.transitions.cancel_all()
        self._stop_event.set()
        self.tray.stop()
        self.collector.close()
        self.quit()
        self.destroy()
