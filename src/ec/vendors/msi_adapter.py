"""MSI laptop hardware adapter (MS-1585 & configurable MSI board prefixes).

Primary backend: signed Windows firmware ACPI-WMI (`root\\WMI` -> `MSI_ACPI`).
Optional fallback: local Direct EC bridge (`drivers\\InpOutx64.dll`), enabled only
when `enable_optional_direct_ec: true` in `config/settings.json`.
"""

from __future__ import annotations

import json
import logging
import subprocess
from typing import Any

from src.ec.base import (
    VALID_BATTERY_LIMITS,
    VALID_FAN_MODES,
    BaseVendorAdapter,
    ECState,
    HardwareCapabilities,
    is_admin,
)

logger = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Verified MS-1585 (MSI G2) EC register map
REG_CPU_TEMP = 0x68
REG_GPU_TEMP = 0x80
REG_BATTERY_LIMIT = 0xD7
REG_COOLER_BOOST = 0x98
REG_FAN_MODE = 0xD4
REG_SHIFT_MODE = 0xD2

BATTERY_LIMIT_VALUES: dict[int, int] = {60: 0xBC, 80: 0xD0, 100: 0xE4}
BATTERY_LIMIT_REVERSE: dict[int, int] = {v: k for k, v in BATTERY_LIMIT_VALUES.items()}

FAN_MODE_VALUES: dict[str, int] = {
    "auto": 0x0D,
    "silent": 0x1D,
    "basic": 0x4D,
    "performance": 0x4D,
    "advanced": 0x8D,
}
FAN_MODE_REVERSE: dict[int, str] = {
    0x0D: "auto",
    0x1D: "silent",
    0x4D: "performance",
    0x8D: "advanced",
}

SHIFT_MODE_VALUES: dict[str, int] = {
    "auto": 0xC1,
    "performance": 0xC0,
    "balanced": 0xC1,
    "silent": 0xC2,
}

INPOUT_DOWNLOAD_URL = "https://www.highrez.co.uk/downloads/inpout32/default.htm"


def matches_msi_board(
    board_id: str | None,
    expected_board_match: str = "MS-1585",
    prefixes: tuple[str, ...] = ("MS-",),
) -> bool:
    """Return True when the detected baseboard matches expected MSI board or prefix."""
    upper = (board_id or "").strip().upper()
    if not upper:
        return False
    if expected_board_match and expected_board_match.strip().upper() in upper:
        return True
    return any(upper.startswith(p.strip().upper()) for p in prefixes if p.strip())


