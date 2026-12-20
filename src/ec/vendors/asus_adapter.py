"""ASUS laptop hardware adapter using safe native WMI/ACPI probes.

Supports ROG/TUF/Zenbook systems exposing `AsusAtkWmi_WMNB` / `ASUSManagement`
in `root\\WMI`. Safely degrades to read-only powercfg mode on locked BIOSes.
"""

from __future__ import annotations

import json
import logging
import subprocess
from typing import Any

from src.ec.base import (
    VALID_BATTERY_LIMITS,
    BaseVendorAdapter,
    ECState,
    HardwareCapabilities,
    is_admin,
)

logger = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Standard ASUS ATK WMI Device IDs (read/write only when AsusAtkWmi_WMNB is exposed)
ASUS_DEVID_CHARGE_LIMIT = 0x00120057
ASUS_DEVID_THROTTLE_POLICY = 0x00120075  # 0=Balanced, 1=Turbo/Performance, 2=Silent

_ASUS_FAN_TO_POLICY: dict[str, int] = {
    "auto": 0,
    "balanced": 0,
    "performance": 1,
    "silent": 2,
}


class AsusAdapter(BaseVendorAdapter):
    """ASUS ACPI-WMI adapter with full try/except degradation for non-ROG/locked models."""

    def __init__(
        self,
        *,
        board_id: str = "ASUS System",
        dry_run: bool = False,
        probe_hardware: bool = True,
    ) -> None:
        self.vendor = "ASUS"
        self.board_id = board_id or "ASUS System"
        self.dry_run = dry_run
        self._admin = is_admin()
        self._atk_available = False
        self.backend_name = "ASUS Read-Only (powercfg)"
        self.live_writes_enabled = False
        if probe_hardware:
            self._probe_asus_wmi()

    def _run_ps_json(self, script: str, timeout_sec: float = 5.0) -> dict[str, Any]:
        cmd = [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ]
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                creationflags=CREATE_NO_WINDOW,
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return {}
            data = json.loads(res.stdout)
            return data if isinstance(data, dict) else {}
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError) as exc:
            logger.debug("ASUS WMI call failed: %s", exc)
            return {}

    def _probe_asus_wmi(self) -> None:
        if self.dry_run:
            self.backend_name = "ASUS Dry-Run (Safe Mode)"
            self.live_writes_enabled = False
            return
        if not self._admin:
            self.backend_name = "ASUS Read-Only (Admin Required)"
            self.live_writes_enabled = False
            return

        script = (
            "$inst = Get-CimInstance -Namespace root\\WMI -ClassName 'AsusAtkWmi_WMNB' -ErrorAction SilentlyContinue | Select-Object -First 1; "
            "@{ found = [bool]$inst } | ConvertTo-Json -Compress"
        )
        data = self._run_ps_json(script)
        if data.get("found"):
            self._atk_available = True
            self.backend_name = "Native AsusAtkWmi_WMNB"
            self.live_writes_enabled = True
            logger.info("ASUS backend active: Native AsusAtkWmi_WMNB")
        else:
            self.backend_name = "ASUS Read-Only (BIOS Locked / No ATK WMI)"
            self.live_writes_enabled = False

    def _call_devs(self, dev_id: int, ctrl_param: int) -> bool:
        if not self._atk_available:
            return False
        script = (
            "$inst = Get-CimInstance -Namespace root\\WMI -ClassName 'AsusAtkWmi_WMNB' -ErrorAction Stop | Select-Object -First 1; "
            f"$r = Invoke-CimMethod -InputObject $inst -MethodName DEVS -Arguments @{{ Device_ID = [uint32]{dev_id}; Control_status = [uint32]{ctrl_param} }} -ErrorAction Stop; "
            "@{ ok = ($r.result -eq 1) } | ConvertTo-Json -Compress"
        )
        data = self._run_ps_json(script)
        return bool(data.get("ok"))

    def get_capabilities(self) -> HardwareCapabilities:
        supported = bool(self._atk_available or self.dry_run)
        return HardwareCapabilities(
            supports_battery_limit=supported,
            supports_fan_mode=supported,
            supports_cooler_boost=False,
            supports_power_presets=True,
            backend_name=self.backend_name,
            vendor=self.vendor,
            board_id=self.board_id,
            is_admin=self._admin,
            live_ec_writes=self.live_writes_enabled,
            dry_run=self.dry_run,
            notes=(
                "Native ASUS ATK WMI active."
                if self._atk_available
                else "No unlocked AsusAtkWmi_WMNB detected; powercfg presets & telemetry active."
            ),
        )

    def get_backend_status(self) -> dict[str, Any]:
        return {
            "backend": self.backend_name,
            "vendor": self.vendor,
            "board_id": self.board_id,
            "is_admin": self._admin,
            "live_ec_writes": self.live_writes_enabled,
            "dry_run": self.dry_run,
            "firmware": None,
            "direct_ec_driver": None,
            "driver_found": False,
            "driver_blocked": False,
            "last_error": None,
            "is_ms1585": False,
        }

    def read_state(self) -> ECState:
        return ECState(
            backend=self.backend_name,
            is_admin=self._admin,
            live_writes_enabled=self.live_writes_enabled,
        )

    def set_battery_limit(self, percent: int) -> bool:
        if percent not in VALID_BATTERY_LIMITS:
            raise ValueError(f"Battery limit must be one of {VALID_BATTERY_LIMITS}, got {percent}")
        if self.dry_run:
            return True
        if not self._atk_available or not self._admin:
            return False
        return self._call_devs(ASUS_DEVID_CHARGE_LIMIT, percent)

    def set_cooler_boost(self, enabled: bool) -> bool:
        return False

    def set_fan_mode(self, mode: str) -> bool:
        key = mode.strip().lower()
        if key not in _ASUS_FAN_TO_POLICY:
            return False
        if self.dry_run:
            return True
        if not self._atk_available or not self._admin:
            return False
        return self._call_devs(ASUS_DEVID_THROTTLE_POLICY, _ASUS_FAN_TO_POLICY[key])

    def set_shift_mode(self, preset: str) -> bool:
        return self.set_fan_mode(preset)
