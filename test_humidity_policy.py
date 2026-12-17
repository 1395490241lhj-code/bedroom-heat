"""Standalone offline checks: python3 -B -m unittest test_humidity_policy."""
import unittest

from custom_components.bedroom_heat.humidity_policy import (Cap, capped_target, cold_cap, correction, dew_limit,
                                                            next_cap)

OLD, LOW_E = "老式双层", "Low-E"
TEMPS = (5, 0, -5, -10, -15, -20, -25, -30, -35)
H = 3600


class ColdCapTests(unittest.TestCase):
    def test_limits_and_caps_match_the_design_table(self):
        self.assertEqual([round(dew_limit(t, OLD)) for t in TEMPS], [69, 62, 55, 49, 44, 39, 34, 30, 27])
        self.assertEqual([cold_cap(t, OLD) for t in TEMPS], [60, 55, 50, 40, 35, 30, 25, 25, 20])
        self.assertEqual([round(dew_limit(t, LOW_E)) for t in TEMPS], [81, 76, 71, 67, 63, 59, 55, 52, 48])
        self.assertEqual([cold_cap(t, LOW_E) for t in TEMPS], [75, 70, 65, 60, 55, 50, 50, 45, 40])

    def test_correction_is_bounded_and_the_cap_never_negative(self):
        self.assertEqual([cold_cap(-5, OLD, c) for c in (5, 9, -20, -30)], [55, 55, 30, 30])
        self.assertEqual(cold_cap(-40, OLD, -20), 0)
        self.assertEqual(cold_cap(-5, "unknown"), cold_cap(-5, OLD))

    def test_first_reading_is_used_as_is_and_cooling_lowers_at_once(self):
        state, cap, why = next_cap(None, 0.0, 100, 100, OLD, 0)
        self.assertEqual((state, cap, why), (Cap(55, 100), 55, "fresh"))
        self.assertEqual(next_cap(state, -2.0, 200, 200, OLD, 0)[:2], (Cap(50, 200), 50))

    def test_warming_needs_one_more_degree(self):
        self.assertEqual(next_cap(Cap(50, 0), -1.0, 100, 100, OLD, 0)[1], 50)
        self.assertEqual(next_cap(Cap(50, 0), 0.0, 100, 100, OLD, 0)[1], 55)

    def test_missing_or_stale_weather(self):
        last = Cap(55, 0)
        self.assertEqual(next_cap(last, -30.0, -1, 2 * H, OLD, 0), (last, 55, "kept"))   # 2 h + 1 s old
        self.assertEqual(next_cap(last, None, None, 12 * H, OLD, 0), (last, 55, "kept"))
        self.assertEqual(next_cap(last, None, None, 12 * H + 1, OLD, 0), (last, 45, "fallback"))
        self.assertEqual(next_cap(Cap(40, 0), None, None, 13 * H, OLD, 0)[1:], (40, "fallback"))
        for outside, reported in ((float("nan"), 0), (True, 0), (0.0, 10)):   # 10 is in the future
            self.assertEqual(next_cap(None, outside, reported, 0, OLD, 0), (None, 45, "missing"))
        self.assertEqual(next_cap(None, 0.0, 0, 2 * H, OLD, 0)[2], "fresh")

    def test_target_never_rises_above_the_owner_and_stays_in_device_range(self):
        self.assertEqual(capped_target(55, 50, 1, 70), 50)
        self.assertEqual(capped_target(40, 55, 1, 70), 40)
        self.assertEqual(capped_target(55, 20, 30, 70), 30)
        self.assertIsNone(capped_target(25, 20, 30, 70))
        self.assertIsNone(capped_target(55, 20, 60, 40))


    def test_a_settings_change_applies_at_once_even_when_it_raises_the_cap(self):
        state, cap, _ = next_cap(None, -5.0, 0, 0, OLD, -5)
        self.assertEqual(cap, 45)
        self.assertEqual(next_cap(state, -5.0, 60, 60, OLD, 0)[1], 50)          # correction raised
        self.assertEqual(next_cap(state, -5.0, 60, 60, LOW_E, -5)[1], 60)       # window changed
        kept, cap, why = next_cap(state, None, None, H, OLD, 0)                  # stale weather
        self.assertEqual((cap, why, kept.at), (50, "kept", 0))
        self.assertEqual(next_cap(state, None, None, 13 * H, OLD, 5)[1:], (45, "fallback"))

    def test_stored_correction_must_be_a_whole_number_in_range(self):
        self.assertEqual([correction(v) for v in (-5, -5.0, 5, -20)], [-5, -5, 5, -20])
        for bad in (-5.5, 6, -21, True, "1", None, float("nan"), float("inf")):
            self.assertEqual(correction(bad), 0)


class AwayTests(unittest.TestCase):
    def test_sensor_validation_keeps_water_and_humidity_distinct(self):
        from custom_components.bedroom_heat.humidity_policy import percent_reading

        self.assertEqual(percent_reading("0", "%", None, water=True), 0)
        self.assertEqual(percent_reading("99.1", "%", "humidity"), 99.1)
        for v in ("unknown", "NaN", -1, "100.1", True, None, float("inf")):
            self.assertIsNone(percent_reading(v, "%", None))
        self.assertIsNone(percent_reading(50, "°C", None))
        self.assertIsNone(percent_reading(50, "%", "battery", water=True))
        self.assertIsNone(percent_reading(50, "%", "humidity", water=True))
        self.assertIsNone(percent_reading(50, "%", "water"))

    def test_only_confirmed_today_and_daytime_can_save(self):
        from custom_components.bedroom_heat.humidity_policy import away_target

        for presence, today, hour, reason in (("unknown", True, 10, "unknown"), ("home", True, 10, "home"),
                                             ("away", False, 8, "unknown"), ("away", True, 7, "outside_hours"),
                                             ("away", True, 17, "outside_hours")):
            self.assertEqual(away_target(55, 1, 40, 50, presence, today, hour, True), (55, reason))

    def test_hysteresis_owner_cold_limit_and_device_minimum(self):
        from custom_components.bedroom_heat.humidity_policy import away_target

        def choose(room, active=False, base=55, minimum=1, floor=40):
            return away_target(base, minimum, floor, room, "away", True, 8, active)
        self.assertEqual(choose(45.99), (55, "waiting"))
        self.assertEqual(choose(46), (43, "saving"))
        self.assertEqual(choose(43.1, True), (43, "saving"))
        self.assertEqual(choose(43, True), (55, "near_floor"))
        self.assertEqual(choose(52, floor=45), (48, "saving"))
        self.assertEqual(choose(51, minimum=45), (55, "limited"))
        self.assertEqual(choose(51, base=40), (40, "limited"))
        self.assertEqual(choose(39, True, base=35), (35, "limited"))
        self.assertEqual(choose(None, True), (55, "stale"))
        self.assertEqual(choose(55, base=None), (None, "limited"))

if __name__ == "__main__":
    unittest.main()
