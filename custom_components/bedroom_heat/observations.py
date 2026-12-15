"""Read issued forecasts and collect heating measurements without controlling HA."""
import json
import math
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from .cold_policy import WARM
from .preferences import DEFAULTS, RANGES

FORECAST_DB = Path("/config/.bedroom-heat-study/forecasts-v1.sqlite3")
LOCAL_ZONE = timezone.utc  # Stored timestamps are unambiguous across time zones.
HORIZON = 30 * 60
MAX_AGE = 10 * 60
WINDOW = 5 * 60
_ACTIVE_KEY = "_bedroom_heat_observations"
_ACTIVE_FIELDS = ("first_goal_at", "gap_at_first_goal", "first_21_at", "first_21_unknown", "start_living", "start_living_at",
                  "last_living_at", "living_30m", "living_30m_at")


def _finite(value):
    return type(value) in (int, float) and -math.inf < value < math.inf


def _iso(ts):
    return datetime.fromtimestamp(ts, LOCAL_ZONE).isoformat() if ts is not None else None


def _fresh(ts, now):
    return _finite(ts) and _finite(now) and 0 <= now - ts <= MAX_AGE


def _delta(sample, baseline):
    if sample is None or baseline is None:
        return None
    return round(sample - baseline, 3)


def forecast_attributes(path, *, now, control, daylight=None, invalidated_at=None):
    """Read in an executor. Caller checks room freshness and tracks phase/control changes."""
    if not _finite(now) or not isinstance(control, (list, tuple)) or len(control) != 3:
        return {}
    mode, target, fan = control
    if mode != "heat" or fan != "auto" or not _finite(target):
        return {}
    try:
        uri = Path(path).absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
            # Do not let SQLite create WAL or shared-memory sidecars on a read.
            db.execute("PRAGMA locking_mode=EXCLUSIVE")
            row = db.execute("""SELECT origin, written, due, status, data FROM forecasts
                                ORDER BY slot DESC LIMIT 1""").fetchone()
        if row is None:
            return {}
        origin, written, due, status, raw = row
        if (status != "pending" or not all(_finite(t) for t in (origin, written, due))
                or due - origin != HORIZON or not origin <= written <= now < due
                or written - origin >= 90):
            return {}
        if invalidated_at is not None and (not _finite(invalidated_at) or invalidated_at > origin):
            return {}
        data = json.loads(raw)
        issued_control = data["control"]
        if issued_control != list(control) or not _finite(issued_control[1]):
            return {}
        trend = data["forecasts"]["trend"]
        if _finite(trend):
            return {"预计卧室温度_°C": trend, "预测签发": _iso(written), "预测到期": _iso(due)}
    except (sqlite3.Error, OSError, TypeError, KeyError, ValueError, OverflowError):
        pass
    return {}


