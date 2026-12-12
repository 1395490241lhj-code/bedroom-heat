"""Celsius thermostat capabilities. Only this module maps a setpoint to HA service fields."""
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, floor, isfinite

from .policy import complete_range, setpoint, supports_targets

# ClimateEntityFeature.TARGET_TEMPERATURE, TARGET_TEMPERATURE_RANGE and FAN_MODE.
# Keep the policy layer usable by the offline tools without importing HA.
SINGLE = 1
RANGE = 2
FAN_MODE = 8


@dataclass(frozen=True)
class Grid:
    """The device's setpoint lattice, anchored at min_temp as in the HA selector."""

    minimum: float | None = None
    maximum: float | None = None
    step: float = 0.5

    @classmethod
    def from_attrs(cls, attrs):
        low, high = attrs.get("min_temp"), attrs.get("max_temp")
        step = attrs.get("target_temp_step")
        if step is None:
            step = 0.5
        if (setpoint(step) is None or step <= 0 or round(step, 8) != step
                or any(v is not None and setpoint(v) is None for v in (low, high))
                or (low is not None and high is not None and low > high)):
            return None
        return cls(low, high, step)

    def accepts(self, value):
        return supports_targets({"min_temp": self.minimum, "max_temp": self.maximum,
                                 "target_temp_step": self.step}, value)

    def readable(self, precision):
        """Intersect device steps with HA's zero-based reporting increments."""
        unit = Fraction(str(precision))
        origin = Fraction(str(self.minimum or 0)) / unit
        step = Fraction(str(self.step)) / unit
        # In reporting units, step is a/b in lowest terms. The first readable
        # point solves b*origin + n*a == 0 (mod b), then repeats every b steps.
        a, b = step.numerator, step.denominator
        offset = origin * b
        if offset.denominator != 1:
            return None
        n = (-offset.numerator * pow(a, -1, b)) % b
        first = float((origin + n * step) * unit) if self.minimum is not None else None
        if first is not None and self.maximum is not None and first > self.maximum:
            return None
        return Grid(first, self.maximum, float(a * unit))

    def snap(self, value, *, up):
        """Round toward a heating threshold or a stop threshold before applying limits."""
        origin = self.minimum or 0
        ticks = (value - origin) / self.step
        index = ceil(ticks - 1e-7) if up else floor(ticks + 1e-7)
        return round(origin + index * self.step, 8)

    def fit(self, requested, lower, upper, *, up):
        """Pick a reachable point in a closed safety interval, or decline the action."""
        if any(setpoint(x) is None for x in (requested, lower, upper)):
            return None
        if self.minimum is not None:
            lower = max(lower, self.minimum)
        if self.maximum is not None:
            upper = min(upper, self.maximum)
        if lower > upper:
            return None
        origin = self.minimum or 0
        ticks = [(v - origin) / self.step for v in (lower, upper, requested)]
        if not all(isfinite(t) for t in ticks):
            return None
        first, last = ceil(ticks[0] - 1e-7), floor(ticks[1] + 1e-7)
        if first > last:
            return None
        target = ceil(ticks[2] - 1e-7) if up else floor(ticks[2] + 1e-7)
        value = round(origin + max(first, min(target, last)) * self.step, 8)
        return value if lower <= value <= upper and self.accepts(value) else None


def _feature(attrs, bit):
    flags = attrs.get("supported_features")
    return flags is None or (isinstance(flags, int) and not isinstance(flags, bool) and flags >= 0 and bool(flags & bit))


def can_set_fan(attrs):
    return attrs.get("fan_mode") is not None and _feature(attrs, FAN_MODE)


def _celsius(attrs):
    return all(attrs.get(k) in (None, "°C") for k in ("temperature_unit", "unit_of_measurement"))


