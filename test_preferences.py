"""Household preferences, validated independently of device I/O."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_record_paths import ScheduledTrip, sensor, REAL_PREHEAT_TARGET

from custom_components.bedroom_heat import night, policy
from custom_components.bedroom_heat.preferences import DEFAULTS, Preferences

ZONE = ZoneInfo("America/Toronto")


class ScheduleTests(unittest.TestCase):
    def test_each_day_is_independent_and_an_explicit_time_still_wins(self):
        prefs = Preferences.parse({"returns": {"mon": "16:45", "sat": "12:15:00"}})
        monday = datetime(2026, 12, 7, 10, 0, tzinfo=ZONE)
        for day, expected in enumerate(((16, 45), None, None, None, None, (12, 15), None)):
            left = monday + timedelta(days=day)
            with self.subTest(day=day):
                self.assertEqual(policy.arrival(left, None, prefs),
                                 left.replace(hour=expected[0], minute=expected[1]).timestamp() if expected else None)
                self.assertEqual(policy.arrival(left, left + timedelta(hours=25), prefs), left.timestamp() + 90000)
        self.assertIsNone(policy.arrival(monday.replace(hour=16, minute=45), None, prefs))
        disabled = Preferences.parse({"returns": {}})
        self.assertIsNone(policy.arrival(monday, None, disabled))
        self.assertIsNone(policy.arrival(monday, monday + timedelta(hours=37), disabled))
        self.assertEqual(policy.arrival(monday, None), monday.replace(hour=17, minute=30).timestamp())
        self.assertIsNone(policy.arrival(monday + timedelta(days=5), None))
        self.assertEqual(Preferences.parse(prefs.as_dict()), prefs)
        self.assertEqual(Preferences.parse(disabled.as_dict()), disabled)
        self.assertEqual(Preferences.parse({}), DEFAULTS)

    def test_minutes_after_midnight_and_both_priority_directions(self):
        settings = dict(start="20:15", switch="00:45", wake="08:10",
                        first_priority="bedroom", second_priority="living_room")
        prefs = Preferences.parse(settings)
        start = datetime(2026, 12, 7, 20, 15, tzinfo=ZONE)
        for minutes, active, living in ((-1, False, False), (0, True, False), (269, True, False),
                                        (270, True, True), (714, True, True), (715, False, False)):
            when = start + timedelta(minutes=minutes)
            with self.subTest(minutes=minutes):
                self.assertEqual(night.in_window(when, prefs), active)
                self.assertEqual(night.living_first(when, prefs), living)
                if active:
                    self.assertEqual(night.window_start(when, prefs), start)
                    self.assertEqual(night.minutes_to_wake(when, prefs), 715 - minutes)
        all_bed = Preferences.parse({**settings, "second_priority": "bedroom"})
        self.assertFalse(night.living_first(start + timedelta(hours=6), all_bed))
        daytime = Preferences.parse(dict(start="06:30", switch="08:15", wake="15:00"))
        self.assertFalse(night.in_window(start, daytime))
        self.assertTrue(night.in_window(start.replace(hour=7), daytime))

    def test_local_dst_transition_does_not_start_twice_or_extend_the_session(self):
        spring = datetime(2026, 3, 8, 0, 0, tzinfo=ZONE)
        fall = datetime(2026, 11, 1, 0, 0, tzinfo=ZONE)
        self.assertEqual(night.minutes_to_wake(spring), 420)
        self.assertEqual(night.minutes_to_wake(fall), 540)
        prefs = Preferences.parse(dict(start="01:30", switch="03:30", wake="08:00", returns={"sun": "02:20"}))
        second = fall.replace(hour=1, minute=5, fold=1)
        self.assertTrue(night.in_window(second, prefs))
        self.assertEqual(night.window_start(second, prefs).timestamp(), fall.replace(hour=1, minute=30).timestamp())
        self.assertEqual(policy.arrival(spring, None, prefs), spring.replace(hour=3).timestamp())
        past = Preferences.parse({"returns": {"sun": "01:30"}})
        self.assertIsNone(policy.arrival(second, None, past))

    def test_malformed_and_contradictory_preferences_are_rejected(self):
        for bad in ({"start": "24:00"}, {"switch": "23:45:05"}, {"switch": "17:00"}, {"wake": "17:00"},
                    {"switch": "14:00"}, {"first_priority": "outside"}, {"returns": {"foo": "17:30"}},
                    {"returns": []}, {"returns": {"mon": "17:99"}}, {"away": 24}, {"away": True},
                    {"home": 25.7}, {"home": 23.2}, {"sleep_low": 23}, {"sleep_high": 21},
                    {"sleep_low": float("nan")}, {"living_limit": 25.1}, {"bedroom_limit": 25.3},
                    {"manual_minutes": 5}, {"other": "23:00"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Preferences.parse(bad)
        with self.assertRaises(ValueError):
            Preferences.parse({"home": 25}, preheat_cap=24.5)

    def test_preheat_bands_and_learning_follow_the_home_target(self):
        prefs = Preferences.parse({"home": 23, "away": 20})
        self.assertEqual(policy.preheat_target(22.1, 23.5, 30, prefs), 23)
        self.assertEqual(policy.preheat_target(21.9, 23.5, 30, prefs), 24.5)
        self.assertEqual(policy.lead_minutes(23, None, 0, prefs), 0)
        self.assertEqual(policy.lead_minutes(21, None, 0, prefs), 75)
        self.assertEqual(policy.learning_band(22.5, prefs), "30")
        trip = policy.Trip(1, due=3600, learn=True, band="30", reached=2100)
        self.assertEqual(policy.learn_correction(trip, 22.1, 0, prefs), -5)
        self.assertEqual(policy.learn_correction(trip, 21.4, 0, prefs), 5)
        self.assertEqual(policy.learn_correction(trip, 21.9, 0, prefs), 0)


class NightPreferenceTests(unittest.TestCase):
    def setUp(self):
        self.prefs = Preferences.parse({"sleep_low": 21, "sleep_high": 22, "living_limit": 23.5,
                                        "bedroom_limit": 24.3, "switch": "23:20"})
        self.inputs = dict(heat_setpoint_c=24.5, upper_bound_c=30, fan="auto", wall_c=23.5,
                           living_c=24.2, bedroom_c=22.3, priority="bedroom")

    def test_configured_stop_and_distinct_caps_apply_to_the_guard_and_fallback(self):
        def guard(room, living, evening=False):
            proposal = {"setpoint": 25, "fan": "auto", "reason": "fixture"}
            return night.guard(proposal, low=24.5, high=30, fan="auto", fans=["auto"],
                               wall=23.5, living=living, room=room, evening=evening, prefs=self.prefs)["setpoint"]
        self.assertEqual(guard(22.0, 21), 23.5)
        self.assertEqual(guard(21.5, 24.3), 24.5)
        self.assertEqual(guard(21.5, 24.2), 25.0)
        self.assertEqual(guard(21.5, 23.5, True), 24.5)
        inputs = self.inputs | {"bedroom_c": 21.8, "wall_c": 24.5}
        self.assertEqual(night.fallback(inputs, None, ["auto"], self.prefs)["setpoint"], 24.5)
        self.assertEqual(night.fallback(inputs, None, ["auto"])["setpoint"], 25.5)

    def test_the_same_limits_reach_advice_and_continuous_heat_evidence(self):
        prompt = night.prompt(self.inputs, [], prefs=self.prefs)
        for fragment in ("21.0 and 22.0", "23:20", "23.5 C", "24.3 C"):
            self.assertIn(fragment, prompt)
        self.assertNotIn("22:00", prompt)
        self.assertNotIn("17:30", prompt)
        heat = night.LivingHeat(self.prefs)
        for now in (0, 300, 600):
            heat.observe(23.6, now, now, True)
        values = dict(room=21.5, living=23.6, wall=24, low=25, high=30)
        self.assertEqual(heat.target(600, evening=True, **values), 24)
        self.assertIsNone(heat.target(600, evening=False, **values))
        same = night.LivingHeat(Preferences.parse({"living_limit": 24, "bedroom_limit": 24}))
        same.observe(24, 0, 0, True)
        same.observe(24, 600, 600, False)
        self.assertIsNone(same.target(600, evening=False, **(values | {"room": 22.5, "living": 24})))

class HouseholdControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_device_limits_are_checked_again_before_writing(self):
        f = ScheduledTrip()
        attrs = f.states[sensor.CLIMATE].attributes
        for limits, requested in (({"min_temp": 21}, 20), ({"max_temp": 25}, 25.5),
                                  ({"target_temp_step": 1}, 22.5), ({"min_temp": "unknown"}, 20),
                                  ({"target_temp_step": 0}, 20)):
            with self.subTest(limits=limits):
                f.thermostat(21.5)
                f.states[sensor.CLIMATE].attributes.update(limits)
                await f.controller._write_range(requested, 30)
                f.calls.assert_not_awaited()
        f.states[sensor.CLIMATE].attributes = attrs | {"min_temp": 7, "max_temp": 30, "target_temp_step": 0.5}
        await f.controller._write_range(20.5, 30)
        f.calls.assert_awaited_once()

    async def test_yaml_return_time_and_away_setting_are_scoped_to_this_controller(self):
        hass = SimpleNamespace(config=SimpleNamespace(units=SimpleNamespace(temperature_unit="°C")),
                               config_entries=SimpleNamespace(async_entries=lambda domain: []), data={})
        entities = []
        config = {"thermostat": "climate.demo", "bedroom_sensor": "sensor.demo",
                  "preferences": {"returns": {"sat": "12:15"}, "home": 23, "away": 20}}
        await sensor.async_setup_platform(hass, config, entities.extend)
        control, = entities
        saturday = datetime(2026, 12, 12, 10, tzinfo=timezone.utc)
        util = SimpleNamespace(as_local=lambda t: t, utc_from_timestamp=lambda t: datetime.fromtimestamp(t, timezone.utc))
        with patch.object(sensor, "dt_util", util):
            self.assertEqual(control._arrival_for(saturday.timestamp(), None),
                             saturday.replace(hour=12, minute=15).timestamp())
            self.assertIsNone(sensor.HeatingStatus()._arrival_for(saturday.timestamp(), None))
        with self.assertRaises(ValueError):
            control._check_bindings({"trip": {"left": saturday.timestamp()}})
        control._check_bindings({"trip": None, "samples": 13})

    async def test_preheat_and_a_late_retry_use_the_saved_target_with_configured_readback(self):
        f = ScheduledTrip()
        c = f.controller
        c._prefs = Preferences.parse({"home": 23, "away": 20})
        f.thermostat(20)
        c._trip.target = 23
        with patch.object(sensor, "preheat_target", REAL_PREHEAT_TARGET):
            await f.tick(0, room=22.1)
            await f.tick(125, room=20.8)
        self.assertEqual([c.args[2]["target_temp_low"] for c in f.calls.await_args_list], [23, 23])
        self.assertEqual(f.saved["trip_target"], 23)
        self.assertEqual(f.saved["preferences"]["away"], 20)
        await f.tick(130, target=23, room=22.1)
        self.assertTrue(c._trip.acknowledged)
        obs = c._records.active["scheduled"]
        self.assertEqual(obs.room_goal_c, 22.5)
        await f.tick(200, target=23, room=22.6)
        await f.tick(1200, target=23, room=22.6)
        last = c._records.completed[-1]
        self.assertEqual(last["room_goal_status"], "reached")
        self.assertEqual(last["time_to_goal_s"], 70)
        self.assertIsNone(last["time_to_23_5_s"])

    async def test_arrival_without_eta_restores_configured_home_value_only_when_owned(self):
        for low, expected in ((20, [23]), (21.5, [])):
            f = ScheduledTrip()
            c = f.controller
            c._prefs = Preferences.parse({"home": 23, "away": 20})
            c._trip = None
            c._presence.state = "home"
            c._away_hold = {"at": f.now - 300, "return_at": f.now}
            f.thermostat(low)
            await c._hold_step(f.states[sensor.CLIMATE], f.now)
            self.assertEqual([call.args[2]["target_temp_low"] for call in f.calls.await_args_list], expected)
