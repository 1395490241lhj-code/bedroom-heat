"""Prospective local heating-rate estimates with real, synthetic run summaries."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest

from custom_components.bedroom_heat import learning
from custom_components.bedroom_heat.policy import learning_band
from custom_components.bedroom_heat.preferences import DEFAULTS
from custom_components.bedroom_heat.records import RunRecords
from custom_components.bedroom_heat.thermostat import Grid
from test_record_paths import ScheduledTrip, sensor, START

DAY = 86400
DEVICES = {"thermostat": sensor.CLIMATE, "bedroom_sensor": sensor.ROOM, "erv_switch": sensor.ERV}
ROOM = 22.5
BAND = "60"


def profile(prefs=DEFAULTS, *, target=24, devices=DEVICES, grid=Grid(), fan="auto", cap=25.5, generation=0):
    return learning.profile_id(devices, grid, prefs, cap, target, fan, generation)


def plan(rows, now=START, *, prefs=DEFAULTS, room=ROOM, step=0, target=24, **changes):
    args = dict(now=now, room=room, room_at=now - step, prefs=prefs, target=target, baseline=60,
                profile=profile(prefs, target=target), mode="adaptive", can_shorten=True)
    return learning.assess(rows, **(args | changes))


def series(minutes=30, count=6, *, start=START, room=ROOM, prefs=DEFAULTS, target=24,
           duration=60, mode="observe", identity=None):
    """Predict solely from earlier samples, then collect reports up to that day's ETA."""
    records = RunRecords({})
    goal = prefs.home - 0.5
    for index in range(count):
        now = start - (count - index) * DAY
        rate_time = minutes[index] if isinstance(minutes, list) else minutes
        decision = plan(records.completed, now, prefs=prefs, room=room, target=target,
                        profile=identity or profile(prefs, target=target), mode=mode)
        conditions = dict(original_target=prefs.away, home_c=prefs.home, away_c=prefs.away, room_goal_c=goal,
                          fan="auto", adaptation=decision)
        end = now + duration * 60
        records.start("scheduled", now, target, room, now, conditions, eta=end, band=learning_band(room, prefs),
                      lead=duration)
        obs = records.active["scheduled"]
        obs.readback(target, now, now=now, room=room, room_at=now)
        for elapsed in range(5, duration + 1, 5):
            stamp = now + elapsed * 60
            obs.observe(min(goal, room + (goal - room) * elapsed / rate_time), stamp, now=stamp)
        records.finish("scheduled", end, "done", interrupted=False, at_eta=True, eta=end,
                       room=obs.last_room, room_at=obs.last_room_at)
    return json.loads(json.dumps(records.completed, allow_nan=False))


