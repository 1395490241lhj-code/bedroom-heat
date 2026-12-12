"""Regressions for 1.5.0: outcomes that used to leave the home cold or protection off.

Run locally with python3 -B -m unittest -v test_recovery_paths.
"""
import unittest
from unittest.mock import AsyncMock, Mock

from custom_components.bedroom_heat.boost import FAULT_BLOCK_SECONDS, MANUAL_BLOCK_SECONDS, ColdControl
from custom_components.bedroom_heat.presence import REPEAT_DEPARTURE, HouseholdPresence
import test_presence_control as fixture
from test_record_paths import sensor


def report(cold, value, stamp):
    cold.evidence = cold.evidence.observe(value, stamp, stamp)


class ColdBlockTests(unittest.IsolatedAsyncioTestCase):
    async def lapse(self, stored, limit):
        cold = ColdControl(stored, 0)
        parent = Mock(_save=AsyncMock())
        for stamp, blocked in ((limit - 1, True), (limit, False)):
            report(cold, 19, stamp)  # Still cold: only elapsed time can release the block.
            await cold.step(parent, stamp, None, 19, stamp, None)
            self.assertEqual(cold.blocked, blocked)
        self.assertNotIn("cold_block", cold.store_fields())
        parent._save.assert_awaited_once()

    async def test_device_fault_block_lapses_after_thirty_minutes_in_a_cold_room(self):
        await self.lapse({"cold_blocked": True, "cold_block": {"at": 0, "fault": True}}, FAULT_BLOCK_SECONDS)

    async def test_owner_block_lapses_after_six_hours_in_a_cold_room(self):
        await self.lapse({"cold_blocked": True, "cold_block": {"at": 0, "fault": False}}, MANUAL_BLOCK_SECONDS)

    async def test_block_stored_by_an_earlier_release_counts_from_load(self):
        await self.lapse({"cold_blocked": True}, MANUAL_BLOCK_SECONDS)

    async def test_finish_records_the_kind_of_block(self):
        sink = Mock(_save=AsyncMock(), _records=Mock())
        for fault, limit in ((True, FAULT_BLOCK_SECONDS), (False, MANUAL_BLOCK_SECONDS)):
            cold = ColdControl({}, 0)
            await cold.finish(sink, 100, "结束", interrupted=True, fault=fault)
            self.assertEqual(cold.store_fields()["cold_block"], {"at": 100, "fault": fault})
            self.assertEqual(cold.block_ends(), 100 + limit)
        await cold.finish(sink, 200, "结束", interrupted=False, fault=True)
        self.assertFalse(cold.blocked)
        self.assertIsNone(cold.block_ends())


class RepeatDepartureTests(unittest.TestCase):
    def test_only_a_late_repeat_departure_without_a_trip_counts_again(self):
        presence = HouseholdPresence()
        self.assertTrue(presence.record("away", 100, None, None, None, renew=True))
        late = 100 + REPEAT_DEPARTURE
        self.assertFalse(presence.record("away", late - 1, None, None, None, renew=True))
        self.assertFalse(presence.record("away", late, None, None, None))
        self.assertEqual(presence.departed, 100)
        self.assertTrue(presence.record("away", late, None, None, None, renew=True))
        self.assertEqual(presence.departed, late)
        self.assertTrue(presence.record("home", late + 1, None, None, None, renew=True))
        self.assertFalse(presence.record("home", late + REPEAT_DEPARTURE * 2, None, None, None, renew=True))


class ControllerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.case = fixture.PresenceControlTests()
        self.case.start()
        self.f = self.case.f
        self.c = self.case.control
        self.shown = []
        self.c._show = lambda message, *rest: self.shown.append(message)

    def last(self):
        """The newest status. The stubbed _show keeps no display, so each tick repeats 等待离家."""
        return next(message for message in reversed(self.shown) if message != "等待离家")

    async def leave(self):
        await self.case.signal(fixture.DEPARTURE)

    async def home(self):
        await self.case.signal(fixture.ARRIVAL)

    async def echo(self, low, **kw):
        self.case.readback(low, **kw)
        await self.case.drain()

    async def tick(self, seconds):
        self.f.now += seconds
        self.f.thermostat(self.f.states[sensor.CLIMATE].attributes["target_temp_low"])
        await self.c._tick(None)

    async def expire(self):
        """A confirmed setback whose trip ends at 36 hours with nobody home."""
        await self.leave()
        await self.echo(21.5)
        self.c._due = lambda left: None
        await self.tick(sensor.MAX_TRIP_SECONDS + 60)
        self.assertIsNone(self.c._trip)
        self.assertIn("离家记录已过期", self.shown)
        self.case.assert_commands([21.5])

    async def test_arrival_after_an_expired_trip_restores_comfort(self):
        await self.expire()
        await self.home()
        self.case.assert_commands([21.5, 24])
        self.assertEqual(self.last(), "实际到家 · 已请求 24°C")
        await self.echo(24)
        self.assertIsNone(self.c._away_hold)
        self.assertIsNone(self.f.saved["away_hold"])
        self.assertEqual(self.last(), "实际到家 · 恒温器已恢复 24°C")
        await self.tick(600)
        self.case.assert_commands([21.5, 24])

    async def test_arrival_leaves_a_setpoint_someone_else_chose(self):
        for change in ({"low": 23}, {"low": 21.5, "user": "operator"}, {"mode": "暂停"}):
            with self.subTest(change=change):
                self.setUp()
                await self.expire()
                if "mode" in change:
                    self.case.publish(sensor.MODE, change["mode"])
                    await self.case.drain()
                    self.case.publish(sensor.MODE, "自动")
                else:
                    self.case.publish(sensor.CLIMATE, "heat", target_temp_low=change["low"],
                                      target_temp_high=30, fan_mode="auto", current_temperature=24,
                                      user=change.get("user"))
                await self.case.drain()
                self.assertIsNone(self.c._away_hold)
                self.assertIsNone(self.f.saved["away_hold"])  # A restart must not revive it.
                await self.home()
                await self.tick(300)
                self.case.assert_commands([21.5])

    async def test_a_changed_upper_bound_or_fan_also_releases_the_setpoint(self):
        for attrs in ({"target_temp_high": 27, "fan_mode": "auto"}, {"target_temp_high": 30, "fan_mode": "low"}):
            with self.subTest(attrs=attrs):
                self.setUp()
                await self.expire()
                self.case.publish(sensor.CLIMATE, "heat", target_temp_low=21.5, current_temperature=24, **attrs)
                await self.case.drain()
                self.assertIsNone(self.f.saved["away_hold"])
                await self.home()
                self.assertEqual(len(self.f.calls.await_args_list), 1)

    async def test_departure_cancels_an_arrival_restore_that_never_reached_the_thermostat(self):
        for stale in (False, True):
            with self.subTest(stale=stale):
                self.setUp()
                await self.expire()
                if stale:
                    self.f.now += 3 * 3600  # Online, but no report for longer than two hours.
                else:
                    self.f.state(sensor.CLIMATE, "unavailable")
                await self.home()
                self.assertIsNotNone(self.c._away_hold["return_at"])
                self.f.now += 600
                await self.leave()
                self.assertIsNone(self.c._away_hold)
                self.f.now += 600
                self.f.thermostat(21.5)
                await self.c._tick(None)
                await self.tick(300)
                self.case.assert_commands([21.5])

    async def test_departure_during_an_unread_arrival_restore_is_refused_and_reported(self):
        await self.expire()
        await self.home()
        self.case.assert_commands([21.5, 24])
        self.f.now += 20
        await self.leave()
        self.assertIsNone(self.c._trip)
        self.assertEqual(self.last(), "离家通知未执行 · 到家恢复 24°C 尚未回读")
        await self.echo(24)
        self.case.assert_commands([21.5, 24])

    async def test_repeated_refused_departure_is_announced_each_time(self):
        self.f.state(sensor.CLIMATE, "off")
        alerts = []
        self.c._show = sensor.HeatingStatus._show.__get__(self.c)
        self.c._alert = lambda message, now: alerts.append(message)
        self.c._local = str
        self.c.async_write_ha_state = lambda: None
        self.c._forecast, self.c._samples = {}, 0
        await self.leave()
        first = self.c._shown_at
        self.f.now += REPEAT_DEPARTURE
        await self.leave()
        self.assertEqual(alerts, ["离家通知未执行 · 请核对制热模式和温控范围"] * 2)
        self.assertGreater(self.c._shown_at, first)

    async def test_deferred_departure_that_times_out_is_reported(self):
        self.case.readback(24, partial=True)
        await self.case.drain()
        await self.leave()
        self.assertEqual(self.last(), "已记录离家 · 等待温控回读")
        await self.tick(301)
        self.assertEqual(self.last(), "离家通知未执行 · 温控回读超时")
        self.case.assert_commands([])

    async def test_restore_the_device_never_accepts_is_released_after_the_fault_delay(self):
        await self.case.start_boost(self.f, 23, 24)
        await self.echo(24)
        for minute in (20, 26, 31):
            await self.case.report_room(self.f.start + minute * 60, 21.5)
        self.case.assert_commands([24, 21.5])
        await self.tick(121)
        self.case.assert_commands([24, 21.5, 21.5])
        await self.tick(FAULT_BLOCK_SECONDS - 1)
        self.assertEqual(self.c._cold.run.phase, "restoring")
        await self.tick(60)
        self.assertIsNone(self.c._cold.run)
        self.assertTrue(self.c._cold.block_fault)
        self.assertEqual(self.last(), "临时设定恢复未获确认 · 本次停止")
        self.case.assert_commands([24, 21.5, 21.5])

    async def test_change_and_change_back_between_ticks_still_releases_the_setpoint(self):
        await self.expire()
        async with self.c._lock:
            self.case.readback(23)
            self.case.readback(21.5)
        await self.case.drain()
        await self.home()
        self.case.assert_commands([21.5])

    async def test_unconfirmed_arrival_restore_stops_after_two_requests(self):
        await self.expire()
        await self.home()
        await self.tick(60)
        self.case.assert_commands([21.5, 24])
        await self.tick(61)
        self.case.assert_commands([21.5, 24, 24])
        await self.tick(121)
        self.case.assert_commands([21.5, 24, 24])
        self.assertIsNone(self.c._away_hold)
        self.assertEqual(self.last(), "到家恢复 24°C 未获确认 · 本次停止")

    async def test_arrival_waits_for_the_thermostat_before_restoring(self):
        await self.expire()
        self.f.state(sensor.CLIMATE, "unavailable")
        await self.home()
        self.case.assert_commands([21.5])
        self.assertEqual(self.c._away_hold["return_at"], self.f.now)
        self.f.now += 600
        self.f.thermostat(21.5)
        await self.c._tick(None)
        self.case.assert_commands([21.5, 24])

    async def test_hold_survives_a_store_roundtrip_and_old_trips_gain_one(self):
        await self.leave()
        hold = {"at": self.c._trip.left, "high": 30, "fan": "auto"}
        self.assertEqual(self.f.saved["away_hold"], hold)
        await self.echo(21.5)
        self.c._due = lambda left: None
        await self.tick(sensor.MAX_TRIP_SECONDS + 60)
        self.assertEqual(self.f.saved["away_hold"], hold)

    async def test_late_repeat_departure_after_a_missed_arrival_sets_back_again(self):
        await self.leave()
        await self.echo(21.5)
        await self.echo(24)  # Someone came home and raised it; the arrival signal was lost.
        self.assertIsNone(self.c._trip)
        self.assertIsNone(self.c._away_hold)
        self.f.now += REPEAT_DEPARTURE - 60
        self.f.thermostat(24)
        await self.leave()
        self.case.assert_commands([21.5])
        self.f.now += 120
        self.f.thermostat(24)
        await self.leave()
        self.case.assert_commands([21.5, 21.5])
        self.assertIsNotNone(self.c._trip)
        self.assertEqual(self.c._trip.left, self.f.now)

    async def test_cold_room_at_the_temporary_limit_reports_why_nothing_happened(self):
        self.f.state(sensor.CLIMATE, "heat", target_temp_low=25.5, target_temp_high=30,
                     fan_mode="auto", current_temperature=24.5)
        for minute in (1, 9, 16, 17):
            await self.case.report_room(self.f.start + minute * 60, 19.5)
        self.case.assert_commands([])
        self.assertEqual(self.c._cold.skip_reason, "制热设定已达临时加热上限")
        self.f.state(sensor.CLIMATE, "heat", target_temp_low=21.5, target_temp_high=30, fan_mode="auto")
        await self.case.report_room(self.f.start + 17 * 60 + 30, 19.5)
        self.assertEqual(self.c._cold.skip_reason, "恒温器墙温读数缺失")
        self.f.state(sensor.CLIMATE, "heat", target_temp_low=21.5, target_temp_high=30,
                     fan_mode="auto", current_temperature=23)
        await self.case.report_room(self.f.start + 18 * 60, 19.5)
        self.assertIsNone(self.c._cold.skip_reason)
        self.case.assert_commands([24])

    async def test_only_outcomes_needing_the_owner_raise_a_notification(self):
        self.c.hass.services.has_service = lambda domain, name: (domain, name) == ("persistent_notification", "create")
        self.c._local = lambda stamp: "local"
        for message in ("等待离家", "等待恒温器确认", "手动确认设定 · 已让出控制", "低温临时加热中"):
            self.c._alert(message, self.f.now)
        await self.case.drain()
        self.f.calls.assert_not_awaited()
        for message in ("离家通知未执行 · 请核对制热模式和温控范围", "恒温器未确认 · 本次停止",
                        "低温加热未获确认 · 本次停止"):
            self.c._alert(message, self.f.now)
        await self.case.drain()
        self.assertEqual(self.f.calls.await_count, 3)
        domain, name, data = self.f.calls.await_args.args
        self.assertEqual((domain, name, data["notification_id"]),
                         ("persistent_notification", "create", "bedroom_heat_alert"))
        self.assertIn("低温加热未获确认", data["message"])

    async def test_notification_failure_never_reaches_the_controller(self):
        self.c._local = lambda stamp: "local"
        with self.assertLogs(sensor._LOGGER, "ERROR"):  # This fixture has no has_service.
            self.c._alert("恒温器未确认 · 本次停止", self.f.now)


class CompletedLimitTests(unittest.TestCase):
    def test_each_source_keeps_its_own_latest_two_hundred(self):
        old = ([{"source": "scheduled", "n": n} for n in range(10)]
               + [{"source": "low_temp", "n": n} for n in range(200)])
        records = sensor.RunRecords({"completed": old})
        records.start("low_temp", 0, 24, 19.9, 0, {})
        records.finish("low_temp", 60, "结束")
        cold = [run for run in records.completed if run["source"] == "low_temp"]
        self.assertEqual(len(cold), 200)
        self.assertEqual(cold[0]["n"], 1)
        self.assertEqual(cold[-1]["reason"], "结束")
        self.assertEqual(sum(run["source"] == "scheduled" for run in records.completed), 10)


if __name__ == "__main__":
    unittest.main()
