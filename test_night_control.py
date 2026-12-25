"""Night control on the real controller. Run locally with python3 -B -m unittest -v test_night_control."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_boost_reconnect import BoostControllerFixture
from test_record_paths import REAL_PREHEAT_TARGET, ScheduledTrip, sensor

ENTITY = "ai_task.fixture"
ARRIVAL = "input_button.bedroom_heat_arrival"
ZONE = timezone(timedelta(hours=-5))
FANS = ["auto", "low", "medium", "high"]
RAISE, FAN_UP = ("set_temperature", 25.0, 30), ("set_fan_mode", "medium")
RESTORE, FAN_BACK = ("set_temperature", 24.5, 30), ("set_fan_mode", "auto")
LIVING = "sensor.living_fixture"


def at(hour, minute=0, day=2):
    return datetime(2026, 12, day, hour, minute, tzinfo=ZONE).timestamp()


class NightControlTests(BoostControllerFixture):
    def setUp(self):
        self.attach(ScheduledTrip(start=at(22)))
        self.c = self.control
        self.c._night_clock = lambda: datetime.fromtimestamp(self.f.now, ZONE)
        self.f.state(ARRIVAL, "unknown")
        self.unit()
        self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")
        self.f.state(sensor.AI, "Claude")
        self.c._ai_entities = lambda preferred: [ENTITY]
        self.c._night_store = SimpleNamespace(async_save=AsyncMock())
        self.shown = []
        self.c._show = lambda message, *rest: self.shown.append(message)
        self.answer = {"setpoint": 25, "fan": "medium", "reason": "卧室偏冷"}
        self.f.calls.side_effect = self.reply

    def reply(self, domain, service, data, **kw):
        if domain == "ai_task":
            if isinstance(self.answer, Exception):
                raise self.answer
            return {"data": self.answer}

    def unit(self, low=24.5, fan="auto", *, wall=23.5, high=30):
        self.f.state(sensor.CLIMATE, "heat", target_temp_low=low, target_temp_high=high, fan_mode=fan,
                     current_temperature=wall, fan_modes=FANS)

    async def report(self, state="heat", **changes):
        """The thermostat reports new values, as after a write or an owner's change."""
        self.publish(sensor.CLIMATE, state, **self.f.states[sensor.CLIMATE].attributes | changes)
        await self.drain()

    async def decide(self):
        await self.c._night_cycle(self.f.now, self.c._night_clock())
        return self.c._night.decisions[-1]

    async def tick(self, seconds=60, room=20.8):
        """Time passes; the thermostat and the bedroom sensor report their unchanged values."""
        self.f.now += seconds
        unit = self.f.states[sensor.CLIMATE]
        self.f.state(sensor.CLIMATE, unit.state, **unit.attributes)
        self.f.state(sensor.ROOM, str(room), unit_of_measurement="°C")
        await self.c._tick(None)

    def commands(self):
        made = []
        for call in self.f.calls.await_args_list:
            domain, service, data = call.args
            if domain == "climate":
                made.append((service, data["target_temp_low"], data["target_temp_high"])
                            if service == "set_temperature" else (service, data["fan_mode"]))
        return made

    def asked(self):
        return sum(call.args[0] == "ai_task" for call in self.f.calls.await_args_list)

    async def applied(self):
        """A night session with setpoint 25 and fan medium, both read back."""
        row = await self.decide()
        await self.report(target_temp_low=25.0)
        await self.report(fan_mode="medium")
        self.assertEqual(self.commands(), [RAISE, FAN_UP])
        self.assertEqual(self.c._night_session["writes"], {})
        return row

    async def test_a_reply_after_the_configured_wake_time_cannot_start_a_session(self):
        self.f.now = at(7, 59)
        self.unit()
        self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")

        def delayed(domain, service, data, **kw):
            if domain == "ai_task":
                self.f.now += 61
                return {"data": self.answer}

        self.f.calls.side_effect = delayed
        result = await self.decide()
        self.assertFalse(result["applied"])
        self.assertEqual(self.commands(), [])
        self.assertIsNone(self.c._night_session)

    async def test_save_and_retry_cannot_carry_commands_across_the_priority_switch(self):
        for during_save in (True, False):
            with self.subTest(during_save=during_save):
                self.setUp()
                self.c._prefs = sensor.Preferences.parse({"switch": "22:01", "first_priority": "bedroom",
                                                          "second_priority": "living_room"})
                if during_save:
                    self.f.during_save = lambda: setattr(self.f, "now", at(22, 1))
                row = await self.decide()
                await self.tick(125)
                self.assertEqual(self.commands(), [] if during_save else [RAISE, FAN_UP])
                self.assertEqual(row["applied"], not during_save)

    async def test_erv_cannot_turn_off_when_saving_crosses_an_early_wake(self):
        self.c._prefs = sensor.Preferences.parse({"switch": "21:30", "wake": "22:01"})
        self.f.state(sensor.ERV, "on")
        record = self.c._night_erv = {"key": at(17), "want": "off", "attempts": 0}
        self.f.during_save = lambda: setattr(self.f, "now", at(22, 1))
        await self.c._night_erv_send(record, self.f.now, "on")
        self.assertFalse(any(c.args[0] == "switch" for c in self.f.calls.await_args_list))

    async def test_configured_sleep_boundary_and_wake_restore(self):
        self.c._prefs = sensor.Preferences.parse({"start": "21:45", "switch": "23:30", "wake": "06:15",
                                                  "first_priority": "bedroom", "second_priority": "living_room",
                                                  "sleep_low": 21, "sleep_high": 22})
        self.unit(low=25, wall=24.2)
        self.f.state(sensor.ROOM, "22.2", unit_of_measurement="°C")
        self.answer = {"setpoint": 25.5, "fan": "auto", "reason": "fixture"}
        row = await self.decide()
        self.assertEqual(row["inputs"]["priority"], "bedroom")
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])
        self.assertEqual(self.c._night_session["key"], at(21, 45))
        await self.report(target_temp_low=24)
        self.f.now = at(23, 28)
        self.unit(low=24)
        self.f.state(sensor.ROOM, "22.2", unit_of_measurement="°C")
        await self.decide()
        self.f.now = at(23, 30)
        self.assertTrue(self.c._night_handover(self.f.now, self.c._night_clock()))
        self.f.now = at(6, 14, day=3)
        await self.tick(60, room=22.2)
        self.assertEqual(self.commands()[-1], ("set_temperature", 25, 30))
        await self.report(target_temp_low=25)
        self.assertIsNone(self.c._night_session)

    async def test_owner_pause_can_be_extended_without_affecting_other_controllers(self):
        self.c._prefs = sensor.Preferences.parse({"manual_minutes": 45})
        await self.applied()
        await self.report(target_temp_low=23.0)
        self.f.now += 31 * 60
        self.assertTrue(self.c._night_stopped())
        self.f.now += 14 * 60
        self.assertFalse(self.c._night_stopped())

    async def test_manual_deadline_survives_changes_to_the_next_hold_duration(self):
        legacy = {"at": self.f.now, "owner": True}
        self.c._prefs = sensor.Preferences.parse({"manual_minutes": 90})
        extended = self.c._manual_stop(self.f.now)
        self.f.now += 31 * 60
        self.assertFalse(self.c._night_holds(legacy))
        self.c._prefs = sensor.Preferences.parse({})
        self.assertTrue(self.c._night_holds(extended))
        self.f.now += 59 * 60
        self.assertFalse(self.c._night_holds(extended))

    async def test_proposal_is_applied_recorded_and_confirmed_by_read_back(self):
        row = await self.applied()
        self.assertEqual((row["applied"], row["why"], row["source"], row["entity"]), (True, None, "ai", ENTITY))
        self.assertEqual(row["proposal"], {"setpoint": 25.0, "fan": "medium", "reason": "卧室偏冷"})
        self.assertEqual(row["inputs"]["heat_setpoint_c"], 24.5)
        session = self.f.saved["night_session"]
        self.assertEqual((session["low"], session["high"], session["fan"]), (24.5, 30, "auto"))
        self.assertEqual(session["now"], {"low": 25.0, "fan": "medium"})
        self.assertEqual(self.c._night_mode(), "自动调控")
        self.assertEqual(self.c._night.attributes(self.f.now, str, self.c._night_mode())["夜间调控"],
                         "制热设定 25.0°C · 风档 medium")
        await self.tick(300)
        self.assertEqual(self.commands(), [RAISE, FAN_UP])
        self.assertIsNone(self.c._night_stop)  # Its own echoes are not an owner change.
        self.assertFalse(self.c._cold.blocked)
        self.answer = {"setpoint": 25, "fan": "medium", "reason": "保持"}
        await self.tick(1500)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "无需改动"))
        self.assertEqual(self.c._night.decisions[0]["after"],
                         {"minutes": 30, "bedroom_c": 20.8, "heat_setpoint_c": 25.0, "fan": "medium"})

    async def test_local_limits_clamp_the_setpoint(self):
        self.answer = {"setpoint": 25.5, "fan": "auto", "reason": "更暖"}
        row = await self.decide()
        self.assertEqual(self.commands(), [RAISE])  # At most 0.5 per decision.
        self.assertEqual((row["proposal"]["setpoint"], row["raw"]["setpoint"]), (25.0, 25.5))
        await self.report(target_temp_low=25.0)
        self.answer = {"setpoint": 22.5, "fan": "auto", "reason": "降温"}
        for expected in (24.5, 24.5):  # The 20.8 C bedroom is below the evening line: the setpoint that heats is kept.
            await self.tick(1800)
            row = await self.decide()
            self.assertEqual(row["proposal"]["setpoint"], expected)
            await self.report(target_temp_low=expected)
        self.assertEqual(self.commands(), [RAISE, RESTORE])
        self.assertEqual(self.c._night_session["low"], 24.5)

    async def test_setpoint_is_not_raised_over_a_warm_wall_or_above_the_upper_bound(self):
        for change in ({"wall": 26.5}, {"high": 24.5}):
            with self.subTest(change=change):
                self.setUp()
                self.unit(**change)
                self.answer = {"setpoint": 24.5, "fan": "low", "reason": "试试"} if "high" in change else self.answer
                row = await self.decide()
                self.assertEqual(self.commands(), [("set_fan_mode", row["proposal"]["fan"])])
                self.assertEqual(row["proposal"]["setpoint"], 24.5)

    async def test_fan_high_is_never_sent(self):
        self.answer = {"setpoint": 25, "fan": "high", "reason": "最快"}
        row = await self.decide()
        self.assertEqual((row["source"], row["error"]), ("local", "回答超出本地限制"))
        self.assertEqual(self.commands(), [FAN_UP])
        # The write site refuses it even if a stored session were to ask for it.
        await self.c._night_write("fan", "high", self.f.states[sensor.CLIMATE], self.c._night_session)
        await self.report(fan_mode="medium")
        self.c._night_session["now"]["fan"] = "high"
        self.c._night_session["writes"]["fan"] = {"from": ["medium"], "attempts": 0, "at": 0}
        for _ in range(3):
            await self.tick(121)
        self.assertEqual(self.commands(), [FAN_UP])
        self.assertIsNone(self.c._night_session)
        self.assertNotIn("high", str(self.f.calls.await_args_list[-1]))

    async def test_fan_the_owner_left_on_high_is_not_touched(self):
        self.unit(fan="high")
        row = await self.decide()
        self.assertEqual(self.commands(), [RAISE])
        self.assertEqual(row["proposal"]["fan"], "high")
        self.assertEqual(row["raw"]["fan"], "medium")

    async def test_owner_change_hands_off_for_half_an_hour_and_nothing_is_restored(self):
        changes = ({"target_temp_low": 23.5}, {"target_temp_high": 28}, {"fan_mode": "low"}, {"state": "off"})
        for change in changes:
            with self.subTest(change=change):
                self.setUp()
                await self.applied()
                await self.report(**change)
                self.assertIsNone(self.c._night_session)
                self.assertNotIn("night_session", self.f.saved)
                self.assertTrue(self.f.saved["night_stop"]["owner"])
                self.assertEqual(self.c._night_mode(), "已让出")
                if "state" in change:
                    await self.report()
                await self.tick(1500)
                row = await self.decide()
                self.assertEqual((row["applied"], row["why"]), (False, "已让出"))
                self.assertEqual(self.commands(), [RAISE, FAN_UP])

    async def test_night_control_takes_over_again_half_an_hour_after_the_last_manual_change(self):
        await self.applied()
        await self.report(target_temp_low=24.0, fan_mode="low")  # The owner's values.
        await self.tick(1200)
        await self.report(fan_mode="auto")  # Another manual change: the half hour starts again.
        await self.tick(1500)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"], self.c._night_mode()), (False, "已让出", "已让出"))
        await self.tick(1800)
        self.answer = {"setpoint": 24.5, "fan": "medium", "reason": "接管"}
        row = await self.decide()
        self.assertEqual((row["applied"], self.c._night_mode()), (True, "自动调控"))
        self.assertEqual(self.commands()[2:], [("set_temperature", 24.5, 30), FAN_UP])
        session = self.c._night_session  # 08:00 puts back what the owner last set.
        self.assertEqual((session["low"], session["fan"]), (24.0, "auto"))

    async def test_owner_change_while_a_write_is_pending_also_wins(self):
        await self.decide()
        await self.report(target_temp_low=25.0)  # The fan write is still unread.
        self.assertIn("fan", self.c._night_session["writes"])
        await self.report(fan_mode="low")
        self.assertIsNone(self.c._night_session)
        await self.tick(121)
        await self.tick(121)
        self.assertEqual(self.commands(), [RAISE, FAN_UP])
        self.assertFalse([message for message in self.shown if "未获确认" in message])

    async def test_owner_change_before_any_night_write_and_the_next_window(self):
        await self.report(target_temp_low=25.5)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "已让出"))
        self.assertEqual(self.commands(), [])
        self.f.now += 1799
        self.assertEqual(self.c._night_mode(), "已让出")
        self.f.now += 1
        self.assertEqual(self.c._night_mode(), "自动调控")
        await self.tick()
        row = await self.decide()
        self.assertTrue(row["applied"])
        self.assertEqual(self.commands(), [RAISE, FAN_UP])  # The model's 25.0 is one step below the owner's 25.5.
        self.assertEqual(self.c._night_session["low"], 25.5)

    async def test_originals_are_restored_at_0800(self):
        await self.applied()
        self.f.now = at(7, 58, day=3)
        await self.tick()
        self.assertEqual(self.commands(), [RAISE, FAN_UP])
        await self.tick(120)
        self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK])
        self.assertEqual(self.f.saved["night_session"]["ending"], "夜间时段结束")
        await self.report(target_temp_low=24.5)
        self.assertIsNotNone(self.c._night_session)
        await self.report(fan_mode="auto")
        self.assertIsNone(self.c._night_session)
        self.assertNotIn("night_session", self.f.saved)
        self.assertIsNone(self.c._night_stop)
        await self.tick(600)
        self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK])

    async def test_pause_restores_the_originals(self):
        await self.applied()
        self.publish(sensor.MODE, "暂停")
        await self.drain()
        self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK])
        await self.report(target_temp_low=24.5, fan_mode="auto")
        self.assertIsNone(self.c._night_session)
        await self.tick(1800)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "控制已暂停"))

    async def test_away_without_a_departure_setback_restores_both(self):
        await self.applied()
        self.c._presence.state = "away"  # As after a departure the controller refused.
        await self.tick()
        self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK])
        self.assertEqual(self.c._night_session["ending"], "全家离家")

    async def restart(self, moment):
        old = self.f
        self.assertFalse(self.pending)
        self.attach(ScheduledTrip(start=moment, saved=old.saved))
        self.f.calls = self.control.hass.services.async_call = old.calls
        self.f.states.update({key: old.states[key] for key in (sensor.CLIMATE, sensor.ROOM)})
        self.control._night_load(self.f.saved)
        self.control._night_clock = lambda: datetime.fromtimestamp(self.f.now, ZONE)
        self.control._show = lambda message, *rest: self.shown.append(message)
        self.c = self.control

    async def test_restart_mid_session_still_restores_at_0800(self):
        await self.applied()
        await self.restart(at(3, day=3))
        await self.tick()
        self.assertEqual(self.c._night_session["now"], {"low": 25.0, "fan": "medium"})
        self.assertEqual(self.commands(), [RAISE, FAN_UP])
        await self.restart(at(9, day=3))  # HA was down across the end of the night.
        await self.tick()
        self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK])
        await self.restart(at(9, 1, day=3))  # And again before the restore was read back.
        await self.tick()
        await self.report(target_temp_low=24.5, fan_mode="auto")
        self.assertIsNone(self.c._night_session)
        self.assertNotIn("night_session", self.f.saved)
        self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK])

    async def test_restart_after_the_owner_changed_the_thermostat_restores_nothing(self):
        await self.applied()
        self.unit(23.0, "medium")  # Changed while HA was down: no event reaches the controller.
        await self.restart(at(9, day=3))
        await self.tick()
        self.assertEqual(self.commands(), [RAISE, FAN_UP, FAN_BACK])  # Only the field it still holds.

    async def test_unconfirmed_write_is_reported_and_ends_the_night(self):
        await self.decide()
        await self.report(target_temp_low=25.0)
        await self.tick(60)
        self.assertEqual(self.commands(), [RAISE, FAN_UP])
        await self.tick(61)
        self.assertEqual(self.commands(), [RAISE, FAN_UP, FAN_UP])
        await self.tick(121)
        failed = "夜间调控未获确认 · 本次停止 · 调控前为 24.5°C auto"
        self.assertEqual(self.shown.count(failed), 1)
        self.assertTrue(any(word in failed for word in sensor.ALERT_WORDS))
        self.assertIsNone(self.c._night_session)
        await self.report(fan_mode="medium")  # The write lands late: still not an owner change.
        self.assertEqual(self.c._night_mode(), "自动调控")
        await self.tick(1800)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "指令未获确认 · 今晚停止"))
        self.f.now = at(8, 1, day=3)
        await self.tick()
        self.assertEqual(self.commands(), [RAISE, FAN_UP, FAN_UP])

    async def test_departure_takes_the_setpoint_and_records_the_values_from_before_the_night(self):
        await self.applied()
        self.f.eta = self.f.now + 8 * 3600
        self.publish(sensor.DEPARTURE, datetime.fromtimestamp(self.f.now + 1, timezone.utc).isoformat())
        await self.drain()
        self.assertEqual(self.commands(), [RAISE, FAN_UP, ("set_temperature", 21.5, 30), FAN_BACK])
        setback = self.f.saved["departure_setback"]
        self.assertEqual((setback["original"], setback["fan"]), (24.5, "auto"))
        self.assertEqual(self.f.saved["away_hold"]["fan"], "auto")
        await self.report(target_temp_low=21.5)  # The fan still reads medium.
        self.assertIsNone(self.c._setback)
        self.assertIsNotNone(self.c._trip)
        await self.report(fan_mode="auto")
        self.assertIsNone(self.c._night_session)
        self.assertIsNotNone(self.c._trip)
        self.assertIsNone(self.c._night_stop)
        await self.tick(300)
        self.assertEqual(self.commands(), [RAISE, FAN_UP, ("set_temperature", 21.5, 30), FAN_BACK])
        self.assertNotIn("离家保温已让出控制", self.shown)

    async def test_no_night_write_while_a_trip_is_in_progress(self):
        self.c._trip = sensor.Trip(left=self.f.now - 60)
        self.unit(22.5)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "离家或到家流程进行中"))
        self.c._trip = None
        self.c._presence.state = "away"
        await self.c._night_cycle(self.f.now + 1800, self.c._night_clock())
        self.assertEqual(len(self.c._night.decisions), 1)
        self.assertEqual(self.commands(), [])

    async def test_cold_departure_through_preheat_eta_and_late_arrival(self):
        """Use the actual schedule and fresh reports through both handoffs."""
        self.enterContext(patch.object(sensor, "preheat_target", REAL_PREHEAT_TARGET))
        f, c = self.f, self.c
        f.now = start = at(15, 45, day=3)
        f.eta = at(17, 30, day=3)
        c._presence.record("away", start, None, None, None)
        c._cold.set_presence("away", start)
        c._trip = sensor.Trip(left=start)
        self.unit(21.5, wall=23)
        self.living(23.8)
        for minute in (1, 6, 11, 16):
            await self.report_room(start + minute * 60, 19.4)
        first = ("set_temperature", 24.0, 30)
        self.assertEqual(self.commands(), [first])
        await self.report(target_temp_low=24, current_temperature=23.5)
        for minute in range(20, 106, 5):
            f.now = start + minute * 60
            self.unit(24 if minute <= 30 else 24.5, wall=23.5)
            self.living(23.8)
            await self.report_room(f.now, 19.4)
            if minute == 30:
                self.assertEqual(self.commands(), [first, RESTORE])
                await self.report(target_temp_low=24.5)
                self.assertTrue(c._trip.acknowledged)
                self.assertTrue(c._trip.mixed)
        self.assertIsNone(c._trip)
        self.assertEqual(c._cold.run.target, 24.5)
        f.now = at(17, 33, day=3)
        self.unit(24.5, wall=24)
        self.living(23.8)
        self.publish(ARRIVAL, datetime.fromtimestamp(f.now + 1, timezone.utc).isoformat())
        await self.drain()
        await self.report_room(f.now + 1, 19.5)
        self.answer = {"setpoint": 25, "fan": "auto", "reason": "卧室偏冷"}
        self.assertTrue((await self.decide())["applied"])
        self.assertEqual(self.commands(), [first, RESTORE, RAISE])
        self.assertEqual(c._night_session["low"], 24)
        self.assertIsNone(c._cold.run)

    async def late_arrival_boost(self, *, living=23.7, pending=False):
        """A legacy boost still owns 24 after the scheduled trip ended at its ETA."""
        self.f.now = at(16, 40, day=3)
        self.c._presence.record("away", self.f.now, None, None, None)
        self.c._cold.set_presence("away", self.f.now)
        self.unit(21.5, wall=23)
        for minute in (41, 49, 56):
            await self.report_room(at(16, minute, day=3), 19.4)
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])
        await self.report(target_temp_low=24.0)
        # Model an old installation's reserved, but not yet applied, preheat.
        self.c._cold.run.restore_to = 24.5
        self.c._preheat_raised = {"low": 24.5, "at": self.f.now}
        self.f.eta = at(17, 30, day=3)
        self.answer = {"setpoint": 25, "fan": "auto", "reason": "卧室过冷"}
        if pending:
            # Load a restore already dispatched by the previous version. Do not send it
            # again or let a night decision overtake the pending readback.
            self.f.now = at(17, 32, day=3)
            b = self.c._cold.run
            b.phase, b.restore_from, b.sent_to = "restoring", 24.0, 24.5
            b.last_attempt, b.attempts = self.f.now, 1
            await self.c._save()
        self.f.now = at(17, 33, day=3)
        self.unit(24.0, wall=24)
        self.living(living)
        self.f.state(sensor.ROOM, "19.5", unit_of_measurement="°C")
        self.publish(ARRIVAL, datetime.fromtimestamp(self.f.now + 1, timezone.utc).isoformat())
        await self.drain()
        await self.report_room(self.f.now + 1, 19.5)

    async def test_personal_21_5_is_not_an_away_setback_for_night_handoff(self):
        self.c._presence.record("home", self.f.now, None, None, None)
        self.c._cold.set_presence("home", self.f.now)
        self.unit(21.5, wall=23)
        for minute in (1, 9, 16):
            await self.report_room(at(22, minute), 19.4)
        await self.report(target_temp_low=24.0, current_temperature=24)
        for minute in (23, 31, 39, 47):
            await self.report_room(at(22, minute), 19.4)
        await self.decide()
        self.assertIsNotNone(self.c._cold.run)
        self.assertEqual(self.c._cold.run.restore_to, 21.5)
        for minute in (48, 53, 58):
            await self.report_room(at(22, minute), 21.5)
        self.assertEqual(self.commands()[-1], ("set_temperature", 21.5, 30))

    async def test_manual_edit_after_night_handoff_cannot_rearm_a_boost_within_half_hour(self):
        await self.late_arrival_boost()
        await self.decide()
        await self.report(target_temp_low=25)
        await self.report(target_temp_low=23)
        for minute in (34, 41, 49):
            await self.report_room(at(17, minute, day=3), 19.4)
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30), RAISE])
        self.assertIsNone(self.c._cold.run)

    async def test_late_arrival_raise_rechecks_room_and_wall_after_advice(self):
        for change in ("warm", "restored", "wall"):
            with self.subTest(change=change):
                self.setUp()
                await self.late_arrival_boost()
                def changed(domain, *args, **kwargs):
                    if domain == "ai_task":
                        if change == "wall":
                            self.unit(24, wall=26.5)
                        else:
                            self.f.state(sensor.ROOM, "23.5" if change == "warm" else "19.5",
                                         unit_of_measurement="°C", restored=change == "restored")
                    return self.reply(domain, *args, **kwargs)
                self.f.calls.side_effect = changed
                await self.decide()
                self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])

    async def test_late_arrival_releases_stalled_boost_and_restores_home_setpoint_at_wake(self):
        await self.late_arrival_boost()
        row = await self.decide()
        sent = [("set_temperature", 24.0, 30), RAISE]
        self.assertEqual(self.commands(), sent)
        self.assertTrue(row["applied"])
        await self.report(target_temp_low=25)
        for minute in (39, 46, 53, 59):
            await self.report_room(at(17, minute, day=3), 19.6)
        self.assertEqual(self.commands(), sent)
        self.f.now = at(8, day=4)
        await self.tick(room=22.2)
        await self.report(target_temp_low=24)
        await self.tick(180, room=22.2)
        self.assertEqual(self.commands(), sent + [("set_temperature", 24.0, 30)])

    async def test_a_low_band_keeps_a_backstop_after_night_control_took_over_a_boost(self):
        """No new boost starts in this session, so forced heat has to begin above the protection it replaced."""
        for hour, priority in ((18, "living_room"), (22, "bedroom")):
            with self.subTest(priority=priority):
                self.setUp()
                self.c._prefs = sensor.Preferences.parse({"sleep_low": 20, "sleep_high": 22})
                await self.late_arrival_boost()
                await self.decide()
                await self.report(target_temp_low=25)
                self.assertTrue(self.c._night_session["took_boost"])
                self.f.now = at(hour, 5, day=3)
                self.unit(25, wall=24)
                self.living(23.8)
                self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")
                self.answer = {"setpoint": 23, "fan": "auto", "reason": "fixture"}
                row = await self.decide()
                self.assertEqual(row["inputs"]["priority"], priority)
                self.assertEqual((row["proposal"]["setpoint"], row["proposal"]["reason"]),
                                 (25, "卧室低于 21°C · 设定提到能启动加热的温度"))

    async def test_a_raise_is_not_repeated_once_the_bedroom_reached_the_upper_edge(self):
        self.unit(24, wall=23.8)
        self.f.state(sensor.ROOM, "22.8", unit_of_measurement="°C")
        self.answer = {"setpoint": 25, "fan": "auto", "reason": "fixture"}
        await self.decide()
        self.assertEqual(self.commands(), [RAISE])
        await self.tick(121, room=23.0)  # The first command was not read back. The bedroom warmed meanwhile.
        self.assertEqual(self.commands(), [RAISE])
        self.assertEqual((self.c._night_session["writes"], self.c._night_session["now"]["low"]), ({}, 24))

    async def test_a_raise_is_not_sent_when_the_bedroom_reached_the_upper_edge_during_the_answer(self):
        self.unit(24, wall=23.8)
        self.f.state(sensor.ROOM, "22.8", unit_of_measurement="°C")
        self.answer = {"setpoint": 25, "fan": "auto", "reason": "fixture"}

        def warmed(domain, *args, **kwargs):
            if domain == "ai_task":
                self.f.state(sensor.ROOM, "23.0", unit_of_measurement="°C")
            return self.reply(domain, *args, **kwargs)
        self.f.calls.side_effect = warmed
        row = await self.decide()
        self.assertEqual(self.commands(), [])
        self.assertEqual((row["applied"], row["proposal"]["setpoint"], row["proposal"]["reason"]),
                         (False, 24, "卧室已到 23°C · 取消上调"))

    async def test_late_arrival_respects_evening_living_limit_then_resumes_when_cool(self):
        await self.late_arrival_boost(living=25)
        self.assertFalse((await self.decide())["applied"])
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])
        self.f.now = at(18, 3, day=3)
        self.living(23.8)
        await self.report_room(self.f.now + 5, 19.6)
        await self.decide()
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30), RAISE])

    async def test_late_arrival_does_not_compete_with_pending_restore(self):
        await self.late_arrival_boost(pending=True)
        self.assertFalse((await self.decide())["applied"])
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])
        self.assertEqual(self.c._cold.run.sent_to, 24.5)
        await self.report(target_temp_low=24.5)
        self.assertIsNone(self.c._cold.run)
        self.assertFalse(self.c._cold.blocked)

    async def test_late_arrival_owner_edit_still_wins_over_night_control(self):
        await self.late_arrival_boost()
        await self.report(target_temp_low=23.5)
        await self.tick(300, room=19.6)
        self.assertFalse((await self.decide())["applied"])
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])

    async def test_cold_boost_runs_inside_a_session_and_returns_to_the_night_values(self):
        self.answer = {"setpoint": 24.5, "fan": "medium", "reason": "先加风"}
        await self.decide()
        await self.report(fan_mode="medium", current_temperature=24)
        boost = ("set_temperature", 25.0, 30)
        for minute in (1, 9, 16):
            await self.report_room(at(22, minute), 20)
        self.assertEqual(self.commands(), [FAN_UP, boost])
        self.assertEqual((self.c._cold.run.fan, self.c._cold.run.restore_to), ("medium", 24.5))
        await self.report(target_temp_low=25.0)
        self.assertEqual(self.c._cold.run.phase, "active")
        for minute in (23, 30):
            await self.report_room(at(22, minute), 20)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "低温加热进行中"))
        for minute in (31, 37, 42):
            await self.report_room(at(22, minute), 21.5)
        self.assertEqual(self.commands(), [FAN_UP, boost, RESTORE])
        await self.report(target_temp_low=24.5)
        self.assertIsNone(self.c._cold.run)
        self.assertFalse(self.c._cold.blocked)
        self.assertIsNone(self.c._night_stop)
        session = self.c._night_session
        self.assertEqual((session["low"], session["fan"], session["now"]), (24.5, "auto", {"low": 24.5, "fan": "medium"}))
        self.f.now = at(8, 1, day=3)
        await self.tick()
        self.assertEqual(self.commands(), [FAN_UP, boost, RESTORE, FAN_BACK])

    async def test_no_boost_starts_between_a_night_write_and_its_read_back(self):
        self.answer = {"setpoint": 24.5, "fan": "medium", "reason": "先加风"}
        for minute in (1, 9, 15):
            await self.report_room(at(22, minute), 20)
        await self.decide()
        await self.report_room(at(22, 16), 20)
        self.assertEqual(self.commands(), [FAN_UP])
        self.assertIsNone(self.c._cold.run)
        await self.report(fan_mode="medium", current_temperature=24)
        await self.report_room(at(22, 17), 20)
        self.assertEqual(self.commands(), [FAN_UP, ("set_temperature", 25.0, 30)])
        self.assertEqual(self.c._cold.run.fan, "medium")

    async def test_owner_change_during_a_boost_also_ends_the_night_session(self):
        self.answer = {"setpoint": 24.5, "fan": "medium", "reason": "先加风"}
        await self.decide()
        await self.report(fan_mode="medium", current_temperature=24)
        for minute in (1, 9, 16):
            await self.report_room(at(22, minute), 20)
        await self.report(target_temp_low=25.0)
        await self.report(target_temp_low=23.0)
        self.assertIsNone(self.c._cold.run)
        self.assertIsNone(self.c._night_session)
        self.assertEqual(self.c._night_mode(), "已让出")

    async def test_ai_failure_or_local_only_uses_the_local_rule(self):
        for case, room, fan in (("timeout", 20.8, "medium"), ("invalid", 22.3, "low"), ("local", 22.9, None)):
            with self.subTest(case=case):
                self.setUp()
                self.f.state(sensor.ROOM, str(room), unit_of_measurement="°C")
                if case == "timeout":
                    self.answer = asyncio.TimeoutError()
                elif case == "invalid":
                    self.answer = {"setpoint": 30, "fan": "auto", "reason": "更暖"}
                else:
                    self.c._ai_entities = lambda preferred: []
                row = await self.decide()
                self.assertEqual(self.asked(), 0 if case == "local" else 1)
                self.assertEqual(row["source"], "local")
                self.assertEqual(row["error"], {"timeout": "TimeoutError", "invalid": "回答超出本地限制", "local": None}[case])
                self.assertEqual(row["proposal"]["setpoint"], 24.5)
                self.assertEqual(self.commands(), [("set_fan_mode", fan)] if fan else [])
                self.assertEqual(row["applied"], fan is not None)

    async def test_bedroom_at_23_stops_heating_until_it_has_cooled(self):
        await self.applied()  # 24.5 auto -> 25.0 medium. The wall reads 23.5.
        self.c._ai_entities = lambda preferred: []
        stop, sent = ("set_temperature", 23.5, 30), [RAISE, FAN_UP]
        await self.tick(1800, room=23.0)
        row = await self.decide()
        self.assertEqual((row["proposal"]["setpoint"], row["proposal"]["reason"], row["applied"]),
                         (23.5, "卧室已到 23°C · 停止加热等降温", True))  # Below the 24.5 the night began with.
        await self.report(target_temp_low=23.5)
        await self.report(fan_mode="auto")
        self.assertEqual(self.commands(), sent + [stop, FAN_BACK])
        await self.tick(1800, room=23.1)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "无需改动"))
        self.c._ai_entities = lambda preferred: [ENTITY]
        self.answer = {"setpoint": 22.5, "fan": "auto", "reason": "再低一点"}
        await self.tick(1800, room=22.8)  # Cooled into the band: the model may go lower, a step at a time.
        row = await self.decide()
        self.assertEqual((row["proposal"]["setpoint"], row["applied"]), (23.0, True))
        await self.report(target_temp_low=23.0)
        self.answer = {"setpoint": 23.0, "fan": "auto", "reason": "维持"}
        await self.tick(1800, room=21.9)  # Below the band: straight to the setpoint that heats.
        row = await self.decide()
        self.assertEqual((row["proposal"]["setpoint"], row["applied"]), (24.5, True))
        self.assertEqual(self.commands(), sent + [stop, FAN_BACK, ("set_temperature", 23.0, 30),
                                                  ("set_temperature", 24.5, 30)])
        self.assertEqual(self.c._night_session["low"], 24.5)

    def living(self, value):
        self.c._living = LIVING
        self.f.state(LIVING, str(value), unit_of_measurement="°C")

    def living_report(self, value):
        self.living(value)
        state = self.f.states[LIVING]
        self.c._living_event(SimpleNamespace(data={"new_state": state, "last_reported": state.last_reported}))

    def hot_spell(self, *, hour=20, living=25.4, room=22.1, elapsed=10):
        self.f.now = at(hour)
        self.c._night.add(self.f.now, {"bedroom_c": 21.9, "living_c": living,
                                       "heat_setpoint_c": 25.5, "fan": "auto",
                                       "priority": "living_room" if hour < 22 else "bedroom"}, None)
        self.living_report(living)
        self.f.now += elapsed * 60
        self.unit(25.5, wall=24.5)
        self.f.state(sensor.ROOM, str(room), unit_of_measurement="°C")
        self.living_report(living)

    def cold_night(self, outside=2.0, low=-6.0, **settings):
        """The usual range is 22 to 23. At -5 or colder it is 23 to 24."""
        self.c._prefs = sensor.Preferences.parse({"cold_line": -5, "cold_add": 1} | settings)
        self.c._night_weather = AsyncMock(return_value=(outside, low))

    def room(self, value):
        self.f.state(sensor.ROOM, str(value), unit_of_measurement="°C")

    def edges(self):
        prefs = self.c._tonight()
        return prefs.sleep_low, prefs.sleep_high

    async def early_stop(self):
        self.c._night_tick(None)
        await self.drain()

    async def test_a_cold_forecast_moves_the_range_for_the_same_decision_and_the_whole_night(self):
        self.cold_night()
        self.unit(24, wall=23.8)
        self.room(22.6)
        self.answer = {"setpoint": 24, "fan": "auto", "reason": "fixture"}
        self.assertEqual(self.edges(), (22, 23))
        row = await self.decide()
        self.assertEqual((row["inputs"]["sleep_low_c"], row["inputs"]["sleep_high_c"]), (23, 24))
        self.assertEqual((row["proposal"]["setpoint"], row["proposal"]["reason"]),
                         (25, "卧室低于 23°C · 设定提到能启动加热的温度"))
        for weather in ((3.0, 1.0), (None, None)):  # A milder forecast and a lost weather service change nothing.
            self.c._night_weather.return_value = weather
            await self.tick(1800, room=22.6)
            await self.decide()
            self.assertEqual(self.edges(), (23, 24))
        self.c._night_low = None  # A restart: the stored decisions still know.
        self.c._night = sensor.night.NightLog(self.c._night.store_fields())
        self.f.now = at(7, 59, day=3)
        self.assertEqual(self.edges(), (23, 24))

    async def test_last_nights_lowest_temperature_does_not_carry_over(self):
        self.cold_night(start="21:30", wake="06:15")
        await self.decide()
        self.assertEqual(self.c._night_low, (at(21, 30), -6.0))
        for hour, minute, expected in ((6, 14, (23, 24)), (6, 15, (22, 23)), (12, 0, (22, 23)), (21, 30, (22, 23))):
            with self.subTest(hour=hour, minute=minute):
                self.f.now = at(hour, minute, day=3)
                self.assertEqual(self.edges(), expected)
        self.f.now = at(22, day=3)
        self.unit()
        self.room(22.6)
        self.c._night_weather.return_value = (3.0, 1.0)
        row = await self.decide()
        self.assertNotIn("sleep_low_c", row["inputs"])
        self.assertEqual((self.c._night_low, self.edges()), ((at(21, 30, day=3), 1.0), (22, 23)))

    async def test_measured_cold_counts_and_missing_or_milder_weather_keeps_the_usual_range(self):
        for outside, low, expected in ((-5.0, None, (23, 24)), (None, -5.0, (23, 24)), (-4.9, -4.5, (22, 23)),
                                       (None, None, (22, 23))):
            with self.subTest(outside=outside, low=low):
                self.setUp()
                self.cold_night(outside, low)
                row = await self.decide()
                self.assertEqual(self.edges(), expected)
                self.assertEqual("sleep_low_c" in row["inputs"], expected == (23, 24))

    async def test_the_model_and_every_check_during_its_answer_use_the_same_range(self):
        self.cold_night()
        during = []

        def reply(domain, service, data, **kw):
            during.append((self.edges(), "between 23.0 and 24.0 C" in data["instructions"]))
            return self.reply(domain, service, data, **kw)
        self.f.calls.side_effect = lambda domain, *args, **kw: reply(domain, *args, **kw) if domain == "ai_task" else None
        await self.decide()
        self.assertEqual(during, [((23, 24), True)])

    async def test_the_local_rule_uses_the_range_of_a_cold_night(self):
        for low, fan in ((-6.0, "medium"), (1.0, "low")):
            with self.subTest(low=low):
                self.setUp()
                self.cold_night(low=low)
                self.room(22.4)
                self.c._ai_entities = lambda preferred: []
                self.assertEqual((await self.decide())["proposal"]["fan"], fan)

    async def test_the_early_stop_waits_for_the_upper_edge_of_a_cold_night(self):
        self.cold_night()
        self.unit(25, wall=23.8)
        self.room(23.4)
        self.answer = {"setpoint": 25, "fan": "auto", "reason": "fixture"}
        self.assertEqual((await self.decide())["why"], "无需改动")
        await self.tick(660, room=23.4)
        await self.early_stop()
        self.assertEqual(self.c._night_weather.await_count, 1)  # Nothing to stop yet, so no extra evaluation either.
        self.assertEqual(self.commands(), [])
        await self.tick(60, room=24.0)
        await self.early_stop()
        self.assertEqual(self.commands(), [("set_temperature", 23.5, 30)])

    async def test_a_reading_inside_the_cold_range_does_not_use_up_the_early_stop(self):
        self.cold_night()
        self.unit(25, wall=23.8)
        self.room(23.4)
        self.answer = {"setpoint": 25, "fan": "auto", "reason": "fixture"}
        await self.decide()
        await self.tick(660, room=24.0)
        await self.early_stop()
        self.assertEqual(self.commands(), [("set_temperature", 23.5, 30)])

    async def test_weather_read_for_an_early_stop_can_make_it_unnecessary(self):
        for low, stops in ((-6.0, []), (1.0, [("set_temperature", 23.5, 30)])):
            with self.subTest(low=low):
                self.setUp()
                self.cold_night(low=low)
                self.unit(25, wall=23.8)
                self.room(23.4)
                await self.c._night_cycle(self.f.now, self.c._night_clock(), ask=False)
                self.assertEqual(self.commands(), stops)
                self.assertEqual(len(self.c._night.decisions), len(stops))
                # What it saw still counts, although it recorded no decision and the forecast turned milder.
                self.c._night_weather.return_value = (3.0, 2.0)
                await self.tick(1800, room=23.4)
                await self.decide()
                self.assertEqual(self.edges(), (22, 23) if stops else (23, 24))

    async def test_fresh_air_is_cut_below_the_line_of_a_cold_night(self):
        for low, room, switched in ((-6.0, 22.4, ["turn_off"]), (-6.0, 22.5, []), (1.0, 22.4, []),
                                    (1.0, 21.4, ["turn_off"])):
            with self.subTest(low=low, room=room):
                self.setUp()
                self.cold_night(low=low)
                self.f.state(sensor.ERV, "on")
                self.room(room)
                self.answer = {"setpoint": 24.5, "fan": "auto", "erv": "off", "reason": "fixture"}
                await self.decide()
                self.assertEqual([call.args[1] for call in self.f.calls.await_args_list if call.args[0] == "switch"],
                                 switched)

    async def test_a_hot_living_room_stops_heating_from_the_lower_edge_of_a_cold_night(self):
        for outside, room, sent in ((1, 22.5, 1), (-6, 22.5, 0), (-6, 23.5, 1), (1, 23.5, 1)):
            with self.subTest(outside=outside, room=room):
                self.setUp()
                self.cold_night(outside, None)
                self.hot_spell(room=room)
                self.c._night.decisions[0]["inputs"]["outside_c"] = outside
                await self.early_stop()
                self.assertEqual(self.commands(), [("set_temperature", 24.5, 30)] * sent)

    async def test_status_shows_the_range_in_force_only_while_cold_nights_can_change_it(self):
        self.c.async_write_ha_state, self.c._forecast = Mock(), {}
        self.c._display = ("等待离家", None, None, 0)
        zoned = SimpleNamespace(utc_from_timestamp=lambda stamp: datetime.fromtimestamp(stamp, timezone.utc),
                                as_local=lambda moment: moment)
        names = ("bedroom_target_low_c", "bedroom_target_high_c", "bedroom_target_basis", "night_outside_low_c")

        def shown(localized=True):
            self.c._localized = localized
            sensor.HeatingStatus._show(self.c, *self.c._display)
            self.c._localized = False
            return self.c._attr_extra_state_attributes
        with patch.object(sensor, "dt_util", zoned):
            self.assertFalse(set(names) & set(shown()))
            self.cold_night(sleep_low=24, sleep_high=25)  # No room above: a cold night cannot change the range.
            self.assertFalse(set(names) & set(shown()))
            self.cold_night()
            self.assertEqual([shown().get(name) for name in names], [22, 23, "usual", None])
            await self.decide()
            self.assertEqual([shown().get(name) for name in names], [23, 24, "cold_night", -6])
            legacy = shown(localized=False)
            self.assertEqual([legacy[name] for name in ("卧室目标下限_°C", "卧室目标上限_°C", "卧室目标依据", "今晚最低气温_°C")],
                             [23, 24, "冷夜", -6])

    async def test_a_raise_after_a_boost_follows_the_upper_edge_of_a_cold_night(self):
        for low, sent in ((-6.0, [RAISE]), (1.0, [])):
            with self.subTest(low=low):
                self.setUp()
                self.cold_night(low=low)
                await self.late_arrival_boost()

                def warmed(domain, *args, **kwargs):
                    if domain == "ai_task":
                        self.room(23.4)
                    return self.reply(domain, *args, **kwargs)
                self.f.calls.side_effect = warmed
                await self.decide()
                self.assertEqual(self.commands(), [("set_temperature", 24.0, 30), *sent])

    async def test_ten_minutes_hot_stops_locally_then_keeps_the_next_scheduled_decision(self):
        self.hot_spell()
        self.c._night_tick(None)
        await self.drain()
        self.assertEqual(self.commands(), [("set_temperature", 24.5, 30)])
        self.assertEqual(self.asked(), 0)
        self.assertEqual(len(self.f.calls.await_args_list), 1)
        row = self.c._night.decisions[-1]
        self.assertEqual((row["source"], row["applied"]), ("local", True))
        self.assertIn("客厅持续偏热", row["proposal"]["reason"])
        self.assertTrue(sensor.night.NightLog(self.c._night.store_fields()).due(at(20, 30)))
        await self.report(target_temp_low=24.5)
        self.assertEqual(self.c._night_session["writes"], {})
        self.assertEqual(self.c._night_session["low"], 25.5)
        self.f.now = at(20, 20)
        self.living_report(25.6)
        self.unit(24.5, wall=24.0)
        self.f.state(sensor.ROOM, "22.2", unit_of_measurement="°C")
        self.c._night_tick(None)
        await self.drain()
        self.assertEqual(len(self.commands()), 1)

    async def test_balanced_stop_works_for_both_priorities_even_with_no_cloud(self):
        for hour, threshold in ((20, 25.0), (23, 25.2)):
            with self.subTest(hour=hour):
                self.setUp()
                self.hot_spell(hour=hour, living=threshold, room=22.0)
                self.c._ai_entities = lambda preferred: []
                row = await self.decide()
                self.assertEqual(self.commands(), [("set_temperature", 24.5, 30)])
                self.assertEqual(row["proposal"]["fan"], "auto")

    async def test_balance_requires_fresh_continuous_reports_and_no_higher_priority_control(self):
        for case in ("cold", "one", "gap", "cool", "stale", "paused", "manual", "pending", "away", "boost",
                     "no_wall", "missed", "no_living", "record_only", "already_stopped"):
            with self.subTest(case=case):
                self.setUp()
                self.hot_spell(room=21.99 if case == "cold" else 22.4,
                               elapsed={"one": 0, "gap": 11}.get(case, 10))
                if case == "cool":
                    self.living_report(24.9)
                elif case == "stale":
                    self.f.now += 601
                elif case == "paused":
                    self.f.state(sensor.MODE, "暂停")
                elif case == "manual":
                    self.c._night_owner(self.f.now)
                elif case == "pending":
                    self.c._trip = sensor.Trip(left=self.f.now - 100)
                elif case == "away":
                    self.c._presence.state = "away"
                elif case == "boost":
                    self.c._cold.run = SimpleNamespace()
                elif case == "no_wall":
                    self.unit(25.5, wall=None)
                elif case == "missed":
                    self.f.states[sensor.ROOM].last_reported -= timedelta(seconds=601)
                elif case == "no_living":
                    self.living_report("unavailable")
                elif case == "already_stopped":
                    self.unit(24.5, wall=24.5)
                with patch.object(sensor.night, "ACTUATE", case != "record_only"):
                    self.assertFalse(self.c._night_over(self.f.now, self.c._night_clock()))

    async def test_bedroom_cools_during_save_or_before_retry_cancels_balance_stop(self):
        for stage in ("saving", "retry"):
            with self.subTest(stage=stage):
                self.setUp()
                self.hot_spell()
                if stage == "saving":
                    self.f.during_save = lambda: self.f.state(sensor.ROOM, "21.9", unit_of_measurement="°C")
                self.c._night_tick(None)
                await self.drain()
                if stage == "saving":
                    self.assertFalse(self.c._night.decisions[-1]["applied"])
                await self.tick(121, room=21.9)
                self.assertEqual(len(self.commands()), int(stage == "retry"))
                self.assertFalse(self.c._night_session and self.c._night_session["writes"])

    async def test_cold_update_before_local_task_starts_cannot_trigger_a_new_command(self):
        self.hot_spell(hour=23)
        self.c._night_tick(None)
        self.f.state(sensor.ROOM, "21.7", unit_of_measurement="°C")
        await self.drain()
        self.assertEqual(self.commands(), [])
        self.assertEqual(self.asked(), 0)

    async def test_restart_or_restored_reading_cannot_prove_continuous_living_heat(self):
        for source in (sensor.CLIMATE, sensor.ROOM, LIVING, "restart"):
            with self.subTest(source=source):
                self.setUp()
                self.hot_spell()
                if source == "restart":
                    self.c._living_heat = sensor.night.LivingHeat()
                else:
                    self.f.states[source].attributes["restored"] = True
                self.assertFalse(self.c._night_over(self.f.now, self.c._night_clock()))

    async def test_living_room_reaches_limit_while_the_model_is_thinking(self):
        for hour, limit in ((20, 25.0), (23, 25.2)):
            with self.subTest(hour=hour):
                self.f.now = at(hour)
                self.unit(24, wall=23.5)
                self.living(limit - 0.2)
                self.f.state(sensor.ROOM, "21.6", unit_of_measurement="°C")

                def delayed(domain, service, data, **kw):
                    if domain == "ai_task":
                        self.living(limit)
                        return {"data": {"setpoint": 24.5, "fan": "auto", "reason": "偏冷"}}

                self.f.calls.side_effect = delayed
                row = await self.decide()
                self.assertEqual(row["inputs"]["living_c"], limit - 0.2)
                self.assertEqual(row["proposal"]["setpoint"], 24)
                self.assertFalse(row["applied"])
                self.assertEqual(self.commands(), [])

    async def test_one_cooler_report_does_not_release_an_existing_living_block(self):
        self.f.now = at(20)
        self.unit(24, wall=23.5)
        self.living(25.1)
        self.f.state(sensor.ROOM, "21.6", unit_of_measurement="°C")

        def delayed(domain, service, data, **kw):
            if domain == "ai_task":
                self.living(24.8)
                return {"data": {"setpoint": 24.5, "fan": "auto", "reason": "偏冷"}}

        self.f.calls.side_effect = delayed
        row = await self.decide()
        self.assertFalse(row["applied"])
        self.assertEqual(self.commands(), [])

    async def test_new_hot_reading_during_save_vetoes_an_unsent_raise(self):
        self.living(24.6)
        self.answer = {"setpoint": 25, "fan": "auto", "reason": "升温"}
        self.f.during_save = lambda: self.living(25.3)
        row = await self.decide()
        self.assertEqual(self.commands(), [])
        self.assertEqual(row["proposal"]["setpoint"], 24.5)
        self.assertFalse(row["applied"])
        await self.tick(130)
        self.assertEqual(self.commands(), [])

    async def test_retry_cannot_raise_into_a_hot_living_room(self):
        self.living(24.6)
        self.answer = {"setpoint": 25, "fan": "auto", "reason": "升温"}
        await self.decide()
        self.assertEqual(self.commands(), [RAISE])
        self.living(25.3)
        await self.tick(121)
        self.assertEqual(self.commands(), [RAISE])
        self.living(24)
        await self.tick(121)
        self.assertEqual(self.commands(), [RAISE])

    async def test_hot_living_room_cannot_block_morning_restoration(self):
        self.unit(25.5, wall=24.5)
        self.living(25.3)
        self.f.state(sensor.ROOM, "22.4", unit_of_measurement="°C")
        self.answer = {"setpoint": 24.5, "fan": "auto", "reason": "暂时停热"}
        await self.decide()
        await self.report(target_temp_low=24.5)
        self.f.now = at(7, 59, day=3)
        self.living(25.8)
        await self.tick(120, room=22.4)
        self.assertEqual(self.commands(), [("set_temperature", 24.5, 30), ("set_temperature", 25.5, 30)])

    async def test_confirmed_hot_living_room_stops_without_model_fan_or_erv_writes(self):
        self.hot_spell()
        self.f.state(sensor.ERV, "on")
        self.answer = {"setpoint": 25.5, "fan": "medium", "erv": "off", "reason": "维持"}
        row = await self.decide()
        self.assertEqual((row["source"], row["applied"]), ("local", True))
        self.assertEqual(self.commands(), [("set_temperature", 24.5, 30)])
        self.assertEqual(len(self.f.calls.await_args_list), 1)
        await self.report(target_temp_low=24.5)
        self.assertEqual(self.c._night_session["writes"], {})

    async def test_model_can_choose_the_early_start_in_one_thermostat_write(self):
        self.unit(low=24.5, fan="low", wall=24.4)
        self.living(24.5)
        self.f.state(sensor.ROOM, "22.18", unit_of_measurement="°C")
        self.f.state(sensor.WEATHER, "cloudy", temperature=2.5, temperature_unit="°C")
        for minutes, room, outdoor in ((60, 22.56, 4.5), (30, 22.39, 3.5)):
            self.c._night.add(self.f.now - 60 * minutes, {
                "bedroom_c": room, "outside_c": outdoor, "living_c": 24.3, "wall_c": 24.4,
                "heat_setpoint_c": 24.5, "fan": "low"}, None)

        prompts = []

        def reply(domain, service, data, **kwargs):
            if domain == "ai_task":
                prompt = data["instructions"]
                prompts.append(prompt)
                target = 25.5 if "early_heat_option_c=25.5" in prompt else 24.5
                return {"data": {"setpoint": target, "fan": "low", "reason": "卧室连续降温"}}

        self.f.calls.side_effect = reply
        row = await self.decide()
        self.assertEqual(len(prompts), 1)
        earlier = [line for line in prompts[0].splitlines() if line.startswith("Earlier:")]
        self.assertIn("outside_c=4.5", earlier[0])
        self.assertIn("living_c=24.3", earlier[1])
        self.assertEqual((row["source"], row["applied"]), ("ai", True))
        self.assertEqual(self.commands(), [("set_temperature", 25.5, 30)])
        await self.report(target_temp_low=25.5)
        self.assertEqual(self.c._night_session["writes"], {})

    async def test_warm_living_room_blocks_a_raise_until_2200(self):
        self.f.now = at(21, 30)
        self.unit(25.0, "auto", wall=24.8)
        self.f.state(sensor.ROOM, "21.4", unit_of_measurement="°C")
        self.living(25.0)
        self.answer = {"setpoint": 25.5, "fan": "auto", "reason": "卧室偏冷"}
        row = await self.decide()  # The bedroom is below its band, the main floor at 25.0: no raise, no stop.
        self.assertEqual((row["inputs"]["priority"], row["proposal"]["setpoint"], row["proposal"]["fan"],
                          row["proposal"]["reason"], row["applied"], row["why"]),
                         ("living_room", 25.0, "auto", "本地限制未采纳设定 · 卧室偏冷", False, "无需改动"))
        self.assertEqual(self.commands(), [])
        self.assertFalse(self.c._night_over(self.f.now, self.c._night_clock()))  # No early stop either.
        self.answer = {"setpoint": 24.5, "fan": "auto", "reason": "客厅偏暖，降一档"}
        await self.tick(1740, room=21.4)  # 21:59, the last minute of the living room's turn.
        self.living(25.3)
        row = await self.decide()  # The model may still step down.
        self.assertEqual((row["inputs"]["priority"], row["proposal"]["setpoint"], row["proposal"]["reason"],
                          row["applied"]), ("living_room", 24.5, "客厅偏暖，降一档", True))
        self.assertEqual(self.commands(), [("set_temperature", 24.5, 30)])
        await self.report(target_temp_low=24.5)
        self.answer = {"setpoint": 25.5, "fan": "auto", "reason": "卧室偏冷"}
        await self.tick(1800, room=21.3)  # 22:29: the bedroom comes first, 25.0 no longer blocks.
        self.living(25.0)
        await self.report(current_temperature=24.2)
        row = await self.decide()
        self.assertEqual((row["inputs"]["priority"], row["proposal"]["setpoint"], row["applied"]), ("bedroom", 25.5, True))
        self.assertEqual(self.commands(), [("set_temperature", 24.5, 30), ("set_temperature", 25.5, 30)])
        self.assertEqual(self.c._night_session["low"], 25.0)  # What 08:00 puts back.

    async def test_warm_living_room_starts_no_early_decision(self):
        ran = []
        cycle = self.c._night_cycle

        async def counted(now, local, ask):
            ran.append(ask)
            await cycle(now, local, ask=ask)
        self.f.now = at(21, 0)
        self.unit()
        self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")
        await self.applied()  # 25.0 medium, the wall at 23.5.
        self.c._night_cycle = counted
        self.c._night.add(self.f.now, None, None)
        for minutes, living in ((5, 25.1), (12, 25.0), (20, 25.6), (29, 25.3)):
            with self.subTest(minutes=minutes):
                self.f.now = at(21, minutes)
                self.f.state(sensor.ROOM, "21.6", unit_of_measurement="°C")
                self.living(living)
                unit = self.f.states[sensor.CLIMATE]
                self.f.state(sensor.CLIMATE, unit.state, **unit.attributes)
                self.c._night_tick(None)
                await self.drain()
                self.assertEqual(ran, [])
        self.assertEqual(self.commands(), [RAISE, FAN_UP])  # Heating at 25.0 carries on: nothing is forced down.

    async def test_bedroom_takes_over_at_2200_after_a_late_evening_decision(self):
        ran = []
        cycle = self.c._night_cycle

        async def counted(now, local, ask):
            ran.append(ask)
            await cycle(now, local, ask=ask)
        self.f.now = at(21, 40)  # A decision that came late in its slot, with the main floor warm.
        self.unit(24.5, "medium", wall=24.2)
        self.f.state(sensor.ROOM, "21.5", unit_of_measurement="°C")
        self.living(25.1)
        self.answer = {"setpoint": 25.5, "fan": "medium", "reason": "卧室偏冷"}
        row = await self.decide()
        self.assertEqual((row["inputs"]["priority"], row["applied"]), ("living_room", False))
        self.c._night_cycle = counted
        for minutes, expected in ((19, []), (20, [True]), (21, [True]), (49, [True]), (50, [True, True])):
            with self.subTest(minutes=minutes):
                self.f.now = at(21, 40) + minutes * 60
                self.f.state(sensor.ROOM, "21.5", unit_of_measurement="°C")
                self.living(25.1)
                unit = self.f.states[sensor.CLIMATE]
                self.f.state(sensor.CLIMATE, unit.state, **unit.attributes)
                self.c._night_tick(None)
                await self.drain()
                if minutes == 20:
                    await self.report(target_temp_low=25.5)
                self.assertEqual(ran, expected)
        # 21:40 no raise over a warm main floor; 22:00 the bedroom below 22.0 heats without waiting for 22:10.
        self.assertEqual(self.commands(), [("set_temperature", 25.5, 30)])

    async def test_early_stop_leaves_an_owner_setpoint_outside_the_night_range(self):
        for low in (26.0, 24.3):
            with self.subTest(low=low):
                self.setUp()
                self.unit(low, wall=23.5)
                self.c._night.add(self.f.now - 1200, None, None)
                self.f.state(sensor.ROOM, "23.4", unit_of_measurement="°C")
                self.assertFalse(self.c._night_over(self.f.now, self.c._night_clock()))
                self.assertFalse(self.c._night_hot)

    async def test_cold_bedroom_jumps_to_the_setpoint_that_heats(self):
        self.unit(wall=24.2)  # 24.5 starts nothing here: heating needs 25.5.
        self.answer = {"setpoint": 24.5, "fan": "auto", "reason": "维持"}
        row = await self.decide()
        self.assertEqual((row["proposal"]["setpoint"], row["proposal"]["reason"], row["applied"]),
                         (25.5, "卧室低于 22°C · 设定提到能启动加热的温度", True))
        self.assertEqual(row["raw"]["setpoint"], 24.5)
        self.assertEqual(self.commands(), [("set_temperature", 25.5, 30)])
        await self.report(target_temp_low=25.5)
        self.assertEqual(self.c._night_session["writes"], {})
        self.f.now = at(8, 1, day=3)
        await self.tick()
        self.assertEqual(self.commands(), [("set_temperature", 25.5, 30), RESTORE])

    async def test_stop_at_23_does_not_wait_for_the_half_hour(self):
        ran = []
        cycle = self.c._night_cycle

        async def counted(now, local, ask):
            ran.append(ask)
            await cycle(now, local, ask=ask)
        await self.applied()
        self.c._night_cycle = counted
        self.c._night.add(self.f.now, None, None)
        for minutes, room, expected in ((5, 23.1, []), (11, 22.9, []), (12, 23.1, [False]), (13, 23.2, [False]),
                                        (14, 22.9, [False]), (15, 23.1, [False])):
            with self.subTest(minutes=minutes):
                self.f.now = at(22, minutes)
                self.f.state(sensor.ROOM, str(room), unit_of_measurement="°C")
                unit = self.f.states[sensor.CLIMATE]
                self.f.state(sensor.CLIMATE, unit.state, **unit.attributes)
                self.c._night_tick(None)
                await self.drain()
                self.assertEqual(ran, expected)
        # The stop was the local rule: the model was not asked again, and heating is off.
        self.assertEqual(self.asked(), 1)
        # Only the setpoint moved: the fan stays as the last decision left it.
        self.assertEqual(self.commands(), [RAISE, FAN_UP, ("set_temperature", 23.5, 30)])
        self.assertEqual(self.c._night.decisions[-1]["source"], "local")

    async def test_raised_return_preheat_goes_back_to_24_at_wake_up(self):
        self.unit(25.0)
        self.f.state(sensor.ROOM, "22.8", unit_of_measurement="°C")
        self.c._preheat_raised = {"low": 25.0, "at": self.f.now - 3600}  # The wall was too warm for 24.
        self.answer = {"setpoint": 25.0, "fan": "auto", "reason": "维持"}
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"], self.commands()), (False, "无需改动", []))
        self.assertEqual((self.c._night_session["low"], self.c._night_session["now"]["low"]), (24.0, 25.0))
        self.assertNotIn("preheat_raised", self.f.saved)
        self.f.now = at(8, 1, day=3)
        await self.tick()
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])

    async def test_raised_preheat_goes_back_to_24_in_the_daytime_or_with_nobody_home(self):
        back = [("set_temperature", 24.0, 30)]
        for case, hour, presence, room, age, expected in (
                ("daytime, bedroom warm", 14, "home", 23.0, 600, back),
                ("daytime, bedroom still cool", 14, "home", 22.4, 600, []),
                ("daytime, two hours on", 14, "home", 22.4, 7200, back),
                ("evening at home: night control's job", 18, "home", 23.1, 7200, []),
                ("evening, nobody home", 18, "away", 22.4, 7200, back),
                ("a day old", 14, "home", 23.1, 90000, [])):
            with self.subTest(case=case):
                self.setUp()
                self.f.now = at(hour)
                self.unit(25.0)
                self.c._presence.state = presence
                self.c._preheat_raised = {"low": 25.0, "at": self.f.now - age}
                await self.tick(60, room=room)
                self.assertEqual(self.commands(), expected)
                if expected:
                    await self.report(target_temp_low=24.0)  # Its own echo: no hands-off, nothing left over.
                    await self.tick()
                    self.assertEqual((self.c._night_session, self.c._night_stop, self.c._preheat_raised),
                                     (None, None, None))
                    self.assertEqual(self.commands(), back)

    async def test_owner_change_during_the_0800_restore_ends_it_and_starts_the_half_hour(self):
        for change in ({"target_temp_high": 29}, {"fan_mode": "low"}, {"target_temp_low": 23.0}):
            with self.subTest(change=change):
                self.setUp()
                await self.applied()
                self.f.now = at(8, 1, day=3)
                await self.tick()
                self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK])
                await self.report(**change)  # Before either restore write was read back.
                for _ in range(3):
                    await self.tick(125)
                self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK])  # No retry.
                self.assertIsNone(self.c._night_session)
                self.assertTrue(self.c._night_stop["owner"])

    async def test_owner_setpoint_after_a_raised_preheat_is_never_put_back(self):
        self.f.now = at(14)
        self.unit(25.0)
        self.c._preheat_raised = {"low": 25.0, "at": self.f.now - 600}
        await self.report(target_temp_low=24.5)
        await self.report(target_temp_low=25.0)  # The owner's 25.0 now, not the preheat's.
        self.assertIsNone(self.c._preheat_raised)
        await self.tick(7200, room=23.8)
        self.assertEqual(self.commands(), [])

    async def test_owner_change_before_24_is_read_back_wins_and_starts_the_half_hour(self):
        for change in ({"target_temp_low": 25.5}, {"fan_mode": "low"}):
            with self.subTest(change=change):
                self.setUp()
                self.f.now = at(16, 50)
                self.unit(25.0)
                self.c._preheat_raised = {"low": 25.0, "at": self.f.now - 600}
                await self.tick(60, room=23.1)
                self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])
                await self.report(**change)
                await self.tick(130, room=23.1)
                self.assertIsNone(self.c._night_session)
                self.assertTrue(self.c._night_stop["owner"])
                self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])  # No retry, no night write.

    async def test_unconfirmed_return_to_24_does_not_stop_tonights_control(self):
        self.f.now = at(14)
        self.unit(25.0)
        self.c._preheat_raised = {"low": 25.0, "at": self.f.now - 600}
        for _ in range(4):
            await self.tick(130, room=23.1)
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)] * 2)
        self.assertEqual((self.c._night_session, self.c._night_stop), (None, None))
        self.assertIn("回家预热后改回 24°C 未获确认 · 本次停止", self.shown)

    async def test_last_nights_unconfirmed_stop_does_not_block_the_daytime_return_to_24(self):
        self.c._night_stop = {"at": at(3, day=3), "owner": False}
        self.f.now = at(15, day=3)
        self.unit(25.0)
        self.c._preheat_raised = {"low": 25.0, "at": self.f.now - 600}
        await self.tick(60, room=23.8)
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])

    async def test_stop_blocked_by_hands_off_still_runs_early_once_the_half_hour_is_over(self):
        self.unit(25.5)
        await self.report(fan_mode="low")  # The owner's change at 22:00.
        await self.tick(600, room=23.1)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "已让出"))
        self.assertFalse(self.c._night_hot)
        self.f.now += 1500
        unit = self.f.states[sensor.CLIMATE]
        self.f.state(sensor.CLIMATE, unit.state, **unit.attributes)
        self.f.state(sensor.ROOM, "23.2", unit_of_measurement="°C")
        self.assertTrue(self.c._night_over(self.f.now, self.c._night_clock()))

    async def test_fan_change_after_a_raised_preheat_still_lets_24_come_back(self):
        self.f.now = at(14)
        self.unit(25.0)
        self.c._preheat_raised = {"low": 25.0, "at": self.f.now - 600}
        await self.report(fan_mode="low")  # The owner's fan: hands off for half an hour, setpoint untouched.
        await self.tick(60, room=23.1)
        self.assertEqual(self.commands(), [])
        await self.tick(1800, room=23.1)
        self.assertEqual(self.commands(), [("set_temperature", 24.0, 30)])

    async def test_session_from_tonights_old_2000_start_carries_on_after_the_upgrade(self):
        await self.applied()
        saved = self.f.saved
        saved["night_session"]["key"] = at(20)  # As stored by 1.8.0 this evening.
        self.c._night_load(saved)
        self.c._night_rekey()
        self.assertEqual(self.c._night_session["key"], at(17))
        await self.tick()
        self.assertEqual(self.commands(), [RAISE, FAN_UP])  # Not ended and restored.

    async def test_owner_setpoint_after_a_raised_preheat_is_kept(self):
        self.unit(25.0)
        self.c._preheat_raised = {"low": 25.0, "at": self.f.now - 3600}
        await self.report(target_temp_low=25.5)  # The owner chose it: nothing goes back to 24.
        await self.tick(1860, room=22.8)
        self.answer = {"setpoint": 25.5, "fan": "low", "reason": "加风"}
        await self.decide()
        self.assertEqual(self.c._night_session["low"], 25.5)

    async def test_local_rule_reacts_to_a_falling_bedroom(self):
        self.c._ai_entities = lambda preferred: []
        self.f.state(sensor.ROOM, "22.7", unit_of_measurement="°C")
        await self.decide()
        await self.tick(1800, room=22.6)
        self.assertEqual((await self.decide())["proposal"]["fan"], "auto")  # Half an hour is too short to judge.
        await self.tick(1800, room=22.5)
        row = await self.decide()
        self.assertEqual(row["proposal"]["fan"], "medium")
        self.assertEqual(self.commands(), [FAN_UP])

    async def test_record_only_switch_writes_nothing(self):
        with patch.object(sensor.night, "ACTUATE", False):
            row = await self.decide()
            self.assertEqual((row["applied"], row["why"], row["proposal"]["fan"]), (False, "仅记录", "medium"))
            self.assertEqual(self.c._night_mode(), "仅记录")
            self.assertIsNone(self.c._night_session)
            self.assertIn("record-only", self.f.calls.await_args.args[2]["instructions"])
            # A session left by an earlier controlling release is dropped without a write.
            self.c._night_session = {"key": 0, "low": 24.0, "high": 30, "fan": "low",
                                     "now": {"low": 24.5, "fan": "auto"}, "writes": {}, "ending": None}
            await self.tick(1800)
            self.assertIsNone(self.c._night_session)
        self.assertEqual(self.commands(), [])
        self.assertEqual(self.asked(), 1)

    async def test_tick_asks_once_per_half_hour_inside_the_window_only(self):
        ran = []
        self.c._night_cycle = lambda now, local, ask: ran.append((local.hour, ask)) or asyncio.sleep(0)
        self.f.now = at(16, 59)
        self.c._night_tick(None)
        self.assertEqual(ran, [])
        self.f.now = at(17)
        self.c._night_tick(None)
        await self.drain()
        self.assertEqual(ran, [(17, True)])
        self.c._night.add(self.f.now, None, None)
        self.f.now = at(17, 29)
        self.c._night_tick(None)
        self.f.now = at(8, 0, day=3)
        self.c._night_tick(None)
        self.assertEqual(ran, [(17, True)])


    # Review findings on 1.6.0.

    async def press_departure(self, eta_hours=8):
        self.f.eta = self.f.now + eta_hours * 3600
        self.publish(sensor.DEPARTURE, datetime.fromtimestamp(self.f.now + 1, timezone.utc).isoformat())
        await self.drain()

    async def test_session_ended_before_the_read_back_waits_for_the_write_to_land(self):
        for end in ("pause", "away"):
            with self.subTest(end=end):
                self.setUp()
                await self.decide()  # Both writes are sent; the thermostat has not reported them.
                if end == "pause":
                    self.publish(sensor.MODE, "暂停")
                    await self.drain()
                else:
                    self.c._presence.state = "away"
                    await self.tick()
                self.assertEqual(self.commands(), [RAISE, FAN_UP])
                self.assertIn("night_session", self.f.saved)
                await self.report(target_temp_low=25.0, fan_mode="medium")
                self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK])
                self.assertIsNone(self.c._night_stop)  # Its own late read-back is not an owner change.
                await self.report(target_temp_low=24.5, fan_mode="auto")
                self.assertIsNone(self.c._night_session)

    async def test_write_that_never_lands_needs_no_restore(self):
        await self.decide()
        self.publish(sensor.MODE, "暂停")
        await self.drain()
        await self.tick(60)
        self.assertIsNotNone(self.c._night_session)
        await self.tick(61)
        self.assertIsNone(self.c._night_session)
        self.assertEqual(self.commands(), [RAISE, FAN_UP])

    async def test_departure_before_the_fan_read_back_still_puts_the_fan_back(self):
        self.answer = {"setpoint": 24.5, "fan": "medium", "reason": "先加风"}
        await self.decide()
        await self.press_departure()
        away = ("set_temperature", 21.5, 30)
        self.assertEqual(self.commands(), [FAN_UP, away])
        self.assertEqual((self.f.saved["departure_setback"]["fan"], self.f.saved["away_hold"]["fan"]), ("auto", "auto"))
        await self.report(target_temp_low=21.5, fan_mode="medium")
        self.assertEqual(self.commands(), [FAN_UP, away, FAN_BACK])
        await self.report(fan_mode="auto")
        self.assertIsNone(self.c._night_session)
        self.assertIsNotNone(self.c._trip)
        self.assertIsNone(self.c._night_stop)

    async def test_fan_put_back_after_a_departure_does_not_cost_the_trip_its_learning(self):
        await self.applied()
        await self.press_departure(eta_hours=0.5)  # Short errand: the preheat is due at once.
        await self.report(target_temp_low=21.5)
        self.assertTrue(self.c._trip.requested and self.c._trip.learn)
        await self.report(fan_mode="auto")
        self.assertTrue(self.c._trip.learn)
        self.assertNotIn("controls_changed", self.c._records.active["scheduled"].conditions)
        await self.report(fan_mode="low")  # A later fan change is still somebody else's.
        self.assertFalse(self.c._trip.learn)

    async def test_owner_change_during_a_trip_setback_or_away_hold_stops_the_night(self):
        for case in ("trip", "setback", "hold"):
            with self.subTest(case=case):
                self.setUp()
                self.unit(24.5 if case == "setback" else 21.5)
                self.c._away_hold = {"at": self.f.now - 60, "high": 30, "fan": "auto"}
                if case != "hold":
                    self.c._trip = sensor.Trip(left=self.f.now - 60)
                if case == "setback":
                    self.c._setback = {"original": 24.5, "fan": "auto", "high": 30, "sent_at": self.f.now - 10}
                await self.report(target_temp_low=23.5)
                self.assertIsNone(self.c._trip)
                self.assertIsNone(self.c._away_hold)
                self.assertEqual(self.c._night_mode(), "已让出")
                await self.tick(1500)
                row = await self.decide()
                self.assertEqual((row["applied"], row["why"]), (False, "已让出"))
                self.assertEqual(self.commands(), [])

    async def test_the_controllers_other_writes_are_not_an_owner_change(self):
        self.unit(wall=24)
        for minute in (1, 9, 16):  # A cold boost before night control has written anything.
            await self.report_room(at(22, minute), 20)
        boost = ("set_temperature", 25.0, 30)
        self.assertEqual(self.commands(), [boost])
        await self.report(target_temp_low=25.0)
        for minute in (31, 37, 42):
            await self.report_room(at(22, minute), 21.5)
        await self.report(target_temp_low=24.5)
        self.assertIsNone(self.c._cold.run)
        self.assertIsNone(self.c._night_stop)
        await self.press_departure()  # The departure setback and the arrival write.
        await self.report(target_temp_low=21.5)
        self.publish(ARRIVAL, datetime.fromtimestamp(self.f.now + 1, timezone.utc).isoformat())
        await self.drain()
        self.assertEqual(self.commands(), [boost, RESTORE, ("set_temperature", 21.5, 30), ("set_temperature", 24.0, 30)])
        await self.report(target_temp_low=24.0)
        await self.tick()
        self.assertIsNone(self.c._night_stop)
        self.assertEqual(self.c._night_mode(), "自动调控")

    async def test_0800_during_a_cold_boost_hands_the_setpoint_to_the_boost_and_the_fan_follows(self):
        self.unit(24.0)
        self.answer = {"setpoint": 24.5, "fan": "medium", "reason": "偏冷"}
        await self.decide()
        await self.report(target_temp_low=24.5, fan_mode="medium", current_temperature=24)
        for minute in (1, 9, 16):
            await self.report_room(at(22, minute), 20)
        sent = [("set_temperature", 24.5, 30), FAN_UP, ("set_temperature", 25.0, 30)]
        self.assertEqual(self.commands(), sent)
        await self.report(target_temp_low=25.0)
        await self.report_room(at(8, 1, day=3), 20)
        self.assertEqual(self.c._cold.run.restore_to, 24.0)  # The setpoint from before the night.
        self.assertEqual(list(self.f.saved["night_session"]["writes"]), ["fan"])
        self.assertEqual(self.commands(), sent)  # The boost still owns the fan it started with.
        for minute in (2, 8, 13):
            await self.report_room(at(8, minute, day=3), 21.5)
        self.assertEqual(self.commands(), sent + [("set_temperature", 24.0, 30)])
        await self.report(target_temp_low=24.0)
        self.assertIsNone(self.c._cold.run)
        await self.tick()
        self.assertEqual(self.commands(), sent + [("set_temperature", 24.0, 30), FAN_BACK])
        await self.report(fan_mode="auto")
        self.assertIsNone(self.c._night_session)
        self.assertIsNone(self.c._night_stop)
        self.assertFalse(self.c._cold.blocked)

    async def test_change_back_to_the_value_from_before_a_pending_write_is_the_owners(self):
        self.answer = {"setpoint": 25, "fan": "auto", "reason": "更暖"}
        await self.decide()
        attrs = self.f.states[sensor.CLIMATE].attributes
        self.publish(sensor.CLIMATE, "heat", **attrs | {"target_temp_low": 25.0})
        self.publish(sensor.CLIMATE, "heat", user="owner", **attrs | {"target_temp_low": 24.5})
        await self.drain()  # Both were queued before one tick.
        self.assertIsNone(self.c._night_session)
        self.assertEqual(self.c._night_mode(), "已让出")
        await self.tick(121)
        await self.tick(121)
        self.assertEqual(self.commands(), [RAISE])

    async def test_change_and_change_back_between_two_ticks_is_still_seen(self):
        await self.applied()
        attrs = self.f.states[sensor.CLIMATE].attributes
        self.publish(sensor.CLIMATE, "heat", **attrs | {"target_temp_low": 23.5})
        self.publish(sensor.CLIMATE, "heat", **attrs)
        await self.drain()
        self.assertIsNone(self.c._night_session)
        self.assertTrue(self.f.saved["night_stop"]["owner"])

    async def test_nothing_is_recorded_as_applied_when_the_home_went_away_during_the_model_call(self):
        def away(domain, *rest, **kw):
            if domain == "ai_task":
                self.c._presence.state = "away"  # A departure the controller refused: no trip.
            return self.reply(domain, *rest, **kw)
        self.f.calls.side_effect = away
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "全家离家"))
        self.assertEqual(self.commands(), [])
        self.assertIsNone(self.c._night_session)

    async def test_thermostat_change_during_the_model_call_is_not_written_over(self):
        def changed(domain, *rest, **kw):
            if domain == "ai_task":
                self.unit(24.0)
            return self.reply(domain, *rest, **kw)
        self.f.calls.side_effect = changed
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "恒温器设定已变化"))
        self.assertEqual(self.commands(), [])

    async def test_queued_thermostat_report_does_not_cost_the_decision(self):
        attrs = self.f.states[sensor.CLIMATE].attributes
        self.publish(sensor.CLIMATE, "heat", **attrs | {"current_temperature": 23.6})  # Its tick has not run.
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (True, None))
        await self.drain()
        self.assertEqual(self.commands(), [RAISE, FAN_UP])

    async def test_no_write_on_a_stale_thermostat_or_while_a_departure_or_arrival_is_pending(self):
        blocks = {"_away_hold": {"at": 0}, "_setback": {"sent_at": 0}, "_deferred_departure": (0, {})}
        for name, value in blocks.items():
            with self.subTest(name=name):
                self.setUp()
                setattr(self.c, name, value)
                self.assertEqual(self.c._night_gate(self.f.now, self.c._night_clock(), self.f.states[sensor.CLIMATE]),
                                 "离家或到家流程进行中")
        self.setUp()
        self.f.states[sensor.CLIMATE].last_reported = datetime.fromtimestamp(self.f.now - 7201, timezone.utc)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "恒温器状态变化中"))
        self.assertEqual(self.commands(), [])

    async def test_restore_waits_for_a_departure_that_awaits_the_thermostat_range(self):
        await self.applied()
        self.c._presence.state = "away"
        self.c._deferred_departure = (self.f.now, {})
        await self.c._night_drive(self.f.states[sensor.CLIMATE], self.f.now)
        self.assertEqual(self.c._night_session["ending"], "全家离家")
        self.assertEqual(self.commands(), [RAISE, FAN_UP])

    async def test_owner_change_during_the_store_write_before_a_restore_wins(self):
        await self.applied()
        self.f.now = at(8, 1, day=3)
        self.f.during_save = lambda: self.unit(23.0, "low")
        await self.tick()
        self.assertEqual(self.commands(), [RAISE, FAN_UP])
        await self.tick()
        self.assertIsNone(self.c._night_session)
        self.assertEqual(self.commands(), [RAISE, FAN_UP])

    async def test_stored_setpoint_outside_the_night_limits_is_not_sent(self):
        await self.applied()
        session = self.c._night_session  # As from a damaged store: below the night range.
        session["now"]["low"] = 22.0
        session["writes"]["low"] = {"from": [25.0], "attempts": 0, "at": 0}
        for _ in range(3):
            await self.tick(121)
        self.assertEqual(self.commands(), [RAISE, FAN_UP])
        self.assertIsNone(self.c._night_session)

    async def test_unconfirmed_restore_is_reported_with_the_values_to_put_back(self):
        await self.applied()
        self.f.now = at(8, 1, day=3)
        await self.tick()
        await self.tick(121)
        self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK, RESTORE, FAN_BACK])
        await self.tick(121)
        self.assertEqual(self.shown.count("夜间恢复原设定未获确认 · 本次停止 · 调控前为 24.5°C auto"), 1)
        self.assertIsNone(self.c._night_session)
        await self.tick(600)
        self.assertEqual(len(self.commands()), 6)

    async def test_restart_finds_a_changed_mode_or_upper_bound_and_restores_nothing(self):
        for change in ("off", "high"):
            with self.subTest(change=change):
                self.setUp()
                await self.applied()
                attrs = self.f.states[sensor.CLIMATE].attributes
                if change == "off":
                    self.f.state(sensor.CLIMATE, "off", **attrs)
                else:
                    self.unit(25.0, "medium", high=28)
                await self.restart(at(3, day=3))
                await self.tick()
                self.assertIsNone(self.c._night_session)
                self.assertTrue(self.f.saved["night_stop"]["owner"])
                self.assertEqual(self.commands(), [RAISE, FAN_UP])

    async def test_session_from_an_earlier_night_is_restored_inside_the_next_window(self):
        await self.applied()
        await self.restart(at(21, day=3))  # HA was down from before 08:00 until after 17:00.
        await self.tick()
        self.assertEqual(self.commands(), [RAISE, FAN_UP, RESTORE, FAN_BACK])

    async def test_start_up_loads_the_session_and_the_stop_from_the_store(self):
        await self.applied()
        saved = self.f.saved | {"night_stop": {"at": self.f.now, "owner": True}}

        class Host:
            async def async_added_to_hass(self):
                pass

            def async_on_remove(self, _):
                pass

        class Loaded(sensor.HeatingStatus, Host):
            pass

        class Store:
            def __init__(self, hass, version, key):
                self.key = key

            async def async_load(self):
                return saved if self.key == "bedroom_heat.trip" else None

        control = Loaded()
        control._now = lambda: self.f.now
        control.hass = SimpleNamespace(state="starting", config=SimpleNamespace(path=lambda *parts: ":memory:"))
        at_started = Mock()
        with patch.multiple(sensor, Store=Store, CoreState=SimpleNamespace(running="running"),
                            async_track_state_change_event=Mock(), async_track_state_report_event=Mock(),
                            async_track_time_interval=Mock(), async_at_started=at_started):
            await control.async_added_to_hass()
        at_started.assert_called_once_with(control.hass, control._start)
        self.assertEqual(control._night_session, self.f.saved["night_session"])
        self.assertEqual(control._night_session["now"], {"low": 25.0, "fan": "medium"})
        self.assertEqual(control._night_stop, saved["night_stop"])