@dataclass
class HeatingObservation:
    """One heating instance. Persist to_dict() after transitions and accepted reports."""
    source: str
    instance_id: str
    started_at: float
    target: float
    eta: float | None = None
    band: str | None = None
    lead: float | None = None
    conditions: dict = field(default_factory=dict)
    requested_room: float | None = None
    requested_room_at: float | None = None
    coverage_gap: bool = False
    start_room: float | None = None
    start_room_at: float | None = None
    readback_at: float | None = None
    first_23_5_at: float | None = None
    gap_at_first_23_5: bool | None = None
    last_room: float | None = None
    last_room_at: float | None = None
    room_30m: float | None = None
    room_30m_at: float | None = None
    first_21_at: float | None = None
    first_21_unknown: bool = False
    start_living: float | None = None
    start_living_at: float | None = None
    last_living_at: float | None = None
    living_30m: float | None = None
    living_30m_at: float | None = None
    first_goal_at: float | None = None
    gap_at_first_goal: bool | None = None

    @classmethod
    def start(cls, *, source, instance_id, started_at, target, eta=None, band=None,
              lead=None, room=None, room_at=None, conditions=None):
        """Snapshot the original request. Response metrics begin upon thermostat readback."""
        home = (conditions or {}).get("home_c", DEFAULTS.home)
        if (source not in ("scheduled", "low_temp") or not instance_id
                or not _finite(started_at) or not _finite(target)
                or (source == "scheduled" and (not _finite(home) or not RANGES["home"][0] <= home <= target <= 25.5))
                or (eta is not None and not _finite(eta))
                or (lead is not None and not _finite(lead))):
            raise ValueError("Invalid heating instance or schedule")
        active = cls(source, instance_id, started_at, target, eta, band, lead,
                     dict(conditions or {}))
        if _finite(room) and _fresh(room_at, started_at):
            active.requested_room, active.requested_room_at = room, room_at
        return active

    @property
    def room_goal_c(self):
        return self.conditions.get("room_goal_c", WARM if self.source == "low_temp" else 23.5)

    @property
    def goal_at(self):
        if self.source == "scheduled" and self.room_goal_c != 23.5:
            return self.first_goal_at
        return self.first_23_5_at

    def to_dict(self):
        """Keep the top-level constructor arguments readable by v1.1."""
        row = asdict(self)
        extra = {key: row.pop(key) for key in _ACTIVE_FIELDS}
        extra["tracked_room_at"] = self.last_room_at
        row["conditions"][_ACTIVE_KEY] = extra
        return row

    @classmethod
    def from_dict(cls, data):
        conditions = dict(data.get("conditions") or {})
        extra = conditions.pop(_ACTIVE_KEY, {})
        active = cls(**(data | {"conditions": conditions}),
                     **{key: extra[key] for key in _ACTIVE_FIELDS if key in extra})
        # A legacy reader preserves conditions but cannot track the 21°C crossing.
        if (active.source == "low_temp" and active.first_21_at is None
                and active.last_room_at != extra.get("tracked_room_at")):
            active.first_21_unknown = True
        return active

    def readback(self, target, reported_at, *, now, room=None, room_at=None,
                 living=None, living_at=None):
        """Record the first matching thermostat report after start, once."""
        if (self.readback_at is not None or not _finite(target) or target != self.target
                or not _fresh(reported_at, now) or reported_at < self.started_at):
            return False
        self.readback_at = reported_at
        if _finite(room) and _fresh(room_at, now) and room_at <= reported_at:
            self.start_room, self.start_room_at = room, room_at
        if _finite(living) and _fresh(living_at, now) and living_at <= reported_at:
            self.start_living, self.start_living_at = living, living_at
        self.observe(room, room_at, now=now)
        self.observe_living(living, living_at, now=now)
        return True

    def _accepts(self, value, reported_at, now, last_at):
        return (self.readback_at is not None and _finite(value) and _fresh(reported_at, now)
                and reported_at >= self.readback_at and (last_at is None or reported_at > last_at))

    def _nearer_30m(self, reported_at, previous_at):
        midpoint = self.readback_at + HORIZON
        distance = abs(reported_at - midpoint)
        return distance <= WINDOW and (previous_at is None or distance < abs(previous_at - midpoint))

    @property
    def delta_30m(self):
        return _delta(self.room_30m, self.start_room)

    @property
    def living_delta_30m(self):
        return _delta(self.living_30m, self.start_living)

    def observe_living(self, living, reported_at, *, now):
        if not self._accepts(living, reported_at, now, self.last_living_at):
            return False
        self.last_living_at = reported_at
        if self._nearer_30m(reported_at, self.living_30m_at):
            self.living_30m, self.living_30m_at = living, reported_at
        return True

    def _last_evidence_at(self):
        if self.last_room_at is not None:
            return self.last_room_at
        return self.start_room_at if self.start_room_at is not None else self.readback_at

    def observe(self, room, reported_at, *, now):
        """Accept strictly newer, recent sensor reports and retain bounded evidence."""
        if not self._accepts(room, reported_at, now, self.last_room_at):
            return False
        if reported_at - self._last_evidence_at() > MAX_AGE:
            self.coverage_gap = True
            if self.source == "low_temp":
                # A reporting outage is not evidence of stalled heating.
                self.conditions["review"] = [reported_at, room]
                self.conditions.pop("review_delta", None)
        self.last_room, self.last_room_at = room, reported_at
        if (self.source == "low_temp" and not self.first_21_unknown
                and self.first_21_at is None and room >= 21):
            self.first_21_at = reported_at
        if self.first_23_5_at is None and room >= 23.5:
            self.first_23_5_at = reported_at
            self.gap_at_first_23_5 = self.coverage_gap
        if self.source == "scheduled" and self.first_goal_at is None and room >= self.room_goal_c:
            self.first_goal_at = reported_at
            self.gap_at_first_goal = self.coverage_gap
        if self._nearer_30m(reported_at, self.room_30m_at):
            self.room_30m, self.room_30m_at = room, reported_at
        return True

    def finish(self, *, now, reason, interrupted=False, scheduled_evaluation=False):
        """Finish at actual end time. Only an explicit, timely original ETA evaluation counts."""
        if not _finite(now) or now < max(self.started_at, self.last_room_at or self.started_at,
                                          self.last_living_at or self.started_at,
                                          self.readback_at or self.started_at):
            raise ValueError("End precedes observed events")
        end_room = self.last_room if _fresh(self.last_room_at, now) else None
        scheduled = (scheduled_evaluation and not interrupted and self.source == "scheduled"
                     and self.eta is not None and 0 <= now - self.eta < MAX_AGE)
        last = self._last_evidence_at()
        gap = self.coverage_gap or (last is not None and now - last > MAX_AGE)
        reached = self.goal_at
        if reached is not None:
            status = "reached"
        elif interrupted:
            status = "interrupted"
        elif gap or end_room is None:
            status = "missing"
        else:
            status = "not_reached"
        summary = asdict(self)
        for key in ("started_at", "eta", "requested_room_at", "start_room_at", "readback_at", "first_23_5_at",
                    "last_room_at", "room_30m_at", "first_21_at", "first_goal_at", "start_living_at",
                    "last_living_at", "living_30m_at"):
            summary[key] = _iso(summary[key])
        summary.update(
            ended_at=_iso(now), elapsed_s=None if self.readback_at is None else now - self.readback_at,
            reason=reason, coverage_gap=gap, room_goal_c=self.room_goal_c,
            interrupted=interrupted, threshold_status=status,
            time_to_23_5_s=None if self.first_23_5_at is None else self.first_23_5_at - self.readback_at,
            time_to_21_s=None if self.first_21_at is None else self.first_21_at - self.readback_at,
            delta_30m=self.delta_30m, living_delta_30m=self.living_delta_30m,
            end_room=end_room, scheduled_room=end_room if scheduled else None,
        )
        if self.source == "scheduled":
            summary["time_to_goal_s"] = None if reached is None else reached - self.readback_at
        if self.source == "low_temp":
            fixed_hold = self.conditions.get("recovered_21_at")
            confirmed = self.conditions.get("recovered_goal_at")
            if "room_goal_c" not in self.conditions:  # Before occupancy profiles, every goal was 21°C.
                confirmed = fixed_hold
            summary["recovered_21_at"] = _iso(fixed_hold)
            summary["recovered_goal_at"] = _iso(confirmed)
            summary["time_to_confirmed_recovery_s"] = (
                confirmed - self.readback_at if confirmed is not None and
                self.readback_at is not None and confirmed >= self.readback_at else None)
        return summary


