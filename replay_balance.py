"""Count living-room outcomes or replay actual sensor reports. No service calls or raw log output."""
import argparse
from datetime import datetime
import json
import sys

from custom_components.bedroom_heat import night
from custom_components.bedroom_heat.preferences import DEFAULTS, Preferences
from custom_components.bedroom_heat.thermostat import Grid


def bands(inputs):
    """Older records omit these fields and always used the original bands."""
    return Preferences.parse({key: inputs[key + "_c"]
                              for key in ("sleep_low", "sleep_high", "living_limit", "bedroom_limit")
                              if key + "_c" in inputs})


def replay(decisions, since=None):
    """Count opportunities, never infer a temperature or energy saving from a setpoint."""
    log = night.NightLog()
    counts = {phase: dict(samples=0, hot=0, bedroom_below_22=0, hot_and_cold=0, rising=0)
              for phase in ("living_room", "bedroom")}
    previous = None
    for item in decisions:
        now = item["at"]
        if not night._number(now) or (previous is not None and now < previous):
            raise ValueError("Expected decisions in chronological order")
        previous = now
        inputs = item.get("inputs") or {}
        history = log.history(now)
        # Restrict the history to information available at decision time. Exclude 'after' and 'reason'.
        log.decisions.append({"at": now, "inputs": inputs})
        phase = inputs.get("priority")
        living, room = inputs.get("living_c"), inputs.get("bedroom_c")
        if ((since is not None and now < since) or phase not in counts
                or not night._number(living) or not night._number(room)):
            continue
        result = counts[phase]
        prefs = bands(inputs)
        limit = night.living_limit(phase == "living_room", prefs)
        result["samples"] += 1
        result["hot"] += living >= limit
        result["bedroom_below_22"] += room < DEFAULTS.sleep_low
        result["hot_and_cold"] += living >= limit and room < prefs.sleep_low
        result["rising"] += night.living_rising(inputs, history, prefs)
    return counts


def opportunities(reports):
    """Replay real reports and optional timer ticks with as-of measurements only."""
    heat = night.LivingHeat()
    previous = None
    for row in reports:
        now = row["at"]
        if not night._number(now) or (previous is not None and now < previous):
            raise ValueError("Expected reports in chronological order")
        previous = now
        phase = row.get("priority")
        prefs = bands(row)
        if prefs != heat.prefs:
            heat = night.LivingHeat(prefs)
        evening = phase == "living_room"
        living = row.get("living_c") if phase in ("living_room", "bedroom") else None
        if not row.get("tick"):
            heat.observe(living, now, now, evening)
        if row.get("observe_only") or phase not in ("living_room", "bedroom"):
            continue
        grid = Grid.from_attrs(row)
        if grid is None:
            continue
        target = heat.target(now, evening=evening, living=living, room=row.get("bedroom_c"),
                             low=row.get("heat_setpoint_c"), high=row.get("upper_bound_c"),
                             wall=row.get("wall_c"), grid=grid)
        if target is not None:
            heat.served = True
            yield now, phase, target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", help="First included ISO 8601 time, with a UTC offset")
    args = parser.parse_args()
    try:
        stamp = datetime.fromisoformat(args.since) if args.since else None
        if stamp and stamp.tzinfo is None:
            parser.error("--since requires a UTC offset")
        doc = json.load(sys.stdin)
        data = doc.get("data", doc)
        since = stamp.timestamp() if stamp else None
        result = replay(data["decisions"], since)
        if "reports" in data:
            for phase in result:
                result[phase]["potential_stops"] = 0
            for at, phase, _ in opportunities(data["reports"]):
                if since is None or at >= since:
                    result[phase]["potential_stops"] += 1
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        parser.error("Check the timestamp and chronological bedroom_heat.night input")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
