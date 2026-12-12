import unittest

from replay_balance import opportunities, replay


def row(at, living, bedroom, setpoint=25):
    return {"at": at, "inputs": {"bedroom_c": bedroom, "living_c": living, "wall_c": 24.5,
                                  "priority": "living_room", "heat_setpoint_c": 25.5,
                                  "upper_bound_c": 30}, "proposal": {"setpoint": setpoint}}


class ReplayTests(unittest.TestCase):
    def test_stop_uses_the_step_and_origin_reported_for_that_thermostat(self):
        for step, minimum, low, expected in ((1, 7, 25, 24), (0.25, 7, 25.25, 24.5), (1, 7.5, 25.5, 24.5)):
            live = row(0, 25.5, 22.1)["inputs"] | {
                "target_temp_step": step, "min_temp": minimum, "heat_setpoint_c": low, "wall_c": 24.6}
            self.assertEqual(list(opportunities([live | {"at": 0}, live | {"at": 600}])),
                             [(600, "living_room", expected)])
        self.assertEqual(list(opportunities([live | {"at": 0}, live | {"at": 600, "target_temp_step": 0}])), [])

    def test_uses_the_bands_in_force_at_each_sample_without_lending_hot_time(self):
        from datetime import datetime, timezone

        from custom_components.bedroom_heat import night
        from custom_components.bedroom_heat.preferences import Preferences

        prefs = Preferences.parse({"sleep_low": 21, "sleep_high": 22, "living_limit": 24})
        when = datetime(2026, 12, 7, 19, 0, tzinfo=timezone.utc)
        inputs = night.snapshot(0, when, room=21.5, room_at=0, living=24.4, living_at=0,
                                wall=24, low=25, high=30, fan="auto", outside=None, presence="home",
                                prefs=prefs)
        self.assertNotIn("returns", inputs)
        summary = replay([{"at": 0, "inputs": inputs}])["living_room"]
        self.assertEqual((summary["hot"], summary["hot_and_cold"], summary["bedroom_below_22"]), (1, 0, 1))
        reports = [row(0, 25.1, 22.1)["inputs"] | {"at": 0},
                   inputs | {"at": 600}, inputs | {"at": 1200}]
        self.assertEqual(list(opportunities(reports)), [(1200, "living_room", 24)])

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
