"""Pure humidifier ownership and retry rules. Times are epoch seconds, humidity is % RH."""
from dataclasses import asdict, dataclass
from math import inf

from .humidity_policy import Cap


VERSION = 1
HOLD_S = DEVICE_WAIT_S = 30 * 60  # Step back after an owner change; wait after the device returns to auto.
SPACING_S = 10 * 60  # Minimum time between two new writes.
RETRY_S = 120  # Wait this long for an echo before trying again.
ATTEMPTS = 2  # Sends per value before giving up until the target changes.
OWN_TTL_S = 15 * 60  # Values we sent stay ours this long after the last send.
MANUAL_MODES = tuple(f"manual_{n}" for n in range(1, 6))


@dataclass(frozen=True)
class Reading:
    available: bool  # False: missing, unknown, unavailable or restored
    on: bool = False
    mode: str | None = None  # Lower case; the caller passes "auto" for devices without modes.
    target: int | None = None
    current: float | None = None
    low: int = 0
    high: int = 100
    restorable: tuple[str, ...] = ()  # Confirmed capabilities, never an inferred "auto".
    user_at: float | None = None
    reported_at: float | None = None

    @property
    def valid_target(self):
        return (self.available and type(self.target) is int
                and 0 <= self.low <= self.target <= self.high <= 100)


@dataclass(frozen=True)
class Decision:
    reason: str
    send: int | None = None  # Write this now (only when writable).
    retry: bool = False
    would_send: int | None = None  # What automatic control would write while only recording.
    gave_up: int | None = None  # Set once, when a value is abandoned.
    mode: str | None = None  # Proposed instead of a target. Requires write permission too.


def _int(value):
    if type(value) is int:
        return value
    raise ValueError(value)


def _time(value):
    if type(value) in (int, float) and -inf < value < inf:
        return value
    raise ValueError(value)


def _flag(value):
    if type(value) is bool:
        return value
    raise ValueError(value)


def _maybe(check, value):
    return None if value is None else check(value)


@dataclass(frozen=True)
class ModeControl:
    """A temporary switch from one known manual speed. Never operate the power switch."""
    original: str | None = None
    pending: str | None = None
    at: float = 0
    attempts: int = 0
    blocked_trip: float | None = None

    def __post_init__(self):
        if ((self.original is not None and self.original not in MANUAL_MODES)
                or (self.pending is not None and (not self.original or self.pending not in ("auto", self.original)))
                or not 0 <= _int(self.attempts) <= ATTEMPTS or bool(self.attempts) != bool(self.pending)
                or _time(self.at) < 0 or (self.blocked_trip is not None and
                                         (self.original or _time(self.blocked_trip) < 0))):
            raise ValueError("Invalid saved humidifier mode")


