"""Lightweight hardware telemetry sensor reader (read-only, no kernel drivers)."""

from __future__ import annotations

import logging
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

import psutil

logger = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

try:
    import pynvml  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional runtime dependency
    pynvml = None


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
    """Collects CPU, GPU, RAM, and battery telemetry with minimal overhead."""

    def __init__(self) -> None:
        self._nvml_handle: Any = None
        self._nvml_ready = False
        self._nvml_attempted = False
        self._cpu_temp_source: str | None = None
        self._cpu_temp_next_probe_ts: float = 0.0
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
        """Read CPU temp from LibreHardwareMonitor/OpenHardwareMonitor WMI if present.

        Returns None cleanly when no safe user-mode thermal provider is active.
        """
        now = time.monotonic()
        if self._cpu_temp_source is None and now < self._cpu_temp_next_probe_ts:
            return None

        if self._cpu_temp_source is None:
            # Probe rarely (every 60s) to avoid spawning PowerShell on every poll cycle.
            for namespace in ("root\\LibreHardwareMonitor", "root\\OpenHardwareMonitor"):
                temp = self._query_lhm_temp(namespace)
                if temp is not None:
                    self._cpu_temp_source = namespace
                    return temp
            self._cpu_temp_next_probe_ts = now + 60.0
            return None

        temp = self._query_lhm_temp(self._cpu_temp_source)
        if temp is None:
            self._cpu_temp_source = None
            self._cpu_temp_next_probe_ts = now + 60.0
        return temp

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
        on_ac_power = bool(battery.power_plugged) if (battery is not None and battery.power_plugged is not None) else None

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
        """Release NVML handle if initialized."""
        if self._nvml_ready and pynvml is not None:
            try:
                pynvml.nvmlShutdown()
            except Exception:
                pass
        self._nvml_ready = False
        self._nvml_handle = None
