"""Scheduled heating regressions. Run locally with python3 -B test_record_paths.py."""
import json
import sys
import unittest
from collections import deque
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch


def load_controller():
    """Load the real controller in a private package, with only its HA imports stubbed."""
    package = ModuleType("_record_paths_bedroom_heat")
    package.__path__ = [str(Path(__file__).parent / "custom_components" / "bedroom_heat")]
    imports = {
        "components.sensor": SimpleNamespace(SensorEntity=object),
        "const": SimpleNamespace(EVENT_HOMEASSISTANT_STARTED="started"),
        "core": SimpleNamespace(CoreState=None, callback=lambda fn: fn),
        "helpers": SimpleNamespace(area_registry=None, device_registry=None, entity_registry=None),
        "helpers.event": SimpleNamespace(async_track_state_change_event=None,
                                         async_track_state_report_event=None, async_track_time_interval=None),
        "helpers.storage": SimpleNamespace(Store=None),
        "util": SimpleNamespace(dt=None),
    }
    modules = {"homeassistant." + name: module for name, module in imports.items()}
    modules[package.__name__ + ".config"] = SimpleNamespace(PLATFORM_SCHEMA=None)
    with patch.dict(sys.modules, modules | {package.__name__: package}):
        return import_module(package.__name__ + ".sensor")


sensor = load_controller()
REAL_PREHEAT_TARGET = sensor.preheat_target
# The cases built on this module run the trip state machine at the base 24°C. test_preheat_target
# covers a preheat that is raised because the wall is too warm for 24°C to start heating.
sensor.preheat_target = lambda room, wall, high, prefs: prefs.home
START = 1_800_000_000


class ScheduledTrip:
    """A real scheduled controller tick with in-memory states, Store and service calls."""

    def __init__(self, start=START, saved=None):
        saved = saved or {}
        self.start = self.now = start
        self.eta = start + 1200
        self.states = {}
        self.calls = AsyncMock()
        self.during_save = None
        self.saved = saved
        self.state(sensor.MODE, "自动")
        self.thermostat(21.5)

        controller = self.controller = sensor.HeatingStatus()
        controller.hass = SimpleNamespace(
            states=SimpleNamespace(get=self.states.get, is_state=self.is_state),
            services=SimpleNamespace(async_call=self.calls))
        controller._store = SimpleNamespace(async_save=self.save)
        controller._now = lambda: self.now
        controller._due = lambda left: self.eta
        controller._show = lambda *args: None
        controller._attr_native_value = "等待离家"
        controller._attr_extra_state_attributes = {}
        controller._forecast_floor = start
        controller._history = deque()
        controller._trip = sensor.Trip(left=start - 3600)
        controller._records = sensor.RunRecords(saved)
        controller._living = None
        controller._cold = sensor.ColdControl(saved, start)
        controller._samples = saved.get("samples", 0)
        controller._correction = saved.get("correction", 0)
        controller._bands = sensor.validate_band_corrections(saved.get("bands"), controller._correction)

    def state(self, key, value, **attrs):
        stamp = datetime.fromtimestamp(self.now, timezone.utc)
        self.states[key] = SimpleNamespace(state=value, attributes=attrs, last_reported=stamp,
                                           last_updated=stamp, context=SimpleNamespace(user_id=None))

    def is_state(self, key, value):
        return key in self.states and self.states[key].state == value

    def thermostat(self, low):
        self.state(sensor.CLIMATE, "heat", target_temp_low=low, target_temp_high=30,
                   current_temperature=23, fan_mode="auto")

    async def save(self, data):
        self.saved = json.loads(json.dumps(data, allow_nan=False))
        if self.during_save:
            action, self.during_save = self.during_save, None
            action()

    async def tick(self, seconds, room=22.5, target=None):
        self.now = self.start + seconds
        self.state(sensor.ROOM, str(room), unit_of_measurement="°C")
        if target is not None:
            self.thermostat(target)
        await self.controller._advance(None)

    async def through_arrival(self):
        await self.tick(130, target=24)
        await self.tick(300, room=23.5)
        for seconds in range(600, self.eta - self.start + 1, 300):
            await self.tick(seconds, room=23.2)


