"""Universal Windows 10/11 fallback adapter (Dell, HP, Lenovo, Acer, etc.)."""

from __future__ import annotations

from typing import Any

from src.ec.base import BaseVendorAdapter, ECState, HardwareCapabilities, is_admin


class GenericAdapter(BaseVendorAdapter):
    """Safe universal adapter exposing telemetry, alerts, and powercfg presets."""

    def __init__(
        self,
        *,
        board_id: str = "Generic PC",
        vendor_label: str = "Universal",
        dry_run: bool = False,
    ) -> None:
        self.vendor = vendor_label
        self.board_id = board_id or "Generic PC"
        self.dry_run = dry_run
        self._admin = is_admin()
        self.backend_name = "Universal (powercfg)"
        self.live_writes_enabled = False

    def get_capabilities(self) -> HardwareCapabilities:
        return HardwareCapabilities(
            supports_battery_limit=False,
            supports_fan_mode=False,
            supports_cooler_boost=False,
            supports_power_presets=True,
            backend_name=self.backend_name,
            vendor=self.vendor,
            board_id=self.board_id,
            is_admin=self._admin,
            live_ec_writes=False,
            dry_run=self.dry_run,
            notes="Telemetry, thermal alerts, and Windows powercfg presets supported on all PCs.",
        )

    def get_backend_status(self) -> dict[str, Any]:
        return {
            "backend": self.backend_name,
            "vendor": self.vendor,
            "board_id": self.board_id,
            "is_admin": self._admin,
            "live_ec_writes": False,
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
            live_writes_enabled=False,
        )

    def set_battery_limit(self, percent: int) -> bool:
        return False

    def set_cooler_boost(self, enabled: bool) -> bool:
        return False

    def set_fan_mode(self, mode: str) -> bool:
        return False