class LearningTests(unittest.TestCase):
    def test_three_prior_measurements_then_three_prospective_checks_are_required(self):
        rows = series()
        for n in range(6):
            with self.subTest(n=n):
                result = plan(rows[:n])
                self.assertEqual(result["samples"], n)
                self.assertEqual(result["adjustment"], 0)
                self.assertEqual(result["verified"], max(0, n - 3))
                self.assertEqual(result["proposed"], None if n < 3 else 50)
        before = deepcopy(rows)
        result = plan(list(reversed(rows)))
        self.assertEqual(result["adjustment"], -10)
        self.assertEqual(result["state"], "applied")
        self.assertEqual(result["rate"], 2.0)
        self.assertEqual(result["verified"], 3)
        self.assertEqual(rows, before)
        preview = plan(rows, mode="observe")
        self.assertEqual((preview["adjustment"], preview["proposed"], preview["state"]), (0, 50, "ready"))
        self.assertNotIn(sensor.CLIMATE, json.dumps(result))
        self.assertNotIn(sensor.ROOM, json.dumps(result))

    def test_slow_homes_may_extend_but_missing_crossings_never_justify_shorter_heat(self):
        rows = series(minutes=100)
        self.assertTrue(all(row["threshold_status"] == "not_reached" for row in rows))
        longer = plan(rows)
        self.assertEqual((longer["adjustment"], longer["rate"]), (10, 0.6))
        self.assertEqual(plan(rows, baseline=85)["adjustment"], 5)
        self.assertEqual(plan(rows, baseline=90)["adjustment"], 0)
        self.assertEqual(plan(rows, baseline=20)["adjustment"], 10)
        rows = series([30] * 5 + [65])
        self.assertEqual(plan(rows)["adjustment"], 0)
        self.assertNotEqual(plan(rows)["state"], "applied")
        for row in rows:
            row.update(room_30m_at=None, room_30m=None, delta_30m=None)
        self.assertEqual(plan(rows)["adjustment"], 0)

    def test_no_early_actuation_from_one_optimistic_run_or_unstable_history(self):
        for times in ([55] * 6, [30, 30, 30, 30, 30, 55], [15, 55, 60, 15, 55, 15], [30, 30, 30, 30, 30, 100]):
            with self.subTest(times=times):
                self.assertEqual(plan(series(times))["adjustment"], 0)
        self.assertEqual(plan(series(), can_shorten=False)["adjustment"], 0)
        self.assertEqual(plan(series(), step=601)["adjustment"], 0)
        self.assertEqual(plan(series(), step=-1)["adjustment"], 0)
        for room in (None, 23, 25, float("nan"), 0, True):
            self.assertEqual(plan(series(), room=room)["adjustment"], 0)

    def test_device_and_target_isolation_and_explicit_restart(self):
        rows = series()
        for key in (profile(devices=DEVICES | {"thermostat": "climate.other"}),
                    profile(devices=DEVICES | {"bedroom_sensor": "sensor.other"}),
                    profile(devices=DEVICES | {"thermostat_type": "single"}),
                    profile(grid=Grid(7, 30, 1)), profile(fan="low"), profile(generation=1), profile(cap=24.5),
                    profile(replace(DEFAULTS, away=21)), profile(replace(DEFAULTS, home=23.5), target=23.5)):
            self.assertEqual(plan(rows, profile=key)["samples"], 0)
        self.assertEqual(plan(rows, room=21)["samples"], 0)
        self.assertEqual(plan(rows, target=25)["samples"], 0)
        # A raised target may be compared with the same target only.
        self.assertEqual(plan(series(target=25), target=25)["adjustment"], -10)
        other = replace(DEFAULTS, home=23.75, away=21.25)
        custom = series(prefs=other, room=22.25, target=23.75)
        self.assertEqual(plan(custom, prefs=other, room=22.25, target=23.75)["adjustment"], -10)

    def test_excludes_uncertain_evidence_and_summaries_without_matching_issuance(self):
        for key in ("legacy", "mixed", "ai_start", "rescheduled", "controls_changed", "control_gap", "handoff"):
            with self.subTest(key=key):
                rows = series()
                for row in rows:
                    row["conditions"][key] = True
                self.assertEqual(plan(rows)["samples"], 0)
        for changes in ({"source": "low_temp"}, {"band": "75"}, {"recovery_clean": False},
                        {"coverage_gap": True}, {"interrupted": True}, {"conditions": []},
                        {"start_room": False}, {"readback_at": None}, {"first_23_5_at": None},
                        {"ended_at": "not a date"}, {"room_goal_c": 23.1}, {"instance_id": []},
                        {"target": 25}, {"start_room_at": None}):
            with self.subTest(changes=changes):
                self.assertEqual(plan([row | changes for row in series()])["samples"], 0)
        rows = series()
        invalid = [None, {}, False, "bad", [], {"conditions": 1}]
        self.assertEqual(plan(invalid)["samples"], 0)
        self.assertEqual(plan(rows * 3 + invalid)["samples"], 6)
        self.assertEqual(plan(rows, now=START - 10 * DAY)["samples"], 0)
        self.assertEqual(plan(rows, now=START + 91 * DAY)["samples"], 0)
        self.assertEqual(plan(series(count=14))["samples"], 10)
        for changes in ({"issued_at": START}, {"issued_at": None}, {"proposed": 0}, {"proposed": True},
                        {"baseline": float("nan")}, {"samples": 1}):
            with self.subTest(changes=changes):
                bad = deepcopy(rows)
                bad[-1]["conditions"]["adaptation"].update(changes)
                self.assertEqual(plan(bad)["adjustment"], 0)
        rows[0]["conditions"].pop("adaptation")
        self.assertEqual(plan(rows)["samples"], 5)

    def test_delayed_arrival_or_a_shortened_window_is_not_evidence_of_slow_recovery(self):
        rows = series(minutes=100, duration=35)
        self.assertEqual(plan(rows)["adjustment"], 0)
        rows = series(minutes=100)
        for row in rows:
            row["room_30m_at"] = row["ended_at"]
        self.assertEqual(plan(rows)["adjustment"], 0)


