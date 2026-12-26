"""Offline boost ownership checks. Run with python3 -B test_boost_reconnect.py."""
import asyncio
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from custom_components.bedroom_heat.boost import ColdControl
from test_record_paths import ScheduledTrip, sensor


def unit(low=25, high=30, at=110, *, fan="auto", mode="heat", user=None):
    attrs = {"target_temp_low": low, "target_temp_high": high, "fan_mode": fan}
    return SimpleNamespace(state=mode, attributes={k: v for k, v in attrs.items() if v is not None},
                           context=SimpleNamespace(user_id=user),
                           last_updated=datetime.fromtimestamp(at, timezone.utc))


def controller(phase, **updates):
    stored = dict(original=21.5, target=25, high=30, fan="auto", started=50,
                  restore_to=21.5, phase=phase, attempts=1, last_attempt=100)
    if phase == "restoring":
        stored.update(restore_from=25, sent_to=21.5)
    return ColdControl({"boost": {**stored, **updates}}, 100)


class BoostReconnectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sensor = Mock(_trip=None, _prefs=sensor.Preferences(), _save=AsyncMock(), _overlap_schedule=AsyncMock(),
                           _write_range=AsyncMock(), _end=AsyncMock())
        self.sensor._records.active = {"low_temp": SimpleNamespace(last_room_at=100)}

    async def step(self, cold, state, now=110):
        self.sensor._automatic_heat.return_value = state
        return await cold.step(self.sensor, now, state, None, None, None)

    async def test_incomplete_does_not_spend_attempts_acknowledge_or_transfer(self):
        for phase in ("starting", "active", "restoring"):
            for low, high in ((None, 30), (25, None), (None, None), (25, "unknown")):
                with self.subTest(phase=phase, low=low, high=high):
                    cold = controller(phase, restore_to=24)
                    saved = cold.store_fields()
                    self.assertTrue(await self.step(cold, unit(low, high), now=500))
                    self.assertEqual(cold.store_fields(), saved)
        self.sensor._overlap_schedule.assert_not_awaited()
        self.sensor._write_range.assert_not_awaited()

    async def test_partial_contradictions_and_manual_confirmation_release_trip(self):
        self.sensor._trip = SimpleNamespace(requested=85, due=800)
        for phase, state in (("starting", unit(23, None)), ("starting", unit(None, 28)),
                             ("active", unit(21.5, None)), ("restoring", unit(24, None)),
                             ("restoring", unit(None, 30, fan="high")),
                             ("active", unit(None, 30, user="operator")),
                             ("active", unit(25, 30, user="operator"))):
            with self.subTest(phase=phase, state=state):
                cold = controller(phase, restore_to=24)
                self.assertFalse(await self.step(cold, state))
                self.assertIsNone(cold.run)
                self.sensor._end.assert_awaited()
                self.sensor._end.reset_mock()
        self.sensor._write_range.assert_not_awaited()

    async def test_start_confirmation_uses_complete_report_time_after_restart(self):
        for at, active in ((220, True), (221, False)):
            with self.subTest(at=at):
                cold = controller("starting")
                await self.step(cold, unit(25, None, at=215), now=215)
                cold = ColdControl(cold.store_fields(), 218)
                await self.step(cold, unit(at=at), now=225)
                self.assertEqual(cold.run.phase if cold.run else None, "active" if active else None)
        self.sensor._write_range.assert_not_awaited()

    async def test_restored_snapshot_cannot_confirm_or_start_a_write(self):
        cached = unit(21.5)
        cached.attributes["restored"] = True
        cold = controller("restoring")
        saved = cold.store_fields()
        self.assertFalse(cold.own_echo(unit(), cached))
        self.assertTrue(await self.step(cold, cached))
        self.assertEqual(cold.store_fields(), saved)
        self.sensor._write_range.assert_not_awaited()

    async def test_restore_retry_clock_and_cap_survive_missing_range(self):
        cold = controller("restoring")
        await self.step(cold, unit(None, 30), now=210)
        await self.step(cold, unit(at=219), now=219)
        self.sensor._write_range.assert_not_awaited()
        await self.step(cold, unit(at=220), now=220)
        self.sensor._write_range.assert_awaited_once_with(21.5, 30)
        await self.step(cold, unit(None, 30), now=500)
        await self.step(cold, unit(at=501), now=501)
        self.sensor._write_range.assert_awaited_once()
        self.assertEqual(cold.run.attempts, 2)

    async def test_late_ack_of_old_restore_before_handoff(self):
        cold = controller("restoring", restore_to=24, attempts=2)
        await self.step(cold, unit(21.5, None), now=700)
        self.sensor._write_range.assert_not_awaited()
        cold = ColdControl(cold.store_fields(), 701)
        await self.step(cold, unit(21.5, at=702), now=702)
        self.sensor._write_range.assert_awaited_once_with(24, 30)
        self.assertEqual((cold.run.restore_from, cold.run.sent_to, cold.run.attempts), (21.5, 24, 1))

    async def test_disappearing_range_during_save_preserves_last_actual_attempt(self):
        cold = controller("restoring")
        saved = cold.store_fields()
        self.sensor._automatic_heat.return_value = unit(25, None)
        await cold.step(self.sensor, 230, unit(at=230), None, None, None)
        self.sensor._write_range.assert_not_awaited()
        self.assertEqual(cold.store_fields(), saved)

    def test_late_start_ack_is_not_owned_even_after_partial_or_offline_report(self):
        cold = controller("starting")
        for prior in (unit(None), unit(mode="unavailable")):
            self.assertFalse(cold.handles_event(prior, unit(at=221)))

    async def test_cached_conflicting_controls_are_not_a_live_edit(self):
        cold = controller("active")
        cached = unit(23, 27)
        cached.attributes["restored"] = True
        self.assertTrue(cold.handles_event(unit(), cached))
        self.assertTrue(await self.step(cold, cached))
        self.assertEqual(cold.run.phase, "active")

    async def test_missing_fan_at_reconnect_requires_original_fan_before_ack(self):
        cold = controller("restoring")
        partial = unit(21.5, fan=None)
        self.assertTrue(cold.handles_event(unit(), partial))
        self.assertTrue(await self.step(cold, partial))
        self.assertTrue(cold.own_echo(partial, unit(21.5, at=111)))
        self.sensor._write_range.assert_not_awaited()

    async def test_queued_restore_ack_precedes_timer_readback_with_newer_temperature(self):
        cold = controller("restoring", attempts=2)
        # The timer observes the same restored range with a newer wall temperature.
        await self.step(cold, unit(21.5, at=505), now=505)
        self.assertIsNone(cold.run)
        self.assertFalse(cold.handles_event(unit(), unit(21.5, at=99)))
        self.assertTrue(cold.handles_event(unit(None), unit(21.5, at=500)))
        self.assertFalse(cold.handles_event(unit(), unit(21.5, at=510)))

    async def test_event_gap_and_queued_ack_are_owned_but_explicit_edits_win(self):
        cold = controller("restoring", attempts=2)
        partial = unit(None, 30, at=450)
        ack = unit(21.5, 30, at=500)
        self.assertTrue(cold.handles_event(unit(), partial))
        self.assertFalse(cold.own_echo(unit(), partial))
        for edit in (unit(24, None), unit(None, 29), unit(None, 30, fan="high"),
                     unit(mode="off"), unit(21.5, None, user="operator")):
            self.assertFalse(cold.handles_event(partial, edit))
        self.assertTrue(cold.own_echo(partial, ack))
        await self.step(cold, ack, now=510)
        self.assertIsNone(cold.run)
        self.assertTrue(cold.handles_event(partial, ack))
        self.assertFalse(cold.handles_event(unit(at=520), unit(21.5, at=530)))


