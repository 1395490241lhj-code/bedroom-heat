import unittest

from replay_balance import opportunities, replay


def row(at, living, bedroom, setpoint=25):
    return {"at": at, "inputs": {"bedroom_c": bedroom, "living_c": living, "wall_c": 24.5,
                                  "priority": "living_room", "heat_setpoint_c": 25.5,
                                  "upper_bound_c": 30}, "proposal": {"setpoint": setpoint}}


class ReplayTests(unittest.TestCase):
    def test_excludes_future_measurements_and_preserves_history_at_cutoff(self):
        cases = [row(0, 25.1, 21.9), row(1800, 25.6, 22.3)]
        summary = replay(cases, since=1800)
        self.assertEqual(summary["living_room"]["samples"], 1)
        self.assertEqual(summary["living_room"]["hot"], 1)
        self.assertNotIn("potential_stops", summary["living_room"])
        cases[-1]["after"] = {"bedroom_c": 12}
        cases[-1]["proposal"]["reason"] = "unused"
        self.assertEqual(summary, replay(cases, since=1800))
        self.assertEqual(replay(cases[:1])["living_room"]["hot_and_cold"], 1)

    def test_missing_sensor_gaps_and_duplicate_samples_do_not_prove_sustained_heat(self):
        for cases in ([row(0, 25.1, 22.1), row(1800, None, 22.4), row(3600, 25.5, 22.4)],
                      [row(0, 25.1, 22.1), row(0, 25.4, 22.3)],
                      [row(0, 25.1, 22.1), row(3600, 25.4, 22.3)]):
            reports = [item["inputs"] | {"at": item["at"]} for item in cases]
            self.assertEqual(list(opportunities(reports)), [])
        with self.assertRaises(ValueError):
            replay([row(100, 25.2, 22), row(90, 25.3, 22)])

    def test_same_rule_at_report_resolution_never_uses_next_temperature(self):
        reports = [row(t, 25.4, r)["inputs"] | {"at": t} for t, r in
                   ((0, 21.8), (500, 21.9), (600, 21.99), (850, 22.1), (1200, 22.3))]
        self.assertEqual(list(opportunities(reports[:3])), [])
        self.assertEqual(list(opportunities(reports)), [(850, "living_room", 24.5)])

    def test_timer_does_not_invent_reports_but_may_use_a_fresh_wall_reading(self):
        live = row(0, 25.5, 22.1)["inputs"]
        samples = [live | {"at": 0, "observe_only": True}, live | {"at": 600, "tick": True}]
        self.assertEqual(list(opportunities(samples)), [])
        samples.insert(1, live | {"at": 600, "observe_only": True, "wall_c": None})
        samples[-1]["at"] = 710
        self.assertEqual(list(opportunities(samples)), [(710, "living_room", 24.5)])
