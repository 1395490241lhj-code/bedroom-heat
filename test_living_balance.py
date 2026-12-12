"""Synthetic living-room reports, with no access to a home or cloud integration."""
import unittest

from custom_components.bedroom_heat import night


class LivingHeatTests(unittest.TestCase):
    def setUp(self):
        self.heat = night.LivingHeat()
        self.now = 1800000000

    def report(self, minutes, value=25.2, evening=True):
        stamp = self.now + minutes * 60
        self.heat.observe(value, stamp, stamp, evening)

    def target(self, minutes, **updates):
        args = dict(evening=True, room=22, living=25.2, wall=24.6, low=25.5, high=31)
        return self.heat.target(self.now + minutes * 60, **(args | updates))

    def test_report_span_not_timer_or_repeated_one_sample(self):
        self.report(0)
        self.report(0)
        self.assertIsNone(self.target(10))
        self.report(9)
        self.assertIsNone(self.target(11))
        self.report(10)
        self.assertEqual(self.target(10), 24.5)
        self.assertIsNone(self.target(21))

    def test_invalid_cool_out_of_order_and_missing_reports_break_the_hold(self):
        for cool in [None, 24.99, float("nan"), float("inf"), False]:
            self.setUp()
            self.report(0)
            self.report(5, cool)
            self.report(10)
            self.assertIsNone(self.target(10))
        self.setUp()
        self.report(0)
        self.report(11)
        self.assertIsNone(self.target(11))
        self.report(20)
        self.report(15)
        self.assertIsNone(self.target(21))
        self.heat.observe(25.2, self.now + 1800, self.now + 1200, True)
        self.assertIsNone(self.target(30))

    def test_new_phase_restarts_evidence_and_requires_its_own_limit(self):
        self.report(0, 25.0)
        self.report(10, 25.0)
        self.assertEqual(self.target(10, living=25.0), 24.5)
        self.assertIsNone(self.target(10, evening=False))
        self.report(11, 25.1, False)
        self.report(20, 25.2, False)
        self.assertIsNone(self.target(20, evening=False))
        self.report(30, 25.2, False)
        self.assertEqual(self.target(30, evening=False), 24.5)

    def test_only_a_reachable_reduction_when_bedroom_is_back_in_band(self):
        self.report(0)
        self.report(10)
        for key, value in (("room", 21.99), ("room", None), ("room", 23), ("wall", None),
                           ("wall", 22.4), ("low", 26), ("low", 25.1), ("low", 24.5),
                           ("high", 24.5), ("living", None), ("living", 24.99)):
            with self.subTest(key=key, value=value):
                self.assertIsNone(self.target(10, **{key: value}))
        self.assertEqual(self.target(10, room=22.99), 24.5)

    def test_at_most_one_early_stop_per_hot_spell(self):
        self.report(0)
        self.report(10)
        self.heat.served = True
        self.report(17)
        self.assertIsNone(self.target(17))
        self.report(18, 24.8)
        self.report(19)
        self.report(29)
        self.assertEqual(self.target(29), 24.5)