DEPARTURE = "input_button.bedroom_heat_departure"
ARRIVAL = "input_button.bedroom_heat_arrival"


class BoostControllerFixture(unittest.IsolatedAsyncioTestCase):
    async def start_boost(self, f, wall, expected, *, original=21.5):
        self.attach(f)
        f.eta = f.start + 4 * 3600
        f.state(sensor.CLIMATE, "heat", target_temp_low=original, target_temp_high=30,
                fan_mode="auto", current_temperature=wall)
        for minute in (1, 9, 16):
            await self.report_room(f.start + minute * 60, 20)
        self.assert_commands([expected])

    def attach(self, f):
        self.f = f
        f.state(DEPARTURE, "unknown")
        self.control = f.controller
        self.control._trip = None
        self.control._ready = True
        self.control._lock = asyncio.Lock()
        self.control._display = ("等待离家", None, None, 0)
        self.control._forecast_db = ":memory:"
        self.control.hass.async_add_executor_job = AsyncMock(return_value={})
        self.pending = []
        self.control.hass.async_create_task = self.enqueue

    async def report_room(self, at, degrees):
        self.f.now = at
        self.f.state(sensor.ROOM, str(degrees), unit_of_measurement="°C")
        self.control._room_event(SimpleNamespace(data={"new_state": self.f.states[sensor.ROOM]}))
        await self.drain()

    async def restart(self, at, low):
        # ScheduledTrip.save has already round-tripped the actual Store payload through JSON.
        old = self.f
        self.assertFalse(self.pending)
        self.assertIsNone(old.saved["trip"])
        f = ScheduledTrip(start=at, saved=old.saved)
        f.eta = old.eta
        f.calls = f.controller.hass.services.async_call = old.calls
        f.states[sensor.ROOM] = old.states[sensor.ROOM]
        if low is None:
            f.state(sensor.CLIMATE, "unavailable")
        else:
            f.thermostat(low)
        self.attach(f)
        await self.control._start(None)

    def enqueue(self, coro, name):
        task = asyncio.create_task(coro, name=name)
        self.pending.append(task)
        return task

    async def drain(self):
        await asyncio.gather(*self.pending)
        self.pending.clear()

    def publish(self, entity, value, *, user=None, **attrs):
        before = self.f.states[entity]
        self.f.now += 1
        self.f.state(entity, value, **attrs)
        self.f.states[entity].context.user_id = user
        self.control._control_event(SimpleNamespace(data={
            "entity_id": entity, "old_state": before, "new_state": self.f.states[entity],
        }))

    def readback(self, low, *, partial=False):
        attrs = {"target_temp_low": low, "fan_mode": "auto", "current_temperature": 24}
        if not partial:
            attrs["target_temp_high"] = 30
        self.publish(sensor.CLIMATE, "heat", **attrs)

    def assert_commands(self, lows):
        expected = []
        for low in lows:
            data = {"entity_id": sensor.CLIMATE, "target_temp_low": low, "target_temp_high": 30}
            expected.append(call("climate", "set_temperature", data, blocking=True))
        self.assertEqual(self.f.calls.await_args_list, expected)

    def publish_press(self):
        # This in-memory fixture has no HA service registry. A press publishes UTC now.
        value = datetime.fromtimestamp(self.f.now + 1, timezone.utc).isoformat()
        self.publish(DEPARTURE, value)

    async def press_departure(self):
        self.publish_press()
        await self.drain()


