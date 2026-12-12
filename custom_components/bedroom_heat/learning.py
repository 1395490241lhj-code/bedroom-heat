"""Local return-heating estimates, evaluated against predictions made before each trip."""
from dataclasses import dataclass
import hashlib
import json
from math import ceil
from statistics import median

from .observations import MAX_AGE, recovery_outcome, summary_time
from .policy import learning_band, setpoint

MODES = ("standard", "observe", "adaptive")
MAX_CHANGE = 10
RECENT = 90 * 86400
MIN_SAMPLES = 3
CHECKS = 3


def profile_id(devices, grid, prefs, cap, target, fan, generation):
    """Only this opaque key enters the local records. Sensor attributes never include it."""
    def value(v):
        return None if v is None else float(v)

    key = [1, generation, devices["thermostat"], devices.get("thermostat_type", "range"),
           devices["bedroom_sensor"], value(grid.minimum), value(grid.maximum), value(grid.step),
           value(prefs.home), value(prefs.away), value(cap), value(target), fan]
    return hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Sample:
    rate: float
    verified: int  # -1 shorter, +1 longer, 0 neither
    censored: bool


def _verified(note, elapsed, minutes, shortfall):
    """Check a pre-issued recommendation, never a prediction refitted to its outcome."""
    reference, proposed = note.get("baseline"), note.get("proposed")
    if (type(note.get("samples")) is not int or not MIN_SAMPLES <= note["samples"] <= 10
            or type(reference) is not int or type(proposed) is not int
            or not 15 <= reference <= 90 or not 15 <= proposed <= 90
            or not 3 <= abs(reference - proposed) <= MAX_CHANGE):
        return 0
    if minutes is None:
        # Missing the goal at the full reference time is one-sided evidence.
        # A shorter observation cannot identify a late start.
        return int(proposed > reference and elapsed >= reference - 1 and shortfall >= 0.2)
    if abs(proposed - minutes) + 2 > abs(reference - minutes):
        return 0
    if proposed < reference:
        return -1 if proposed >= minutes + 3 else 0
    return 1


def _sample(row, note, prefs, target, band, end):
    conditions = row["conditions"]
    start, eta, ack = (summary_time(row, k) for k in ("started_at", "eta", "readback_at"))
    goal = prefs.home - 0.5
    before = setpoint(row.get("start_room"))
    requested = setpoint(row.get("requested_room"))
    issued = setpoint(note.get("issued_at"))
    request_sensor, ack_sensor = (summary_time(row, key) for key in ("requested_room_at", "start_room_at"))
    flags = ("legacy", "mixed", "ai_start", "rescheduled", "controls_changed", "control_gap", "handoff")
    if (any(conditions.get(k) for k in flags) or row.get("coverage_gap") is not False
            or conditions.get("original_target") != prefs.away or conditions.get("home_c") != prefs.home
            or conditions.get("away_c") != prefs.away or row.get("room_goal_c") != goal
            or None in (before, requested, start, eta, ack, issued, request_sensor, ack_sensor)
            or not 0 <= start - request_sensor <= MAX_AGE or not 0 <= ack - ack_sensor <= MAX_AGE
            or abs(issued - start) > 0.00001 or row["instance_id"] != f"scheduled/{issued:.6f}"
            or not 0 <= end - eta < MAX_AGE or not 0 <= ack - start <= 120
            or not 5 <= before < goal or not 5 <= requested < prefs.comfort
            or learning_band(requested, prefs) != band or abs(requested - before) > 0.3):
        return None
    kind, minutes = recovery_outcome(row, target=target)
    elapsed = (end - ack) / 60
    if kind == "measured" and 5 <= minutes <= 100:
        rate = (goal - before) * 60 / minutes
        shortfall = 0
    elif kind == "censored":
        # Use only a real report near 30 min. Never record ETA as a goal crossing.
        at, room = summary_time(row, "room_30m_at"), setpoint(row.get("room_30m"))
        final = setpoint(row.get("end_room"))
        if (None in (at, room, final) or not 25 * 60 <= at - ack <= 35 * 60 or at > end
                or not before < room < goal or not 5 <= final < goal):
            return None
        rate = (room - before) * 3600 / (at - ack)
        shortfall = round(goal - final, 3)
    else:
        return None
    if not 0.1 <= rate <= 6:
        return None
    return Sample(rate, _verified(note, elapsed, minutes, shortfall), kind == "censored")


def _recent(history, profile, band, now, prefs, target):
    unique = {}
    for row in history:
        if not isinstance(row, dict) or row.get("source") != "scheduled" or row.get("band") != band:
            continue
        conditions = row.get("conditions")
        note = conditions.get("adaptation") if isinstance(conditions, dict) else None
        if not isinstance(note, dict) or note.get("profile") != profile:
            continue
        key, end = row.get("instance_id"), summary_time(row, "ended_at")
        if not isinstance(key, str) or not key or end is None or not 0 < now - end <= RECENT:
            continue
        if key not in unique or end > unique[key][0]:
            unique[key] = end, row, note
    latest = sorted(unique.values(), key=lambda item: item[0])[-10:]
    return [_sample(row, note, prefs, target, band, end) for end, row, note in latest]


def assess(history, *, profile, now, room, room_at, prefs, target, baseline, mode, can_shorten):
    """Return the prospective snapshot and signed change to the normal scheduled lead."""
    result = dict(profile=profile, issued_at=now, baseline=baseline, adjustment=0, proposed=None,
                  rate=None, samples=0, verified=0, state="unavailable")
    if (mode not in ("observe", "adaptive") or setpoint(room_at) is None or not 0 <= now - room_at <= MAX_AGE
            or setpoint(room) is None or not 5 <= room < prefs.comfort
            or type(baseline) is not int or not 15 <= baseline <= 90):
        return result
    band = learning_band(room, prefs)
    recent = _recent(history, profile, band, now, prefs, target)
    rates = [s.rate for s in recent if s is not None]
    result.update(samples=len(rates), state="collecting")
    if len(rates) < MIN_SAMPLES or len(rates) * 2 <= len(recent):
        return result
    rate = median(rates)
    result.update(rate=round(rate, 3), state="unstable")
    if median(abs(r - rate) for r in rates) > rate * 0.3:
        return result
    # Budget five minutes for the next bedroom report and thermal lag.
    estimate = ceil((prefs.home - 0.5 - room) * 60 / rate) + 5
    change = max(15 - baseline, -MAX_CHANGE, min(90 - baseline, MAX_CHANGE, estimate - baseline))
    result.update(proposed=baseline + change, state="similar")
    if abs(change) < 3:
        return result
    direction = 1 if change > 0 else -1
    if change < 0 and (not can_shorten or any(s is None or s.censored for s in recent[-CHECKS:])):
        result["state"] = "protected"
        return result
    result["state"] = "checking"
    for sample in reversed(recent[-CHECKS:]):
        if sample is None or sample.verified != direction:
            break
        result["verified"] += 1
    if result["verified"] == CHECKS and len(rates) >= MIN_SAMPLES + CHECKS:
        result["state"] = "ready"
        if mode == "adaptive":
            result.update(adjustment=change, state="applied")
    return result
