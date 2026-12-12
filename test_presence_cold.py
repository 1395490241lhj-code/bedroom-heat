"""Offline occupancy, manual ownership and measured recovery regressions."""
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, Mock

from custom_components.bedroom_heat.boost import Boost, ColdControl
from test_record_paths import ScheduledTrip, sensor
from test_boost_reconnect import unit


def report(cold, value, stamp, now=None):
    cold.evidence = cold.evidence.observe(value, stamp, stamp if now is None else now)


class PresenceEvidenceTests(unittest.TestCase):
    def test_exact_profile_thresholds_report_durations_and_progress(self):
        for presence, low, high in (("home", 20.5, 21.5), ("away", 19.5, 20.5),
                                    ("unknown", 20, 21)):
            with self.subTest(presence=presence):
                cold = ColdControl({}, -1)
                cold.set_presence(presence, -1)
                self.assertEqual(cold.thresholds, (low, high))
                for stamp in (0, 600, 900):
                    report(cold, low + 0.01, stamp)
                self.assertFalse(cold.evidence.cold)
                for stamp in (901, 1501, 1800):
                    report(cold, low, stamp)
                self.assertFalse(cold.evidence.cold)
                self.assertEqual(cold.evidence.progress_minutes(low, 1800, 1800, recovering=False), 14)
                report(cold, low, 1801)
                self.assertTrue(cold.evidence.cold)
                for stamp in (1802, 2402):
                    report(cold, high - 0.01, stamp)
                self.assertFalse(cold.evidence.recovered)
                report(cold, high, 2403)
                report(cold, high, 3004)  # >10 minute gap
                report(cold, high, 3004, 3500)  # repeated timer
                self.assertEqual(cold.evidence.progress_minutes(high, 3004, 3500, recovering=True), 0)
                report(cold, high, 3603)
                self.assertFalse(cold.evidence.recovered)
                report(cold, high, 3604)
                self.assertTrue(cold.evidence.recovered)
                report(cold, None, 3605)
                for stamp in (3606, 4206, 4506):
                    report(cold, low, stamp)
                self.assertTrue(cold.evidence.cold)

    def test_transition_excludes_cached_and_prior_reports_duplicate_preserves_time(self):
        cold = ColdControl({}, -1)
        for stamp in (0, 600):
            report(cold, 19, stamp)
        cold.set_presence("home", 601)
        for stamp in (600, 601, 900, 1500):
            report(cold, 19, stamp, max(601, stamp))
        self.assertFalse(cold.evidence.cold)
        cold.set_presence("home", 1799)
        report(cold, 19, 1800)
        self.assertTrue(cold.evidence.cold)


class EpisodeTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_uses_current_profile_and_records_goal_before_device_ack(self):
        for presence, low, goal in (("home", 20.5, 21.5), ("away", 19.5, 20.5)):
            with self.subTest(presence=presence):
                fixture = ScheduledTrip()
                parent = fixture.controller
                parent._trip = None
                cold = parent._cold
                cold.set_presence(presence, fixture.start)
                for seconds in (1, 601, 900, 901):
                    fixture.now = stamp = fixture.start + seconds
                    fixture.state(sensor.ROOM, str(low), unit_of_measurement="°C")
                    report(cold, low, stamp)
                    await cold.step(parent, stamp, fixture.states[sensor.CLIMATE], low, stamp, None)
                    self.assertEqual(fixture.calls.await_count, int(seconds == 901))
                self.assertEqual(parent._records.attributes(stamp, low, stamp)["本次卧室目标_°C"], goal)
                cold.set_presence("unknown", stamp + 1)
                self.assertEqual(parent._records.attributes(stamp + 1, low, stamp)["本次卧室目标_°C"], 21)

    def test_restoring_keeps_confirmed_goal_across_restart_and_presence_change(self):
        records = sensor.RunRecords({})
        records.start("low_temp", 0, 25, 19, 0, {"room_goal_c": 20.5, "recovered_goal_at": 800})
        saved = records.store_fields()
        saved["boost"] = vars(Boost(21.5, 25, 30, "auto", 0, 21.5, "restoring"))
        records = sensor.RunRecords(saved)
        cold = ColdControl(saved, 900, records=records)
        cold.set_presence("home", 900)
        self.assertEqual(cold.thresholds, (20.5, 21.5))
        self.assertEqual(records.attributes(900, 21, 900)["本次卧室目标_°C"], 20.5)

    async def test_persisted_block_uses_fixed_hold_with_its_own_start_time(self):
        for presence, before in (("away", 20.5), ("home", 21.5)):
            with self.subTest(presence=presence):
                cold = ColdControl({"cold_blocked": True}, -1)
                report(cold, 21, 0)
                cold.set_presence(presence, 500)
                parent = Mock(_save=AsyncMock())
                for stamp, value, blocked in ((500, 21, True), (501, before, True),
                                              (1101, 20.9, True), (1102, 21, True),
                                              (1701, 21, True), (1702, 21, False)):
                    report(cold, value, stamp)
                    await cold.step(parent, stamp, None, value, stamp, None)
                    self.assertEqual(cold.store_fields()["cold_blocked"], blocked)
                parent._save.assert_awaited_once()

    async def test_active_transition_changes_display_and_requires_fresh_recovery(self):
        for initial, current, goal in (("away", "home", 21.5), ("home", "away", 20.5)):
            with self.subTest(current=current):
                records = sensor.RunRecords({})
                records.start("low_temp", 0, 25, 19, 0, {})
                obs = records.active["low_temp"]
                obs.readback(25, 0, now=0, room=19, room_at=0)
                saved = records.store_fields()
                saved["boost"] = vars(Boost(21.5, 25, 30, "auto", 0, 25, "active"))
                records = sensor.RunRecords(saved)
                cold = ColdControl(saved, 1, records=records)
                parent = Mock(_records=records, _trip=None, _save=AsyncMock(), _overlap_schedule=AsyncMock())
                cold.set_presence(initial, 1)
                report(cold, 22, 2)
                cold.set_presence(current, 500)
                attrs = records.attributes(500, 20, 500)
                self.assertEqual(attrs["本次卧室目标_°C"], goal)
                self.assertEqual(attrs[f"距{goal:g}°C_°C"], goal - 20)
                self.assertNotIn(f"首次达到{goal:g}°C_分钟", attrs)
                for stamp, value in ((600, goal), (1199, goal), (1200, goal)):
                    report(cold, value, stamp)
                    records.report(value, stamp, stamp)
                    await cold.step(parent, stamp, unit(), value, stamp, None)
                    self.assertEqual(cold.run is None, stamp == 1200)
                last = records.completed[-1]
                self.assertEqual((last["room_goal_c"], last["room_goal_status"]), (goal, "held"))
                self.assertIsNotNone(last["recovered_goal_at"])
                self.assertEqual(last["time_to_confirmed_recovery_s"], 1200)
                self.assertEqual(last["time_to_21_s"], 600 if current == "home" else None)
                self.assertEqual(last["recovered_21_at"] is None, current == "away")
                result = sensor.RunRecords(records.store_fields()).attributes(1200, goal, 1200)["最近一次加热结果"]
                self.assertEqual(result["本次卧室目标_°C"], goal)
                self.assertEqual(result["确认持续回温_分钟"], 20)

    async def test_measured_21_hold_survives_unfinished_home_goal_and_transition(self):
        records = sensor.RunRecords({})
        records.start("low_temp", 0, 25, 19, 0, {})
        records.active["low_temp"].readback(25, 0, now=0)
        saved = records.store_fields()
        saved["boost"] = vars(Boost(21.5, 25, 30, "auto", 0, 25, "active"))
        cold = ColdControl(saved, 0, records=records)
        parent = Mock(_records=records, _trip=None, _save=AsyncMock(), _overlap_schedule=AsyncMock())
        cold.set_presence("home", 0)
        for stamp in (1, 601, 605):
            report(cold, 21, stamp)
            records.report(21, stamp, stamp)
            await cold.step(parent, stamp, unit(), 21, stamp, None)
        self.assertIsNotNone(cold.run)
        cold.set_presence("unknown", 610)
        await cold.finish(parent, 620, "手动暂停", interrupted=True)
        last = records.completed[-1]
        self.assertEqual(last["room_goal_status"], "interrupted")
        self.assertIsNone(last["recovered_goal_at"])
        self.assertIsNone(last["time_to_confirmed_recovery_s"])
        self.assertIsNotNone(last["recovered_21_at"])
        self.assertEqual(datetime.fromisoformat(last["recovered_21_at"]).timestamp(), 601)

    def test_display_distinguishes_fixed_21_measurement_from_episode_goal(self):
        records = sensor.RunRecords({})
        records.start("low_temp", 0, 25, 20, 0, {"room_goal_c": 21.5})
        obs = records.active["low_temp"]
        obs.readback(25, 0, now=0, room=20, room_at=0)
        records.report(21, 300, 300)
        attrs = records.attributes(300, 21, 300)
        self.assertEqual(attrs["本次卧室目标_°C"], 21.5)
        self.assertEqual(attrs["首次达到21°C_分钟"], 5)
        records.finish("low_temp", 300, "手动暂停")
        self.assertEqual(records.completed[-1]["room_goal_status"], "interrupted")
        self.assertIsNone(records.completed[-1]["time_to_confirmed_recovery_s"])


if __name__ == "__main__":
    unittest.main()