class DepartureButtonTests(BoostControllerFixture):
    async def test_1657_manual_setback_during_active_cold_never_arms(self):
        start = datetime(2026, 12, 1, 16, 40, tzinfo=timezone.utc).timestamp()
        for user in (None, "operator"):
            with self.subTest(user=user):
                await self.start_boost(ScheduledTrip(start=start), wall=23, expected=24)
                self.readback(24)
                await self.drain()
                self.assertEqual(self.control._cold.run.phase, "active")
                self.f.now = start + 17 * 60 - 1
                self.publish(sensor.CLIMATE, "heat", target_temp_low=21.5, target_temp_high=30,
                             fan_mode="auto", current_temperature=23, user=user)
                await self.drain()
                self.assertIsNone(self.control._trip, "16:57 manual 24→21.5 armed a return trip")
                self.assertIsNone(self.control._cold.run)
                self.assertIsNone(self.f.saved["trip"])
                self.f.now = self.f.eta - 3600
                await self.control._tick(None)
                self.assert_commands([24])

    def home_at_24(self):
        self.attach(ScheduledTrip())
        self.f.thermostat(24)
        self.f.eta = self.f.start + 4 * 3600

    async def test_queued_duplicate_presses_keep_first_trip_and_single_setback(self):
        self.home_at_24()
        async with self.control._lock:
            self.publish_press()
            left = self.f.now
            self.publish_press()
        await self.drain()
        self.assert_commands([21.5])
        self.assertEqual(self.f.saved["trip"]["left"], left)
        await self.press_departure()  # Another press while the device ACK is pending.
        self.readback(21.5)
        await self.drain()
        self.assert_commands([21.5])
        self.assertEqual(self.f.saved["trip"]["left"], left)
        self.assertIsNone(self.f.saved["departure_setback"])

    async def test_timely_setback_ack_survives_queue_past_timeout(self):
        self.home_at_24()
        await self.press_departure()
        left = self.f.now
        self.assert_commands([21.5])
        async with self.control._lock:
            self.f.now = left + 118
            self.readback(21.5)  # Genuine device ACK at +119 seconds.
            self.f.now = left + 121
        await self.drain()
        self.assertIsNotNone(self.f.saved["trip"], "Timely device ACK expired in the event queue")
        self.assertEqual(self.f.saved["trip"]["left"], left)
        self.assertIsNone(self.f.saved["departure_setback"])
        self.assert_commands([21.5])

    async def test_queued_button_with_boost_start_ack_or_manual_edit(self):
        for next_event in ("device_ack", "manual_edit"):
            with self.subTest(next_event=next_event):
                await self.start_boost(ScheduledTrip(), wall=24, expected=25, original=24)
                self.assertEqual(self.control._cold.run.phase, "starting")
                async with self.control._lock:
                    self.publish_press()
                    left = self.f.now
                    if next_event == "device_ack":
                        self.readback(25)
                    else:
                        self.publish(sensor.CLIMATE, "heat", target_temp_low=23, target_temp_high=30,
                                     fan_mode="auto", user="operator")
                await self.drain()
                self.assert_commands([25])
                if next_event == "device_ack":
                    self.assertEqual(self.control._cold.run.phase, "active")
                    self.assertIsNotNone(self.control._trip, "The boost ACK suppressed the button press")
                    self.assertEqual(self.f.saved["trip"]["left"], left)
                    self.assertEqual(self.f.saved["boost"]["restore_to"], 21.5)
                else:
                    self.assertIsNone(self.control._trip)
                    self.assertIsNone(self.control._cold.run)

    async def test_press_during_cold_restores_setback_then_preheats_once(self):
        for original in (23, 24):
            with self.subTest(original=original):
                await self.start_boost(ScheduledTrip(), wall=24, expected=25, original=original)
                self.readback(25)
                await self.drain()
                self.assertEqual(self.control._cold.run.phase, "active")
                await self.press_departure()
                left = self.f.now
                await self.press_departure()
                self.assert_commands([25])
                for seconds in (60, 360, 660):
                    await self.report_room(left + seconds, 21)
                self.assert_commands([25, 21.5])
                self.readback(21.5)
                await self.drain()
                self.assertEqual(self.f.saved["trip"]["left"], left)
                self.assertIsNone(self.f.saved["boost"])
                self.f.now = self.f.eta - 3600
                await self.control._tick(None)
                self.readback(24)
                await self.drain()
                self.assert_commands([25, 21.5, 24])
                self.assertTrue(self.f.saved["trip"]["acknowledged"])

    async def test_manual_setback_during_pressed_cold_overlap_releases_trip(self):
        await self.start_boost(ScheduledTrip(), wall=24, expected=25, original=23)
        self.readback(25)
        await self.drain()
        await self.press_departure()
        self.assertIsNotNone(self.f.saved["trip"])
        self.publish(sensor.CLIMATE, "heat", target_temp_low=21.5, target_temp_high=30,
                     fan_mode="auto", current_temperature=24, user="operator")
        await self.drain()
        self.assertIsNone(self.f.saved["boost"])
        self.assertIsNone(self.f.saved["trip"], "Manual cancellation kept the cold boost's return plan")
        self.f.now = self.f.eta - 3600
        await self.control._tick(None)
        self.assert_commands([25])

    async def block_by_hand(self):
        """Someone lowers the setpoint during a boost, which holds it back for six hours."""
        await self.start_boost(ScheduledTrip(), wall=24, expected=25, original=24)
        self.f.eta = self.f.start + 12 * 3600
        self.readback(25)
        await self.drain()
        self.publish(sensor.CLIMATE, "heat", target_temp_low=24.5, target_temp_high=30,
                     fan_mode="auto", current_temperature=24, user="operator")
        await self.drain()
        self.assertTrue(self.f.saved["cold_blocked"])

    async def cold_room(self, degrees=19.5):
        start = self.f.now
        for minute in (1, 6, 11, 17):
            await self.report_room(start + minute * 60, degrees)

    async def leave(self, hours):
        self.f.now += hours * 3600
        self.readback(24.5)  # The thermostat keeps reporting. A departure needs a recent reading.
        await self.press_departure()
        self.readback(21.5)
        await self.drain()

    async def test_departure_ends_a_hold_from_a_change_made_at_home(self):
        await self.block_by_hand()
        await self.cold_room()
        self.assert_commands([25])  # Hands off while the person who changed it is still home.
        await self.leave(3)
        self.assertFalse(self.f.saved["cold_blocked"])
        self.assert_commands([25, 21.5])
        await self.cold_room(19.6)
        self.assert_commands([25, 21.5])
        await self.cold_room()
        self.assert_commands([25, 21.5, 25])
        self.assertEqual(self.f.saved["boost"]["restore_to"], 21.5)

    async def test_departure_ends_the_hold_while_the_thermostat_is_offline(self):
        await self.block_by_hand()
        self.publish(sensor.CLIMATE, "unavailable")
        await self.press_departure()
        self.assertFalse(self.f.saved["cold_blocked"])
        self.assert_commands([25])

    async def test_change_made_after_departure_keeps_its_hold(self):
        await self.block_by_hand()
        await self.leave(3)
        await self.cold_room()
        self.readback(25)
        await self.drain()
        self.publish(sensor.CLIMATE, "heat", target_temp_low=20, target_temp_high=30,
                     fan_mode="auto", current_temperature=22, user="operator")
        await self.drain()
        await self.press_departure()  # The same departure, sent twice.
        self.assertTrue(self.f.saved["cold_blocked"])
        await self.cold_room(18)
        self.assert_commands([25, 21.5, 25])

    async def test_second_departure_after_a_missed_arrival_waits_for_new_reports(self):
        """Four hours later the home must have been occupied again, so that change was made at home."""
        await self.block_by_hand()
        await self.leave(1)
        left = self.f.now
        await self.cold_room()
        self.readback(25)
        await self.drain()
        self.publish(sensor.CLIMATE, "heat", target_temp_low=22, target_temp_high=30,
                     fan_mode="auto", current_temperature=22, user="operator")
        await self.drain()
        self.f.now = left + 4 * 3600 - 1020
        await self.cold_room(18)  # Reports from before the second departure do not count.
        self.readback(22)
        self.assert_commands([25, 21.5, 25])
        await self.press_departure()
        self.assertFalse(self.f.saved["cold_blocked"])
        self.readback(21.5)
        await self.drain()
        self.assert_commands([25, 21.5, 25, 21.5])
        await self.cold_room(18)
        self.assert_commands([25, 21.5, 25, 21.5, 25])

    async def test_change_and_departure_queued_together_end_the_hold(self):
        await self.start_boost(ScheduledTrip(), wall=24, expected=25, original=24)
        self.f.eta = self.f.start + 12 * 3600
        self.readback(25)
        await self.drain()
        async with self.control._lock:
            self.publish(sensor.CLIMATE, "heat", target_temp_low=24.5, target_temp_high=30,
                         fan_mode="auto", current_temperature=24, user="operator")
            self.publish_press()
        await self.drain()
        self.assertFalse(self.f.saved["cold_blocked"])
        self.assert_commands([25, 21.5])

    async def test_arrival_does_not_end_a_hold(self):
        await self.block_by_hand()
        self.f.state(ARRIVAL, "unknown")
        self.publish(ARRIVAL, datetime.fromtimestamp(self.f.now + 1, timezone.utc).isoformat())
        await self.drain()
        self.assertEqual(self.f.saved["presence"]["state"], "home")
        self.assertTrue(self.f.saved["cold_blocked"])

    async def test_departure_keeps_the_short_delay_after_a_device_fault(self):
        await self.start_boost(ScheduledTrip(), wall=24, expected=25, original=24)
        self.f.eta = self.f.start + 12 * 3600
        for _ in range(2):  # Two requests the thermostat never confirms.
            await self.report_room(self.f.now + 121, 20)
        self.assertEqual(self.f.saved["cold_block"]["fault"], True)
        fault = self.f.saved["cold_block"]
        self.publish(sensor.CLIMATE, "heat", target_temp_low=24, target_temp_high=30,
                     fan_mode="auto", current_temperature=24.5)
        await self.drain()
        await self.press_departure()
        self.assertEqual(self.f.saved["cold_block"], fault)


