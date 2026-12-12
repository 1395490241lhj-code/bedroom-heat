"""Validated per-controller heating preferences. No device or Home Assistant dependencies."""
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import re

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
PRIORITIES = ("living_room", "bedroom")
# Bounds are shared with the UI. Safety limits can be tightened, never relaxed.
RANGES = {
    "away": (19.5, 24.5, 0.5),
    "home": (22.5, 25.5, 0.5),
    "sleep_low": (20, 24.5, 0.5),
    "sleep_high": (20.5, 25, 0.5),
    "living_limit": (20, 25, 0.1),
    "bedroom_limit": (20, 25.2, 0.1),
    "manual_minutes": (30, 180, 5),
}


def clock(value):
    """Store local HH:MM, accepting the HA time selector's zero seconds."""
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9](?::00)?", value):
        raise ValueError("invalid_time")
    return value[:5]


def local_time(day, value, zone):
    """Use the first occurrence of a repeated minute, or the first real minute after a gap."""
    hour, minute = map(int, value.split(":"))
    when = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
    if zone is not None:
        while datetime.fromtimestamp(when.timestamp(), zone) != when:
            when += timedelta(minutes=1)
    return when


@dataclass(frozen=True)
class Preferences:
    returns: tuple[str | None, ...] = ("17:30",) * 5 + (None, None)
    start: str = "17:00"
    switch: str = "22:00"
    wake: str = "08:00"
    first_priority: str = "living_room"
    second_priority: str = "bedroom"
    away: float = 21.5
    home: float = 24.0
    sleep_low: float = 22.0
    sleep_high: float = 23.0
    living_limit: float = 25.0
    bedroom_limit: float = 25.2
    manual_minutes: int = 30

    @classmethod
    def parse(cls, data, *, preheat_cap=25.5, device_targets=False):
        if not isinstance(data, Mapping) or set(data) - cls.__dataclass_fields__.keys():
            raise ValueError("invalid_preferences")
        values = dict(data)
        if "returns" in values:
            days = values["returns"]
            if not isinstance(days, Mapping) or set(days) - set(DAYS):
                raise ValueError("invalid_time")
            values["returns"] = tuple(clock(days[d]) if d in days else None for d in DAYS)
        for key in ("start", "switch", "wake"):
            if key in values:
                values[key] = clock(values[key])
        for key, (low, high, step) in RANGES.items():
            if key in values:
                v = values[key]
                if type(v) not in (float, int) or not low <= v <= high:
                    raise ValueError("invalid_number")
                if device_targets and key in ("away", "home"):
                    # Device alignment is checked against live attributes at save and dispatch.
                    if v != round(v, 8):
                        raise ValueError("invalid_number")
                elif not float(v * 10).is_integer() or int(v * 10) % round(step * 10):
                    raise ValueError("invalid_number")
                values[key] = int(v) if key == "manual_minutes" else float(v)
        result = cls(**values)
        if result.first_priority not in PRIORITIES or result.second_priority not in PRIORITIES:
            raise ValueError("invalid_priority")
        a, b, c = result.start, result.switch, result.wake
        if not (a < b < c or b < c < a or c < a < b):
            raise ValueError("invalid_window")
        if result.away >= result.home:
            raise ValueError("invalid_away")
        if result.home > preheat_cap:
            raise ValueError("invalid_home")
        if result.sleep_low >= result.sleep_high:
            raise ValueError("invalid_sleep")
        return result

    def as_dict(self):
        data = asdict(self)
        data["returns"] = {day: value for day, value in zip(DAYS, self.returns) if value is not None}
        return data

    @property
    def comfort(self):
        """Bedroom threshold for learning and ending a raised return preheat."""
        return self.home - 1

    @property
    def evening_cold(self):
        return self.sleep_low - 1

    def window(self, local):
        """Most recent local start and the following switch and wake instants."""
        day, zone = local.date(), local.tzinfo
        start = local_time(day, self.start, zone)
        if start.timestamp() > local.timestamp():
            day -= timedelta(days=1)
            start = local_time(day, self.start, zone)
        switch = local_time(day + timedelta(days=self.switch < self.start), self.switch, zone)
        wake = local_time(day + timedelta(days=self.wake < self.start), self.wake, zone)
        return start, switch, wake


DEFAULTS = Preferences()
