"""Offline HA ownership regressions. Run python3 -B test_control_races.py -v."""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from custom_components.bedroom_heat.sensor import HeatingStatus
from test_cold_ha import CLIMATE, ETA, HIGH, MODE, ROOM, Fixture


DEPARTURE = "input_button.bedroom_heat_departure"


class RaceFixture(Fixture):
    async def press_departure(self):
        if self.hass.services.has_service("input_button", "press"):
            await self.helper("input_button", "press", {"entity_id": DEPARTURE})
        else:
            # Bare HA core has no helper platform. Publish the same timestamp as a press.
            self.set_state(DEPARTURE, self.now.isoformat(), {})
            await self.hass.async_block_till_done()

    def range_report(self, *, low=None, high=None, context=None):
        attrs = {"current_temperature": 23.5, "fan_mode": self.fan}
        if low is not None:
            attrs["target_temp_low"] = low
        if high is not None:
            attrs["target_temp_high"] = high
        self.set_state(CLIMATE, "heat", attrs, context=context)

    async def eta_at(self, minute):
        eta = self.start + timedelta(minutes=minute)
        self.set_state(ETA, eta.isoformat(), {"timestamp": eta.timestamp()})
        await self.hass.async_block_till_done()

    async def reconnect_without_range(self, minute):
        self.at(minute)
        self.set_state(CLIMATE, "unavailable", {})
        await self.hass.async_block_till_done()
        self.at(minute + 1)
        self.set_state(CLIMATE, "heat", {"current_temperature": 23.5, "fan_mode": self.fan})
        await self.hass.async_block_till_done()


async def timer_before_callbacks(f, publish):
    """Queue a real timer evaluation before the callbacks for the new HA states."""
    async with f.controller._lock:
        timer = asyncio.create_task(f.controller._tick(f.now))
        await asyncio.sleep(0)
        publish()
    await timer
    await f.hass.async_block_till_done()


class ControlRaceTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, original=23, *, previous_press=False, stored_trip=False):
        config = self.enterContext(TemporaryDirectory(prefix="bedroom-control-races-"))
        hass = HomeAssistant(config)
        f = RaceFixture(hass, datetime.now(timezone.utc).replace(microsecond=0))
        self.enterContext(patch.object(dt_util, "utcnow", side_effect=lambda: f.now))
        self.addAsyncCleanup(hass.async_stop)
        for service in ("set_temperature", "set_hvac_mode", "set_fan_mode", "turn_on", "turn_off"):
            hass.services.async_register("climate", service, f.service)
        f.set_state(MODE, "自动", {})
        f.climate(original)
        previous = (f.start - timedelta(minutes=5)).isoformat() if previous_press else "unknown"
        f.set_state(DEPARTURE, previous, {})
        if stored_trip:
            left = (f.start - timedelta(hours=1)).timestamp()
            eta = f.start + timedelta(minutes=100)
            f.set_state(ETA, eta.isoformat(), {"timestamp": eta.timestamp()})
            await Store(hass, 1, "bedroom_heat.trip").async_save(
                {"trip": {"left": left}, "samples": 3})
        await hass.async_start()
        f.controller = HeatingStatus()
        f.controller.hass = hass
        # This fixture needs no frontend entity platform or living-room registry.
        self.enterContext(patch.object(f.controller, "async_write_ha_state"))
        await f.controller.async_added_to_hass()
        self.assertEqual(f.calls, [])
        return f

    def assert_lower(self, f, expected):
        self.assertEqual(f.hass.states.get(CLIMATE).attributes["target_temp_low"], expected)

    async def pending_departure(self):
        f = await self.start(original=21.5)
        await f.eta_at(100)  # No room sensor report: the 60-minute lead starts at minute 40.
        f.at(1)
        await f.press_departure()
        self.assertIsNotNone(f.controller._trip)
        self.assertEqual(f.controller._trip.left, f.now.timestamp())
        self.assertFalse(f.controller._trip.requested)
        self.assertEqual(f.calls, [])
        return f

    async def test_first_button_press_at_setback_arms_once(self):
        f = await self.pending_departure()
        left = f.controller._trip.left
        f.at(2)
        await f.press_departure()
        await f.tick(3)
        self.assertEqual(f.controller._trip.left, left)
        saved = await f.controller._store.async_load()
        self.assertEqual(saved["trip"]["left"], left)
        self.assertEqual(f.calls, [])

    async def test_first_button_press_at_24_sends_one_acknowledged_setback(self):
        f = await self.start(original=24)
        await f.eta_at(100)
        f.at(1)
        await f.press_departure()
        f.check_command(0, 21.5)  # The climate service publishes its normal device ACK.
        self.assertIsNotNone(f.controller._trip)
        left = f.controller._trip.left
        self.assertEqual(left, f.now.timestamp())
        await f.tick(3)
        f.check_command(0, 21.5)
        self.assertEqual(f.controller._trip.left, left)
        await f.tick(40)
        f.check_command(1, 24)
        self.assertTrue(f.controller._trip.acknowledged)

    async def test_paused_or_off_button_press_cannot_arm_on_resume(self):
        f = await self.start(original=24)
        await f.eta_at(100)
        f.at(1)
        f.set_state(MODE, "暂停", {})
        await f.hass.async_block_till_done()
        await f.press_departure()
        self.assertIsNone(f.controller._trip)
        f.at(2)
        f.climate(24, mode="off")
        f.set_state(MODE, "自动", {})
        await f.hass.async_block_till_done()
        await f.press_departure()
        self.assertIsNone(f.controller._trip)
        f.at(3)
        f.climate(24)
        await f.hass.async_block_till_done()
        await f.tick(40)
        self.assertIsNone(f.controller._trip)
        self.assertEqual(f.calls, [])

    async def test_startup_restored_and_replayed_button_states_cannot_arm(self):
        f = await self.start(original=24, previous_press=True)
        await f.eta_at(100)
        self.assertIsNone(f.controller._trip)
        prior = f.hass.states.get(DEPARTURE).state
        f.at(1)
        f.set_state(DEPARTURE, f.now.isoformat(), {"restored": True})
        await f.hass.async_block_till_done()
        self.assertIsNone(f.controller._trip)
        f.at(2)
        f.set_state(DEPARTURE, "unavailable", {})
        await f.hass.async_block_till_done()
        f.at(3)
        f.set_state(DEPARTURE, prior, {})
        await f.hass.async_block_till_done()
        await f.tick(40)
        self.assertIsNone(f.controller._trip)
        self.assertEqual(f.calls, [])

    async def test_replay_after_manual_cancellation_cannot_rearm(self):
        f = await self.pending_departure()
        previous = f.hass.states.get(DEPARTURE).state
        f.at(1 + 1 / 60)
        f.climate(23)
        await f.hass.async_block_till_done()
        self.assertIsNone(f.controller._trip)
        f.at(1 + 2 / 60)
        f.set_state(DEPARTURE, previous, {"friendly_name": "Departure"})
        await f.hass.async_block_till_done()
        self.assertIsNone(f.controller._trip)
        # A helper reload can republish the consumed timestamp within seconds.
        f.at(1 + 3 / 60)
        f.set_state(DEPARTURE, "unknown", {})
        await f.hass.async_block_till_done()
        f.at(1 + 4 / 60)
        f.set_state(DEPARTURE, previous, {})
        await f.hass.async_block_till_done()
        self.assertIsNone(f.controller._trip, "A replay revived a manually cancelled trip")
        await f.tick(40)
        self.assert_lower(f, 23)
        self.assertEqual(f.calls, [])

    async def test_persisted_trip_preheats_after_startup_without_new_press(self):
        f = await self.start(original=21.5, previous_press=True, stored_trip=True)
        left = (f.start - timedelta(hours=1)).timestamp()
        self.assertEqual(f.controller._trip.left, left)
        await f.tick(40)
        f.check_command(0, 24)
        saved = await f.controller._store.async_load()
        self.assertEqual(saved["trip"]["left"], left)
        self.assertTrue(saved["trip"]["acknowledged"])
        self.assertEqual(saved["samples"], 3)

    async def test_reconnect_preserves_departure_eta_and_single_preheat(self):
        f = await self.pending_departure()
        left = f.controller._trip.left
        eta = (f.start + timedelta(minutes=100)).timestamp()
        await f.reconnect_without_range(8)
        f.at(10)
        f.climate(21.5)
        await f.hass.async_block_till_done()
        self.assertIsNotNone(f.controller._trip)
        self.assertEqual(f.controller._trip.left, left)
        displayed = f.controller.extra_state_attributes["预计到家"]
        self.assertEqual(datetime.fromisoformat(displayed).timestamp(), eta)
        await f.tick(40 - 1 / 60)
        self.assertEqual(f.calls, [])
        await f.tick(40)
        f.check_command(0, 24)
        self.assertEqual(f.controller._trip.due, eta)
        self.assertTrue(f.controller._trip.acknowledged)
        await f.tick(100)
        self.assertIsNone(f.controller._trip)
        f.check_command(0, 24)

    async def test_reconnect_without_departure_does_not_arm_preheat(self):
        f = await self.start(original=21.5)
        await f.eta_at(100)
        await f.reconnect_without_range(8)
        f.at(10)
        f.climate(21.5)
        await f.hass.async_block_till_done()
        self.assertIsNone(f.controller._trip)
        await f.tick(40)
        self.assertEqual(f.calls, [])

    async def test_device_setpoint_after_reconnect_cancels_departure(self):
        f = await self.pending_departure()
        await f.reconnect_without_range(8)
        f.climate(23)
        await f.hass.async_block_till_done()
        self.assertIsNone(f.controller._trip)
        await f.tick(40)
        self.assertEqual(f.calls, [])
        self.assert_lower(f, 23)

    async def test_pause_during_reconnect_cancels_departure(self):
        f = await self.pending_departure()
        await f.reconnect_without_range(8)
        for mode in ("暂停", "自动"):
            f.set_state(MODE, mode, {})
            await f.hass.async_block_till_done()
        f.climate(21.5)
        await f.hass.async_block_till_done()
        self.assertIsNone(f.controller._trip)
        await f.tick(40)
        self.assertEqual(f.calls, [])

    async def reconnect_with_request_in_flight(self):
        f = await self.pending_departure()
        f.acknowledge = False
        await f.tick(40)
        f.check_command(0, 24)
        left = f.controller._trip.left
        await f.reconnect_without_range(41)
        await f.tick(43)  # A retry would now be due if the setback had been read back.
        trip = f.controller._trip
        self.assertIsNotNone(trip)
        self.assertEqual(trip.left, left)
        self.assertEqual(trip.attempts, 1)
        self.assertFalse(trip.acknowledged)
        self.assertEqual(len(f.calls), 1)
        f.at(44)
        return f

    async def test_inflight_reconnect_device_readback_acknowledges_once(self):
        f = await self.reconnect_with_request_in_flight()
        f.climate(24)
        await f.hass.async_block_till_done()
        self.assertIsNotNone(f.controller._trip)
        self.assertTrue(f.controller._trip.acknowledged)
        await f.tick(100)
        self.assertIsNone(f.controller._trip)
        f.check_command(0, 24)

    async def test_inflight_reconnect_user_target_takes_precedence_over_ack(self):
        f = await self.reconnect_with_request_in_flight()
        attrs = dict(f.hass.states.get(CLIMATE).attributes, target_temp_low=24, target_temp_high=HIGH)
        f.set_state(CLIMATE, "heat", attrs, context=Context(user_id="0" * 32))
        await f.hass.async_block_till_done()
        self.assertIsNone(f.controller._trip)
        result = f.controller.extra_state_attributes["最近一次加热结果"]
        self.assertIsNone(result["温控器确认时间"])
        await f.tick(100)
        f.check_command(0, 24)

    async def test_partial_manual_return_then_reconnect_cancels_pending_trip(self):
        f = await self.pending_departure()
        async with f.controller._lock:
            f.at(8)
            f.range_report(low=24, context=Context(user_id="0" * 32))
            f.at(8.01)
            f.set_state(CLIMATE, "unavailable", {})
            f.at(8.02)
            f.climate(21.5)
        await f.hass.async_block_till_done()
        await f.tick(40)
        self.assertEqual(f.calls, [])
        self.assertIsNone(f.controller._trip)

    async def test_window_timer_before_pause_resume_and_range_recovery(self):
        f = await self.pending_departure()
        await f.reconnect_without_range(38)
        self.assertIsNotNone(f.controller._trip)
        f.at(40)

        def pause_resume_and_recover():
            f.set_state(MODE, "暂停", {})
            f.set_state(MODE, "自动", {})
            f.climate(21.5)

        await timer_before_callbacks(f, pause_resume_and_recover)
        await f.tick(42)
        self.assertEqual(f.calls, [])
        self.assertIsNone(f.controller._trip)

    async def test_partial_user_setback_waits_for_press_after_passive_reconnect(self):
        f = await self.start(original=24)
        await f.eta_at(100)
        await f.reconnect_without_range(2)
        f.range_report(low=21.5)
        f.range_report(low=21.5, high=30)
        await f.hass.async_block_till_done()
        await f.tick(40)
        self.assertIsNone(f.controller._trip)
        self.assertEqual(f.calls, [])

        await f.eta_at(160)
        f.range_report(low=24, high=30)
        await f.hass.async_block_till_done()
        f.at(41)
        f.range_report(low=21.5, context=Context(user_id="0" * 32))
        f.at(42)
        f.range_report(low=21.5, high=30)
        await f.hass.async_block_till_done()
        self.assertIsNone(f.controller._trip)
        f.at(43)
        await f.press_departure()
        self.assertIsNotNone(f.controller._trip)
        self.assertEqual(f.controller._trip.left, f.now.timestamp())
        await f.tick(100 - 1 / 60)
        self.assertEqual(f.calls, [])
        await f.tick(100)
        self.assertTrue(f.controller._trip.acknowledged)
        await f.tick(160)
        self.assertIsNone(f.controller._trip)
        self.assertEqual(f.calls, [("set_temperature", {
            "entity_id": CLIMATE, "target_temp_low": 24, "target_temp_high": 30})])
        saved = await f.controller._store.async_load()
        scheduled = [row for row in saved["completed"] if row["source"] == "scheduled"]
        self.assertEqual([row["interrupted"] for row in scheduled], [False])

    async def test_inflight_partial_user_upper_limit_prevents_retry(self):
        f = await self.pending_departure()
        f.acknowledge = False
        await f.tick(40)
        f.check_command(0, 24)
        self.assertFalse(f.controller._trip.acknowledged)
        f.at(41)
        f.range_report(high=28, context=Context(user_id="0" * 32))
        f.at(42)
        f.range_report(low=21.5, high=28)
        await f.hass.async_block_till_done()
        await f.tick(44)
        self.assertEqual(len(f.calls), 1, "Preheat retried after the user changed the upper limit")
        self.assertIsNone(f.controller._trip)

    async def test_arrival_timer_before_gap_callbacks_excludes_learning(self):
        f = await self.pending_departure()
        await f.room(40, 22.5)
        f.check_command(0, 24)
        self.assertTrue(f.controller._trip.acknowledged)
        await f.room(99, 23)
        self.assertTrue(f.controller._trip.learn)
        gap_at = f.start + timedelta(seconds=100 * 60 - 1)
        f.at(100)

        def gap_and_recover():
            f.set_state(CLIMATE, "unavailable", {}, stamp=gap_at)
            f.climate(24)

        await timer_before_callbacks(f, gap_and_recover)
        self.assertIsNone(f.controller._trip)
        f.check_command(0, 24)
        saved = await f.controller._store.async_load()
        self.assertEqual(saved["samples"], 0)
        scheduled = [row for row in saved["completed"] if row["source"] == "scheduled"]
        self.assertEqual([row["interrupted"] for row in scheduled], [False])
        self.assertTrue(scheduled[0]["conditions"].get("control_gap"))

    async def test_manual_raise_hours_after_failed_boost_is_retained(self):
        f = await self.start()
        f.acknowledge = False
        target = await f.boost()
        for minute in range(18, 199, 5):
            await f.room(minute, 20)
        self.assert_lower(f, 23)
        # At most one pair of requests per 30-minute fault delay, never a changed target.
        self.assertLessEqual(len(f.calls), 2 * 7)
        self.assertEqual(len({str(call) for call in f.calls}), 1)
        count = len(f.calls)
        f.acknowledge = True
        f.at(199)
        attrs = dict(f.hass.states.get(CLIMATE).attributes, target_temp_low=target)
        f.set_state(CLIMATE, "heat", attrs, context=Context(user_id="0" * 32))
        await f.hass.async_block_till_done()
        for minute in (200, 205, 210, 215):
            await f.room(minute, 21)
        self.assertEqual(f.calls[count:], [], "Controller overwrote the user's explicit raise")
        self.assert_lower(f, target)

    async def test_failed_boost_leaves_return_schedule_able_to_heat(self):
        f = await self.start(original=21.5)
        await f.eta_at(110)
        f.at(0.5)
        await f.press_departure()
        f.acknowledge = False
        await f.boost(room=19.5)
        await f.tick(18)
        self.assert_lower(f, 21.5)
        # The device is accepting writes again before preheat is due at minute 35.
        f.acknowledge = True
        f.at(19)
        f.climate(21.5, wall=23)
        await f.hass.async_block_till_done()
        for minute in range(20, 111, 5):
            await f.room(minute, 19.5)
        self.assert_lower(f, 24)
        self.assertIn(24, [data["target_temp_low"] for _, data in f.calls],
                      "The original return plan finished at setback without sending 24°C")

    async def test_handoff_preserves_trip_while_setback_restore_is_in_flight(self):
        f = await self.start(original=21.5)
        await f.eta_at(107)
        f.at(0.5)
        await f.press_departure()
        await f.boost(room=19.5)
        f.acknowledge = False
        await f.recover(21.5)  # Restore sent at 31, before preheat becomes due at 32.
        await f.tick(32)
        f.acknowledge = True
        f.at(32.5)
        f.climate(21.5)  # The device acknowledges the command that was actually sent.
        await f.hass.async_block_till_done()
        for minute in range(37, 108, 5):
            await f.room(minute, 22.5)
        self.assert_lower(f, 24)
        completed = (await f.controller._store.async_load())["completed"]
        scheduled = [row for row in completed if row["source"] == "scheduled"]
        self.assertEqual([row["interrupted"] for row in scheduled], [False],
                         "The setback ACK cancelled or replaced the original return plan")

    async def test_pause_and_resume_during_store_save_cancel_normal_preheat(self):
        f = await self.start(original=21.5)
        await f.eta_at(130)
        await f.room(1, 22.5)
        await f.press_departure()
        await f.room(65, 22.5)
        self.assertEqual(f.calls, [])
        save = f.controller._save
        interleaved = False

        async def save_with_mode_change():
            nonlocal interleaved
            if not interleaved:
                interleaved = True
                attrs = dict(f.hass.states.get(MODE).attributes)
                f.set_state(MODE, "暂停", attrs)
                f.set_state(MODE, "自动", attrs)
            await save()

        with patch.object(f.controller, "_save", save_with_mode_change):
            await f.tick(70)
        self.assertTrue(interleaved, "The fixture missed the scheduled write's persistence window")
        await f.tick(130)
        self.assertEqual(f.calls, [], "A cancelled trip sent a normal preheat command")
        self.assert_lower(f, 21.5)

    async def test_queued_warm_reversal_breaks_cold_window_before_timer_write(self):
        f = await self.start()
        for minute in (1, 6, 11):
            await f.room(minute, 20)
        f.at(16)

        def warm_then_cold():
            f.set_state(ROOM, 21, {"unit_of_measurement": "°C"})
            f.at(16.01)
            f.set_state(ROOM, 20, {"unit_of_measurement": "°C"})

        await timer_before_callbacks(f, warm_then_cold)
        for minute in (17, 22, 27, 31):
            await f.room(minute, 20)
        self.assertEqual(f.calls, [], "A timer dispatched a boost across the warm report")
        await f.room(32, 20)
        f.check_command(0)

    async def test_timer_first_late_restore_does_not_create_a_departure(self):
        f = await self.start(original=21.5)  # Pre-existing setback, nobody departed.
        await f.eta_at(150)
        await f.boost()
        f.acknowledge = False
        await f.recover(21.5)
        await f.tick(33)  # Last possible restore retry.
        before = len(f.calls)
        f.at(40)
        f.acknowledge = True
        await timer_before_callbacks(f, lambda: f.climate(21.5))
        await f.eta_at(65)  # A falsely armed departure would immediately request 24°C.
        for minute in (45, 50, 55, 60, 65):
            await f.room(minute, 22.5)
        self.assertEqual(f.calls[before:], [], "The controller scheduled heat for its own restore")
        self.assert_lower(f, 21.5)

    async def test_queued_preheat_ack_before_unavailable_persists_without_retry(self):
        f = await self.pending_departure()
        f.acknowledge = False
        await f.tick(40)
        f.check_command(0, 24)
        self.assertFalse(f.controller._trip.acknowledged)
        requested = f.now
        async with f.controller._lock:
            f.at(40 + 10 / 60)
            readback_at = f.now.timestamp()
            f.climate(24)
            f.at(40 + 11 / 60)
            f.set_state(CLIMATE, "unavailable", {})
        await f.hass.async_block_till_done()
        saved = await f.controller._store.async_load()
        self.assertTrue(saved["trip"]["acknowledged"])
        self.assertEqual(saved["trip"]["requested"], requested.timestamp())
        self.assertEqual(saved["observations"]["scheduled"]["readback_at"], readback_at)

        f.at(40 + 131 / 60)
        f.climate(21.5)
        await f.hass.async_block_till_done()
        await f.tick(43)
        self.assert_lower(f, 21.5)
        f.check_command(0, 24)

    async def test_acknowledged_eta_round_trip_excludes_original_band_learning(self):
        f = await self.pending_departure()
        await f.room(40, 22.5)
        f.check_command(0, 24)
        before = await f.controller._store.async_load()
        self.assertTrue(before["trip"]["acknowledged"])
        self.assertTrue(before["trip"]["learn"])
        band = before["trip_learning"]["band"]
        self.assertEqual(band, "60")
        original_correction = before["bands"][band]

        async with f.controller._lock:
            for minute, arrival in ((41, 105), (42, 100)):
                f.at(minute)
                eta = f.start + timedelta(minutes=arrival)
                f.set_state(ETA, eta.isoformat(), {"timestamp": eta.timestamp()})
        await f.hass.async_block_till_done()
        await f.room(100, 23.2)
        saved = await f.controller._store.async_load()
        scheduled = [row for row in saved["completed"] if row["source"] == "scheduled"]
        self.assertEqual([row["scheduled_room"] for row in scheduled], [23.2])
        self.assertEqual(saved["samples"], before["samples"])
        self.assertEqual(saved["bands"][band], original_correction)
        self.assertTrue(scheduled[0]["conditions"].get("rescheduled"))
        f.check_command(0, 24)


def main():
    if sys.argv[1:2] == ["--child"]:
        unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("tests", nargs="*", help="Optional method or ControlRaceTests.method")
    args = parser.parse_args()
    methods = unittest.defaultTestLoader.getTestCaseNames(ControlRaceTests)
    selected = [name.removeprefix("ControlRaceTests.") for name in args.tests] or methods
    for name in selected:
        if name not in methods:
            parser.error(f"unknown test {name!r}")
    failed = []
    for name in selected:
        command = [sys.executable, "-B", str(Path(__file__).resolve()), "--child",
                   f"ControlRaceTests.{name}"]
        if args.verbose:
            command.append("-v")
        try:
            result = subprocess.run(command, timeout=120)
        except subprocess.TimeoutExpired:
            print(f"Timed out: {name}", file=sys.stderr, flush=True)
            failed.append(name)
        else:
            if result.returncode:
                failed.append(name)
    print(f"{len(selected) - len(failed)}/{len(selected)} race cases passed", flush=True)
    if failed:
        sys.exit("Failed: " + ", ".join(failed))


if __name__ == "__main__":
    main()
