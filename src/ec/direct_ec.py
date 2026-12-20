"""Self-contained local EC port I/O bridge using a bundled DLL in drivers/.

Supports standard x86 ACPI Embedded Controller ports:
- Data port:    0x62
- Command port: 0x66
- Commands:     0x80 (read byte), 0x81 (write byte)

Supported drop-in libraries inside `C:\\GAMES\\CONTROL ROOM\\drivers\\`:
- InpOutx64.dll (preferred; embeds inpoutx64.sys and exposes IsInpOutDriverOpen / Inp32 / Out32)
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

EC_DATA_PORT = 0x62
EC_CMD_PORT = 0x66
EC_OBF = 0x01  # Output Buffer Full
EC_IBF = 0x02  # Input Buffer Full
EC_CMD_READ = 0x80
EC_CMD_WRITE = 0x81


def get_driver_search_dirs() -> list[Path]:
    """Return strictly local workspace/bundle directories searched for EC DLLs."""
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        # Prefer writable workspace root drivers/ first, then bundled _MEIPASS/drivers
        workspace_drivers = exe_dir.parent.parent / "drivers"
        if workspace_drivers.exists():
            dirs.append(workspace_drivers)
        if hasattr(sys, "_MEIPASS"):
            meipass_drivers = Path(sys._MEIPASS) / "drivers"  # type: ignore[attr-defined]
            if meipass_drivers.exists():
                dirs.append(meipass_drivers)
        local_drivers = exe_dir / "drivers"
        if local_drivers.exists():
            dirs.append(local_drivers)
    else:
        root_drivers = Path(__file__).resolve().parents[2] / "drivers"
        dirs.append(root_drivers)
    return dirs


def find_bundled_driver() -> tuple[str, Path] | None:
    """Locate InpOutx64.dll strictly inside local drivers/ folders."""
    for directory in get_driver_search_dirs():
        if not directory.exists():
            continue
        for candidate in ("InpOutx64.dll", "inpoutx64.dll"):
            dll_path = directory / candidate
            if dll_path.is_file() and dll_path.stat().st_size > 0:
                return "inpout", dll_path
    return None


def _is_hvci_enabled() -> bool:
    """Read-only check whether Windows Memory Integrity (HVCI) is enabled."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\HypervisorEnforcedCodeIntegrity",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "Enabled")
            return bool(val)
    except Exception:
        return False


