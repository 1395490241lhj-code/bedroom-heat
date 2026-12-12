"""Pure cold-weather humidity cap. Temperatures are degrees Celsius, humidity is % RH."""
from dataclasses import dataclass
from math import exp, floor, inf


WINDOW_TYPES = ("老式双层", "Low-E")  # The first one is the default.
U_VALUES = {"老式双层": 2.8, "Low-E": 1.6}  # W/(m²·K), centre of glass
INSIDE = 22.0  # Assumed room temperature for the glass estimate.
SURFACE_RESISTANCE = 0.125  # m²·K/W, inside surface
MARGIN = 5  # % RH kept below the dew limit
CORRECTION = (-20, 5)  # Owner correction bounds.
STEP = 5  # The cap moves in 5 % steps.
COMFORT_FLOOR = 45  # Cap used when weather has never been usable, and the most a stale cap may give.
FRESH_S = 7200  # A weather report older than this is not used.
KEEP_S = 43200  # How long the last good cap is kept without fresh weather.


def _number(value):
    return type(value) in (int, float) and -inf < value < inf


def _vapour(t):
    # Magnus formula, hPa over water.
    return 6.112 * exp(17.62 * t / (243.12 + t))


def dew_limit(outside_c, window):
    """Room humidity at which the centre of the glass reaches its dew point."""
    u = U_VALUES.get(window, U_VALUES[WINDOW_TYPES[0]])
    glass = INSIDE - u * SURFACE_RESISTANCE * (INSIDE - outside_c)
    return 100 * _vapour(glass) / _vapour(INSIDE)


def correction(value):
    """A stored owner correction, or 0 when it is not a whole number in range."""
    if type(value) in (int, float) and CORRECTION[0] <= value <= CORRECTION[1] and value == int(value):
        return int(value)
    return 0


def cold_cap(outside_c, window, correction=0):
    correction = min(max(correction, CORRECTION[0]), CORRECTION[1])
    return max(0, STEP * floor((dew_limit(outside_c, window) - MARGIN + correction) / STEP))


@dataclass(frozen=True)
class Cap:
    value: int
    at: float  # When it was computed from a fresh reading.


def next_cap(prev, outside_c, reported_at, now, window, correction):
    """Return (state to keep, cap to use now, reason: fresh|kept|fallback|missing)."""
    if _number(outside_c) and _number(reported_at) and 0 <= now - reported_at <= FRESH_S:
        cap = cold_cap(outside_c, window, correction)
        if prev is not None and cap > prev.value:
            # Warming needs one more degree before the cap rises.
            cap = max(prev.value, cold_cap(outside_c - 1, window, correction))
        return Cap(cap, now), cap, "fresh"
    if prev is not None:
        if now - prev.at <= KEEP_S:
            return prev, prev.value, "kept"
        return prev, min(prev.value, COMFORT_FLOOR), "fallback"
    return None, COMFORT_FLOOR, "missing"


def capped_target(owner, cap, low, high):
    """The owner's target, never above the cap, inside the device range."""
    return min(max(min(owner, cap), low), high)
