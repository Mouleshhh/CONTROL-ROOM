"""Self-contained local EC port I/O bridge using a local InpOutx64.dll in drivers/.

Supports standard x86 ACPI Embedded Controller ports:
- Data port:    0x62
- Command port: 0x66
- Commands:     0x80 (read byte), 0x81 (write byte)

Drop-in library searched strictly inside local workspace/app `drivers\\` folders:
- InpOutx64.dll (official highrez.co.uk InpOutBinaries x64; embeds inpoutx64.sys)
"""

from __future__ import annotations

import ctypes
import logging
import struct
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

INPOUT_DOWNLOAD_URL = "https://www.highrez.co.uk/downloads/inpout32/default.htm"
_PE_MACHINE_AMD64 = 0x8664
_PE_MACHINE_I386 = 0x014C


def get_driver_search_dirs() -> list[Path]:
    """Return strictly local workspace/bundle directories searched for EC DLLs."""
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        # Prefer writable workspace root drivers/ first, then app folder, then _MEIPASS.
        for candidate in (
            exe_dir.parent.parent / "drivers",
            exe_dir / "drivers",
            Path(sys._MEIPASS) / "drivers" if hasattr(sys, "_MEIPASS") else None,  # type: ignore[attr-defined]
        ):
            if candidate is not None and candidate not in dirs:
                dirs.append(candidate)
    else:
        dirs.append(Path(__file__).resolve().parents[2] / "drivers")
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


def _check_pe_architecture(dll_path: Path) -> str:
    """Inspect PE header Machine field to catch x86/x64 mismatches cleanly."""
    try:
        with dll_path.open("rb") as handle:
            dos = handle.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return "invalid-pe"
            pe_offset = struct.unpack_from("<I", dos, 0x3C)[0]
            handle.seek(pe_offset)
            pe_hdr = handle.read(6)
            if len(pe_hdr) < 6 or pe_hdr[:4] != b"PE\x00\x00":
                return "invalid-pe"
            machine = struct.unpack_from("<H", pe_hdr, 4)[0]
            if machine == _PE_MACHINE_AMD64:
                return "x64"
            if machine == _PE_MACHINE_I386:
                return "x86"
            return f"unknown(0x{machine:04x})"
    except OSError as exc:
        return f"unreadable({exc})"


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


def _inpout_sys_present() -> bool:
    return Path(r"C:\WINDOWS\system32\Drivers\inpoutx64.sys").is_file()


