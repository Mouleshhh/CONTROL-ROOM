"""Windows 11 native toast notifications via winotify."""

from __future__ import annotations

import logging
from typing import Literal

logger = logging.getLogger(__name__)

APP_ID = "CONTROL ROOM"

try:
    from winotify import Notification, audio  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional runtime fallback
    Notification = None
    audio = None


def send_thermal_notification(
    sensor: str,
    level: Literal["warn", "crit"],
    temp_c: float,
    threshold_c: float,
    *,
    is_test: bool = False,
) -> bool:
    """Display a native Windows 11 toast notification for a thermal event."""
    sensor_label = sensor.upper()
    if level == "crit":
        title = f"{APP_ID} — Critical Alert"
        action = "Close heavy tasks or enable Cooler Boost / lift rear vents."
    else:
        title = f"{APP_ID} — Thermal Warning"
        action = "Ensure airflow is clear and consider easing sustained load."

    prefix = "[TEST] " if is_test else ""
    msg = (
        f"{prefix}{sensor_label} reached {temp_c:.1f}°C "
        f"(threshold {threshold_c:.1f}°C). {action}"
    )

    if Notification is None or audio is None:
        logger.warning("winotify unavailable; notification fallback: %s | %s", title, msg)
        return False

    try:
        toast = Notification(app_id=APP_ID, title=title, msg=msg, duration="short")
        toast.set_audio(audio.Default, loop=False)
        toast.show()
        return True
    except Exception as exc:
        logger.warning("Windows toast notification failed (%s): %s | %s", exc, title, msg)
        return False