if __name__ == "__main__":
    import unittest
    unittest.main()


class FreshAirTests(BoostControllerFixture):
    """Night control of the fresh-air switch."""

    reply, unit, report, decide, tick, commands = (
        NightControlTests.reply, NightControlTests.unit, NightControlTests.report, NightControlTests.decide,
        NightControlTests.tick, NightControlTests.commands)

    def setUp(self):
        NightControlTests.setUp(self)
        self.f.state(sensor.ERV, "on")
        self.answer = {"setpoint": 24.5, "fan": "auto", "erv": "off", "reason": "减少热损失"}

    def switched(self):
        return [call.args[1] for call in self.f.calls.await_args_list if call.args[0] == "switch"]

    async def off(self):
        row = await self.decide()
        self.assertEqual(self.switched(), ["turn_off"])
        self.f.state(sensor.ERV, "off")
        await self.tick()
        self.assertTrue(self.c._night_erv["seen"])
        return row

    async def test_switch_off_is_recorded_and_the_model_is_asked_for_the_field(self):
        row = await self.off()
        self.assertEqual((row["applied"], row["why"], row["inputs"]["erv"]), (True, None, "on"))
        self.assertEqual(row["proposal"], {"setpoint": 24.5, "fan": "auto", "reason": "减少热损失", "erv": "off"})
        self.assertEqual(self.commands(), [])
        asked = next(call.args[2] for call in self.f.calls.await_args_list if call.args[0] == "ai_task")
        self.assertIn("erv", asked["structure"])
        self.assertIn("Fresh air", asked["instructions"])
        self.assertEqual(self.f.saved["night_erv"]["original"], "on")
        self.assertEqual(self.c._night.attributes(self.f.now, str, "自动调控")["夜间调控"],
                         "制热设定 24.5°C · 风档 auto · 新风 关")

    async def test_off_for_at_most_ninety_minutes_then_half_an_hour_of_air(self):
        await self.off()
        for _ in range(2):
            await self.tick(1800)
            await self.decide()
        self.assertEqual(self.switched(), ["turn_off"])
        await self.tick(1800)
        row = await self.decide()  # 90 minutes: back on although the model still asks for off.
        self.assertEqual((self.switched(), row["proposal"]["erv"]), (["turn_off", "turn_on"], "on"))
        self.f.state(sensor.ERV, "on")
        await self.tick()
        await self.tick(1740)
        await self.decide()
        self.assertEqual(self.switched(), ["turn_off", "turn_on", "turn_off"])

    async def test_back_on_without_a_decision(self):
        await self.off()
        self.f.state(sensor.CLIMATE, "off")  # No decisions are taken while heating is off.
        sent = None
        for _ in range(13):
            await self.tick(600)
            if self.switched()[-1] == "turn_on":
                sent = sent or self.f.now
                self.f.state(sensor.ERV, "on")
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])
        self.assertLessEqual(sent - at(22), 100 * 60 + 60)

    async def test_warm_bedroom_or_no_usable_answer_keeps_fresh_air_on(self):
        self.f.state(sensor.ROOM, "21.6", unit_of_measurement="°C")
        await self.decide()
        self.assertEqual(self.switched(), [])
        self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")
        await self.off()
        self.answer = OSError("offline")
        await self.tick(1740)
        row = await self.decide()  # The local rule does not hold it off.
        self.assertEqual((self.switched(), row["source"], row["raw"]), (["turn_off", "turn_on"], "local", None))

    async def test_answer_without_the_field_is_rejected(self):
        self.answer = {"setpoint": 24.5, "fan": "auto", "reason": "保持"}
        row = await self.decide()
        self.assertEqual((row["source"], row["error"], self.switched()), ("local", "回答超出本地限制", []))

    async def test_restored_at_wake_up(self):
        await self.ends(lambda: setattr(self.f, "now", at(8, 0, day=3)))

    async def test_restored_on_pause(self):
        await self.ends(lambda: self.f.state(sensor.MODE, "暂停"))

    async def test_restored_when_the_owner_takes_the_thermostat(self):
        await self.ends(lambda: self.c._night_owner(self.f.now))

    async def ends(self, change):
        await self.off()
        change()
        await self.tick()
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])
        self.f.state(sensor.ERV, "on")
        await self.tick(130)
        self.assertIsNotNone(self.c._night_erv)  # "on" must hold for ten minutes.
        await self.tick(600)
        self.assertIsNone(self.c._night_erv)
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])

    async def test_owner_switching_it_back_stops_fresh_air_control_for_the_night(self):
        await self.off()
        self.f.state(sensor.ERV, "on")
        await self.tick()
        self.assertTrue(self.c._night_holds(self.c._night_erv_stop))
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])  # Harmless if it really is on.
        await self.tick(660)
        await self.tick(660)
        self.assertIsNone(self.c._night_erv)
        await self.tick(420)
        row = await self.decide()
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])
        asked = [call.args[2] for call in self.f.calls.await_args_list if call.args[0] == "ai_task"][-1]
        self.assertNotIn("erv", asked["structure"])
        self.assertNotIn("erv", row["proposal"])

    async def test_unconfirmed_switch_is_sent_twice_then_given_up(self):
        await self.decide()
        for _ in range(5):
            await self.tick(130)
        self.assertEqual(self.switched(), ["turn_off", "turn_off", "turn_on"])  # Turned on to be sure.
        self.assertTrue(self.c._night_holds(self.c._night_erv_stop))
        self.assertEqual(sum("新风关闭未获确认" in text for text in self.announced()), 1)
        self.assertFalse(self.c._night_erv_stop["owner"])  # Holds for the night.
        self.f.state(sensor.ERV, "off")  # The switch-off lands late: the unit is turned back on.
        await self.tick(130)
        self.assertEqual(self.switched(), ["turn_off", "turn_off", "turn_on", "turn_on"])
        self.f.state(sensor.ERV, "on")
        await self.tick()
        await self.tick(700)
        self.assertIsNone(self.c._night_erv)

    def announced(self):
        return [text for text in self.shown if "新风" in text]

    async def test_old_switch_off_is_not_repeated_after_a_dropout(self):
        await self.decide()
        self.f.state(sensor.ERV, "unavailable")
        await self.tick(2400, room=21.9)
        self.f.state(sensor.ERV, "on")
        await self.tick(room=21.9)
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])

    async def test_stale_on_after_a_dropout_across_wake_up(self):
        await self.off()
        self.f.state(sensor.ERV, "unavailable")
        self.f.now = at(8, 0, day=3)
        await self.tick()
        self.f.state(sensor.ERV, "on")  # An old value: the unit is really off.
        await self.tick()
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])
        self.f.state(sensor.ERV, "off")
        await self.tick(130)
        self.assertEqual(self.switched(), ["turn_off", "turn_on", "turn_on"])
        self.assertIsNotNone(self.c._night_erv)

    async def test_stale_on_at_the_hundred_minute_limit(self):
        await self.off()
        self.f.state(sensor.CLIMATE, "off")
        self.f.state(sensor.ERV, "unavailable")
        for _ in range(11):
            await self.tick(600)
        self.f.state(sensor.ERV, "on")
        await self.tick()
        self.f.state(sensor.ERV, "off")
        await self.tick(130)
        self.assertEqual(self.switched(), ["turn_off", "turn_on", "turn_on"])
        self.assertIsNone(self.c._night_erv_stop)

    async def test_half_hour_of_air_counts_from_the_read_back(self):
        await self.off()
        for _ in range(3):
            await self.tick(1800)
            await self.decide()
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])
        await self.tick(1500)  # The unit only reports "on" 25 minutes later.
        self.f.state(sensor.ERV, "on")
        await self.tick(240)
        await self.decide()
        self.assertEqual(self.switched()[-1], "turn_on")
        await self.tick(1800)
        await self.decide()
        self.assertEqual(self.switched()[-1], "turn_off")

    async def test_person_switching_it_off_after_the_turn_back_is_left_alone(self):
        await self.off()
        for _ in range(3):
            await self.tick(1800)
            await self.decide()
        self.f.state(sensor.ERV, "on")
        await self.tick()
        await self.tick(660)
        count = len(self.switched())
        self.f.state(sensor.ERV, "off")
        for _ in range(5):
            await self.tick(300)
        self.assertEqual(len(self.switched()), count)
        self.assertEqual((self.c._night_erv, self.c._night_erv_stop["owner"]), (None, True))

    async def test_turn_back_notifies_once(self):
        await self.off()
        self.f.state(sensor.MODE, "暂停")
        for _ in range(30):
            await self.tick(130)
        self.assertEqual(sum("新风开回未获确认" in text for text in self.announced()), 1)

    async def test_fresh_air_is_left_alone_before_2000(self):
        self.f.state(sensor.ERV, "on")
        for hour, free in ((17, False), (19, False), (20, True), (3, True)):
            with self.subTest(hour=hour):
                self.assertEqual(self.c._night_erv_free(datetime(2026, 12, 2, hour, 30, tzinfo=ZONE)), free)

    async def test_turning_back_on_is_never_given_up(self):
        for change in (lambda: setattr(self.f, "now", at(8, 0, day=3)), lambda: self.f.state(sensor.MODE, "暂停"),
                       lambda: self.c._presence.__setattr__("state", "away")):
            with self.subTest(change=change):
                self.c._night_erv = self.c._night_erv_stop = None
                self.f.calls.reset_mock()
                self.f.state(sensor.ERV, "on")
                self.c._night_erv = {"key": at(17), "original": "on", "want": "off", "since": self.f.now,
                                     "sent": self.f.now, "attempts": 1, "seen": True, "ending": False}
                self.f.state(sensor.ERV, "off")
                change()
                for _ in range(30):
                    await self.tick(130)
                self.assertGreaterEqual(self.switched().count("turn_on"), 5)
                self.assertNotIn("turn_off", self.switched())
                self.assertIsNotNone(self.c._night_erv)
                self.f.state(sensor.ERV, "on")
                await self.tick()
                await self.tick(660)
                self.assertIsNone(self.c._night_erv)

    async def test_dropout_then_stale_on_keeps_watching_a_unit_that_is_really_off(self):
        await self.off()
        self.f.state(sensor.ERV, "unavailable")
        await self.tick(240)
        self.f.state(sensor.ERV, "on")  # An old value after the dropout.
        await self.tick()
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])
        self.f.state(sensor.ERV, "off")  # The real state.
        await self.tick(130)
        self.assertEqual(self.switched(), ["turn_off", "turn_on", "turn_on"])

    async def test_unavailable_across_wake_up_is_turned_on_when_it_returns(self):
        await self.off()
        self.f.state(sensor.ERV, "unavailable")
        self.f.now = at(8, 0, day=3)
        await self.tick()
        self.assertEqual(self.switched(), ["turn_off"])
        self.f.state(sensor.ERV, "off")
        await self.tick()
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])

    async def test_change_just_before_a_decision_is_not_overridden(self):
        await self.off()
        self.f.now += 1740
        self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")
        self.f.state(sensor.ERV, "on")  # HomeKit, between the last tick and the decision.
        row = await self.decide()
        self.assertEqual((self.switched(), row["proposal"]["erv"]), (["turn_off", "turn_on"], "on"))
        self.assertTrue(self.c._night_holds(self.c._night_erv_stop))

    async def test_thermostat_stop_or_takeover_turns_fresh_air_back_on(self):
        await self.off()
        self.c._night_stop = {"at": self.f.now, "owner": False}  # A thermostat write was not confirmed.
        await self.tick()
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])

    async def test_unit_already_off_is_not_asked_about(self):
        self.f.state(sensor.ERV, "off")
        self.answer = {"setpoint": 24.5, "fan": "auto", "reason": "保持"}
        row = await self.decide()
        self.assertEqual((row["source"], row["inputs"]["erv"], self.switched()), ("ai", "off", []))
        self.assertNotIn("erv", row["proposal"])

    async def test_bedroom_reaching_the_band_turns_it_back_on(self):
        await self.off()
        await self.tick(1740, room=21.6)
        await self.decide()
        self.assertEqual(self.switched(), ["turn_off"])
        await self.tick(1800, room=21.7)
        await self.decide()
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])

    async def test_unavailable_unit_is_not_asked_about_or_switched(self):
        self.f.state(sensor.ERV, "unavailable")
        self.answer = {"setpoint": 24.5, "fan": "auto", "reason": "保持"}
        row = await self.decide()
        self.assertEqual((row["source"], self.switched()), ("ai", []))
        self.assertNotIn("erv", row["inputs"])

    async def test_record_survives_a_restart(self):
        await self.off()
        saved = self.f.saved
        self.c._night_erv = None
        self.c._night_load(saved)
        self.assertEqual(self.c._night_erv["want"], "off")

    async def test_record_of_a_settled_turn_back_is_released_at_wake_up(self):
        await self.off()
        for _ in range(3):
            await self.tick(1800)
            await self.decide()
        self.f.state(sensor.ERV, "on")
        self.answer = self.answer | {"erv": "on"}
        await self.tick()
        await self.tick(660)
        self.assertTrue(self.c._night_erv["stable"])
        self.f.now = at(8, 0, day=3)
        await self.tick()
        self.assertIsNone(self.c._night_erv)

    async def test_no_switch_off_within_half_an_hour_of_a_turn_back_that_ended_the_record(self):
        await self.off()
        self.f.state(sensor.MODE, "暂停")
        await self.tick()
        self.f.state(sensor.MODE, "自动")
        self.f.state(sensor.ERV, "on")
        await self.tick()
        await self.tick(660)
        self.assertIsNone(self.c._night_erv)
        await self.tick(600)
        await self.decide()
        self.assertEqual(self.switched(), ["turn_off", "turn_on"])
        await self.tick(1800)
        await self.decide()
        self.assertEqual(self.switched(), ["turn_off", "turn_on", "turn_off"])


    async def test_bedroom_warming_while_the_answer_is_awaited_keeps_fresh_air_on(self):
        def reply(domain, service, data, **kw):
            if domain == "ai_task":
                self.f.state(sensor.ROOM, "21.6", unit_of_measurement="°C")
                return {"data": self.answer}
        self.f.state(sensor.ROOM, "21.4", unit_of_measurement="°C")
        self.f.calls.side_effect = reply
        row = await self.decide()
        self.assertEqual((self.switched(), row["proposal"]["erv"]), ([], "on"))


    async def test_unconfirmed_switch_off_is_not_repeated_once_the_bedroom_is_warm_or_unread(self):
        for room in (21.6, None):
            with self.subTest(room=room):
                self.c._night_erv = None
                self.f.calls.reset_mock()
                self.f.state(sensor.ERV, "on")
                self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")
                self.c._night.decisions.clear()
                await self.decide()
                self.assertEqual(self.switched(), ["turn_off"])
                if room is None:
                    self.f.now += 130
                    unit = self.f.states[sensor.CLIMATE]
                    self.f.state(sensor.CLIMATE, unit.state, **unit.attributes)
                    self.f.state(sensor.ROOM, "unavailable")
                    await self.c._tick(None)
                else:
                    await self.tick(130, room=room)
                self.assertNotIn("turn_off", self.switched()[1:])
                self.assertEqual(self.c._night_erv["want"], "on")
                self.f.now += 1800


