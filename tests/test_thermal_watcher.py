"""Deterministic unit tests for ThermalWatcher hysteresis, cooldown, and snooze."""

from src.core.thermal_watcher import ThermalWatcher


def _make_watcher() -> ThermalWatcher:
    return ThermalWatcher(
        cpu_warn_c=88.0,
        cpu_crit_c=95.0,
        gpu_warn_c=83.0,
        gpu_crit_c=88.0,
        reset_delta_c=6.0,
        hold_seconds=6.0,
        cooldown_seconds=120.0,
    )


def test_brief_spike_shorter_than_hold_does_not_alert() -> None:
    watcher = _make_watcher()

    assert watcher.evaluate(cpu_temp_c=90.0, gpu_temp_c=60.0, now=0.0) == []
    assert watcher.evaluate(cpu_temp_c=91.0, gpu_temp_c=60.0, now=5.5) == []
    # Drops back below warn before hold_seconds (6.0s) completes.
    assert watcher.evaluate(cpu_temp_c=85.0, gpu_temp_c=60.0, now=6.0) == []
    assert watcher.evaluate(cpu_temp_c=90.0, gpu_temp_c=60.0, now=7.0) == []
    assert watcher.current_level() == "normal"


def test_sustained_heat_alerts_once_and_respects_cooldown() -> None:
    watcher = _make_watcher()

    assert watcher.evaluate(cpu_temp_c=90.0, gpu_temp_c=50.0, now=0.0) == []
    events = watcher.evaluate(cpu_temp_c=90.0, gpu_temp_c=50.0, now=6.0)
    assert len(events) == 1
    assert events[0].sensor == "cpu"
    assert events[0].level == "warn"
    assert watcher.current_level() == "warn"

    # Still within cooldown_seconds (120s)
    assert watcher.evaluate(cpu_temp_c=91.0, gpu_temp_c=50.0, now=60.0) == []
    assert watcher.evaluate(cpu_temp_c=91.0, gpu_temp_c=50.0, now=125.9) == []

    # After cooldown expires, repeat warning triggers.
    repeat = watcher.evaluate(cpu_temp_c=91.0, gpu_temp_c=50.0, now=126.0)
    assert len(repeat) == 1
    assert repeat[0].sensor == "cpu"
    assert repeat[0].level == "warn"


def test_escalation_from_warn_to_crit_triggers_immediately_once_held() -> None:
    watcher = _make_watcher()

    watcher.evaluate(cpu_temp_c=None, gpu_temp_c=84.0, now=0.0)
    warn_events = watcher.evaluate(cpu_temp_c=None, gpu_temp_c=84.0, now=6.0)
    assert len(warn_events) == 1
    assert warn_events[0].sensor == "gpu"
    assert warn_events[0].level == "warn"

    # Escalate to crit within the 120s warn cooldown.
    assert watcher.evaluate(cpu_temp_c=None, gpu_temp_c=89.0, now=10.0) == []
    assert watcher.evaluate(cpu_temp_c=None, gpu_temp_c=90.0, now=15.9) == []

    crit_events = watcher.evaluate(cpu_temp_c=None, gpu_temp_c=90.0, now=16.0)
    assert len(crit_events) == 1
    assert crit_events[0].sensor == "gpu"
    assert crit_events[0].level == "crit"
    assert watcher.current_level() == "crit"


def test_cooling_below_warn_minus_reset_delta_resets_state() -> None:
    watcher = _make_watcher()

    watcher.evaluate(cpu_temp_c=89.0, gpu_temp_c=50.0, now=0.0)
    assert len(watcher.evaluate(cpu_temp_c=89.0, gpu_temp_c=50.0, now=6.0)) == 1
    assert watcher.current_level() == "warn"

    # Inside hysteresis deadband (88 - 6 = 82.0): remains armed.
    assert watcher.evaluate(cpu_temp_c=83.0, gpu_temp_c=50.0, now=10.0) == []
    assert watcher.current_level() == "warn"

    # Drops strictly below 82.0°C: state resets and re-arms.
    assert watcher.evaluate(cpu_temp_c=81.9, gpu_temp_c=50.0, now=12.0) == []
    assert watcher.current_level() == "normal"

    # Heating back up triggers a fresh warning after hold_seconds.
    assert watcher.evaluate(cpu_temp_c=89.0, gpu_temp_c=50.0, now=15.0) == []
    rearmed_events = watcher.evaluate(cpu_temp_c=89.0, gpu_temp_c=50.0, now=21.0)
    assert len(rearmed_events) == 1
    assert rearmed_events[0].level == "warn"


def test_snooze_suppresses_notifications_until_expired() -> None:
    watcher = _make_watcher()
    watcher.snooze_for(15, now=0.0)
    assert watcher.is_snoozed(now=0.0) is True
    assert watcher.is_snoozed(now=899.9) is True

    # Sustained critical heat while snoozed produces no events.
    assert watcher.evaluate(cpu_temp_c=97.0, gpu_temp_c=90.0, now=0.0) == []
    assert watcher.evaluate(cpu_temp_c=97.0, gpu_temp_c=90.0, now=10.0) == []
    assert watcher.evaluate(cpu_temp_c=97.0, gpu_temp_c=90.0, now=899.0) == []

    # At expiry (900s = 15 min), snooze ends and alerts fire immediately.
    assert watcher.is_snoozed(now=900.0) is False
    events = watcher.evaluate(cpu_temp_c=97.0, gpu_temp_c=90.0, now=900.0)
    assert {(e.sensor, e.level) for e in events} == {("cpu", "crit"), ("gpu", "crit")}
