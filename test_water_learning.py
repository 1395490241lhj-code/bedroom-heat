"""Water usage is descriptive only. Synthetic percentages and times, no HA."""
import json
import unittest

from custom_components.bedroom_heat.water_learning import WaterLearning


class WaterLearningTests(unittest.TestCase):
    def setUp(self):
        self.learning = WaterLearning()
        self.mode = "manual_3"
        self.start = 1_800_000_000

    def step(self, minute, level, stamp=None):
        return self.learning.observe(self.start + minute * 60, level,
                                     self.start + (minute if stamp is None else stamp) * 60, self.mode)

    def levels(self, start, length, level):
        for minute in range(start, start + length):
            self.step(minute, level)

    def count(self):
        return self.learning.attributes()["water_samples"]

    def normal(self):
        self.levels(0, 10, 100)
        self.levels(10, 60, 90)
        self.assertFalse(self.step(70, 80))
        self.assertFalse(self.step(71, 80, 70))
        self.assertTrue(self.step(72, 80, 70))

    def test_pending_interval_is_neither_reported_nor_saved(self):
        self.levels(0, 5, 100)
        self.levels(5, 30, 90)
        self.step(35, 80)
        self.assertEqual(self.learning.attributes(), {"learning_status": "waiting", "water_samples": 0,
                                                       "water_rates": {}})
        self.assertEqual(self.learning.dump(), {})
        self.learning = WaterLearning.load(self.learning.dump())
        self.levels(36, 60, 80)
        self.assertFalse(self.step(96, 70))
        self.assertEqual(self.count(), 0)

    def test_known_modes_and_independent_bad_records(self):
        modes = ("auto", "sleep", *(f"manual_{i}" for i in range(1, 6)))
        saved = {key: [[10, 1800]] for key in modes}
        with_bad = saved | {"unknown": [[10, 1800]], "manual_9": [[10, 1800]], "other": []}
        restored = WaterLearning.load(with_bad)
        self.assertEqual(restored.dump(), saved)
        self.assertEqual(restored.attributes()["water_samples"], len(modes))
        saved["auto"][0][0] = 2
        self.assertEqual(restored.dump()["auto"], [[10, 1800]])
        self.assertNotIn("auto", WaterLearning.load(with_bad).dump())
        self.assertIn("sleep", WaterLearning.load(with_bad).dump())

    def test_only_intervals_between_two_confirmed_transitions(self):
        self.normal()
        for minute in range(73, 100):
            self.assertFalse(self.step(minute, 80, 70))
        self.levels(100, 10, 70)
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.learning.attributes()["water_rates"][self.mode],
                         {"points_per_hour": 13.33, "samples": 2, "hours": 1.5})
        self.assertEqual("recording", self.learning.attributes()["learning_status"])

    def test_refill_zero_plateau_and_rebound_do_not_create_samples(self):
        self.levels(0, 5, 20)
        self.levels(5, 60, 10)
        self.levels(65, 20, 0)
        self.levels(85, 30, 100)
        self.levels(115, 60, 90)
        self.step(175, 80)
        self.step(176, 90)
        self.levels(177, 60, 90)
        self.levels(237, 10, 80)
        self.assertEqual(self.count(), 0)

    def test_no_cross_mode_or_offline_interval(self):
        for mode in ("manual_5", "sleep", "auto", "invalid", None):
            with self.subTest(mode=mode):
                self.setUp()
                self.levels(0, 10, 100)
                self.levels(10, 50, 90)
                self.mode = mode
                self.step(60, 90, 59)
                self.mode = "manual_3"
                self.levels(61, 10, 90)
                self.levels(71, 10, 80)
                self.assertEqual(self.count(), 0)

    def test_separate_modes_accumulate_independently(self):
        self.normal()
        self.mode = "auto"
        self.levels(73, 3, 80)
        self.levels(76, 120, 70)
        self.levels(196, 5, 60)
        rates = self.learning.attributes()["water_rates"]
        self.assertEqual(rates["auto"]["points_per_hour"], 5)
        self.assertEqual(rates["manual_3"]["points_per_hour"], 10)

    def test_no_bridge_across_sensor_gap_or_clock_discontinuity(self):
        for args in ((40, None), (40, float("nan")), (40, -1), (40, 101), (40, True),
                     (40, 90, 41), (40, 90, 38), (38, 90), (40, 80, 39), (40, 90, -200)):
            with self.subTest(args=args):
                self.setUp()
                self.levels(0, 10, 100)
                self.levels(10, 30, 90)
                self.step(*args)
                self.levels(41, 30, 90)
                self.levels(71, 10, 80)
                self.assertEqual(self.count(), 0)
        self.setUp()
        self.levels(0, 10, 90)
        self.levels(10, 30, 80)
        self.levels(70, 10, 70)
        self.assertEqual(self.count(), 0)

    def test_fast_drain_and_outlier_jumps_are_excluded(self):
        self.levels(0, 5, 100)
        self.levels(5, 120, 90)
        self.levels(125, 10, 30)
        self.levels(135, 5, 20)
        self.levels(140, 5, 10)
        self.assertEqual(self.count(), 0)

    def test_small_decrements_accumulate(self):
        for minute in range(126):
            self.step(minute, 99 - minute // 10)
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.learning.attributes()["water_rates"][self.mode]["points_per_hour"], 6)

    def test_regular_fine_grained_reports_do_not_postpone_confirmation(self):
        for minute in range(64):
            self.step(minute, 99 - minute / 4)
        self.assertEqual(self.count(), 3)
        self.assertEqual(self.learning.attributes()["water_rates"][self.mode]["points_per_hour"], 15)

    def test_restart_does_not_reuse_last_segment(self):
        self.normal()
        saved = self.learning.dump()
        before = self.learning.attributes()
        self.learning = WaterLearning.load(json.loads(json.dumps(saved)))
        self.assertEqual(before["water_rates"], self.learning.attributes()["water_rates"])
        self.levels(73, 60, 80)
        self.levels(133, 5, 70)
        self.assertEqual(self.count(), 1)
        self.levels(138, 60, 70)
        self.levels(198, 4, 60)
        self.assertEqual(self.count(), 2)
        self.assertEqual(len(saved["manual_3"]), 1)

    def test_bounded_window_and_defensive_store(self):
        for cycle in range(30):
            start = cycle * 70
            self.levels(start, 5, 100)
            self.levels(start + 5, 60, 90)
            self.levels(start + 65, 5, 80)
        self.assertEqual(self.count(), 24)
        for bad in (None, True, [], {"junk": [[10, 3600]]}, {"auto": 123}, {"auto": [None]},
                    {"auto": [[10, 3600]] * 25}, {"auto": [[1, 3600]]}, {"auto": [[10]]},
                    {"auto": [[10, float("nan")]]}, {"auto": [[10, True]]}, {"auto": [[30, 60]]},
                    {"auto": [[10, 10**500]]}, {"auto": [["10", 3600]]}):
            self.assertEqual(WaterLearning.load(bad).attributes()["water_samples"], 0)


if __name__ == "__main__":
    unittest.main()