class HeatingDisplayTests(unittest.TestCase):
    def test_cold_run_displays_its_own_room_goal(self):
        records = sensor.RunRecords({})
        records.start("low_temp", START, 24, 19.9, START, {})
        obs = records.active["low_temp"]
        obs.readback(24, START, now=START, room=19.9, room_at=START)
        attrs = records.attributes(START, 19.9, START)
        self.assertEqual(attrs.get("距21°C_°C"), 1.1)
        self.assertNotIn("距23.5°C_°C", attrs)
        self.assertEqual(attrs["本次卧室目标_°C"], 21)

    def test_legacy_recovery_below_arrival_threshold_was_successful(self):
        records = sensor.RunRecords({})
        records.start("low_temp", START, 24.5, 19.8, START, {})
        obs = records.active["low_temp"]
        obs.readback(24.5, START, now=START, room=19.8, room_at=START)
        obs.observe(21.1, START + 300, now=START + 300)
        obs.observe(21.2, START + 900, now=START + 900)
        # Persist only fields from an actual 1.1.0 final summary.
        old = obs.finish(now=START+900, reason="低温加热结束 · 已回温")
        for name in ("time_to_21_s", "first_21_at", "room_goal_c", "room_goal_status",
                     "recovered_21_at", "time_to_confirmed_recovery_s", "living_delta_30m"):
            old.pop(name, None)
        self.assertEqual(old["threshold_status"], "not_reached")
        records = sensor.RunRecords({"completed": [old]})
        result = records.attributes(START + 900, 21.2, START + 900)["最近一次加热结果"]
        self.assertEqual(result["达标记录"], "已回温并保持10分钟")
        self.assertIsNone(result["首次达到21°C_分钟"])
        self.assertNotIn("首次达到23.5°C_分钟", result)

    def test_interruption_after_a_single_warm_reading_does_not_confirm_hold(self):
        records = sensor.RunRecords({})
        records.start("low_temp", START, 24, 19.9, START, {})
        obs = records.active["low_temp"]
        obs.readback(24, START, now=START, room=19.9, room_at=START)
        obs.observe(21.1, START + 300, now=START + 300)
        records.finish("low_temp", START+300, "手动暂停 · 保留当前设定")
        result = records.attributes(START+300, 21.1, START+300)["最近一次加热结果"]
        self.assertEqual(result["达标记录"], "中断")
        self.assertEqual(result.get("首次达到21°C_分钟"), 5)
        self.assertIsNone(result.get("确认持续回温_分钟"))


class RecordPathTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_trip_waits_for_complete_range_and_uses_current_eta(self):
        f = ScheduledTrip()
        f.eta = START + 3 * 3600
        trip = f.controller._trip
        await f.controller._save()
        await f.tick(0)
        f.state(sensor.CLIMATE, "unavailable")
        await f.tick(30)
        f.state(sensor.CLIMATE, "heat", target_temp_low=None, target_temp_high=None)
        await f.tick(60)
        self.assertIs(f.controller._trip, trip)
        self.assertEqual(f.saved["trip"]["left"], START - 3600)
        f.eta = START + 80 * 60
        await f.tick(600, target=21.5)
        f.calls.assert_not_awaited()
        await f.tick(1200)
        self.assertEqual(f.calls.await_count, 1)
        self.assertEqual(trip.due, f.eta)

    async def test_pending_command_needs_both_setpoints_for_ack_and_measurement(self):
        f = ScheduledTrip()
        await f.tick(0)
        self.assertEqual(f.calls.await_count, 1)
        trip = f.controller._trip
        obs = f.controller._records.active["scheduled"]
        f.state(sensor.CLIMATE, "heat", target_temp_low=24, target_temp_high=None)
        await f.tick(90)
        self.assertIs(f.controller._trip, trip)
        self.assertFalse(trip.acknowledged)
        self.assertIsNone(obs.readback_at)
        await f.tick(125, target=24)
        self.assertTrue(trip.acknowledged)
        self.assertEqual((trip.attempts, f.calls.await_count), (1, 1))
        self.assertEqual(obs.readback_at, START + 125)

    async def test_gap_preserves_retry_budget_and_existing_deadline(self):
        for restored_at, expected in ((180, 2), (1801, 1)):
            with self.subTest(restored_at=restored_at):
                f = ScheduledTrip()
                await f.tick(0)
                f.state(sensor.CLIMATE, "heat", target_temp_low=None, target_temp_high=30)
                await f.tick(120)
                self.assertEqual(f.calls.await_count, 1)
                await f.tick(restored_at, target=21.5)
                await f.tick(restored_at + 121)
                self.assertEqual(f.calls.await_count, expected)
                self.assertIsNone(f.controller._trip)

    async def test_inflight_gap_prevents_learning_even_if_the_range_recovers(self):
        f = ScheduledTrip()
        await f.tick(0)
        self.assertTrue(f.controller._trip.learn)
        f.state(sensor.CLIMATE, "unavailable")
        await f.tick(60)
        await f.through_arrival()
        self.assertEqual(f.saved["samples"], 0)
        result = f.saved["completed"][-1]
        self.assertIsNotNone(result["readback_at"])
        self.assertFalse(result["recovery_clean"])
        self.assertTrue(result["conditions"]["control_gap"])

    async def test_known_manual_target_wins_even_with_missing_high(self):
        for low in (23, 24):
            with self.subTest(low=low):
                f = ScheduledTrip()
                f.state(sensor.CLIMATE, "heat", target_temp_low=low, target_temp_high=None)
                await f.tick(0)
                self.assertIsNone(f.controller._trip)
                f.calls.assert_not_awaited()

    async def clean_history(self):
        saved = {}
        for day in range(-3, 0):
            trip = ScheduledTrip(START + day * 86400, saved)
            await trip.tick(0)
            await trip.through_arrival()
            saved = trip.saved
            self.assertTrue(saved["completed"][-1]["recovery_clean"])
        return saved

    async def test_manual_target_during_first_save_cannot_earn_heating_credit(self):
        trip = ScheduledTrip()
        trip.during_save = lambda: trip.thermostat(24)
        await trip.tick(0)
        self.assertEqual(trip.states[sensor.CLIMATE].attributes["target_temp_low"], 24)
        await trip.through_arrival()
        trip.calls.assert_not_awaited()
        self.assertIsNone(trip.saved["trip"])
        self.assertNotIn("scheduled", trip.saved["observations"])
        self.assertEqual((trip.saved["samples"], trip.saved["bands"]["60"]), (0, 0))
        self.assertFalse(any(run["recovery_clean"] for run in trip.saved["completed"]))

    async def test_eta_edit_before_retry_excludes_learning_and_shadow_score(self):
        history = await self.clean_history()
        trip = ScheduledTrip(saved=history)
        await trip.tick(0)
        snapshot = trip.saved["observations"]["scheduled"]["conditions"]["recovery_forecast"]
        self.assertIsNotNone(snapshot["forecast_minutes"])
        trip.eta += 300
        await trip.tick(121)
        self.assertEqual(trip.calls.await_count, 2)
        await trip.through_arrival()
        self.assertEqual(len(trip.saved["completed"]), 4)
        run = trip.saved["completed"][-1]
        self.assertIsNotNone(run["readback_at"])
        self.assertIsNotNone(run["time_to_23_5_s"])
        self.assertEqual(datetime.fromisoformat(run["eta"]).timestamp(), START + 1200)
        self.assertEqual(run["effective_eta_ts"], START + 1500)
        self.assertFalse(run["recovery_clean"])
        self.assertIsNone(run["recovery_abs_error_minutes"])
        self.assertEqual(trip.saved["samples"], history["samples"])
        self.assertEqual(trip.saved["bands"], history["bands"])

    async def test_unconfirmed_requests_stay_interrupted_and_count_as_missing(self):
        saved = await self.clean_history()
        for day in range(7):
            trip = ScheduledTrip(START + day * 86400, saved)
            await trip.tick(0)
            await trip.tick(121)
            await trip.tick(242)
            self.assertEqual(trip.calls.await_count, 2)
            self.assertEqual(len(trip.saved["completed"]), day + 4)
            run = trip.saved["completed"][-1]
            self.assertTrue(run["interrupted"])
            self.assertIsNone(run["readback_at"])
            self.assertIsNone(run["recovery_abs_error_minutes"])
            saved = trip.saved

        next_trip = ScheduledTrip(START + 7 * 86400, saved)
        await next_trip.tick(0)
        snapshot = next_trip.saved["observations"]["scheduled"]["conditions"]["recovery_forecast"]
        self.assertEqual((snapshot["run_count"], snapshot["sample_size"], snapshot["missing_count"]),
                         (10, 3, 7))
        self.assertIsNone(snapshot["forecast_minutes"])


if __name__ == "__main__":
    unittest.main()
