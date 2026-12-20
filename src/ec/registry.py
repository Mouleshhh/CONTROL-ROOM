"""Multi-brand hardware adapter registry and SMBIOS vendor detection."""

from __future__ import annotations

import logging
from typing import Any

from src.core.config_loader import AppConfig
from src.core.hw_identity import get_system_info
from src.ec.base import BaseVendorAdapter
from src.ec.vendors.asus_adapter import AsusAdapter
from src.ec.vendors.generic_adapter import GenericAdapter
from src.ec.vendors.msi_adapter import MSIControlAdapter, matches_msi_board

logger = logging.getLogger(__name__)


def detect_vendor(
    system_info: dict[str, Any],
    *,
    expected_msi_board: str = "MS-1585",
    msi_board_prefixes: tuple[str, ...] = ("MS-",),
) -> str:
    """Classify laptop vendor from cached SMBIOS/CIM identity (`MSI`, `ASUS`, or `Universal`)."""
    bb_mfg = str(system_info.get("baseboard_manufacturer") or "").upper()
    sys_mfg = str(system_info.get("system_manufacturer") or "").upper()
    bb_prod = str(system_info.get("baseboard_product") or "")
    sys_model = str(system_info.get("system_model") or "").upper()
    combined_mfg = f"{bb_mfg} {sys_mfg}"

    if "MICRO-STAR" in combined_mfg or "MSI" in combined_mfg.split() or matches_msi_board(
        bb_prod, expected_msi_board, msi_board_prefixes
    ):
        return "MSI"

    if "ASUSTEK" in combined_mfg or "ASUS" in combined_mfg or any(
        token in sys_model for token in ("ROG ", "TUF ", "ZENBOOK", "VIVOBOOK", "ZEPHYRUS")
    ):
        return "ASUS"

    return "Universal"


def create_adapter(
    config: AppConfig,
    *,
    system_info: dict[str, Any] | None = None,
    dry_run: bool = False,
    probe_hardware: bool = True,
) -> BaseVendorAdapter:
    """Instantiate the appropriate vendor adapter using cached system identity."""
    info = system_info if system_info is not None else get_system_info()
    vendor = detect_vendor(
        info,
        expected_msi_board=config.expected_board_match,
        msi_board_prefixes=config.msi_board_prefixes,
    )
    board_id = str(info.get("baseboard_product") or info.get("system_model") or "Generic PC").strip()
    logger.info("Detected hardware vendor=%s board=%s", vendor, board_id)

    if vendor == "MSI":
        return MSIControlAdapter(
            dry_run=dry_run,
            expected_board_match=config.expected_board_match,
            board_id=board_id,
            msi_board_prefixes=config.msi_board_prefixes,
            enable_optional_direct_ec=config.enable_optional_direct_ec,
            probe_hardware=probe_hardware,
        )
    if vendor == "ASUS":
        return AsusAdapter(
            board_id=board_id,
            dry_run=dry_run,
            probe_hardware=probe_hardware,
        )
    return GenericAdapter(
        board_id=board_id,
        vendor_label="Universal",
        dry_run=dry_run,
    )
