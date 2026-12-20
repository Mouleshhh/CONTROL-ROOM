"""Minimal CSV logger with automatic size rotation to keep disk usage tiny."""

from __future__ import annotations

import csv
import logging
from pathlib import Path

from src.telemetry.sensors import TelemetrySnapshot

logger = logging.getLogger(__name__)

CSV_FIELDS = (
    "timestamp",
    "cpu_percent",
    "cpu_temp_c",
    "gpu_temp_c",
    "gpu_power_w",
    "ram_percent",
    "battery_percent",
    "on_ac_power",
)

DEFAULT_MAX_BYTES = 2 * 1024 * 1024  # 2 MB cap


class TelemetryCSVLogger:
    """Appends TelemetrySnapshot records to a local CSV file with single-backup rotation."""

    def __init__(
        self,
        csv_path: Path,
        enabled: bool = True,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        self.csv_path = csv_path
        self.enabled = enabled
        self.max_bytes = max(1024, int(max_bytes))

    def _rotate_if_needed(self) -> None:
        if not self.csv_path.exists():
            return
        if self.csv_path.stat().st_size < self.max_bytes:
            return
        backup = self.csv_path.with_suffix(".1.csv")
        try:
            if backup.exists():
                backup.unlink()
            self.csv_path.replace(backup)
            logger.info("Rotated telemetry CSV to %s (size cap %d bytes).", backup.name, self.max_bytes)
        except OSError as exc:
            logger.debug("CSV rotation skipped: %s", exc)

    def write(self, snapshot: TelemetrySnapshot) -> None:
        """Write one telemetry row, rotating if capped and creating the header if needed."""
        if not self.enabled:
            return

        try:
            self.csv_path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed()
            write_header = not self.csv_path.exists() or self.csv_path.stat().st_size == 0
            with self.csv_path.open("a", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
                if write_header:
                    writer.writeheader()
                writer.writerow(snapshot.to_dict())
        except OSError as exc:
            logger.warning("Failed to append telemetry CSV row: %s", exc)