class MSIControlAdapter(BaseVendorAdapter):
    """MSI EC controller preferring signed Native MSI_ACPI with optional Direct EC bridge."""

    def __init__(
        self,
        dry_run: bool = False,
        expected_board_match: str = "MS-1585",
        *,
        board_id: str | None = None,
        msi_board_prefixes: tuple[str, ...] = ("MS-",),
        enable_optional_direct_ec: bool = False,
        probe_hardware: bool = True,
    ) -> None:
        self.vendor = "MSI"
        self.dry_run = dry_run
        self.expected_board_match = expected_board_match
        self.msi_board_prefixes = msi_board_prefixes
        self.enable_optional_direct_ec = enable_optional_direct_ec
        self._admin = is_admin()
        self._use_native_wmi = False
        self._direct_ec: Any = None
        self._firmware_version: str | None = None
        self._last_error: str | None = None
        self._diagnostic_hint: str | None = None
        self._driver_found = False
        self._driver_blocked = False
        self._driver_name: str | None = None

        if board_id is None:
            from src.core.hw_identity import get_system_info

            info = get_system_info()
            board_id = str(info.get("baseboard_product") or "Unknown")

        self.board_id = board_id
        self._board_ok = matches_msi_board(board_id, expected_board_match, msi_board_prefixes)
        self.backend_name = "Read-Only (Admin Required)"
        self.live_writes_enabled = False
        if probe_hardware:
            self._probe_backend()

    def _run_ps_json(self, script: str, timeout_sec: float = 6.0) -> tuple[dict[str, Any], str | None]:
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
            if res.returncode != 0:
                err = (res.stderr or res.stdout or f"exit code {res.returncode}").strip()
                return {}, err
            if not res.stdout.strip():
                return {}, None
            parsed = json.loads(res.stdout)
            return (parsed if isinstance(parsed, dict) else {}), None
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError) as exc:
            logger.debug("MSI WMI query error: %s", exc)
            return {}, str(exc)

    def _probe_backend(self) -> None:
        if not self._board_ok:
            self.backend_name = f"Read-Only (Board != {self.expected_board_match})"
            self.live_writes_enabled = False
            self._last_error = f"Detected board '{self.board_id}' does not match '{self.expected_board_match}'."
            return

        if self.dry_run:
            self.backend_name = "Dry-Run (Safe Mode)"
            self.live_writes_enabled = False
            return

        if not self._admin:
            self.backend_name = "Read-Only (Admin Required)"
            self.live_writes_enabled = False
            self._last_error = "Administrator elevation required to probe MSI_ACPI / Direct EC."
            return

        # Priority 1: Signed native Windows firmware ACPI-WMI (root\WMI -> MSI_ACPI)
        script = (
            "$inst = Get-CimInstance -Namespace root\\WMI -ClassName 'MSI_ACPI' -ErrorAction SilentlyContinue | Select-Object -First 1; "
            "if (-not $inst) { Write-Output '{\"found\":false}'; exit 0 }; "
            "$pkg = New-CimInstance -Namespace root\\WMI -ClassName 'Package_32' -ClientOnly -Property @{ Bytes = ([byte[]]::new(32)) } -ErrorAction SilentlyContinue; "
            "if (-not $pkg) { Write-Output '{\"found\":true,\"fw\":\"\"}'; exit 0 }; "
            "$r = Invoke-CimMethod -InputObject $inst -MethodName Get_EC -Arguments @{ Data = $pkg } -ErrorAction SilentlyContinue; "
            "$bytes = if ($r -and $r.Data -and $r.Data.Bytes) { $r.Data.Bytes } else { $null }; "
            "$fw = ''; "
            "if ($bytes) { $fw = ([System.Text.Encoding]::ASCII.GetString([byte[]]$bytes[2..29]) -replace '[\\x00\\s]+$','') }; "
            "@{ found = $true; fw = $fw } | ConvertTo-Json -Compress"
        )
        data, wmi_err = self._run_ps_json(script)
        if data.get("found"):
            self._use_native_wmi = True
            self._firmware_version = str(data.get("fw") or "").strip() or None
            self.backend_name = "Native MSI_ACPI"
            self.live_writes_enabled = True
            self._last_error = None
            self._diagnostic_hint = None
            logger.info("MSI backend active: Native MSI_ACPI (FW: %s)", self._firmware_version or "unknown")
            return

        wmi_reason = (
            f"MSI_ACPI probe error: {wmi_err}"
            if wmi_err
            else "MSI_ACPI class is not exposed in root\\WMI on this BIOS."
        )
        logger.info("%s", wmi_reason)

        # Priority 2: Opt-in local Direct EC bridge (C:\GAMES\CONTROL ROOM\drivers\InpOutx64.dll)
        if self.enable_optional_direct_ec:
            from src.ec.direct_ec import DirectECBridge

            bridge = DirectECBridge()
            if bridge.open():
                self._direct_ec = bridge
                self._driver_found = True
                self._driver_name = bridge.library_name
                self.backend_name = "Direct EC (Standalone)"
                self.live_writes_enabled = True
                self._last_error = None
                self._diagnostic_hint = None
                logger.info("MSI backend active: Direct EC (Standalone) via %s", bridge.library_name)
                return

            self._driver_found = bridge.driver_found
            self._driver_blocked = bridge.blocked_by_security
            self._driver_name = bridge.library_name
            self._last_error = f"{wmi_reason} | {bridge.last_error}"
            self._diagnostic_hint = bridge.diagnostic_hint
            if bridge.driver_found and bridge.blocked_by_security:
                self.backend_name = "Read-Only (Driver Blocked by HVCI/Defender)"
            else:
                self.backend_name = "Read-Only (No EC DLL in drivers/)"
            self.live_writes_enabled = False
            return

        self.backend_name = "Read-Only (Direct EC Disabled)"
        self.live_writes_enabled = False
        self._last_error = (
            f"{wmi_reason} Optional Direct EC bridge is disabled "
            "(config/settings.json -> enable_optional_direct_ec: false)."
        )
        self._diagnostic_hint = (
            f"To enable MS-1585 EC control, set \"enable_optional_direct_ec\": true in config/settings.json "
            f"and place official x64 InpOutx64.dll ({INPOUT_DOWNLOAD_URL}) in drivers\\InpOutx64.dll."
        )

    def get_capabilities(self) -> HardwareCapabilities:
        ec_ready = bool(self._board_ok and (self.live_writes_enabled or self.dry_run))
        note = (
            "Native MSI_ACPI active."
            if self._use_native_wmi
            else (
                f"Direct EC active via {self._driver_name}."
                if self._direct_ec is not None
                else (
                    "Dry-run preview mode."
                    if self.dry_run
                    else (self._last_error or "EC bridge offline; powercfg presets & telemetry active.")
                )
            )
        )
        return HardwareCapabilities(
            supports_battery_limit=ec_ready,
            supports_fan_mode=ec_ready,
            supports_cooler_boost=ec_ready,
            supports_power_presets=True,
            backend_name=self.backend_name,
            vendor=self.vendor,
            board_id=self.board_id,
            is_admin=self._admin,
            live_ec_writes=self.live_writes_enabled,
            dry_run=self.dry_run,
            firmware=self._firmware_version,
            notes=note,
        )

    def get_backend_status(self) -> dict[str, Any]:
        return {
            "backend": self.backend_name,
            "vendor": self.vendor,
            "board_id": self.board_id,
            "is_admin": self._admin,
            "live_ec_writes": self.live_writes_enabled,
            "dry_run": self.dry_run,
            "direct_ec_enabled": self.enable_optional_direct_ec,
            "firmware": self._firmware_version,
            "direct_ec_driver": self._driver_name,
            "driver_found": self._driver_found,
            "driver_blocked": self._driver_blocked,
            "last_error": self._last_error,
            "diagnostic_hint": self._diagnostic_hint,
            "is_ms1585": self.expected_board_match.upper() in self.board_id.upper(),
        }

    def _wmi_get_byte(self, reg_addr: int) -> int | None:
        script = (
            "$inst = Get-WmiObject -Namespace root\\WMI -Class 'MSI_ACPI' -ErrorAction Stop | Select-Object -First 1; "
            "$pkg = ([wmiclass]'root\\WMI:Package_32').CreateInstance(); "
            "$b = New-Object byte[] 32; "
            f"$b[0] = [byte]{reg_addr}; "
            "$pkg.Bytes = $b; "
            "$out = $inst.Get_Data($pkg); "
            "$rb = [byte[]]$out.Data.Bytes; "
            "@{ ok = ($rb[0] -ne 0); val = [int]$rb[1] } | ConvertTo-Json -Compress"
        )
        data, err = self._run_ps_json(script)
        if err or not data or not data.get("ok"):
            if err:
                logger.warning("MSI_ACPI Get_Data(0x%02X) failed: %s", reg_addr, err)
            return None
        val = data.get("val")
        return int(val) if isinstance(val, int) else None

    def _wmi_set_byte(self, reg_addr: int, value: int) -> bool:
        script = (
            "$inst = Get-WmiObject -Namespace root\\WMI -Class 'MSI_ACPI' -ErrorAction Stop | Select-Object -First 1; "
            "$pkg = ([wmiclass]'root\\WMI:Package_32').CreateInstance(); "
            "$b = New-Object byte[] 32; "
            f"$b[0] = [byte]{reg_addr}; "
            f"$b[1] = [byte]{value}; "
            "$pkg.Bytes = $b; "
            "$out = $inst.Set_Data($pkg); "
            "$rb = [byte[]]$out.Data.Bytes; "
            "@{ ok = ($rb[0] -ne 0) } | ConvertTo-Json -Compress"
        )
        data, err = self._run_ps_json(script)
        if err:
            logger.warning("MSI_ACPI Set_Data(0x%02X, 0x%02X) failed: %s", reg_addr, value, err)
            return False
        return bool(data.get("ok"))

    def _read_byte(self, reg_addr: int) -> int | None:
        if self._use_native_wmi:
            return self._wmi_get_byte(reg_addr)
        if self._direct_ec is not None and self._direct_ec.available:
            return self._direct_ec.read_byte(reg_addr)
        return None

    def _write_byte(self, reg_addr: int, value: int) -> bool:
        if self._use_native_wmi:
            ok = self._wmi_set_byte(reg_addr, value)
        elif self._direct_ec is not None and self._direct_ec.available:
            ok = self._direct_ec.write_byte(reg_addr, value)
        else:
            return False
        if ok:
            logger.info("MSI EC write OK: 0x%02X <- 0x%02X via %s", reg_addr, value, self.backend_name)
        else:
            logger.warning("MSI EC write FAILED: 0x%02X <- 0x%02X via %s", reg_addr, value, self.backend_name)
        return ok

    def read_cpu_temp(self) -> float | None:
        """Read CPU temperature from MSI G2 EC register 0x68 when Direct EC is active."""
        if not self.live_writes_enabled or self._direct_ec is None or not self._direct_ec.available:
            return None
        raw = self._read_byte(REG_CPU_TEMP)
        if raw is not None and 15 <= raw <= 115:
            return float(raw)
        return None

    def _guard_write(self, action: str) -> bool:
        if not self._board_ok:
            logger.warning("Blocked MSI EC action '%s': board %s not allowed.", action, self.board_id)
            return False
        if self.dry_run:
            logger.info("[DRY-RUN MSI] %s (no hardware write).", action)
            return True
        if not self._admin or not self.live_writes_enabled:
            logger.warning("Blocked MSI EC action '%s': %s", action, self._last_error or self.backend_name)
            return False
        return True

    def read_state(self) -> ECState:
        if not self.live_writes_enabled:
            return ECState(
                backend=self.backend_name,
                is_admin=self._admin,
                live_writes_enabled=False,
                firmware_version=self._firmware_version,
            )

        bat_byte = self._read_byte(REG_BATTERY_LIMIT)
        boost_byte = self._read_byte(REG_COOLER_BOOST)
        fan_byte = self._read_byte(REG_FAN_MODE)

        bat_pct = BATTERY_LIMIT_REVERSE.get(bat_byte) if bat_byte is not None else None
        if bat_pct is None and bat_byte is not None and 0x80 <= bat_byte <= 0xE4:
            decoded = bat_byte & 0x7F
            if 50 <= decoded <= 100:
                bat_pct = decoded

        cooler_on = bool(boost_byte & 0x80) if boost_byte is not None else None
        fan_mode = FAN_MODE_REVERSE.get(fan_byte) if fan_byte is not None else None
        return ECState(
            backend=self.backend_name,
            is_admin=self._admin,
            live_writes_enabled=True,
            firmware_version=self._firmware_version,
            battery_limit_percent=bat_pct,
            cooler_boost_enabled=cooler_on,
            fan_mode=fan_mode,
            raw_battery_byte=bat_byte,
        )

    def set_battery_limit(self, percent: int) -> bool:
        if percent not in VALID_BATTERY_LIMITS:
            raise ValueError(f"Battery limit must be one of {VALID_BATTERY_LIMITS}, got {percent}")
        if not self._guard_write(f"set_battery_limit({percent}%)"):
            return False
        if self.dry_run:
            return True
        return self._write_byte(REG_BATTERY_LIMIT, BATTERY_LIMIT_VALUES[percent])

    def set_cooler_boost(self, enabled: bool) -> bool:
        if not self._guard_write(f"set_cooler_boost({enabled})"):
            return False
        if self.dry_run:
            return True
        current = self._read_byte(REG_COOLER_BOOST)
        if current is None:
            return False
        return self._write_byte(REG_COOLER_BOOST, (current | 0x80) if enabled else (current & 0x7F))

    def set_fan_mode(self, mode: str) -> bool:
        normalized = mode.strip().lower()
        if normalized not in VALID_FAN_MODES:
            raise ValueError(f"Fan mode must be one of {VALID_FAN_MODES}, got {mode!r}")
        if not self._guard_write(f"set_fan_mode({normalized})"):
            return False
        if self.dry_run:
            return True
        if normalized == "balanced":
            normalized = "auto"
        ok = self._write_byte(REG_FAN_MODE, FAN_MODE_VALUES[normalized])
        if ok and normalized in SHIFT_MODE_VALUES:
            self._write_byte(REG_SHIFT_MODE, SHIFT_MODE_VALUES[normalized])
        return ok

    def set_shift_mode(self, preset: str) -> bool:
        key = preset.strip().lower()
        if key not in SHIFT_MODE_VALUES:
            return False
        if not self._guard_write(f"set_shift_mode({key})"):
            return False
        if self.dry_run:
            return True
        return self._write_byte(REG_SHIFT_MODE, SHIFT_MODE_VALUES[key])

    def close(self) -> None:
        if self._direct_ec is not None:
            self._direct_ec.close()
            self._direct_ec = None
