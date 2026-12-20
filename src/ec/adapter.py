"""Backward-compatible re-exports for the modular vendor EC architecture."""

from src.ec.base import (
    VALID_BATTERY_LIMITS,
    VALID_FAN_MODES,
    BaseVendorAdapter,
    ECState,
    HardwareCapabilities,
    is_admin,
    relaunch_as_admin,
    relaunch_as_admin_detailed,
)
from src.ec.registry import create_adapter, detect_vendor
from src.ec.vendors.msi_adapter import (
    BATTERY_LIMIT_REVERSE,
    BATTERY_LIMIT_VALUES,
    FAN_MODE_REVERSE,
    FAN_MODE_VALUES,
    REG_BATTERY_LIMIT,
    REG_COOLER_BOOST,
    REG_FAN_MODE,
    REG_SHIFT_MODE,
    SHIFT_MODE_VALUES,
    MSIControlAdapter,
)

__all__ = [
    "BATTERY_LIMIT_REVERSE",
    "BATTERY_LIMIT_VALUES",
    "BaseVendorAdapter",
    "ECState",
    "FAN_MODE_REVERSE",
    "FAN_MODE_VALUES",
    "HardwareCapabilities",
    "MSIControlAdapter",
    "REG_BATTERY_LIMIT",
    "REG_COOLER_BOOST",
    "REG_FAN_MODE",
    "REG_SHIFT_MODE",
    "SHIFT_MODE_VALUES",
    "VALID_BATTERY_LIMITS",
    "VALID_FAN_MODES",
    "create_adapter",
    "detect_vendor",
    "is_admin",
    "relaunch_as_admin",
    "relaunch_as_admin_detailed",
]