class SchedulingTests(unittest.IsolatedAsyncioTestCase):
    def make(self, mode, speed):
        f = ScheduledTrip(saved={"completed": series(speed)})
        f.controller._learning_mode = mode
        f.controller._ai_entities = lambda preferred: []
        f.eta = f.now + 55 * 60
        return f

    async def test_standard_and_observe_preserve_legacy_commands_and_band_learning(self):
        for mode in ("standard", "observe"):
            f = self.make(mode, 30)
            await f.tick(0, room=ROOM)
            self.assertEqual(f.calls.await_count, 1)
            self.assertTrue(f.controller._trip.learn)
            obs = f.saved["observations"]["scheduled"]
            self.assertEqual(obs["lead"], 60)
            if mode == "standard":
                self.assertNotIn("adaptation", obs["conditions"])
            else:
                note = obs["conditions"]["adaptation"]
                self.assertEqual((note["proposed"], note["adjustment"]), (50, 0))

    async def test_slow_and_fast_homes_move_timing_only_and_freeze_the_original_snapshot(self):
        for speed, applied in ((30, -10), (100, 10)):
            f = self.make("adaptive", speed)
            f.eta = f.now + (61 + applied) * 60
            await f.tick(0, room=ROOM)
            f.calls.assert_not_awaited()
            await f.tick(60, room=ROOM)
            f.calls.assert_awaited_once_with("climate", "set_temperature", {
                "entity_id": sensor.CLIMATE, "target_temp_low": 24, "target_temp_high": 30}, blocking=True)
            obs = f.saved["observations"]["scheduled"]
            note = obs["conditions"]["adaptation"]
            self.assertEqual((obs["lead"], note["adjustment"]), (60 + applied, applied))
            self.assertFalse(f.controller._trip.learn)
            self.assertEqual(f.saved["learning_mode"], "adaptive")
            f.controller._records.completed.clear()
            await f.tick(185, room=ROOM)
            self.assertEqual(f.calls.await_count, 2)
            self.assertEqual(f.saved["observations"]["scheduled"]["conditions"]["adaptation"], note)
            await f.tick(200, room=ROOM, target=24)
            self.assertTrue(f.controller._trip.acknowledged)
            self.assertEqual(f.calls.await_count, 2)

    async def test_override_cold_overlap_stale_reports_and_weather_keep_control(self):
        f = self.make("adaptive", 30)
        f.controller._trip.mixed = True
        await f.tick(0, room=ROOM)
        self.assertEqual(f.calls.await_count, 1)
        self.assertNotIn("adaptation", f.saved["observations"]["scheduled"]["conditions"])
        f = self.make("adaptive", 30)
        f.controller._weather_change = lambda *args: 5
        f.eta = f.now + 63 * 60
        await f.tick(0, room=ROOM)
        self.assertEqual(f.calls.await_count, 1)
        self.assertEqual(f.saved["observations"]["scheduled"]["lead"], 65)
        f = self.make("adaptive", 30)
        f.state(sensor.ROOM, "22.5", unit_of_measurement="°C")
        f.now += 601
        f.eta = f.now + 55 * 60
        await f.controller._advance(None)
        self.assertEqual(f.calls.await_count, 1)
        self.assertEqual(f.saved["observations"]["scheduled"]["lead"], 60)
        f = self.make("adaptive", 30)
        f.controller._presence.arrival_since = lambda left: f.now
        f.controller._presence.arrivals = [{"at": f.now, "expected": f.eta, "room": ROOM}]
        await f.tick(0, room=ROOM)
        self.assertEqual(f.calls.await_count, 1)
        self.assertNotIn("adaptation", f.saved["observations"]["scheduled"]["conditions"])

    async def test_seven_days_from_an_empty_store_keep_the_standard_band_and_the_new_model_separate(self):
        saved = {}
        for i in range(7):
            f = ScheduledTrip(START + i * DAY, saved)
            c = f.controller
            c._learning_mode = "observe" if i < 6 else "adaptive"
            c._ai_entities = lambda preferred: []
            reference = 60 + c._bands["60"]
            duration = reference if i < 6 else reference - 10
            f.eta = f.now + duration * 60
            await f.tick(0, room=ROOM)
            self.assertEqual(f.calls.await_count, 1)
            note = f.saved["observations"]["scheduled"]["conditions"]["adaptation"]
            self.assertEqual(note["samples"], i)
            self.assertEqual(note["adjustment"], duration - reference)
            await f.tick(1, target=24, room=ROOM)
            for minute in range(5, duration + 1, 5):
                await f.tick(minute * 60, room=min(23.5, ROOM + minute / 30))
            self.assertIsNone(c._trip)
            self.assertEqual(f.saved["samples"], min(i + 1, 6))
            self.assertEqual(f.saved["completed"][-1]["conditions"]["adaptation"], note)
            self.assertTrue(f.saved["completed"][-1]["recovery_clean"])
            saved = f.saved

    async def test_changed_sensor_or_thermostat_before_dispatch_cancels_an_early_start(self):
        for change in ("bedroom", "step"):
            f = self.make("adaptive", 100)
            f.eta = f.now + 68 * 60
            attrs = f.states[sensor.CLIMATE].attributes
            if change == "bedroom":
                f.during_save = lambda: f.state(sensor.ROOM, "24", unit_of_measurement="°C")
            else:
                f.during_save = lambda: f.state(sensor.CLIMATE, "heat", **attrs, target_temp_step=0.25)
            await f.tick(0, room=ROOM)
            f.calls.assert_not_awaited()
            self.assertFalse(f.controller._trip.requested)
            self.assertNotIn("scheduled", f.saved["observations"])

    async def test_a_changed_step_cannot_add_to_the_profile_or_be_reused_across_a_pending_change(self):
        f = self.make("observe", 30)
        await f.tick(0, room=ROOM)
        c = f.controller
        with self.assertRaises(ValueError):
            sensor.HeatingStatus(learning_mode="adaptive")._check_bindings(f.saved)
        f.states[sensor.CLIMATE].attributes["target_temp_step"] = 0.25
        await f.tick(20)
        self.assertTrue(c._records.active["scheduled"].conditions.get("control_gap"))
        self.assertFalse(c._trip.learn)

    async def test_observation_does_not_override_the_original_retry_policy(self):
        waits = []
        for mode in ("standard", "observe"):
            f = self.make(mode, 30)
            await f.tick(0, room=ROOM)
            await f.tick(130, room=23.4)
            waits.append((f.calls.await_count, f.saved["trip"]["attempts"]))
        self.assertEqual(waits[0], waits[1])

    async def test_continuous_cooling_and_cold_protection_prevent_postponing_heat(self):
        f = self.make("adaptive", 30)
        f.controller._history.append((f.now - 601, ROOM + 0.5))
        f.eta = f.now + 69 * 60
        await f.tick(0, room=ROOM)
        self.assertEqual(f.calls.await_count, 1)
        note = f.saved["observations"]["scheduled"]["conditions"]["adaptation"]
        self.assertEqual(note["baseline"], 70)
        self.assertEqual(note["adjustment"], 0)


