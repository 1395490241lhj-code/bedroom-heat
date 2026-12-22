"""Local observation of tank percentage points used per hour. No control outputs."""

MODES = ("auto", "sleep", *(f"manual_{i}" for i in range(1, 6)))
WINDOW = 24
MAX_GAP = 5 * 60     # The controller normally observes the current mode each minute.
WATER_AGE = 3 * 3600
CONFIRM = 120
MIN_DROP = 5
MAX_DROP = 20


def learning_key(entry):
    return f"bedroom_heat.water_learning.{entry.entry_id}"


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _credible(drop, duration):
    return (_number(drop, MIN_DROP, MAX_DROP) and _number(duration, 15 * 60, 12 * 3600)
            and drop * 3600 <= 60 * duration)


class WaterLearning:
    """Persist completed intervals only. No dates, identity, raw history or open intervals."""

    def __init__(self):
        self._samples = {}
        self._reset()

    def _reset(self):
        self._mode = self._last = self._level = self._stamp = None
        self._anchor = self._pending = None

    @classmethod
    def load(cls, data):
        result = cls()
        if isinstance(data, dict):
            for mode in MODES:
                rows = data.get(mode)
                if (isinstance(rows, list) and 0 < len(rows) <= WINDOW
                        and all(isinstance(r, list) and len(r) == 2 and _credible(*r) for r in rows)):
                    result._samples[mode] = [tuple(r) for r in rows]
        return result

    def dump(self):
        return {mode: [list(row) for row in rows] for mode, rows in self._samples.items()}

    def attributes(self):
        rates = {}
        for mode, rows in self._samples.items():
            hours = sum(seconds for _, seconds in rows) / 3600
            rates[mode] = {
                "points_per_hour": round(sum(drop for drop, _ in rows) / hours, 2),
                "samples": len(rows),
                "hours": round(hours, 2),
            }
        return {"learning_status": "recording" if rates else "waiting",
                "water_samples": sum(map(len, self._samples.values())), "water_rates": rates}

    def observe(self, now, level, reported_at, mode):
        """Call on each tick, even when invalid. True means completed samples changed."""
        if (mode not in MODES or not _number(now, 0, 1e11) or not _number(reported_at, 0, now)
                or now - reported_at > WATER_AGE or not _number(level, 0, 100) or level == 0):
            self._reset()
            return False
        if self._mode != mode or not 0 <= now - self._last <= MAX_GAP:
            self._reset()
        elif (reported_at < self._stamp or (reported_at == self._stamp and level != self._level)
              or level > self._level or self._level - level > MAX_DROP):
            # An out-of-order, inconsistent or rising reading can hide a refill.
            self._reset()

        previous = self._level
        last = self._last
        self._mode, self._last, self._level, self._stamp = mode, now, level, reported_at
        if previous is None:
            return False
        if level < previous and reported_at < last:
            # A delayed reading cannot establish the mode at the time of a drop.
            self._anchor = self._pending = None
            return False

        changed = False
        if self._pending and now - self._pending[1] >= CONFIRM:
            # A cached value may confirm time without a rebound, never start a new interval.
            rows = self._samples.setdefault(mode, [])
            rows.append((self._anchor[0] - self._pending[0], self._pending[1] - self._anchor[1]))
            del rows[:-WINDOW]
            self._anchor, self._pending = self._pending, None
            changed = True

        if level < previous:
            # Time the interval between two falling edges. Starting at a random level
            # or at 100% would count a partial bucket or a full-tank plateau.
            point = (level, reported_at)
            if self._anchor is None:
                self._anchor = point
            elif not self._pending and self._anchor[0] - level >= MIN_DROP:
                if _credible(self._anchor[0] - level, reported_at - self._anchor[1]):
                    self._pending = point
                else:
                    self._anchor = self._pending = None
        return changed
