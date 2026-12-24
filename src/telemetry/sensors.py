"""Lightweight hardware telemetry sensor reader with multi-tier CPU temperature fallbacks."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Callable

import psutil

logger = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_PDH_FMT_DOUBLE = 0x00000200
_PDH_MORE_DATA = 0x800007D2

try:
    import pynvml  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional runtime dependency
    pynvml = None


class _PDH_FMT_COUNTERVALUE(ctypes.Structure):
    _fields_ = [("CStatus", wt.DWORD), ("doubleValue", ctypes.c_double)]


class _PDH_FMT_COUNTERVALUE_ITEM_W(ctypes.Structure):
    _fields_ = [("szName", wt.LPWSTR), ("FmtValue", _PDH_FMT_COUNTERVALUE)]


class _PdhThermalReader:
    """In-process Windows PDH reader for ACPI thermal zones (zero drivers, zero console flash)."""

    _COUNTERS = (
        (r"\Thermal Zone Information(*)\High Precision Temperature", 10.0),
        (r"\Thermal Zone Information(*)\Temperature", 1.0),
    )

    def __init__(self) -> None:
        self._pdh: ctypes.WinDLL | None = None
        self._query: wt.HANDLE | None = None
        self._counter: wt.HANDLE | None = None
        self._divisor: float = 10.0
        self._init_attempted = False
        self.last_error: str | None = None
        self.counter_path: str | None = None

    def _init(self) -> bool:
        if self._init_attempted:
            return self._query is not None and self._counter is not None
        self._init_attempted = True

        try:
            pdh = ctypes.WinDLL("pdh")
            pdh.PdhOpenQueryW.argtypes = [wt.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wt.HANDLE)]
            pdh.PdhOpenQueryW.restype = ctypes.c_long
            pdh.PdhAddEnglishCounterW.argtypes = [
                wt.HANDLE,
                wt.LPCWSTR,
                ctypes.c_size_t,
                ctypes.POINTER(wt.HANDLE),
            ]
            pdh.PdhAddEnglishCounterW.restype = ctypes.c_long
            pdh.PdhCollectQueryData.argtypes = [wt.HANDLE]
            pdh.PdhCollectQueryData.restype = ctypes.c_long
            pdh.PdhGetFormattedCounterArrayW.argtypes = [
                wt.HANDLE,
                wt.DWORD,
                ctypes.POINTER(wt.DWORD),
                ctypes.POINTER(wt.DWORD),
                ctypes.c_void_p,
            ]
            pdh.PdhGetFormattedCounterArrayW.restype = ctypes.c_long
            pdh.PdhCloseQuery.argtypes = [wt.HANDLE]
            pdh.PdhCloseQuery.restype = ctypes.c_long

            h_query = wt.HANDLE()
            rc = pdh.PdhOpenQueryW(None, 0, ctypes.byref(h_query))
            if rc != 0:
                self.last_error = f"PdhOpenQueryW failed (0x{rc & 0xFFFFFFFF:08x})"
                return False

            for path, divisor in self._COUNTERS:
                h_counter = wt.HANDLE()
                rc_add = pdh.PdhAddEnglishCounterW(h_query, path, 0, ctypes.byref(h_counter))
                if rc_add == 0:
                    self._pdh = pdh
                    self._query = h_query
                    self._counter = h_counter
                    self._divisor = divisor
                    self.counter_path = path
                    self.last_error = None
                    logger.info("PDH thermal fallback initialized: %s", path)
                    return True

            pdh.PdhCloseQuery(h_query)
            self.last_error = "No Windows Thermal Zone Information PDH counter exposed."
            return False
        except Exception as exc:
            self.last_error = f"PDH init error: {exc}"
            return False

    def read(self) -> float | None:
        if not self._init():
            return None
        assert self._pdh is not None and self._query is not None and self._counter is not None
        try:
            rc = self._pdh.PdhCollectQueryData(self._query)
            if rc != 0:
                self.last_error = f"PdhCollectQueryData failed (0x{rc & 0xFFFFFFFF:08x})"
                return None

            buf_size = wt.DWORD(0)
            item_count = wt.DWORD(0)
            rc_arr = self._pdh.PdhGetFormattedCounterArrayW(
                self._counter, _PDH_FMT_DOUBLE, ctypes.byref(buf_size), ctypes.byref(item_count), None
            )
            if (rc_arr & 0xFFFFFFFF) != _PDH_MORE_DATA or buf_size.value == 0 or item_count.value == 0:
                self.last_error = f"PDH counter array empty (rc=0x{rc_arr & 0xFFFFFFFF:08x})"
                return None

            buf = ctypes.create_string_buffer(buf_size.value)
            rc_fill = self._pdh.PdhGetFormattedCounterArrayW(
                self._counter, _PDH_FMT_DOUBLE, ctypes.byref(buf_size), ctypes.byref(item_count), buf
            )
            if rc_fill != 0:
                self.last_error = f"PDH array read failed (0x{rc_fill & 0xFFFFFFFF:08x})"
                return None

            items = (_PDH_FMT_COUNTERVALUE_ITEM_W * item_count.value).from_buffer(buf)
            valid_temps: list[float] = []
            for idx in range(item_count.value):
                fmt = items[idx].FmtValue
                if fmt.CStatus != 0:
                    continue
                celsius = (float(fmt.doubleValue) / self._divisor) - 273.15
                if 15.0 <= celsius <= 120.0:
                    valid_temps.append(round(celsius, 1))

            if not valid_temps:
                self.last_error = "PDH thermal zones returned no valid readings."
                return None
            self.last_error = None
            return max(valid_temps)
        except Exception as exc:
            self.last_error = f"PDH read error: {exc}"
            return None

    def close(self) -> None:
        if self._pdh is not None and self._query is not None:
            try:
                self._pdh.PdhCloseQuery(self._query)
            except Exception:
                pass
        self._pdh = None
        self._query = None
        self._counter = None


@dataclass(frozen=True)
class TelemetrySnapshot:
    """Single point-in-time snapshot of system telemetry."""

    timestamp: str
    cpu_percent: float
    cpu_temp_c: float | None
    gpu_temp_c: float | None
    gpu_power_w: float | None
    ram_percent: float
    battery_percent: int | None
    on_ac_power: bool | None

    def to_dict(self) -> dict[str, Any]:
        """Convert snapshot to a JSON-serializable dictionary."""
        return asdict(self)


class SensorCollector:
    """Collects CPU, GPU, RAM, and battery telemetry with minimal overhead.

    CPU temperature priority chain:
    1. LibreHardwareMonitor / OpenHardwareMonitor WMI (if running; probed every 60s when absent).
    2. Direct MS-1585 EC CPU temp register (0x68) when an elevated Direct EC bridge is active.
    3. Windows built-in PDH ACPI thermal zone counter (in-process, zero drivers, non-elevated).
    4. WMI `root\\WMI:MSAcpi_ThermalZoneTemperature` (rare 60s backoff fallback).
    """

    def __init__(self, ec_temp_reader: Callable[[], float | None] | None = None) -> None:
        self._nvml_handle: Any = None
        self._nvml_ready = False
        self._nvml_attempted = False
        self._ec_temp_reader = ec_temp_reader
        self._pdh_reader = _PdhThermalReader()
        self._lhm_source: str | None = None
        self._lhm_next_probe_ts: float = 0.0
        self._acpi_wmi_next_probe_ts: float = 0.0
        self.cpu_temp_source: str | None = None
        self.cpu_temp_error: str | None = None
        # Prime psutil cpu_percent so subsequent non-blocking polls are meaningful.
        psutil.cpu_percent(interval=None)

    def _init_nvml(self) -> None:
        if self._nvml_attempted:
            return
        self._nvml_attempted = True
        if pynvml is None:
            return
        try:
            pynvml.nvmlInit()
            self._nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            self._nvml_ready = True
        except Exception as exc:
            logger.debug("NVML unavailable, will fall back to nvidia-smi: %s", exc)
            self._nvml_ready = False
            self._nvml_handle = None

    def _read_gpu_nvml(self) -> tuple[float | None, float | None] | None:
        if not self._nvml_ready:
            self._init_nvml()
        if not self._nvml_ready or self._nvml_handle is None or pynvml is None:
            return None

        temp_c: float | None = None
        power_w: float | None = None
        try:
            temp_c = float(
                pynvml.nvmlDeviceGetTemperature(
                    self._nvml_handle, pynvml.NVML_TEMPERATURE_GPU
                )
            )
        except Exception as exc:
            logger.debug("NVML GPU temp read failed: %s", exc)

        try:
            power_mw = pynvml.nvmlDeviceGetPowerUsage(self._nvml_handle)
            power_w = round(float(power_mw) / 1000.0, 2)
        except Exception as exc:
            logger.debug("NVML GPU power read failed: %s", exc)

        if temp_c is None and power_w is None:
            return None
        return temp_c, power_w

    def _read_gpu_smi(self) -> tuple[float | None, float | None]:
        try:
            result = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=temperature.gpu,power.draw",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=3.0,
                creationflags=CREATE_NO_WINDOW,
                check=False,
            )
            if result.returncode != 0 or not result.stdout.strip():
                return None, None

            first_line = result.stdout.strip().splitlines()[0]
            parts = [item.strip() for item in first_line.split(",")]
            temp_c = self._safe_float(parts[0]) if len(parts) >= 1 else None
            power_w = self._safe_float(parts[1]) if len(parts) >= 2 else None
            return temp_c, power_w
        except (subprocess.SubprocessError, OSError) as exc:
            logger.debug("nvidia-smi fallback unavailable: %s", exc)
            return None, None

    def _read_gpu(self) -> tuple[float | None, float | None]:
        nvml_reading = self._read_gpu_nvml()
        if nvml_reading is not None:
            return nvml_reading
        return self._read_gpu_smi()

    def _read_cpu_temp(self) -> float | None:
        now = time.monotonic()

        # 1. LibreHardwareMonitor / OpenHardwareMonitor WMI (highest accuracy if running)
        if self._lhm_source is not None:
            temp = self._query_lhm_temp(self._lhm_source)
            if temp is not None:
                self.cpu_temp_source = self._lhm_source.split("\\")[-1]
                self.cpu_temp_error = None
                return temp
            self._lhm_source = None
            self._lhm_next_probe_ts = now + 60.0
        elif now >= self._lhm_next_probe_ts:
            for namespace in ("root\\LibreHardwareMonitor", "root\\OpenHardwareMonitor"):
                temp = self._query_lhm_temp(namespace)
                if temp is not None:
                    self._lhm_source = namespace
                    self.cpu_temp_source = namespace.split("\\")[-1]
                    self.cpu_temp_error = None
                    return temp
            self._lhm_next_probe_ts = now + 60.0

        # 2. Direct MS-1585 EC CPU temp register (0x68) when Direct EC bridge is active
        if self._ec_temp_reader is not None:
            try:
                ec_temp = self._ec_temp_reader()
                if ec_temp is not None and 15.0 <= ec_temp <= 115.0:
                    self.cpu_temp_source = "EC 0x68"
                    self.cpu_temp_error = None
                    return round(float(ec_temp), 1)
            except Exception as exc:
                logger.debug("EC CPU temp reader error: %s", exc)

        # 3. Windows PDH ACPI Thermal Zone Information (zero drivers, in-process, <0.2ms)
        pdh_temp = self._pdh_reader.read()
        if pdh_temp is not None:
            self.cpu_temp_source = "ACPI ThermalZone (PDH)"
            self.cpu_temp_error = None
            return pdh_temp

        # 4. Elevated WMI MSAcpi_ThermalZoneTemperature fallback (rare 60s probe)
        if now >= self._acpi_wmi_next_probe_ts:
            acpi_temp = self._query_msacpi_temp()
            if acpi_temp is not None:
                self.cpu_temp_source = "MSAcpi_ThermalZone"
                self.cpu_temp_error = None
                return acpi_temp
            self._acpi_wmi_next_probe_ts = now + 60.0

        self.cpu_temp_source = None
        self.cpu_temp_error = self._pdh_reader.last_error or "No CPU temperature provider active."
        return None

    def get_diagnostics(self) -> dict[str, Any]:
        """Return active CPU temp source or exact fallback error."""
        return {
            "cpu_temp_source": self.cpu_temp_source,
            "cpu_temp_error": self.cpu_temp_error,
            "pdh_counter": self._pdh_reader.counter_path,
        }

    @staticmethod
    def _query_lhm_temp(namespace: str) -> float | None:
        script = (
            f"Get-CimInstance -Namespace '{namespace}' -ClassName Sensor "
            "-Filter \"SensorType='Temperature'\" -ErrorAction SilentlyContinue | "
            "Where-Object { $_.Name -match 'CPU Package|CPU Total|Core \\(Tctl' } | "
            "Select-Object -First 1 -ExpandProperty Value"
        )
        try:
            result = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    script,
                ],
                capture_output=True,
                text=True,
                timeout=2.5,
                creationflags=CREATE_NO_WINDOW,
                check=False,
            )
            if result.returncode != 0 or not result.stdout.strip():
                return None
            return SensorCollector._safe_float(result.stdout.strip().splitlines()[0])
        except (subprocess.SubprocessError, OSError):
            return None

    @staticmethod
    def _query_msacpi_temp() -> float | None:
        script = (
            "Get-CimInstance -Namespace root\\WMI -ClassName MSAcpi_ThermalZoneTemperature "
            "-ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty CurrentTemperature"
        )
        try:
            result = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    script,
                ],
                capture_output=True,
                text=True,
                timeout=2.5,
                creationflags=CREATE_NO_WINDOW,
                check=False,
            )
            if result.returncode != 0 or not result.stdout.strip():
                return None
            raw_dk = float(result.stdout.strip().splitlines()[0])
            celsius = (raw_dk / 10.0) - 273.15
            return round(celsius, 1) if 15.0 <= celsius <= 120.0 else None
        except (subprocess.SubprocessError, OSError, ValueError):
            return None

    @staticmethod
    def _safe_float(raw: str) -> float | None:
        try:
            return round(float(raw), 1)
        except ValueError:
            return None

    def collect(self, cpu_sample_interval: float | None = None) -> TelemetrySnapshot:
        """Collect a single telemetry snapshot without flashing console windows."""
        timestamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        cpu_percent = round(float(psutil.cpu_percent(interval=cpu_sample_interval)), 1)
        cpu_temp_c = self._read_cpu_temp()
        gpu_temp_c, gpu_power_w = self._read_gpu()
        ram_percent = round(float(psutil.virtual_memory().percent), 1)

        battery = psutil.sensors_battery()
        battery_percent = int(round(battery.percent)) if battery is not None else None
        on_ac_power = (
            bool(battery.power_plugged)
            if (battery is not None and battery.power_plugged is not None)
            else None
        )

        return TelemetrySnapshot(
            timestamp=timestamp,
            cpu_percent=cpu_percent,
            cpu_temp_c=cpu_temp_c,
            gpu_temp_c=gpu_temp_c,
            gpu_power_w=gpu_power_w,
            ram_percent=ram_percent,
            battery_percent=battery_percent,
            on_ac_power=on_ac_power,
        )

    def close(self) -> None:
        """Release PDH and NVML handles cleanly."""
        self._pdh_reader.close()
        if self._nvml_ready and pynvml is not None:
            try:
                pynvml.nvmlShutdown()
            except Exception:
                pass
        self._nvml_ready = False
        self._nvml_handle = None
