import json
import sqlite3
import unittest

from forecast_backtest import HORIZON, History
from forecast_shadow import PLACEMENT_START, initialize, issue, settle


class ShadowTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.t = PLACEMENT_START + 3 * HORIZON
        self.control = ("heat", 24.5, "auto")
        self.walls = [(PLACEMENT_START, (23., self.control))]

    def history(self, start, end):
        rooms = [(PLACEMENT_START + i * HORIZON, 21 + 0.1 * i) for i in range(5)]
        return {"room": History([(t, v) for t, v in rooms if start <= t <= end]),
                "wall": History(self.walls), "sun": History([(start, False)]),
                "weather": History([(start, (4., 90.))])}

    def row(self):
        return self.db.execute("SELECT status,data,result FROM forecasts").fetchone()

    def test_issue_once_then_settle_only_when_due(self):
        issue(self.db, self.t, reader=self.history, clock=lambda: self.t + 0.4)
        status, original, result = self.row()
        self.assertEqual((status, result), ("pending", None))
        self.assertEqual(json.loads(original)["training"], 2)
        issue(self.db, self.t + 1, reader=self.history, clock=lambda: self.t + 1)
        settle(self.db, self.t + HORIZON, reader=self.history)
        self.assertEqual(self.row(), ("pending", original, None))
        settle(self.db, self.t + HORIZON + 60, reader=self.history)
        status, unchanged, result = self.row()
        self.assertEqual((status, unchanged), ("scored", original))
        self.assertEqual(json.loads(result)["error"]["persistence"], -0.1)
        self.assertEqual(json.loads(result)["observed_at"], self.t + HORIZON)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM forecasts").fetchone()[0], 1)

    def test_manual_change_excludes_even_if_restored(self):
        issue(self.db, self.t, reader=self.history, clock=lambda: self.t)
        self.walls += [(self.t + 10, (23., ("heat", 24., "auto"))),
                       (self.t + 20, (23., self.control))]
        settle(self.db, self.t + HORIZON + 60, reader=self.history)
        self.assertEqual(self.row()[0], "excluded")

    def test_never_backfill_a_missed_forecast(self):
        issue(self.db, self.t + 200, reader=self.history, clock=lambda: self.t + 200)
        issue(self.db, self.t, reader=self.history, clock=lambda: self.t + HORIZON)
        self.assertIsNone(self.row())


if __name__ == "__main__":
    unittest.main()
