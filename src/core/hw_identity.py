"""Safe Windows motherboard and system identity detection via CIM/PowerShell."""

from __future__ import annotations

import json
import logging
import subprocess
from functools import lru_cache
from typing import Any

logger = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DEFAULT_BOARD_MATCH = "MS-1585"


def _run_cim_query(ps_script: str, timeout_sec: float = 5.0) -> dict[str, Any]:
    """Execute a read-only PowerShell CIM query and return parsed JSON."""
    cmd = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        ps_script,
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            logger.debug("CIM query returned code %s: %s", result.returncode, result.stderr.strip())
            return {}
        data = json.loads(result.stdout)
        return data if isinstance(data, dict) else {}
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to query system identity via CIM: %s", exc)
        return {}


@lru_cache(maxsize=1)
def get_system_info() -> dict[str, Any]:
    """Return motherboard and computer system metadata without raising on CIM errors."""
    script = (
        "$bb = Get-CimInstance -ClassName Win32_BaseBoard -ErrorAction SilentlyContinue | "
        "Select-Object -First 1 Manufacturer, Product, Version, SerialNumber; "
        "$cs = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction SilentlyContinue | "
        "Select-Object -First 1 Manufacturer, Model; "
        "[ordered]@{ "
        "baseboard_manufacturer = $bb.Manufacturer; "
        "baseboard_product = $bb.Product; "
        "baseboard_version = $bb.Version; "
        "system_manufacturer = $cs.Manufacturer; "
        "system_model = $cs.Model "
        "} | ConvertTo-Json -Compress"
    )
    info = _run_cim_query(script)
    return {
        "baseboard_manufacturer": info.get("baseboard_manufacturer"),
        "baseboard_product": info.get("baseboard_product"),
        "baseboard_version": info.get("baseboard_version"),
        "system_manufacturer": info.get("system_manufacturer"),
        "system_model": info.get("system_model"),
        "is_ms1585": _matches_board(info, DEFAULT_BOARD_MATCH),
    }


def _matches_board(info: dict[str, Any], expected: str) -> bool:
    needle = expected.strip().upper()
    if not needle:
        return False
    for key in ("baseboard_product", "system_model"):
        value = info.get(key)
        if isinstance(value, str) and needle in value.upper():
            return True
    return False


def is_ms1585(expected_board_match: str = DEFAULT_BOARD_MATCH) -> bool:
    """Return True when the detected baseboard/model matches expected MSI chassis."""
    return _matches_board(get_system_info(), expected_board_match)
