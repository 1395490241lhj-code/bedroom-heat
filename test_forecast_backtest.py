import unittest

from forecast_backtest import HORIZON, ROOM_AGE, History, make_origin, normalize, outcome, predict, replay


class ForecastTests(unittest.TestCase):
    def setUp(self):
        self.t = HORIZON
        self.end = 2 * HORIZON
        self.control = ("heat", 24.5, "auto")
        self.h = {
            "room": History([(0, 21.), (self.t, 21.4), (self.end, 21.5)]),
            "wall": History([(0, (23., self.control))]),
            "weather": History([(0, (4., 30.))]),
            "sun": History([(0, False)]),
        }

    def test_as_of_and_freshness(self):
        origin = make_origin(self.h, self.t)
        self.assertEqual(origin.room, 21.4)
        self.assertAlmostEqual(origin.features[0], 0.4)
        self.assertEqual(outcome(self.h, origin), 21.5)
        self.assertIsNone(make_origin(self.h, self.t + ROOM_AGE + 1))
        self.assertIsNone(normalize("room", "nan", {"unit_of_measurement": "°C"}))
        self.assertIsNone(normalize("room", "71", {"unit_of_measurement": "°F"}))

    def test_interrupted_window_and_sensor_relocation(self):
        self.h["wall"] = History([(0, (23., self.control)),
                                  (self.t + 1, (23., ("heat", 24.5, "medium"))),
                                  (self.end - 1, (23., self.control))])
        self.assertIsNone(outcome(self.h, make_origin(self.h, self.t)))
        self.h["room"] = History([(self.t, 21.4), (self.end, 21.5)])
        self.assertIsNone(make_origin(self.h, self.t))
        self.h["room"] = History([(0, 21.), (self.t - 1, None), (self.t, 21.4)])
        self.assertIsNone(make_origin(self.h, self.t))

    def test_unresolved_labels_are_rejected(self):
        origin = make_origin(self.h, self.t)
        with self.assertRaises(ValueError):
            predict(origin, [(origin, 21.5)])

    def test_test_outcome_cannot_affect_its_own_prediction(self):
        def forecast(last_value):
            self.h["room"] = History([(0, 21.), (self.t, 21.4),
                                      (self.end, 21.5), (self.end + HORIZON, last_value)])
            count, rows = replay(self.h, 0, self.end, self.end + HORIZON)
            self.assertEqual((count, len(rows)), (1, 1))
            return rows[0]["ridge"]

        self.assertEqual(forecast(21.8), forecast(27.))


if __name__ == "__main__":
    unittest.main()