class IntegrityTests(unittest.TestCase):
    def test_surviving_predictions_without_their_training_window_cannot_trigger_a_write(self):
        rows = series()
        self.assertEqual(plan(rows[-3:])["adjustment"], 0)
        self.assertEqual(plan(rows, now=START + 86 * DAY)["adjustment"], 0)
        for changes in ({"requested_room_at": rows[0]["ended_at"]}, {"requested_room_at": None},
                        {"start_room_at": None}, {"start_room_at": rows[0]["room_30m_at"]}):
            self.assertEqual(plan([r | changes for r in rows])["samples"], 0)

    def test_status_keys_are_translated_and_never_include_private_calculation_inputs(self):
        from custom_components.bedroom_heat import presentation as ui

        note = plan(series(), mode="observe")
        attrs = ui.learning_attributes("observe", note)
        raw = ui.heating_attributes(attrs)
        self.assertEqual(raw["learning_mode"], "observe")
        self.assertEqual(raw["learning_status"], "ready")
        self.assertEqual(raw["adaptive_adjustment_minutes"], 0)
        self.assertEqual(raw["suggested_lead_minutes"], 50)
        for private in (note["profile"], "issued_at", sensor.CLIMATE, sensor.ROOM):
            self.assertNotIn(private, json.dumps([attrs, raw]))
