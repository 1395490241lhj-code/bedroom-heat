"""Issue prospective 30-minute forecasts and score them in a private study DB."""

import argparse
import json
import os
import sqlite3
import time
from bisect import bisect_right
from pathlib import Path

from forecast_backtest import HORIZON, ROOM_AGE, Origin, make_origin, outcome, predict, read_history, timestamp


STUDY = Path("/config/.bedroom-heat-study")
PLACEMENT_START = timestamp(os.environ.get("BEDROOM_HEAT_PLACEMENT_START", "1970-01-01T00:00+00:00"))


def initialize(db):
    db.execute("CREATE TABLE IF NOT EXISTS runner (id INTEGER PRIMARY KEY, last_tick REAL, ticks INTEGER)")
    db.execute("""CREATE TABLE IF NOT EXISTS forecasts (
        slot INTEGER PRIMARY KEY, origin INTEGER NOT NULL, due INTEGER NOT NULL,
        written REAL NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL,
        scored_at REAL, result TEXT)""")


def issue(db, now, bootstrap=False, reader=read_history, clock=time.time):
    slot = now // HORIZON * HORIZON
    if not bootstrap and now - slot > 90:
        return
    if db.execute("SELECT 1 FROM forecasts WHERE slot=?", (slot,)).fetchone():
        return
    start = max(PLACEMENT_START, slot - 7 * 86400)
    h = reader(start, now)
    origin = make_origin(h, now)
    data = {"bootstrap": bootstrap, "version": 1}
    status = "skipped"
    if origin is None:
        data["reason"] = "ineligible inputs or heat/auto not selected"
    else:
        training = []
        for t in range(start + HORIZON, now - HORIZON + 1, HORIZON):
            past = make_origin(h, t)
            if past is not None:
                value = outcome(h, past)
                if value is not None:
                    training.append((past, value))
        if training:
            data.update(room=origin.room, features=origin.features, daylight=origin.daylight,
                        control=origin.control, training=len(training), forecasts=predict(origin, training))
            status = "pending"
        else:
            data["reason"] = "no resolved training windows"
    written = clock()
    if not now <= written < now + 90:
        return
    with db:
        db.execute("INSERT OR IGNORE INTO forecasts VALUES (?,?,?,?,?,?,NULL,NULL)",
                   (slot, now, now + HORIZON, written, status, json.dumps(data)))


def settle(db, now, reader=read_history):
    # Give the recorder and in-progress sensor reads time to commit.
    pending = db.execute("SELECT slot,origin,due,data FROM forecasts WHERE status='pending' "
                         "AND due<=? ORDER BY due", (now - 60,)).fetchall()
    for slot, t, due, payload in pending:
        data = json.loads(payload)
        origin = Origin(t, data["room"], tuple(data["features"]), data["daylight"], tuple(data["control"]))
        h = reader(t - ROOM_AGE, due)
        value = outcome(h, origin)
        control_at_start = h["wall"].at(t, 120 * 60)
        status = "excluded"
        if control_at_start is None or control_at_start[1] != origin.control:
            result = {"reason": "missing or revised origin control"}
        elif any(w is None or w[1] != origin.control for w in h["wall"].between(t, due)):
            result = {"reason": "control changed or unavailable"}
        elif value is None:
            result = {"reason": "missing or interrupted bedroom readings"}
        else:
            status = "scored"
            times = h["room"].times
            observed_at = times[bisect_right(times, due) - 1]
            result = {"actual": value, "observed_at": observed_at, "error": {k: round(v - value, 4)
                      for k, v in data["forecasts"].items()}}
        with db:
            db.execute("UPDATE forecasts SET status=?, scored_at=?, result=? "
                       "WHERE slot=? AND status='pending'",
                       (status, now, json.dumps(result), slot))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", action="store_true", help="Issue the first forecast immediately")
    args = parser.parse_args()
    os.umask(0o077)
    db = sqlite3.connect(STUDY / "forecasts-v1.sqlite3", timeout=20)
    try:
        initialize(db)
        now = int(time.time())
        first = args.start and not db.execute("SELECT 1 FROM forecasts LIMIT 1").fetchone()
        issue(db, now, bootstrap=first)
        settle(db, int(time.time()))
        with db:
            db.execute("INSERT INTO runner VALUES (1,?,1) ON CONFLICT(id) DO UPDATE "
                       "SET last_tick=excluded.last_tick,ticks=ticks+1", (time.time(),))
    finally:
        db.close()