class BoostControllerReconnectTests(BoostControllerFixture):
    async def asyncSetUp(self):
        await self.start_boost(ScheduledTrip(), wall=24, expected=25)

    async def pause_and_resume_sent_restore(self):
        self.readback(25)
        await self.drain()
        self.f.now += 46 * 60
        await self.control._tick(None)
        self.assert_commands([25, 21.5])

        for mode in ("暂停", "自动"):
            self.publish(sensor.MODE, mode)
            await self.drain()
        self.assertIsNone(self.control._trip)
        self.assert_commands([25, 21.5])

    async def test_queued_start_ack_survives_offline_restart_and_warm_hold(self):
        sent = self.f.now
        async with self.control._lock:
            self.f.now = sent + 7
            self.readback(25)  # publish advances the clock to +8
            ack = self.f.now
            self.publish(sensor.CLIMATE, "unavailable")  # +9, before either tick can run
        await self.drain()

        await self.restart(sent + 121, None)
        self.readback(25)
        await self.drain()
        self.assertEqual(self.f.saved["boost"] and self.f.saved["boost"]["phase"], "active")
        self.assertEqual(self.f.saved["observations"]["low_temp"]["readback_at"], ack)

        warm = self.f.now + 1
        for elapsed in (0, 599):
            await self.report_room(warm + elapsed, 21)
            self.assert_commands([25])
        await self.report_room(warm + 600, 21)
        self.assert_commands([25, 21.5])
        self.readback(21.5)
        await self.drain()
        self.f.now += 121
        await self.control._tick(None)
        self.assert_commands([25, 21.5])
        self.assertIsNone(self.control._trip)
        self.assertIsNone(self.f.saved["boost"])
        result, = self.f.saved["completed"]
        self.assertEqual(datetime.fromisoformat(result["readback_at"]).timestamp(), ack)
        self.assertEqual(result["room_goal_status"], "held")

    async def assert_real_departure(self):
        self.readback(21.5)
        await self.drain()
        self.assertIsNone(self.control._trip)
        await self.press_departure()
        self.assertIsNotNone(self.control._trip, "离家按钮未创建行程")
        self.assertEqual(self.control._trip.left, self.f.now)
        self.assert_commands([25, 21.5])

    async def test_restart_at_24_preserves_real_setback(self):
        await self.pause_and_resume_sent_restore()
        await self.restart(self.f.now + 1, 24)
        await self.assert_real_departure()

    async def test_restart_at_setback_then_raise_preserves_real_departure(self):
        await self.pause_and_resume_sent_restore()
        await self.restart(self.f.now + 1, 21.5)
        self.assertIsNone(self.control._trip)
        # The thermostat rises while HA is down; only the saved state can disown the old echo.
        await self.restart(self.f.now + 1, 25)
        await self.assert_real_departure()

    async def test_restart_at_25_ignores_original_late_restore(self):
        await self.pause_and_resume_sent_restore()
        await self.restart(self.f.now + 1, 25)
        self.readback(21.5)
        await self.drain()
        self.assertIsNone(self.control._trip)
        self.assertIsNone(self.f.saved["trip"])
        self.assert_commands([25, 21.5])

    async def test_late_restore_after_pause_is_not_a_departure(self):
        await self.pause_and_resume_sent_restore()
        self.readback(21.5)
        await self.drain()
        self.assertIsNone(self.control._trip, "迟来的恢复回读被当成了离家")
        self.assert_commands([25, 21.5])

        self.readback(25)
        await self.drain()
        await self.assert_real_departure()
        self.f.now = self.f.eta - 3600
        await self.control._tick(None)
        self.assert_commands([25, 21.5, 24])

    async def test_partial_before_boost_ack_preserves_single_stale_restore(self):
        # The timer sees the complete 25 before callbacks consume the older partial report.
        async with self.control._lock:
            self.enqueue(self.control._tick(None), "timer")
            await asyncio.sleep(0)
            self.readback(21.5, partial=True)
            self.readback(25)
        await self.drain()
        self.assert_commands([25])

        self.f.now += 46 * 60
        await self.control._tick(None)
        self.assert_commands([25, 21.5])
        self.readback(21.5)
        await self.drain()
        self.f.now += 3 * 60
        await self.control._tick(None)
        self.assert_commands([25, 21.5])
        self.assertIsNone(self.control._trip)


if __name__ == "__main__":
    unittest.main()