def _is_driver_blocklist_enabled() -> bool:
    """Read-only check whether the Microsoft Vulnerable Driver Blocklist is enabled."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\CI\Config",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "VulnerableDriverBlocklistEnable")
            return bool(val)
    except Exception:
        return False


class DirectECBridge:
    """Thread-safe EC port 0x62/0x66 reader/writer over local InpOutx64.dll."""

    def __init__(self, timeout_ms: float = 50.0) -> None:
        self._timeout_sec = max(0.01, timeout_ms / 1000.0)
        self._lock = threading.Lock()
        self._dll: ctypes.WinDLL | None = None
        self.library_name: str | None = None
        self.library_path: Path | None = None
        self.driver_found: bool = False
        self.available: bool = False
        self.blocked_by_security: bool = False
        self.last_error: str | None = None

    def open(self) -> bool:
        """Load and initialize InpOutx64.dll, logging exact HVCI/Defender blocks if denied."""
        if self.available:
            return True

        found = find_bundled_driver()
        if found is None:
            self.driver_found = False
            self.blocked_by_security = False
            self.last_error = "No InpOutx64.dll found in drivers/"
            return False

        _, dll_path = found
        self.driver_found = True
        self.library_name = dll_path.name
        self.library_path = dll_path

        hvci = _is_hvci_enabled()
        blocklist = _is_driver_blocklist_enabled()

        try:
            ctypes.set_last_error(0)
            dll = ctypes.WinDLL(str(dll_path), use_last_error=True)
            dll.IsInpOutDriverOpen.argtypes = []
            dll.IsInpOutDriverOpen.restype = ctypes.c_bool
            dll.Inp32.argtypes = [ctypes.c_short]
            dll.Inp32.restype = ctypes.c_short
            dll.Out32.argtypes = [ctypes.c_short, ctypes.c_short]
            dll.Out32.restype = None

            is_open = bool(dll.IsInpOutDriverOpen())
            if not is_open:
                win_err = ctypes.get_last_error()
                self.blocked_by_security = True
                self.available = False
                self.last_error = (
                    f"InpOutx64 failed to open kernel driver handle (WinError={win_err}, "
                    f"HVCI={hvci}, VulnerableDriverBlocklist={blocklist})."
                )
                logger.warning(
                    "Direct EC driver blocked: %s (path=%s)",
                    self.last_error,
                    dll_path,
                )
                return False

            self._dll = dll
            self.available = True
            self.blocked_by_security = False
            self.last_error = None
            logger.info("Direct EC bridge initialized via %s", dll_path)
            return True
        except OSError as exc:
            self.blocked_by_security = True
            self.available = False
            self.last_error = (
                f"Failed to load {dll_path.name}: {exc} "
                f"(HVCI={hvci}, VulnerableDriverBlocklist={blocklist})"
            )
            logger.warning("Direct EC load error: %s", self.last_error)
            return False
        except Exception as exc:
            self.blocked_by_security = True
            self.available = False
            self.last_error = f"Unexpected error initializing {dll_path.name}: {exc}"
            logger.warning("Direct EC init error: %s", self.last_error)
            return False

    def close(self) -> None:
        """Cleanly clear the loaded DLL reference when shutting down."""
        with self._lock:
            self._dll = None
            self.available = False

    def _inb(self, port: int) -> int:
        assert self._dll is not None
        return int(self._dll.Inp32(port)) & 0xFF

    def _outb(self, port: int, value: int) -> None:
        assert self._dll is not None
        self._dll.Out32(port, value & 0xFF)

    def _wait_ibf_clear(self) -> bool:
        deadline = time.perf_counter() + self._timeout_sec
        while time.perf_counter() < deadline:
            if (self._inb(EC_CMD_PORT) & EC_IBF) == 0:
                return True
            time.sleep(0.0005)
        return False

    def _wait_obf_set(self) -> bool:
        deadline = time.perf_counter() + self._timeout_sec
        while time.perf_counter() < deadline:
            if (self._inb(EC_CMD_PORT) & EC_OBF) != 0:
                return True
            time.sleep(0.0005)
        return False

    def read_byte(self, register: int) -> int | None:
        """Safely read one byte from the Embedded Controller RAM."""
        if not self.available or self._dll is None:
            return None
        with self._lock:
            try:
                if not self._wait_ibf_clear():
                    return None
                self._outb(EC_CMD_PORT, EC_CMD_READ)
                if not self._wait_ibf_clear():
                    return None
                self._outb(EC_DATA_PORT, register & 0xFF)
                if not self._wait_obf_set():
                    return None
                return self._inb(EC_DATA_PORT)
            except Exception as exc:
                logger.warning("Direct EC read 0x%02X failed: %s", register, exc)
                return None

    def write_byte(self, register: int, value: int) -> bool:
        """Safely write one byte to the Embedded Controller RAM."""
        if not self.available or self._dll is None:
            return False
        with self._lock:
            try:
                if not self._wait_ibf_clear():
                    return False
                self._outb(EC_CMD_PORT, EC_CMD_WRITE)
                if not self._wait_ibf_clear():
                    return False
                self._outb(EC_DATA_PORT, register & 0xFF)
                if not self._wait_ibf_clear():
                    return False
                self._outb(EC_DATA_PORT, value & 0xFF)
                return True
            except Exception as exc:
                logger.warning("Direct EC write 0x%02X <- 0x%02X failed: %s", register, value, exc)
                return False