def summary_time(run, field):
    """Finished summaries use offset-aware ISO strings."""
    try:
        moment = datetime.fromisoformat(run.get(field))
        return moment.timestamp() if moment.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def recovery_outcome(run, *, target=None):
    """Return a measured duration, right-censoring, or unavailable evidence."""
    missing = ("missing", None)
    home = (run.get("conditions") or {}).get("home_c", DEFAULTS.home)
    if (run.get("recovery_clean") is not True or run.get("interrupted") is not False
            or run.get("source") != "scheduled" or run.get("target") != (home if target is None else target)):
        return missing
    ack = summary_time(run, "readback_at")
    baseline = summary_time(run, "start_room_at")
    start = summary_time(run, "started_at")
    end = summary_time(run, "ended_at")
    if (None in (start, ack, baseline, end) or not start <= ack <= end
            or not _finite(run.get("start_room")) or abs(baseline - ack) > MAX_AGE):
        return missing
    status = run.get("threshold_status")
    if status == "not_reached" and run.get("coverage_gap") is False:
        return "censored", None
    custom = run.get("room_goal_c", 23.5) != 23.5
    crossing = summary_time(run, "first_goal_at" if custom else "first_23_5_at")
    gap = run.get("gap_at_first_goal" if custom else "gap_at_first_23_5")
    if gap is None:  # Older summaries only recorded gaps over the whole run.
        gap = run.get("coverage_gap")
    if status == "reached" and gap is False and crossing is not None and ack <= crossing <= end:
        return "measured", (crossing - ack) / 60
    return missing


def recovery_forecast(history, *, instance_id, band, requested_at, home=DEFAULTS.home, away=DEFAULTS.away):
    """Snapshot an upper bound on the median of the last ten same-band scheduled runs.

    The parent marks unassisted runs recovery_clean=True and interventions False.
    Unknown provenance, missing evidence and censored durations cannot lower the median.
    Require three measurements and a measured majority to issue a finite estimate.
    """
    prior = {}
    for run in history:
        if (not isinstance(run, dict) or not band or run.get("band") != band
                or run.get("source") != "scheduled" or run.get("recovery_clean") is False):
            continue
        conditions = run.get("conditions") or {}
        if (not isinstance(conditions, dict) or conditions.get("home_c", DEFAULTS.home) != home
                or conditions.get("away_c", DEFAULTS.away) != away):
            continue
        key = run.get("instance_id")
        end = summary_time(run, "ended_at")
        if not key or key == instance_id or end is None or end >= requested_at:
            continue
        if key not in prior or end > prior[key][0]:
            prior[key] = (end, run)
    recent = sorted(prior.values(), key=lambda item: item[0])[-10:]
    measured = []
    censored = 0
    for _, run in recent:
        outcome, minutes = recovery_outcome(run)
        if outcome == "measured":
            measured.append(minutes)
        elif outcome == "censored":
            censored += 1
    count = len(recent)
    size = len(measured)
    forecast = None
    if size >= 3 and 2 * size > count:
        forecast = median(measured + [math.inf] * (count - size))
    return dict(instance_id=instance_id, band=band, requested_at=_iso(requested_at),
                run_count=count, sample_size=size, censored_count=censored,
                missing_count=count - size - censored, forecast_minutes=forecast)


def recovery_error_minutes(snapshot, summary):
    """Score only the original prospective snapshot against its own measurable run."""
    forecast = snapshot.get("forecast_minutes")
    issued = summary_time(snapshot, "requested_at")
    start = summary_time(summary, "started_at")
    if (not _finite(forecast) or forecast < 0 or issued is None or start is None or issued > start
            or snapshot.get("instance_id") != summary.get("instance_id")
            or snapshot.get("band") != summary.get("band")):
        return None
    _, actual = recovery_outcome(summary)
    return abs(actual - forecast) if actual is not None else None
