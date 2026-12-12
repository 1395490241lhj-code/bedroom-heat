"""Pure bedroom cold protection policy. All temperatures are degrees Celsius."""
from dataclasses import dataclass
from math import ceil, inf


CAP = 25.5  # Highest temporary heat setpoint. Matches the night control maximum.
MAX_GAP = 600  # seconds, for both report spacing and current freshness
COLD = 20.0
WARM = 21.0  # Also the fixed manual-block re-arm threshold.
THRESHOLDS = {"home": (20.5, 21.5), "away": (19.5, 20.5), "unknown": (COLD, WARM)}
COLD_MINUTES = 15
WARM_MINUTES = 10


def _number(value):
    return type(value) in (int, float) and -inf < value < inf


def _room_degrees(value):
    # Same accepted indoor measurement range as the integration's room sensor.
    return _number(value) and 5 <= value <= 40


@dataclass(frozen=True)
class ColdEvidence:
    """In-memory evidence for one uninterrupted period of eligible monitoring."""

    _stamp: float
    _since: float
    _room: float | None
    thresholds: tuple[float, float]
    _rearm_since: float

    @classmethod
    def reset(cls, now, thresholds=THRESHOLDS["unknown"]):
        """Start at a lifecycle boundary. Reports at or before now are ineligible."""
        if not _number(now):
            raise ValueError("reset requires a finite timestamp in epoch seconds")
        return cls(now, now, None, thresholds, now)

    def observe(self, room, reported_at, now):
        """Return updated evidence from the current °C reading and epoch seconds.

        Pass the sensor's report timestamp even on timer checks. Consult the
        returned flags immediately, including on checks during suppression.
        Reset at startup, mode-off and pause, and at re-enable to exclude readings
        from the disabled period. Never restore this evidence from storage.
        """
        if not _number(now):
            return self.reset(self._stamp, self.thresholds)
        if (not _room_degrees(room) or not _number(reported_at)
                or not 0 <= now - reported_at <= MAX_GAP):
            return self.reset(max(now, self._stamp), self.thresholds)
        if reported_at <= self._stamp:
            if self._room is None or (reported_at == self._stamp and room == self._room):
                return self
            # Conflicting or out-of-order input cannot support the previous run.
            return self.reset(max(now, self._stamp), self.thresholds)

        low, high = self.thresholds
        since = rearm_since = reported_at
        if self._room is not None and reported_at - self._stamp <= MAX_GAP:
            if max(room, self._room) <= low or min(room, self._room) >= high:
                since = self._since
            if min(room, self._room) >= WARM:
                rearm_since = self._rearm_since
        return ColdEvidence(reported_at, since, room, self.thresholds, rearm_since)

    @property
    def cold(self) -> bool:
        return (self._room is not None and self._room <= self.thresholds[0]
                and self._stamp - self._since >= COLD_MINUTES * 60)

    def matches(self, room, reported_at, now):
        """A timer can act only on the exact report already processed in event order."""
        return (self._room is not None and room == self._room and reported_at == self._stamp
                and 0 <= now - self._stamp <= MAX_GAP)

    def progress_minutes(self, room, reported_at, now, *, recovering):
        """Whole minutes supported by the ordered reports for this phase."""
        if not self.matches(room, reported_at, now):
            return None
        low, high = self.thresholds
        if (recovering and room < high) or (not recovering and room > low):
            return 0
        limit = WARM_MINUTES if recovering else COLD_MINUTES
        return min(limit, int((self._stamp - self._since) // 60))

    @property
    def recovered(self) -> bool:
        return (self._room is not None and self._room >= self.thresholds[1]
                and self._stamp - self._since >= WARM_MINUTES * 60)

    @property
    def rearmed(self) -> bool:
        """The owner block always requires a measured 10 minutes at or above 21°C."""
        return (self._room is not None and self._room >= WARM
                and self._stamp - self._rearm_since >= WARM_MINUTES * 60)


def temporary_target(original, wall, target_temp_high, max_temp=None, *, grid=None) -> float | None:
    """Return a higher heat setpoint, or None to skip an unsafe or redundant write.

    Supply the current lower setpoint, a valid wall reading in °C, and the
    upper setpoint that the caller will preserve in the same command.
    """
    if not (_number(original) and _room_degrees(wall) and _number(target_temp_high)):
        return None
    if max_temp is not None and (not _number(max_temp) or target_temp_high > max_temp):
        return None  # The unchanged upper setpoint must itself be legal.
    if grid is not None:
        target = grid.fit(wall + 1, 24, min(CAP, target_temp_high), up=True)
        return target if target is not None and target > original and grid.accepts(original) else None
    requested = max(24.0, ceil((wall + 1) * 2) / 2)
    target = min(requested, CAP, target_temp_high)
    return target if target > original else None
