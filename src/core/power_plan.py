"""Safe wrapper around Windows powercfg for power plans and performance presets."""

from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass

logger = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_PLAN_LINE_RE = re.compile(
    r"Power Scheme GUID:\s*([0-9a-fA-F-]{36})\s*\(([^)]+)\)\s*(\*)?"
)
_GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_AC_IDX_RE = re.compile(r"Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)")

SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"
PROCTHROTTLEMAX = "bc5038f7-23e0-4960-96da-33abaf5935ec"
PERFBOOSTMODE = "be337238-0d82-4146-a960-4f3749d470c7"


@dataclass(frozen=True)
class PowerPlan:
    """Represents a Windows power scheme."""

    guid: str
    name: str
    active: bool


@dataclass(frozen=True)
class PerformancePreset:
    """Windows processor policy values for a one-click performance mode."""

    key: str
    label: str
    max_cpu_ac: int
    max_cpu_dc: int
    boost_ac: int
    boost_dc: int
    description: str


PERFORMANCE_PRESETS: dict[str, PerformancePreset] = {
    "silent": PerformancePreset(
        key="silent",
        label="Silent",
        max_cpu_ac=80,
        max_cpu_dc=65,
        boost_ac=0,  # Disabled
        boost_dc=0,  # Disabled
        description="CPU max 80%/65%, Boost OFF",
    ),
    "balanced": PerformancePreset(
        key="balanced",
        label="Balanced",
        max_cpu_ac=100,
        max_cpu_dc=100,
        boost_ac=3,  # Efficient Enabled
        boost_dc=3,  # Efficient Enabled
        description="CPU max 100%, Efficient Boost",
    ),
    "performance": PerformancePreset(
        key="performance",
        label="Performance",
        max_cpu_ac=100,
        max_cpu_dc=100,
        boost_ac=2,  # Aggressive
        boost_dc=1,  # Enabled
        description="CPU max 100%, Aggressive Boost",
    ),
}


def _run_powercfg(*args: str, timeout_sec: float = 5.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["powercfg", *args],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        logger.warning("powercfg %s failed: %s", " ".join(args), exc)
        return None


def get_active_scheme_guid() -> str | None:
    """Return the GUID of the currently active Windows power scheme, or None."""
    result = _run_powercfg("/getactivescheme")
    if result is None or result.returncode != 0:
        return None
    match = _PLAN_LINE_RE.search(result.stdout)
    return match.group(1).lower() if match else None


def list_plans() -> list[PowerPlan]:
    """List available Windows power plans via `powercfg /list`."""
    result = _run_powercfg("/list")
    if result is None or result.returncode != 0:
        if result is not None:
            logger.warning("powercfg /list returned %s: %s", result.returncode, result.stderr.strip())
        return []

    plans: list[PowerPlan] = []
    for line in result.stdout.splitlines():
        match = _PLAN_LINE_RE.search(line)
        if match:
            guid = match.group(1).lower()
            name = match.group(2).strip()
            active = bool(match.group(3))
            plans.append(PowerPlan(guid=guid, name=name, active=active))
    return plans


def set_plan(guid: str) -> bool:
    """Activate a Windows power plan by GUID using `powercfg /setactive`."""
    normalized = guid.strip().lower()
    if not _GUID_RE.match(normalized):
        logger.error("Invalid power plan GUID rejected: %r", guid)
        return False

    result = _run_powercfg("/setactive", normalized)
    if result is None:
        return False
    if result.returncode != 0:
        logger.warning("powercfg /setactive %s failed: %s", normalized, result.stderr.strip())
        return False
    logger.info("Switched active Windows power plan to %s", normalized)
    return True


def apply_preset(preset_key: str) -> tuple[bool, str]:
    """Apply Silent, Balanced, or Performance tuning to the active Windows scheme."""
    key = preset_key.strip().lower()
    preset = PERFORMANCE_PRESETS.get(key)
    if preset is None:
        return False, f"Unknown preset: {preset_key}"

    commands = [
        ("/setacvalueindex", "SCHEME_CURRENT", SUB_PROCESSOR, PROCTHROTTLEMAX, str(preset.max_cpu_ac)),
        ("/setdcvalueindex", "SCHEME_CURRENT", SUB_PROCESSOR, PROCTHROTTLEMAX, str(preset.max_cpu_dc)),
        ("/setacvalueindex", "SCHEME_CURRENT", SUB_PROCESSOR, PERFBOOSTMODE, str(preset.boost_ac)),
        ("/setdcvalueindex", "SCHEME_CURRENT", SUB_PROCESSOR, PERFBOOSTMODE, str(preset.boost_dc)),
        ("/setactive", "SCHEME_CURRENT"),
    ]

    for cmd in commands:
        res = _run_powercfg(*cmd)
        if res is None or res.returncode != 0:
            err = res.stderr.strip() if res else "subprocess error"
            logger.warning("Preset '%s' failed on %s: %s", key, " ".join(cmd), err)
            return False, f"powercfg failed ({err or 'error'})"

    logger.info("Applied Windows power preset '%s' (%s).", preset.label, preset.description)
    return True, f"{preset.label} preset active ({preset.description})"


def _query_ac_index(setting_guid: str) -> int | None:
    res = _run_powercfg("/qh", "SCHEME_CURRENT", SUB_PROCESSOR, setting_guid)
    if res is None or res.returncode != 0:
        return None
    match = _AC_IDX_RE.search(res.stdout)
    return int(match.group(1), 16) if match else None


def get_active_preset_estimate() -> str:
    """Infer the active preset (silent/balanced/performance) from current AC processor policy."""
    max_cpu = _query_ac_index(PROCTHROTTLEMAX)
    boost = _query_ac_index(PERFBOOSTMODE)

    if max_cpu is not None and max_cpu <= 85:
        return "silent"
    if boost == 0:
        return "silent"
    if boost in (2, 4, 5, 6):
        return "performance"
    return "balanced"