class DirectECBridge:
    """Thread-safe EC port 0x62/0x66 reader/writer over local InpOutx64.dll."""

    def __init__(self, timeout_ms: float = 150.0) -> None:
        self._timeout_sec = max(0.01, timeout_ms / 1000.0)
        self._lock = threading.Lock()
        self._dll: ctypes.WinDLL | None = None
        self.library_name: str | None = None
        self.library_path: Path | None = None
        self.driver_found: bool = False
        self.available: bool = False
        self.blocked_by_security: bool = False
        self.last_error: str | None = None
        self.diagnostic_hint: str | None = None

    def open(self) -> bool:
        """Load and initialize InpOutx64.dll, capturing exact arch/HVCI/permission errors."""
        if self.available:
            return True

        search_dirs = get_driver_search_dirs()
        target_dir = search_dirs[0] if search_dirs else Path("drivers")

        found = find_bundled_driver()
        if found is None:
            self.driver_found = False
            self.blocked_by_security = False
            sys_note = " (inpoutx64.sys is already installed)" if _inpout_sys_present() else ""
            self.last_error = (
                f"InpOutx64.dll not found (searched: {', '.join(str(d) for d in search_dirs)}){sys_note}."
            )
            self.diagnostic_hint = (
                f"Download official InpOutBinaries from {INPOUT_DOWNLOAD_URL}, extract "
                f"x64\\inpoutx64.dll to {target_dir / 'InpOutx64.dll'}, unblock if needed, and restart."
            )
            logger.warning("Direct EC missing DLL: %s", self.last_error)
            return False

        _, dll_path = found
        self.driver_found = True
        self.library_name = dll_path.name
        self.library_path = dll_path

        py_bits = struct.calcsize("P") * 8
        dll_arch = _check_pe_architecture(dll_path)
        expected_arch = "x64" if py_bits == 64 else "x86"
        if dll_arch != expected_arch:
            self.blocked_by_security = False
            self.available = False
            self.last_error = (
                f"Architecture mismatch for {dll_path}: Python is {expected_arch}, DLL is {dll_arch}."
            )
            self.diagnostic_hint = (
                f"Replace {dll_path} with the {expected_arch} build from {INPOUT_DOWNLOAD_URL}."
            )
            logger.warning("Direct EC architecture error: %s", self.last_error)
            return False

        hvci = _is_hvci_enabled()
        blocklist = _is_driver_blocklist_enabled()
        sys_present = _inpout_sys_present()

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
                    f"sys_present={sys_present}, HVCI={hvci}, VulnerableDriverBlocklist={blocklist})."
                )
                self.diagnostic_hint = (
                    "Ensure CONTROL ROOM runs as Administrator. If blocked by Windows Defender / Core Isolation, "
                    "check Properties -> Unblock on InpOutx64.dll and Windows Security -> Protection history."
                )
                logger.warning("Direct EC driver blocked: %s (path=%s)", self.last_error, dll_path)
                return False

            self._dll = dll
            self.available = True
            self.blocked_by_security = False
            self.last_error = None
            self.diagnostic_hint = None
            logger.info("Direct EC bridge initialized via %s", dll_path)
            return True
        except OSError as exc:
            self.blocked_by_security = True
            self.available = False
            self.last_error = (
                f"Failed to load {dll_path.name}: {exc} "
                f"(sys_present={sys_present}, HVCI={hvci}, VulnerableDriverBlocklist={blocklist})"
            )
            self.diagnostic_hint = (
                "If blocked by Windows Defender / SmartScreen, run Unblock-File on InpOutx64.dll "
                "and check Windows Security -> Protection history."
            )
            logger.warning("Direct EC load error: %s", self.last_error)
            return False
        except Exception as exc:
            self.blocked_by_security = True
            self.available = False
            self.last_error = f"Unexpected error initializing {dll_path.name}: {exc}"
            self.diagnostic_hint = None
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

    def _drain_obf(self) -> None:
        """Clear any stale output byte left in port 0x62 before starting a new EC transaction."""
        for _ in range(4):
            if (self._inb(EC_CMD_PORT) & EC_OBF) != 0:
                _ = self._inb(EC_DATA_PORT)
            else:
                break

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
        """Safely read one byte from Embedded Controller RAM with OBF drain and retries."""
        if not self.available or self._dll is None:
            return None
        with self._lock:
            for attempt in range(3):
                try:
                    self._drain_obf()
                    if not self._wait_ibf_clear():
                        time.sleep(0.005)
                        continue
                    self._outb(EC_CMD_PORT, EC_CMD_READ)
                    if not self._wait_ibf_clear():
                        time.sleep(0.005)
                        continue
                    self._outb(EC_DATA_PORT, register & 0xFF)
                    if not self._wait_obf_set():
                        time.sleep(0.005)
                        continue
                    return self._inb(EC_DATA_PORT)
                except Exception as exc:
                    if attempt == 2:
                        logger.warning("Direct EC read 0x%02X failed: %s", register, exc)
                    time.sleep(0.005)
        return None

    def write_byte(self, register: int, value: int) -> bool:
        """Safely write one byte to Embedded Controller RAM with OBF drain and retries."""
        if not self.available or self._dll is None:
            return False
        with self._lock:
            for attempt in range(3):
                try:
                    self._drain_obf()
                    if not self._wait_ibf_clear():
                        time.sleep(0.005)
                        continue
                    self._outb(EC_CMD_PORT, EC_CMD_WRITE)
                    if not self._wait_ibf_clear():
                        time.sleep(0.005)
                        continue
                    self._outb(EC_DATA_PORT, register & 0xFF)
                    if not self._wait_ibf_clear():
                        time.sleep(0.005)
                        continue
                    self._outb(EC_DATA_PORT, value & 0xFF)
                    return True
                except Exception as exc:
                    if attempt == 2:
                        logger.warning("Direct EC write 0x%02X <- 0x%02X failed: %s", register, value, exc)
                    time.sleep(0.005)
        return False