def device_attributes(hass, state):
    """Use the same writable and exactly reportable targets for forms and control."""
    attrs = state.attributes
    # ClimateEntity exposes precision on the entity, not in state attributes.
    # State-only integrations and offline replays supply their own exact reports.
    component = getattr(hass, "data", {}).get("climate")
    get_entity = getattr(component, "get_entity", None)
    entity = get_entity(state.entity_id) if get_entity else None
    if entity is None or not _celsius(attrs):
        return attrs
    prefix = "native_" if hasattr(entity, "native_temperature_unit") else ""
    unit = getattr(entity, prefix + "temperature_unit", None)
    if unit != "°C":
        return {**attrs, "temperature_unit": unit or "unknown", "target_temp_step": 0}
    # HA rounds even min_temp/max_temp for display. Anchor steps at the actual
    # minimum and mirror display_temp's tenths, halves and whole-degree cases.
    precision = entity.precision
    grid = Grid.from_attrs({**attrs, "min_temp": entity.min_temp, "max_temp": entity.max_temp})
    usable = grid.readable(precision if precision in (0.1, 0.5) else 1) if grid else None
    if not usable:
        return {**attrs, "target_temp_step": 0}
    result = {**attrs, "min_temp": usable.minimum, "max_temp": usable.maximum,
              "target_temp_step": usable.step}
    # A user's fine adjustment can round to the previously owned target. Retain
    # off-grid values to disprove ownership, never to confirm a new write. Only
    # consult current native values for the current report, not a queued old one.
    states = getattr(hass, "states", None)
    if states is not None and states.get(state.entity_id) is state:
        for key, suffix in (("temperature", ""), ("target_temp_low", "_low"), ("target_temp_high", "_high")):
            if setpoint(attrs.get(key)) is not None:
                value = setpoint(getattr(entity, prefix + "target_temperature" + suffix, None))
                if value is not None and not usable.accepts(value):
                    result[key] = value
    return result


def detect(attrs):
    """Classify only a complete, live reading. Never infer single from a partial pair."""
    if not _celsius(attrs) or attrs.get("restored") or Grid.from_attrs(attrs) is None:
        return None
    if any(attrs.get(k) is not None for k in ("target_temp_low", "target_temp_high")):
        if (complete_range(attrs) and _feature(attrs, RANGE)
                and supports_targets(attrs, attrs["target_temp_low"], attrs["target_temp_high"])):
            return "range"
        return None
    if _feature(attrs, SINGLE) and supports_targets(attrs, attrs.get("temperature")):
        return "single"
    return None


class _Reading:
    """A view of one HA report, retaining its timestamps, context and identity."""

    def __init__(self, raw, attrs, capabilities):
        self.raw = raw
        self.attributes = attrs
        self.capabilities = capabilities

    def __getattr__(self, name):
        return getattr(self.raw, name)


def reading(state, kind, *, hass=None):
    """For single targets the internal upper bound is a limit, never a second setpoint."""
    if state is None:
        return None
    attrs = device_attributes(hass, state)
    if kind == "range" and _celsius(attrs) and _feature(attrs, RANGE):
        # Preserve partial bounds: they can still disprove ownership.
        return state if attrs is state.attributes else _Reading(state, attrs, attrs)
    values = dict(attrs)
    values.pop("target_temp_low", None)
    values.pop("target_temp_high", None)
    if (kind == "single" and _celsius(attrs) and not attrs.get("restored")
            and setpoint(attrs.get("temperature")) is not None):
        # Even a now off-grid manual value disproves ownership. Only a complete
        # matching contract supplies an upper limit and enables control.
        values["target_temp_low"] = attrs["temperature"]
    if kind == "single" and detect(attrs) == "single":
        # HA's default Celsius maximum. Every active control policy has its own tighter ceiling.
        values["target_temp_high"] = attrs.get("max_temp") if attrs.get("max_temp") is not None else 35.0
    return _Reading(state, values, attrs)


def same_report(a, b):
    return getattr(a, "raw", a) is getattr(b, "raw", b)


def command(unit, kind, low, high):
    """Check the live contract again. Never round a value already journaled or owned by a user."""
    if not unit or unit.state != "heat" or not complete_range(unit.attributes):
        return None
    if unit.attributes["target_temp_high"] != high or setpoint(low) is None or low > high:
        return None
    attrs = unit.capabilities if isinstance(unit, _Reading) else unit.attributes
    if detect(attrs) != kind:
        return None
    if not Grid.from_attrs(attrs).accepts(low):
        return None
    if kind == "single":
        return {"temperature": low}
    if kind == "range" and supports_targets(attrs, low, high):
        return {"target_temp_low": low, "target_temp_high": high}
    return None
