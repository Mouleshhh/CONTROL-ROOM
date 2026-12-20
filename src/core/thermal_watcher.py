"""Thermal watcher with hold-time, hysteresis re-arm, cooldown, and snooze."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Literal

AlertLevel = Literal["normal", "warn", "crit"]
SensorName = Literal["cpu", "gpu"]


@dataclass(frozen=True)
class ThermalAlertEvent:
    """Represents a validated thermal notification trigger."""

    sensor: SensorName
    level: Literal["warn", "crit"]
    temp_c: float
    threshold_c: float
    timestamp: float


@dataclass
class _SensorState:
    active_level: AlertLevel = "normal"
    warn_since: float | None = None
    crit_since: float | None = None
    last_alert_time: float | None = None

    def reset(self) -> None:
        self.active_level = "normal"
        self.warn_since = None
        self.crit_since = None
        self.last_alert_time = None


class ThermalWatcher:
    """Tracks CPU and GPU temperatures and emits anti-spam thermal alert events."""

    def __init__(
        self,
        cpu_warn_c: float = 88.0,
        cpu_crit_c: float = 95.0,
        gpu_warn_c: float = 83.0,
        gpu_crit_c: float = 88.0,
        reset_delta_c: float = 6.0,
        hold_seconds: float = 6.0,
        cooldown_seconds: float = 120.0,
    ) -> None:
        self.thresholds: dict[SensorName, tuple[float, float]] = {
            "cpu": (cpu_warn_c, cpu_crit_c),
            "gpu": (gpu_warn_c, gpu_crit_c),
        }
        self.reset_delta_c = reset_delta_c
        self.hold_seconds = hold_seconds
        self.cooldown_seconds = cooldown_seconds
        self._states: dict[SensorName, _SensorState] = {
            "cpu": _SensorState(),
            "gpu": _SensorState(),
        }
        self._snooze_until: float | None = None

    def snooze_for(self, minutes: int, now: float | None = None) -> None:
        """Suppress outgoing notifications for the specified number of minutes."""
        current = time.monotonic() if now is None else now
        if minutes <= 0:
            self._snooze_until = None
            return
        self._snooze_until = current + (minutes * 60.0)

    def clear_snooze(self) -> None:
        """Immediately resume thermal alert notifications."""
        self._snooze_until = None

    def is_snoozed(self, now: float | None = None) -> bool:
        """Return True while thermal notifications are snoozed."""
        if self._snooze_until is None:
            return False
        current = time.monotonic() if now is None else now
        if current >= self._snooze_until:
            self._snooze_until = None
            return False
        return True

    def current_level(self) -> AlertLevel:
        """Return the highest active alert level across CPU and GPU."""
        levels = (self._states["cpu"].active_level, self._states["gpu"].active_level)
        if "crit" in levels:
            return "crit"
        if "warn" in levels:
            return "warn"
        return "normal"

    def evaluate(
        self,
        cpu_temp_c: float | None,
        gpu_temp_c: float | None,
        now: float | None = None,
    ) -> list[ThermalAlertEvent]:
        """Evaluate current CPU/GPU temperatures and return any triggered alerts."""
        current = time.monotonic() if now is None else now
        snoozed = self.is_snoozed(now=current)
        events: list[ThermalAlertEvent] = []

        for sensor, temp_c in (("cpu", cpu_temp_c), ("gpu", gpu_temp_c)):
            event = self._evaluate_sensor(sensor, temp_c, current, snoozed)
            if event is not None:
                events.append(event)
        return events

    def _evaluate_sensor(
        self,
        sensor: SensorName,
        temp_c: float | None,
        now: float,
        snoozed: bool,
    ) -> ThermalAlertEvent | None:
        state = self._states[sensor]
        warn_c, crit_c = self.thresholds[sensor]

        if temp_c is None:
            state.warn_since = None
            state.crit_since = None
            return None

        # Hysteresis re-arm only after dropping strictly below warn - reset_delta.
        if temp_c < (warn_c - self.reset_delta_c):
            state.reset()
            return None

        # Critical zone
        if temp_c >= crit_c:
            if state.crit_since is None:
                state.crit_since = now
            if state.warn_since is None:
                state.warn_since = now

            if (now - state.crit_since) >= self.hold_seconds:
                escalating = state.active_level != "crit"
                cooldown_ok = (
                    state.last_alert_time is None
                    or (now - state.last_alert_time) >= self.cooldown_seconds
                )
                if (escalating or cooldown_ok) and not snoozed:
                    state.active_level = "crit"
                    state.last_alert_time = now
                    return ThermalAlertEvent(
                        sensor=sensor,
                        level="crit",
                        temp_c=temp_c,
                        threshold_c=crit_c,
                        timestamp=now,
                    )
            return None

        # Warning zone (warn_c <= temp_c < crit_c)
        if temp_c >= warn_c:
            state.crit_since = None
            if state.warn_since is None:
                state.warn_since = now

            if (now - state.warn_since) >= self.hold_seconds:
                if state.active_level == "normal":
                    if not snoozed:
                        state.active_level = "warn"
                        state.last_alert_time = now
                        return ThermalAlertEvent(
                            sensor=sensor,
                            level="warn",
                            temp_c=temp_c,
                            threshold_c=warn_c,
                            timestamp=now,
                        )
                else:
                    cooldown_ok = (
                        state.last_alert_time is None
                        or (now - state.last_alert_time) >= self.cooldown_seconds
                    )
                    if cooldown_ok and not snoozed:
                        state.active_level = "warn"
                        state.last_alert_time = now
                        return ThermalAlertEvent(
                            sensor=sensor,
                            level="warn",
                            temp_c=temp_c,
                            threshold_c=warn_c,
                            timestamp=now,
                        )
            return None

        # Hysteresis deadband: warn_c - reset_delta_c <= temp_c < warn_c
        state.warn_since = None
        state.crit_since = None
        return None
