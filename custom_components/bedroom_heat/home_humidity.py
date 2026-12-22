"""Opt-in bedroom humidity policies. No I/O and no reliance on water-use estimates."""
from dataclasses import dataclass, replace

from .humidifier_core import ATTEMPTS, HOLD_S, OWN_TTL_S, RETRY_S, Decision
from .policy import MAX_TRIP_SECONDS

BASE, FOUR, FIVE = SPEEDS = ("manual_3", "manual_4", "manual_5")


@dataclass(frozen=True)
class Window:
    saving: bool
    end: float
    eta: float | None = None
    release: tuple | None = None


def humidity_window(local, left, due, water, released):
    """For a confirmed departure today, never extend saving after the release for this ETA."""
    now = local.timestamp()
    if (type(left) not in (float, int) or not 0 < left <= now
            or type(due) not in (float, int) or not 0 < due - left <= MAX_TRIP_SECONDS):
        return Window(8 <= local.hour < 17, local.replace(hour=17, minute=0, second=0, microsecond=0).timestamp())
    lead = 0 if water is None or water <= 20 else (60 if water > 50 else 30)
    latest = local.replace(hour=22, minute=0, second=0, microsecond=0).timestamp()
    end = min(due - lead * 60, latest)
    if (isinstance(released, (list, tuple)) and len(released) == 3 and tuple(released[:2]) == (left, due)
            and type(released[2]) in (int, float) and due - 3600 <= released[2] <= min(now, due)):
        end = min(end, released[2])
    return Window(8 <= local.hour and now < end, end, due, (left, due, end) if now >= end else None)


@dataclass(frozen=True)
class HomeBoost:
    """One temporary adjustment from manual speed 3. A missing decision defers to away/weather."""
    gear: str = BASE
    target: int | None = None
    pending: str | None = None
    at: float = 0
    attempts: int = 0
    # An unobserved interval during a restart cannot count as sustained dryness.
    since: float | None = None
    latest: float | None = None

    @property
    def active(self):
        return self.gear != BASE or self.pending is not None

    def saved(self):
        return dict(gear=self.gear, target=self.target, pending=self.pending, at=self.at, attempts=self.attempts)

    @classmethod
    def load(cls, data, now):
        if not isinstance(data, dict) or set(data) != cls().saved().keys():
            return cls()
        fan = cls(**data)
        if (fan.gear not in SPEEDS or fan.pending not in (None, *SPEEDS) or fan.pending == fan.gear
                or (fan.gear == BASE and fan.pending != FOUR)
                or type(fan.attempts) is not int or not 0 <= fan.attempts <= ATTEMPTS
                or bool(fan.attempts) != bool(fan.pending)
                or type(fan.at) not in (int, float) or not 0 < fan.at <= now
                or type(fan.target) is not int or not 0 <= fan.target <= 100):
            return cls()
        return fan

    def request(self, reading, mode, now):
        attempts = min(ATTEMPTS, self.attempts + 1) if self.pending == mode else 1
        return HomeBoost(reading.mode, reading.target, mode, now, attempts)

    def reset_timer(self):
        return replace(self, since=None, latest=None)

    def decide(self, reading, now, room, stamp, limit, can_raise):
        """The caller gates writes. Missing water, weather or occupancy means limit=None."""
        fan, mode = self, reading.mode
        if not reading.available:
            return fan.reset_timer(), Decision("unavailable")
        if fan.active:
            if (not reading.on or mode not in (None, fan.gear, fan.pending)
                    or (reading.valid_target and reading.target != fan.target)
                    or (reading.user_at is not None and reading.user_at >= fan.at)):
                return HomeBoost(), Decision("hold")
            if not reading.valid_target or mode not in reading.restorable or BASE not in reading.restorable:
                return fan.reset_timer(), Decision("waiting_echo")
            increasing = fan.pending and SPEEDS.index(fan.pending) > SPEEDS.index(fan.gear)
            if increasing and now - fan.at >= OWN_TTL_S:
                # No timely echo. Do not claim a newly selected manual speed.
                if mode == fan.pending or mode == BASE:
                    return HomeBoost(), Decision("hold")
                fan = HomeBoost(mode, fan.target, at=fan.at)
            elif fan.pending == mode:
                if mode == BASE:
                    return HomeBoost(), None
                fan = HomeBoost(mode, fan.target, at=fan.at)
            elif fan.pending:
                elapsed = now - fan.at
                if increasing:
                    return fan, Decision("waiting_echo")
                # Never supersede an unconfirmed 5 -> 4 with 5 -> 3 until the
                # echo window closes, or a late 4 looks like a manual override.
                if fan.pending == FOUR and (limit is None or room is None or room >= limit):
                    if elapsed < OWN_TTL_S:
                        return fan, Decision("waiting_echo")
                    return fan, Decision("boost_end", mode=BASE)
                if (elapsed < RETRY_S or (fan.attempts >= ATTEMPTS and (
                        elapsed < HOLD_S or reading.reported_at is None or reading.reported_at <= fan.at))):
                    return fan, Decision("waiting_echo")
                if fan.pending not in reading.restorable:
                    return fan, Decision("mode_failed")
                return fan, Decision("boost_end" if fan.pending == BASE else "boost_down", mode=fan.pending)
        elif mode != BASE or not reading.on or not reading.valid_target:
            return HomeBoost(), None
        elif BASE not in reading.restorable or FOUR not in reading.restorable:
            return HomeBoost(), Decision("boost_blocked")
        elif reading.user_at is not None and now - reading.user_at < HOLD_S:
            return HomeBoost(), Decision("hold")

        if limit is None or room is None or stamp is None or not 0 <= now - stamp <= 600 or room >= limit:
            if fan.active:
                return fan.reset_timer(), Decision("boost_end", mode=BASE)
            return HomeBoost(), Decision("steady" if limit is not None and room is not None else "boost_blocked")
        if mode == FIVE and room >= 43:
            if can_raise and FOUR in reading.restorable:
                return fan, Decision("boost_down", mode=FOUR)
            return fan, Decision("boost_end", mode=BASE)

        goal = FOUR if mode == BASE else FIVE
        edge = min(limit - 3, 45 if mode == BASE else 40)
        if not can_raise or mode == FIVE or goal not in reading.restorable or room >= edge:
            return fan.reset_timer(), Decision("boost_active" if fan.active else "steady")
        if fan.latest is None or not 0 <= stamp - fan.latest <= 600:
            fan = replace(fan, since=now)
        fan = replace(fan, latest=stamp)
        if stamp - fan.since < (600 if mode == BASE else 900):
            return fan, Decision("boost_watch")
        return fan, Decision("boost_up", mode=goal)