class HumidifierCore:
    """Who owns the humidifier target, what we sent, and when we may write again."""

    def __init__(self, entity_id, saved=None, *, mode_binding=None):
        self.entity_id = entity_id
        self.mode_binding = mode_binding
        self._snapshot = None
        self._reset()
        if (isinstance(saved, dict) and saved.get("version") == VERSION and saved.get("entity_id") == entity_id
                and saved.get("mode_binding", mode_binding) == mode_binding):
            try:
                self._load(saved)
            except (KeyError, TypeError, ValueError):
                self._reset()

    def _reset(self):
        self.monitoring = False
        self.owner = self.last_seen = self.gave_up = None
        self.own = []
        self.own_until = self.last_write_at = self.hold_until = self.auto_since = None
        self.sent = None
        self.away = None  # The exact target we requested for occupancy, not for the weather.
        self.left_auto = False
        self.cap = None
        self.mode = ModeControl()

    def _load(self, saved):
        own = saved["own"]
        if not isinstance(own, list):
            raise ValueError(own)
        sent = saved["sent"]
        if sent is not None:
            sent = {"value": _int(sent["value"]), "at": _time(sent["at"]), "attempts": _int(sent["attempts"])}
        cap = saved["cap"]
        if cap is not None:
            if not isinstance(cap, dict):
                raise ValueError("Invalid humidity cap")
            window = cap.get("window")
            if window is not None and not isinstance(window, str):
                raise ValueError(window)
            cap = Cap(_int(cap["value"]), _time(cap["at"]), _maybe(_time, cap.get("outside")), window,
                      _maybe(_int, cap.get("correction")))
        self.monitoring = _flag(saved["monitoring"])
        self.owner = _maybe(_int, saved["owner"])
        self.last_seen = _maybe(_int, saved["last_seen"])
        self.own = [_int(value) for value in own]
        self.own_until = _maybe(_time, saved["own_until"])
        self.sent = sent
        self.away = _maybe(_int, saved.get("away"))
        self.gave_up = _maybe(_int, saved["gave_up"])
        self.last_write_at = _maybe(_time, saved["last_write_at"])
        self.hold_until = _maybe(_time, saved["hold_until"])
        self.left_auto = _flag(saved["left_auto"])
        self.auto_since = _maybe(_time, saved["auto_since"])
        self.cap = cap
        self.mode = ModeControl()
        if self.mode_binding and saved.get("mode_binding") == self.mode_binding:
            self.mode = ModeControl(**saved["mode_control"])
            if self.mode.original and (self.owner is None or not 0 <= self.owner <= 100):
                raise ValueError("Missing owner for saved mode")

    def to_dict(self):
        return {
            "version": VERSION,
            "entity_id": self.entity_id,
            "monitoring": self.monitoring,
            "owner": self.owner,
            "last_seen": self.last_seen,
            "own": list(self.own),
            "own_until": self.own_until,
            "sent": dict(self.sent) if self.sent else None,
            "away": self.away,
            "gave_up": self.gave_up,
            "last_write_at": self.last_write_at,
            "hold_until": self.hold_until,
            "left_auto": self.left_auto,
            "auto_since": self.auto_since,
            **({"mode_binding": self.mode_binding, "mode_control": asdict(self.mode)}
               if self.mode_binding else {}),
            "cap": None if self.cap is None else {
                "value": self.cap.value, "at": self.cap.at, "outside": self.cap.outside,
                "window": self.cap.window, "correction": self.cap.correction},
        }

    def _gate(self, reading, now):
        if not reading.on or reading.mode not in (None, "auto"):
            self.left_auto, self.auto_since = True, None
        elif reading.mode == "auto" and self.left_auto:
            self.left_auto, self.auto_since = False, now

    def _expire_own(self, now):
        if self.sent is None and self.own_until is not None and now > self.own_until:
            self.own, self.own_until = [], None
            if self.away != self.last_seen:
                self.away = None

    def start(self, reading, now):
        self.monitoring = True
        self._expire_own(now)
        if reading.available:
            self._gate(reading, now)
        if self.away is not None or self.mode.original:
            # Observe the first reading against the saved setback, even if startup
            # is offline. A different target still belongs to the owner.
            return
        if reading.valid_target:
            self.last_seen = reading.target
            if reading.target not in self.own:
                self.owner = reading.target
        else:
            # The next usable reading is adopted as the owner's value, without a hold.
            self.last_seen = None

    def stop(self):
        self.monitoring = False
        if self.away is None and not self.mode.original:
            self.last_seen = None
        self.hold_until = self.sent = self.gave_up = None

    def holding(self, now):
        return self.hold_until is not None and now < self.hold_until

    def observe(self, reading, now):
        """Classify a device report: owner, confirmed, own_echo, late_echo or None."""
        if not reading.available:
            return None
        self._gate(reading, now)
        self._expire_own(now)
        target = reading.target
        if not reading.valid_target or target == self.last_seen:
            return None
        if self.last_seen is None:
            self.last_seen = target
            if target not in self.own:
                self.owner = target
            return None
        self.last_seen = target
        if self.sent is not None and target == self.sent["value"]:
            self.own, self.own_until, self.sent, self.gave_up = [], None, None, None
            if target != self.away:
                self.away = None
            return "late_echo" if self.holding(now) else "confirmed"
        if target in self.own:
            return "late_echo" if self.holding(now) else "own_echo"
        self.owner = target
        self.away = None
        self.hold_until = now + HOLD_S
        self.sent = self.gave_up = None
        return "owner"

    def relinquish(self, reading, departure):
        """A power, mode or target override ends both parts of the temporary adjustment."""
        self.mode = ModeControl(blocked_trip=departure)
        self.away = self.sent = self.gave_up = self.own_until = None
        self.own = []
        if reading.valid_target:
            self.owner = self.last_seen = reading.target

    def _mode_decision(self, reading, target, now, reason, departure, owner_change):
        mode, original = reading.mode, self.mode.original
        if self.mode.blocked_trip is not None:
            if self.mode.blocked_trip == departure:
                return Decision("manual_override")
            self.mode = ModeControl()
        user = reading.user_at is not None and reading.user_at >= (departure or self.mode.at)
        changed = mode not in (None, "auto") and not (self.mode.pending and mode == original)
        expired = self.mode.pending == "auto" and now - self.mode.at >= OWN_TTL_S
        if ((original and (not reading.on or changed or user or expired or owner_change))
                or (departure is not None and (not reading.on or mode == "sleep"
                                               or (mode in MANUAL_MODES and (user or self.away is not None))))):
            self.relinquish(reading, departure)
            return Decision("manual_override")
        # New targets count as manual changes even if the mode has not arrived yet.
        if mode is None or not reading.valid_target or target is None or self.owner is None:
            return Decision("no_owner")
        if original and original not in reading.restorable:
            return Decision("no_owner")
        if self.mode.pending == mode:
            if mode == "auto":
                # Only our own confirmed switch bypasses the 30-minute auto wait.
                self.left_auto, self.auto_since = False, None
                self.mode = ModeControl(original, at=self.mode.at)
            else:
                self.mode = ModeControl()
                return Decision("steady")
        if self.holding(now):
            return Decision("hold")
        if self.mode.pending:
            if now - self.mode.at < RETRY_S:
                return Decision("waiting_echo")
            if self.mode.pending == original:
                # A lost speed confirmation must not disable weather control forever.
                if now - self.mode.at >= OWN_TTL_S:
                    self.mode = ModeControl()
                    return None
                if target != reading.target and reason != "saving":
                    return None
            if self.mode.attempts >= ATTEMPTS:
                return Decision("mode_failed")
        if mode in reading.restorable:
            if (reason == "saving" and departure is not None and reading.on and target < reading.target
                    and not self.sent and reading.low <= target <= min(reading.high, self.owner)):
                return Decision("switch_auto", mode="auto")
            return Decision("waiting_echo") if self.mode.pending else None
        if not original:
            return None
        if reason in ("home", "unknown", "outside_hours"):
            # Don't restore speed on top of a delayed setback or an unconfirmed cap.
            if reading.target == target:
                if self.own_until is not None and now < self.own_until and self.own:
                    return Decision("waiting_echo")
                if self.sent is not None and self.sent["value"] != target:
                    # The unconfirmed lowering expired while we were waiting to return.
                    self.sent = self.away = None
                    self._expire_own(now)
                return Decision("restore_mode", mode=original)
        if self.mode.pending:
            return Decision("waiting_echo")
        return None

    def decide(self, reading, target, now, *, writable, away_reason=None, departure=None, owner_change=False):
        if not reading.available:
            return Decision("unavailable")
        if self.mode_binding:
            decision = self._mode_decision(reading, target, now, away_reason, departure, owner_change)
            if decision is not None:
                return decision
        if (not reading.valid_target or self.owner is None or target is None
                or not reading.low <= target <= min(reading.high, self.owner)):
            return Decision("no_owner")
        if not reading.on or reading.mode != "auto" or self.left_auto:
            return Decision("device_off_auto")
        if self.auto_since is not None and now - self.auto_since < DEVICE_WAIT_S:
            return Decision("device_wait")
        if self.hold_until is not None:
            if now < self.hold_until:
                return Decision("hold")
            self.hold_until = None
        if self.sent is not None and self.sent["value"] != target:
            self.sent = None  # Replaced by a newer target.
        if self.sent is not None:
            value = self.sent["value"]
            if now - self.sent["at"] < RETRY_S:
                return Decision("waiting_echo")
            if self.sent["attempts"] < ATTEMPTS:
                return self._write("retry", value, writable, retry=True)
            self.gave_up, self.sent = value, None
            return Decision("gave_up", gave_up=value)
        if self.gave_up != target:
            self.gave_up = None
        if target == reading.target:
            return Decision("steady")
        if self.gave_up is not None:
            return Decision("gave_up")
        # Do not keep a confirmed away setback after arrival or when the room dries out.
        # An identical target chosen by the owner or the weather never earns this exception.
        releasing = self.away is not None and reading.target == self.away
        if not releasing and self.last_write_at is not None and now - self.last_write_at < SPACING_S:
            return Decision("spacing")
        return self._write("lower" if target < self.owner else "restore", target, writable)

    @staticmethod
    def _write(reason, value, writable, retry=False):
        if writable:
            return Decision(reason, send=value, retry=retry)
        return Decision(reason, would_send=value)

    def sending(self, value, now, *, retry, away=False):
        self._snapshot = self.to_dict()
        if away:
            self.away = value
        if value not in self.own:
            self.own.append(value)
        self.own_until = now + OWN_TTL_S
        if retry and self.sent is not None and self.sent["value"] == value:
            self.sent["attempts"] += 1
            self.sent["at"] = now
        else:
            self.sent = {"value": value, "at": now, "attempts": 1}
            self.last_write_at = now
        self.gave_up = None

    def sending_mode(self, reading, mode, now):
        self._snapshot = self.to_dict()
        original = self.mode.original or reading.mode
        attempts = self.mode.attempts + 1 if self.mode.pending == mode else 1
        self.mode = ModeControl(original, mode, now, attempts)

    def cancel_sending(self):
        if self._snapshot is not None:
            self._load(self._snapshot)
            self._snapshot = None
