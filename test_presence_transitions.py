"""Offline controller checks for a second departure while a prior command is in flight."""
import unittest

import test_presence_control as fixture
from test_record_paths import ScheduledTrip, sensor


class TransitionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.case = fixture.PresenceControlTests()
        self.case.start()
        self.f = self.case.f
        self.c = self.case.control

    async def leave(self):
        await self.case.signal(fixture.DEPARTURE)
        return self.f.now

    async def home(self):
        await self.case.signal(fixture.ARRIVAL)

    async def echo(self, low):
        self.case.readback(low)
        await self.case.drain()

    async def pending_return(self):
        await self.leave()
        await self.echo(21.5)
        await self.home()
        self.case.assert_commands([21.5, 24])

    async def test_second_departure_awaits_old_24_and_issues_exactly_one_setback(self):
        await self.pending_return()
        left = await self.leave()
        await self.leave()  # A same-state duplicate while waiting.
        self.case.assert_commands([21.5, 24])
        await self.echo(24)
        await self.echo(24)
        await self.echo(21.5)
        self.case.assert_commands([21.5, 24, 21.5])
        self.assertEqual(self.f.saved["trip"]["left"], left)
        self.assertEqual(self.f.saved["trip"]["attempts"], 0)
        self.assertIsNone(self.f.saved["departure_setback"])
        self.assertEqual(len(self.f.saved["completed"]), 1)

    async def test_queued_24_after_second_departure_is_processed_in_order(self):
        await self.pending_return()
        async with self.c._lock:
            self.case.publish_signal(fixture.DEPARTURE)
            left = self.f.now
            self.case.readback(24)
        await self.case.drain()
        self.case.assert_commands([21.5, 24, 21.5])
        self.assertEqual(self.c._trip.left, left)

    async def test_home_again_before_old_24_ack_uses_the_confirmed_home_value(self):
        await self.pending_return()
        await self.leave()
        await self.home()
        await self.echo(24)
        self.case.assert_commands([21.5, 24])
        self.assertIsNone(self.c._trip)
        self.assertIsNone(self.c._setback)

    async def test_manual_fan_high_mode_and_expired_echo_stop_transfer(self):
        for cause in ("fan", "high", "manual", "off", "pause", "late"):
            with self.subTest(cause=cause):
                self.setUp()
                await self.pending_return()
                await self.leave()
                if cause == "late":
                    self.f.now += 121
                if cause == "pause":
                    self.case.publish(sensor.MODE, "暂停")
                self.case.publish(sensor.CLIMATE, "off" if cause == "off" else "heat",
                                  target_temp_low=24, target_temp_high=29 if cause == "high" else 30,
                                  fan_mode="high" if cause == "fan" else "auto",
                                  user="operator" if cause == "manual" else None)
                await self.case.drain()
                self.case.assert_commands([21.5, 24])
                self.assertIsNone(self.c._trip)

    async def test_second_departure_inherits_original_setback_ack_without_resending(self):
        await self.leave()
        await self.home()
        self.f.now += 20
        left = await self.leave()
        await self.echo(21.5)
        self.case.assert_commands([21.5])
        self.assertEqual(self.f.saved["trip"]["left"], left)
        self.assertIsNone(self.f.saved["departure_setback"])

    async def test_second_departure_does_not_extend_prior_setback_ack_deadline(self):
        first = await self.leave()
        # Old persisted setback records have no separate dispatch timestamp.
        self.c._setback.pop("sent_at", None)
        await self.home()
        self.f.now = first + 110
        await self.leave()
        self.f.now = first + 120
        await self.echo(21.5)  # ACK at +121.
        self.case.assert_commands([21.5])
        self.assertIsNone(self.c._trip)

    async def test_deferred_setback_uses_dispatch_time_and_retains_departure_time(self):
        self.case.readback(24, partial=True)
        await self.case.drain()
        left = await self.leave()
        self.f.now = left + 180
        await self.echo(24)
        self.f.now += 119
        await self.echo(21.5)  # ACK exactly 120 s after dispatch.
        self.assertIsNotNone(self.c._trip)
        self.assertEqual(self.c._trip.left, left)
        await self.home()
        self.case.assert_commands([21.5, 24])

    async def test_pending_return_transfer_survives_store_roundtrip(self):
        await self.pending_return()
        left = await self.leave()
        saved = self.f.saved
        restored = ScheduledTrip(start=self.f.now + 3, saved=saved)
        restored.calls = restored.controller.hass.services.async_call = self.f.calls
        restored.eta = self.f.eta
        self.case.attach(restored)
        self.c = restored.controller
        self.c._trip = sensor.Trip(**(saved["trip"] | saved["trip_learning"]))
        self.c._presence = sensor.HouseholdPresence(saved["presence"])
        self.c._setback = saved["departure_setback"]
        await self.echo(24)
        await self.echo(21.5)
        self.case.assert_commands([21.5, 24, 21.5])
        self.assertEqual(self.c._trip.left, left)

    async def test_slow_store_before_dispatch_does_not_consume_ack_time(self):
        self.f.during_save = lambda: setattr(self.f, "now", self.f.now + 50)
        await self.leave()
        self.f.now += 119
        await self.echo(21.5)
        self.assertIsNotNone(self.c._trip)
        self.assertIsNone(self.c._setback)

    async def test_restart_with_old_matching_target_cannot_dispatch_setback(self):
        await self.pending_return()
        await self.leave()
        self.f.thermostat(24)  # Cached matching state, without a processed event.
        self.f.now += 3 * 3600
        await self.c._tick(None)
        self.case.assert_commands([21.5, 24])
        self.assertIsNone(self.c._trip)

    async def test_arrival_after_expired_departure_returns_the_boost_to_comfort(self):
        await self.leave()
        await self.echo(21.5)
        self.c._due = lambda left: None
        deadline = self.c._trip.left + sensor.MAX_TRIP_SECONDS
        for seconds in (960, 600, 60):
            self.f.now = deadline - seconds
            self.f.thermostat(21.5)
            await self.case.report_room(self.f.now, 19.5)
        await self.echo(self.c._cold.run.target)
        self.assertEqual(self.c._cold.run.phase, "active")
        self.f.now = deadline
        await self.home()  # First event beyond 36 h, before the expiry tick.
        self.assertEqual(self.c._presence.state, "home")
        self.assertIsNone(self.c._trip)
        # The controller set 21.5°C itself, so an occupied home is not returned to it.
        self.assertEqual(self.c._cold.run.restore_to, 24)
        self.assertIsNone(self.c._away_hold)


if __name__ == "__main__":
    unittest.main()
