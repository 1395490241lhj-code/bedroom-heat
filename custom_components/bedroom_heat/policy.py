"""Heating decisions in local time. Temperatures are degrees Celsius."""
from dataclasses import dataclass
from datetime import datetime
from math import ceil, isfinite

AWAY = 21.5  # Away setback.
TARGET = 24.0
COMFORT = 23.0  # Upper comfort boundary for the bedroom.
ARRIVAL_COLD = 22.5  # A bedroom below this at the expected arrival asks for more lead next time.
PREHEAT_CAP = 25.5  # Highest return-preheat setpoint. Matches the night control maximum.
PREHEAT_ROOM = 23.0  # A bedroom this warm needs no more than TARGET.
MAX_TRIP_SECONDS = 36 * 3600
LEARNING_BANDS = ("30", "60", "75")


def setpoint(value):
    return value if type(value) in (int, float) and isfinite(value) else None


def complete_range(attrs):
    low = setpoint(attrs.get("target_temp_low"))
    high = setpoint(attrs.get("target_temp_high"))
    return not attrs.get("restored") and low is not None and high is not None and low <= high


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


def preheat_target(room, wall, high):
    """Setpoint for the return preheat, in °C.

    The thermostat starts heating only about a degree below its setpoint, so TARGET starts
    nothing while the wall reads 23.5 or more. A bedroom below PREHEAT_ROOM then gets the
    lowest setpoint that heats, up to PREHEAT_CAP and the thermostat's upper bound.
    """
    if (setpoint(room) is None or room >= PREHEAT_ROOM or setpoint(wall) is None
            or not 5 <= wall <= 40 or setpoint(high) is None):
        return TARGET
    return max(TARGET, min(ceil((wall + 1) * 2) / 2, int(min(PREHEAT_CAP, high) * 2) / 2))


def arrival(left: datetime, override: datetime | None) -> float | None:
    """A dated override belongs to this departure; weekdays default to same-day 17:30 local time."""
    if override and 0 < override.timestamp() - left.timestamp() <= MAX_TRIP_SECONDS:
        return override.timestamp()
    regular = left.replace(hour=17, minute=30, second=0, microsecond=0)
    if left.weekday() < 5 and regular > left:
        return regular.timestamp()
    return None


def learning_band(room: float | None) -> str | None:
    """Base lead before trend or correction. Capture once when heating starts."""
    if room is None or not isfinite(room) or room >= TARGET:
        return None
    if room <= 22:
        return "75"
    if room <= 23:
        return "60"
    return "30"


def validate_band_corrections(stored, legacy=0) -> dict[str, int]:
    """Load independent integer offsets, seeding missing/invalid bands from legacy."""
    def valid(value):
        return type(value) is int and -10 <= value <= 20

    fallback = legacy if valid(legacy) else 0
    values = stored if isinstance(stored, dict) else {}
    return {key: values[key] if valid(values.get(key)) else fallback for key in LEARNING_BANDS}


def lead_minutes(room: float | None, trend: float | None, correction: int | dict[str, int]) -> int:
    """Accept a validated band map or a legacy scalar correction in minutes."""
    band = learning_band(room)
    if band is None:
        if room is not None and room >= TARGET:
            return 15 if trend is not None and trend <= -0.4 else 0
        return 60
    base = int(band)
    if isinstance(correction, dict):
        correction = correction[band]
    if trend is not None and trend <= -0.4:
        base += 10
    return max(15, min(90, base + correction))


def learn_correction(trip: Trip, room: float, correction: int) -> int:
    if trip.mixed:
        return correction
    if room < ARRIVAL_COLD:
        return min(20, correction + 5)
    if room >= COMFORT and trip.reached and trip.reached <= trip.due - 15 * 60:
        return max(-10, correction - 5)
    return correction


def learn_band_corrections(trip: Trip, room: float, corrections: dict[str, int]) -> dict[str, int]:
    """Apply an eligible arrival outcome only to the recorded start band."""
    if not trip.learn or trip.band not in LEARNING_BANDS:
        return corrections
    return {**corrections, trip.band: learn_correction(trip, room, corrections[trip.band])}
