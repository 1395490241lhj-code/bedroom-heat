"""Local household occupancy from explicit, ordered HomeKit button presses."""
from datetime import datetime

MAX_SIGNAL_AGE = 30
ROOM_READING_AGE = 10 * 60
MAX_ARRIVALS = 40
# A second last-person departure this long after the first means an arrival was missed.
REPEAT_DEPARTURE = 4 * 3600
LABELS = {"unknown": "未知", "home": "有人在家", "away": "全家离家"}


def button_time(before, after, now):
    if (not before or not after or before.state == after.state or before.state == "unavailable"
            or after.attributes.get("restored")):
        return None
    try:
        pressed = datetime.fromisoformat(after.state)
    except (TypeError, ValueError):
        return None
    if pressed.tzinfo is None:
        return None
    timestamp = pressed.timestamp()
    return timestamp if 0 <= now - timestamp <= MAX_SIGNAL_AGE else None


class HouseholdPresence:
    def __init__(self, stored=None):
        stored = stored or {}
        state = stored.get("state")
        self.state = state if state in LABELS else "unknown"
        self.last_signal = stored.get("last_signal", 0)
        self.departed = stored.get("departed")
        self.arrivals = list(stored.get("arrivals", []))[-MAX_ARRIVALS:]

    def record(self, state, stamp, room, room_at, expected, *, left=None, renew=False):
        """Return True for a transition. renew=True also accepts a late repeat departure."""
        self.last_signal = stamp
        if self.state == state and not (renew and state == "away" and self.departed is not None
                                        and stamp - self.departed >= REPEAT_DEPARTURE):
            return False
        self.state = state
        if state == "away":
            self.departed = stamp
        else:
            fresh = room is not None and room_at is not None and 0 <= stamp - room_at <= ROOM_READING_AGE
            self.arrivals.append({"at": stamp, "left": left if left is not None else self.departed, "expected": expected,
                                  "room": room if fresh else None, "room_at": room_at if fresh else None})
            self.arrivals = self.arrivals[-MAX_ARRIVALS:]
        return True

    def arrival_since(self, left):
        if self.state == "home" and self.arrivals and self.arrivals[-1]["at"] >= left:
            return self.arrivals[-1]["at"]
        return None

    def store_fields(self):
        if self.state == "unknown":
            return {}
        return {"presence": {"state": self.state, "last_signal": self.last_signal,
                             "departed": self.departed, "arrivals": self.arrivals}}
