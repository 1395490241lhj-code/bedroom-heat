"""Standalone offline checks: python3 -B test_cold_policy.py."""
import unittest

from custom_components.bedroom_heat.cold_policy import ColdEvidence, temporary_target


def reports(*readings):
    evidence = ColdEvidence.reset(-1)
    for stamp, room in readings:
        evidence = evidence.observe(room, stamp, stamp)
    return evidence


class EvidenceTests(unittest.TestCase):
    def test_progress_uses_elapsed_report_time_and_resets_with_evidence(self):
        samples = reports((0, 20), (300, 20), (510, 19.9))
        progress = getattr(samples, "progress_minutes", None)
        self.assertIsNotNone(progress, "Expose actual report-based minutes for status")
        self.assertEqual(progress(19.9, 510, 720, recovering=False), 8)
        self.assertIsNone(progress(19.9, 510, 1111, recovering=False))
        self.assertIsNone(progress(19.9, 520, 600, recovering=False))
        self.assertEqual(progress(19.9, 510, 550, recovering=True), 0)
        samples = samples.observe(21.0, 600, 600).observe(21.1, 965, 965)
        self.assertEqual(samples.progress_minutes(21.1, 965, 1000, recovering=True), 6)
        samples = samples.observe(20.9, 980, 980)
        self.assertEqual(samples.progress_minutes(20.9, 980, 990, recovering=True), 0)
        complete = reports((0, 19), (600, 19), (1200, 19))
        self.assertEqual(complete.progress_minutes(19, 1200, 1200, recovering=False), 15)

    def test_exact_thresholds_and_intervals(self):
        evidence = reports((0, 20), (600, 20), (899, 19))
        self.assertFalse(evidence.cold)
        evidence = evidence.observe(20, 900, 900)
        self.assertTrue(evidence.cold)
        self.assertFalse(evidence.recovered)
        evidence = evidence.observe(21, 901, 901).observe(21, 1500, 1500)
        self.assertFalse(evidence.cold)
        self.assertFalse(evidence.recovered)
        self.assertTrue(evidence.observe(21, 1501, 1501).recovered)

    def test_timer_only_checks_freshness(self):
        evidence = reports((0, 19), (600, 19))
        for now in (900, 1000, 1200):
            evidence = evidence.observe(19, 600, now)
            self.assertFalse(evidence.cold)
        evidence = evidence.observe(19, 1200, 1200)
        self.assertTrue(evidence.cold)
        self.assertTrue(evidence.observe(19, 1200, 1800).cold)
        self.assertFalse(evidence.observe(19, 1200, 1800.01).cold)
        self.assertFalse(reports((0, 21)).observe(21, 0, 600).recovered)

    def test_reversals_interrupt_both_windows(self):
        for interruption in (20.01, 21.5):
            with self.subTest(interruption=interruption):
                evidence = reports((0, 20), (590, 20), (899, interruption),
                                   (900, 20), (1500, 19))
                self.assertFalse(evidence.cold)
                self.assertTrue(evidence.observe(20, 1800, 1800).cold)
        for interruption in (20.99, 19.5):
            with self.subTest(interruption=interruption):
                evidence = reports((0, 21), (599, interruption), (600, 21), (1199, 21))
                self.assertFalse(evidence.recovered)
                self.assertTrue(evidence.observe(21, 1200, 1200).recovered)

    def test_gaps_and_delayed_reports_use_actual_report_times(self):
        self.assertFalse(reports((0, 20), (600, 20), (1200.01, 20)).cold)
        self.assertFalse(reports((0, 21), (600.01, 21)).recovered)
        evidence = reports((0, 20), (600, 20))
        self.assertFalse(evidence.observe(20, 899, 1400).cold)
        self.assertTrue(evidence.observe(20, 900, 1500).cold)
        self.assertFalse(evidence.observe(20, 900, 1500.01).cold)

    def test_invalid_or_reordered_readings_break_evidence(self):
        evidence = reports((0, 20), (600, 20), (900, 20))
        for room, stamp in [(None, 901), (True, 901), ('unknown', 901),
                            (float('nan'), 901), (float('inf'), 901), (4.9, 901),
                            (40.1, 901), (20, None), (20, float('nan')),
                            (20, 902), (20, 899), (21, 900)]:
            with self.subTest(room=room, stamp=stamp):
                broken = evidence.observe(room, stamp, 901)
                self.assertFalse(broken.cold)
                self.assertFalse(broken.recovered)
                self.assertFalse(broken.observe(20, 900, 902).cold)
                self.assertFalse(broken.observe(20, 1200, 1200).cold)
        warm = reports((0, 21), (600, 21))
        self.assertFalse(warm.observe(19, 600, 601).recovered)
        self.assertFalse(warm.observe(21, 600, 1201).recovered)

    def test_reset_excludes_cached_reading_from_before_resume(self):
        evidence = ColdEvidence.reset(500).observe(20, 490, 510)
        evidence = evidence.observe(20, 500, 510).observe(20, 1000, 1000)
        self.assertFalse(evidence.observe(20, 1400, 1400).cold)
        self.assertTrue(evidence.observe(20, 1400, 1400).observe(20, 1900, 1900).cold)


class TargetTests(unittest.TestCase):
    def test_target_floor_rounding_and_caps(self):
        for wall, high, limit, expected in [
            (19, 30, None, 24), (23, 30, None, 24), (23.01, 30, None, 24.5),
            (23.5, 30, None, 24.5), (23.51, 30, None, 25), (24, 30, None, 25),
            (24.01, 30, None, 25.5), (30, 30, None, 25.5),
            (23.55, 24, 28, 24), (25, 24.5, 24.5, 24.5), (19, 23.5, 25, 23.5),
        ]:
            with self.subTest(wall=wall, high=high, limit=limit):
                self.assertEqual(temporary_target(22.5, wall, high, limit), expected)

    def test_no_write_for_equal_higher_or_invalid_setpoints(self):
        for args in [(24, 20, 30), (24.5, 20, 30), (26, 30, 30), (22.5, 25, 22.5),
                     (23, 25, 22), (22.5, 25, 26, 24.5), (22, 40.1, 30),
                     (22, 4.9, 30), (22, None, 30), (None, 20, 30), (22, 20, None)]:
            with self.subTest(args=args):
                self.assertIsNone(temporary_target(*args))
        for index in range(4):
            for invalid in (True, 'unknown', float('nan'), float('inf'), -float('inf')):
                args = [22, 20, 26, 30]
                args[index] = invalid
                with self.subTest(args=args):
                    self.assertIsNone(temporary_target(*args))


if __name__ == '__main__':
    unittest.main()
