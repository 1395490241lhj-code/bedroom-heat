"""Standalone offline checks: python3 -B test_learning_bands.py."""
import unittest
from dataclasses import asdict

from custom_components.bedroom_heat import policy


class LearningBandTests(unittest.TestCase):
    def test_band_comes_from_start_temperature(self):
        for room, key in [(21, "75"), (22, "75"), (22.01, "60"), (23, "60"),
                          (23.01, "30"), (23.99, "30"), (24, None), (25, None),
                          (None, None), (float("nan"), None)]:
            with self.subTest(room=room):
                self.assertEqual(policy.learning_band(room), key)

    def test_migration_preserves_valid_bands_and_seeds_missing_ones(self):
        for stored in (None, [], 7, {}):
            with self.subTest(stored=stored):
                self.assertEqual(policy.validate_band_corrections(stored, 5),
                                 {"30": 5, "60": 5, "75": 5})
        stored = {"30": -10, "60": 7, "75": 20, "90": 5}
        self.assertEqual(policy.validate_band_corrections(stored),
                         {"30": -10, "60": 7, "75": 20})
        self.assertIn("90", stored)
        for bad in (False, True, None, -11, 21, "5", 5.0):
            with self.subTest(bad=bad):
                self.assertEqual(policy.validate_band_corrections({"60": bad, "75": 2}, -5),
                                 {"30": -5, "60": -5, "75": 2})
                self.assertEqual(policy.validate_band_corrections({"75": 5}, bad),
                                 {"30": 0, "60": 0, "75": 5})

    def test_lead_uses_only_the_selected_correction(self):
        corrections = {"30": -10, "60": 5, "75": 20}
        for room, trend, expected in [(23.5, None, 20), (23.5, -0.4, 30),
                                      (22.5, None, 65), (21.5, -0.5, 90),
                                      (24, None, 0), (24, -0.4, 15), (None, -0.5, 60)]:
            with self.subTest(room=room, trend=trend):
                self.assertEqual(policy.lead_minutes(room, trend, corrections), expected)

    def test_learning_changes_only_start_band_even_if_room_crossed_bands(self):
        before = {"30": -9, "60": 3, "75": 18}
        for band, end_room, after in [
            ("75", 22.4, {"30": -9, "60": 3, "75": 20}),
            ("60", 22.4, {"30": -9, "60": 8, "75": 18}),
            ("30", 23.0, {"30": -10, "60": 3, "75": 18}),
            ("60", 22.6, before),
        ]:
            trip = policy.Trip(left=1, due=2000, reached=1100, learn=True, band=band)
            with self.subTest(band=band, end_room=end_room):
                self.assertEqual(policy.learn_band_corrections(trip, end_room, before), after)
                self.assertEqual(before, {"30": -9, "60": 3, "75": 18})

    def test_unattributable_or_disabled_trips_do_not_train(self):
        corrections = {"30": -5, "60": 0, "75": 5}
        for band, mixed, learn in [(None, False, True), ("45", False, True),
                                   ("30", True, True), ("75", False, False)]:
            trip = policy.Trip(left=1, band=band, mixed=mixed, learn=learn)
            with self.subTest(band=band, mixed=mixed, learn=learn):
                self.assertEqual(policy.learn_band_corrections(trip, 22, corrections), corrections)

    def test_old_payloads_and_scalar_callers(self):
        trip = policy.Trip(**{"left": 1, "due": 2000, "reached": 800, "learn": True})
        self.assertIsNone(trip.band)
        self.assertIs(trip.mixed, False)
        self.assertEqual(policy.learn_correction(trip, 24, 5), 0)
        self.assertEqual(policy.lead_minutes(22.5, -0.4, 5), 75)
        trip.band, trip.mixed = "60", True
        self.assertEqual(policy.Trip(**asdict(trip)), trip)
        self.assertEqual(policy.learn_correction(trip, 22, 5), 5)


if __name__ == "__main__":
    unittest.main()
