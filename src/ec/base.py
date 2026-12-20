"""Shared hardware capability model, EC state, and elevation helpers."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

VALID_BATTERY_LIMITS = (60, 80, 100)
VALID_FAN_MODES = ("auto", "silent", "balanced", "performance", "basic", "advanced")

_SHELL_ERR_MESSAGES: dict[int, str] = {
    0: "Out of memory or system resources.",
    2: "Executable file not found.",
    3: "Working directory path not found.",
    5: "Access denied by Windows policy or security software.",
    8: "Not enough memory to start process.",
    26: "File sharing violation.",
    31: "No associated application found.",
}


def is_admin() -> bool:
    """Return True if the current Windows process is running elevated."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin_detailed(
    extra_args: list[str] | None = None,
    *,
    hwnd: int | None = None,
) -> tuple[bool, str]:
    """Relaunch the current app with UAC elevation using properly typed 64-bit ShellExecuteW."""
    args = extra_args or []
    try:
        if getattr(sys, "frozen", False):
            exe = str(Path(sys.executable).resolve())
            params = subprocess.list2cmdline(args)
            work_dir = str(Path(exe).parent)
        else:
            exe = str(Path(sys.executable).resolve())
            if exe.lower().endswith("python.exe"):
                candidate = Path(exe).with_name("pythonw.exe")
                if candidate.exists():
                    exe = str(candidate)
            params = subprocess.list2cmdline(["-m", "src.main", *args])
            work_dir = str(Path(__file__).resolve().parents[2])

        if not Path(exe).is_file():
            return False, f"Executable missing: {exe}"

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell_exec = shell32.ShellExecuteW
        shell_exec.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.LPCWSTR,
            ctypes.c_int,
        ]
        shell_exec.restype = ctypes.c_void_p

        parent_hwnd = ctypes.wintypes.HWND(hwnd) if hwnd else None
        raw_rc = shell_exec(parent_hwnd, "runas", exe, params, work_dir, 1)
        rc = int(raw_rc or 0)
        if rc > 32:
            logger.info("UAC relaunch succeeded (exe=%s, args=%s, rc=%d)", exe, params, rc)
            return True, "Relaunching as Administrator..."

        last_err = ctypes.get_last_error()
        if last_err == 1223:
            return False, "UAC cancelled — Read-Only Mode active."
        detail = _SHELL_ERR_MESSAGES.get(rc, f"ShellExecuteW code {rc}, WinError {last_err}")
        logger.warning("UAC relaunch failed: %s (exe=%s)", detail, exe)
        return False, f"Elevation failed: {detail}"
    except Exception as exc:
        logger.warning("Failed to trigger UAC relaunch: %s", exc)
        return False, f"Elevation error: {exc}"


def relaunch_as_admin(extra_args: list[str] | None = None, *, hwnd: int | None = None) -> bool:
    """Relaunch the current executable/script with UAC elevation (`runas`)."""
    ok, _ = relaunch_as_admin_detailed(extra_args, hwnd=hwnd)
    return ok


@dataclass(frozen=True)
class HardwareCapabilities:
    """Declarative feature flags exposed to the UI for clean capability gating."""

    supports_battery_limit: bool
    supports_fan_mode: bool
    supports_cooler_boost: bool
    supports_power_presets: bool
    backend_name: str
    vendor: str
    board_id: str
    is_admin: bool = False
    live_ec_writes: bool = False
    dry_run: bool = False
    firmware: str | None = None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ECState:
    """Snapshot of readable vendor EC settings."""

    backend: str
    is_admin: bool
    live_writes_enabled: bool
    firmware_version: str | None = None
    battery_limit_percent: int | None = None
    cooler_boost_enabled: bool | None = None
    fan_mode: str | None = None
    raw_battery_byte: int | None = None


class BaseVendorAdapter(ABC):
    """Unified interface implemented by MSI, ASUS, and Universal hardware adapters."""

    vendor: str = "Universal"
    board_id: str = "Unknown"
    backend_name: str = "Universal (powercfg)"
    live_writes_enabled: bool = False
    dry_run: bool = False

    @abstractmethod
    def get_capabilities(self) -> HardwareCapabilities:
        """Return declarative UI capability flags for this chassis."""

    @abstractmethod
    def get_backend_status(self) -> dict[str, Any]:
        """Return detailed backend status dictionary for UI/CLI."""

    @abstractmethod
    def read_state(self) -> ECState:
        """Read current vendor hardware control state safely."""

    @abstractmethod
    def set_battery_limit(self, percent: int) -> bool:
        """Set battery charge threshold (60, 80, or 100%)."""

    @abstractmethod
    def set_cooler_boost(self, enabled: bool) -> bool:
        """Toggle maximum fan speed (Cooler Boost)."""

    @abstractmethod
    def set_fan_mode(self, mode: str) -> bool:
        """Select a fan/thermal curve mode."""

    def set_shift_mode(self, preset: str) -> bool:
        """Optional vendor shift/scenario mode hook (no-op by default)."""
        return False

    def close(self) -> None:
        """Release any hardware handles cleanly."""
