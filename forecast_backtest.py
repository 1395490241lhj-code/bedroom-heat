"""Replay 30-minute bedroom forecasts inside the HA container, without writing to HA.

Pass local ISO datetimes for the start of a stationary sensor placement, the first
test origin, and the end of the observation period. Start a new run after a move.
Example: python3 forecast_backtest.py 2025-01-15T00:00 2025-01-15T08:00 2025-01-15T20:50
"""

import argparse
import csv
import json
import math
import os
import sqlite3
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np


ZONE = ZoneInfo(os.environ.get("BEDROOM_HEAT_TIME_ZONE", "UTC"))
HORIZON = 30 * 60
ROOM_AGE = 10 * 60
ENTITIES = {
    "room": os.environ.get("BEDROOM_HEAT_ROOM", "sensor.example_bedroom_temperature"),
    "wall": os.environ.get("BEDROOM_HEAT_WALL", "climate.example_heating"),
    "weather": os.environ.get("BEDROOM_HEAT_WEATHER", "weather.example_home"),
    "sun": "sun.sun",
}


def number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def normalize(name, state, attrs):
    if state in (None, "unknown", "unavailable"):
        return None
    if name == "room":
        return number(state) if attrs.get("unit_of_measurement") == "°C" else None
    if name == "sun":
        return {"above_horizon": True, "below_horizon": False}.get(state)
    if attrs.get("temperature_unit") != "°C":
        return None
    if name == "wall":
        wall = number(attrs.get("current_temperature"))
        target = number(attrs.get("target_temp_low"))
        fan = attrs.get("fan_mode")
        if wall is not None and target is not None and fan:
            return wall, (state, target, fan)
    if name == "weather":
        outside = number(attrs.get("temperature"))
        clouds = number(attrs.get("cloud_coverage"))
        if outside is not None and clouds is not None and 0 <= clouds <= 100:
            return outside, clouds
    return None


class History:
    def __init__(self, rows):
        ordered = sorted(rows, key=lambda row: row[0])
        self.times = [t for t, _ in ordered]
        self.values = [v for _, v in ordered]

    def at(self, t, max_age):
        i = bisect_right(self.times, t) - 1
        if i >= 0 and t - self.times[i] <= max_age:
            return self.values[i]
        return None

    def between(self, start, end):
        return self.values[bisect_right(self.times, start):bisect_right(self.times, end)]


def read_history(start, end):
    streams = {}
    db = sqlite3.connect("file:/config/home-assistant_v2.db?mode=ro", uri=True)
    try:
        db.execute("PRAGMA query_only=ON")
        for name, entity in ENTITIES.items():
            rows = db.execute("""
                SELECT s.last_updated_ts, s.state, a.shared_attrs
                FROM states AS s JOIN states_meta AS m USING (metadata_id)
                LEFT JOIN state_attributes AS a USING (attributes_id)
                WHERE m.entity_id = ? AND s.last_updated_ts BETWEEN ? AND ?
                ORDER BY s.last_updated_ts, s.state_id
            """, (entity, start if name == "room" else start - 86400, end))
            streams[name] = [(t, normalize(name, state, json.loads(attrs or "{}")))
                             for t, state, attrs in rows]
    finally:
        db.close()
    for pattern in ("fan-trial-*.csv", "temperature-3min-*.csv"):
        for path in Path("/config/.bedroom-heat-study").glob(pattern):
            with path.open() as f:
                for row in csv.DictReader(f):
                    if row.get("result") != "ok":
                        continue
                    t = datetime.fromisoformat(row["completed_local"]).timestamp()
                    value = number(row["device_read_c"])
                    if start <= t <= end and value is not None:
                        streams["room"].append((t, value))
    return {name: History(rows) for name, rows in streams.items()}


@dataclass
class Origin:
    time: int
    room: float
    features: tuple
    daylight: bool
    control: tuple


def make_origin(h, t):
    room = h["room"].at(t, ROOM_AGE)
    earlier = h["room"].at(t - HORIZON, ROOM_AGE)
    wall = h["wall"].at(t, 120 * 60)
    weather = h["weather"].at(t, 120 * 60)
    daylight = h["sun"].at(t, 24 * 3600)
    if None in (room, earlier, wall, weather, daylight):
        return None
    wall_temp, control = wall
    if control[0] != "heat" or control[2] != "auto":
        return None
    if None in h["room"].between(t - HORIZON, t):
        return None
    outside, clouds = weather
    # Clear daytime sky is a proxy for solar gain at the south-facing window.
    features = (room - earlier, wall_temp - room, control[1] - wall_temp,
                outside - room, float(daylight) * (1 - clouds / 100))
    return Origin(t, room, features, daylight, control)


def outcome(h, origin):
    end = origin.time + HORIZON
    for wall in h["wall"].between(origin.time, end):
        if wall is None or wall[1] != origin.control:
            return None
    if None in h["room"].between(origin.time, end):
        return None
    return h["room"].at(end, ROOM_AGE)


def predict(origin, training):
    # All statistics, including scaling, use only outcomes known at this origin.
    if not training or any(o.time + HORIZON > origin.time for o, _ in training):
        raise ValueError("Training requires resolved, earlier outcomes")
    x = np.array([o.features for o, _ in training])
    y = np.array([actual - o.room for o, actual in training])
    center = x.mean(axis=0)
    scale = x.std(axis=0)
    scale[scale < 1e-8] = 1.0
    z = (x - center) / scale
    # Fixed ridge penalty in standardized units, with an unpenalized intercept.
    weights = np.linalg.solve(z.T @ z + 8 * np.eye(z.shape[1]), z.T @ (y - y.mean()))
    change = y.mean() + ((origin.features - center) / scale) @ weights
    return {"persistence": origin.room, "trend": origin.room + origin.features[0],
            "ridge": float(origin.room + change)}


def local(t):
    return datetime.fromtimestamp(t, ZONE).isoformat(timespec="minutes")


def replay(h, start, split, end):
    training, scores = [], []
    initial_count = None
    for t in range(start + HORIZON, end - HORIZON + 1, HORIZON):
        origin = make_origin(h, t)
        if origin is None:
            continue
        forecasts = predict(origin, training) if t >= split and training else None
        actual = outcome(h, origin)
        if actual is None:
            continue
        if forecasts:
            if initial_count is None:
                initial_count = len(training)
            scores.append({"origin": local(t), "daylight": origin.daylight,
                           "room": origin.room, "actual": actual, **forecasts})
        training.append((origin, actual))
    return initial_count, scores


def mae(rows):
    if not rows:
        return {}
    return {k: round(sum(abs(r[k] - r["actual"]) for r in rows) / len(rows), 3)
            for k in ("persistence", "trend", "ridge")}


def timestamp(value):
    when = datetime.fromisoformat(value)
    if when.tzinfo is None:
        when = when.replace(tzinfo=ZONE)
    return int(when.timestamp())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("start", "split", "end"):
        parser.add_argument(key, type=timestamp)
    args = parser.parse_args()
    if not args.start < args.split < args.end:
        parser.error("Expected start < split < end")
    if args.end > datetime.now(ZONE).timestamp():
        parser.error("Replay requires a completed observation period")
    histories = read_history(args.start, args.end)
    initial, rows = replay(histories, args.start, args.split, args.end)
    print(json.dumps({"initial_training": initial, "test_count": len(rows),
                      "mae": mae(rows), "rows": rows}, indent=2))