class HandsOffTests(BoostControllerFixture):
    reply, unit, report, decide, tick, commands = (
        NightControlTests.reply, NightControlTests.unit, NightControlTests.report, NightControlTests.decide,
        NightControlTests.tick, NightControlTests.commands)

    def setUp(self):
        NightControlTests.setUp(self)

    async def test_change_shortly_before_the_window_still_holds_half_an_hour(self):
        self.f.now = at(16, 50)
        self.unit()
        await self.report(fan_mode="low")
        self.assertIn("night_stop", self.f.saved)  # Saved, so a restart keeps the hands-off.
        self.f.now = at(17, 0)
        self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"], self.commands()), (False, "已让出", []))
        await self.tick(1800)
        row = await self.decide()
        self.assertTrue(row["applied"])

    async def test_manual_change_does_not_shorten_a_stop_for_an_unconfirmed_command(self):
        self.c._night_stop = {"at": self.f.now, "owner": False}
        self.c._night_owner(self.f.now + 60)
        await self.report(fan_mode="low")
        self.assertFalse(self.c._night_stop["owner"])
        await self.tick(3600)
        row = await self.decide()
        self.assertEqual((row["applied"], row["why"]), (False, "指令未获确认 · 今晚停止"))

    async def test_manual_change_in_a_new_window_replaces_an_old_unconfirmed_stop(self):
        self.c._night_stop = {"at": at(8, 4), "owner": False}
        self.f.now = at(17, 2)
        self.unit()
        await self.report(fan_mode="low")
        self.assertTrue(self.c._night_stop["owner"])
