"""Heating decisions in local time. Temperatures are degrees Celsius."""
from dataclasses import dataclass
from datetime import datetime
from math import ceil, isfinite

from .preferences import DEFAULTS, local_time

AWAY = DEFAULTS.away
TARGET = DEFAULTS.home
PREHEAT_CAP = 25.5  # Highest return-preheat setpoint. Matches the night control maximum.
MAX_TRIP_SECONDS = 36 * 3600
LEARNING_BANDS = ("30", "60", "75")


def setpoint(value):
    if type(value) is int and value.bit_length() > 1023:
        return None
    return value if type(value) in (int, float) and isfinite(value) else None


def complete_range(attrs):
    low = setpoint(attrs.get("target_temp_low"))
    high = setpoint(attrs.get("target_temp_high"))
    return not attrs.get("restored") and low is not None and high is not None and low <= high


def supports_targets(attrs, *targets):
    """Respect limits reported by the controller, including a changed step after setup."""
    low, high, step = (attrs.get(key) for key in ("min_temp", "max_temp", "target_temp_step"))
    if any(v is not None and setpoint(v) is None for v in (low, high, step)):
        return False
    for target in targets:
        if (setpoint(target) is None or (low is not None and target < low)
                or (high is not None and target > high)):
            return False
        if step is not None:
            if step <= 0:
                return False
            ticks = (target - (low or 0)) / step
            if not isfinite(ticks) or abs(ticks - round(ticks)) > 1e-6:
                return False
    return True


@dataclass
class Trip:
    left: float
    requested: float = 0
    due: float = 0
    attempts: int = 0
    acknowledged: bool = False
    learn: bool = False
    reached: float = 0
    ai_asked: bool = False
    band: str | None = None
    mixed: bool = False
    target: float = TARGET  # The preheat setpoint of this trip. See preheat_target.


def preheat_target(room, wall, high, prefs=DEFAULTS):
    """Setpoint for the return preheat, in °C.

    With a cold bedroom, use the lowest reachable heating value above the normal target.
    The per-installation ceiling is applied by the controller.
    """
    if (setpoint(room) is None or room >= prefs.comfort or setpoint(wall) is None
            or not 5 <= wall <= 40 or setpoint(high) is None):
        return prefs.home
    return max(prefs.home, min(ceil((wall + 1) * 2) / 2, int(min(PREHEAT_CAP, high) * 2) / 2))


def arrival(left: datetime, override: datetime | None, prefs=DEFAULTS) -> float | None:
    """A valid dated override wins, otherwise use only the departure day in local time."""
    if override and 0 < override.timestamp() - left.timestamp() <= MAX_TRIP_SECONDS:
        return override.timestamp()
    scheduled = prefs.returns[left.weekday()]
    if scheduled is None:
        return None
    regular = local_time(left.date(), scheduled, left.tzinfo)
    return regular.timestamp() if regular.timestamp() > left.timestamp() else None


def learning_band(room: float | None, prefs=DEFAULTS) -> str | None:
    """Base lead before trend or correction. Capture once when heating starts."""
    if room is None or not isfinite(room) or room >= prefs.home:
        return None
    if room <= prefs.home - 2:
        return "75"
    if room <= prefs.comfort:
        return "60"
    return "30"


def validate_band_corrections(stored, legacy=0) -> dict[str, int]:
    """Load independent integer offsets, seeding missing/invalid bands from legacy."""
    def valid(value):
        return type(value) is int and -10 <= value <= 20

    fallback = legacy if valid(legacy) else 0
    values = stored if isinstance(stored, dict) else {}
    return {key: values[key] if valid(values.get(key)) else fallback for key in LEARNING_BANDS}


def lead_minutes(room: float | None, trend: float | None, correction: int | dict[str, int], prefs=DEFAULTS) -> int:
    """Accept a validated band map or a legacy scalar correction in minutes."""
    band = learning_band(room, prefs)
    if band is None:
        if room is not None and room >= prefs.home:
            return 15 if trend is not None and trend <= -0.4 else 0
        return 60
    base = int(band)
    if isinstance(correction, dict):
        correction = correction[band]
    if trend is not None and trend <= -0.4:
        base += 10
    return max(15, min(90, base + correction))


def learn_correction(trip: Trip, room: float, correction: int, prefs=DEFAULTS) -> int:
    if trip.mixed:
        return correction
    if room < prefs.home - 1.5:
        return min(20, correction + 5)
    if room >= prefs.comfort and trip.reached and trip.reached <= trip.due - 15 * 60:
        return max(-10, correction - 5)
    return correction


def learn_band_corrections(trip: Trip, room: float, corrections: dict[str, int], prefs=DEFAULTS) -> dict[str, int]:
    """Apply an eligible arrival outcome only to the recorded start band."""
    if not trip.learn or trip.band not in LEARNING_BANDS:
        return corrections
    return {**corrections, trip.band: learn_correction(trip, room, corrections[trip.band], prefs)}
