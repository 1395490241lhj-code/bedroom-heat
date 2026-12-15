"""Cold-protection handoffs on a fanless, single-setpoint thermostat."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from test_boost_reconnect import BoostControllerFixture
from test_night_control import ARRIVAL, LIVING, ZONE, at
from test_record_paths import REAL_PREHEAT_TARGET, ScheduledTrip, sensor
from test_thermostat import SINGLE


class SingleBoostTests(BoostControllerFixture):
    def setUp(self):
        self.enterContext(patch.object(sensor, "preheat_target", REAL_PREHEAT_TARGET))

    async def start(self, *, away=False, step=1, cap=25.5, home=23):
        self.attach(ScheduledTrip(start=at(16, 5)))
        c, f = self.control, self.f
        c._thermostat_type = "single"
        c._prefs = sensor.Preferences(away=21, home=home, living_limit=23.5)
        c._preheat_cap = cap
        c._night_clock = lambda: datetime.fromtimestamp(f.now, ZONE)
        c._night_store = SimpleNamespace(async_save=AsyncMock())
        c._ai_entities = lambda preferred: []
        c._living = LIVING
        f.state(ARRIVAL, "unknown")
        f.state(LIVING, "23", unit_of_measurement="°C")
        f.eta = f.now + 4 * 3600
        c._presence.record("away" if away else "home", f.now, None, None, None)
        c._cold.set_presence(c._presence.state, f.now)
        if away:
            c._trip = sensor.Trip(left=f.now, target=c._prefs.home)
        f.state(sensor.CLIMATE, "heat", **(SINGLE | {"temperature": 21 if away else 22,
                                                     "target_temp_step": step, "current_temperature": 23}))
        for minute in (1, 6, 11, 16):
            await self.report_room(f.start + minute * 60, 19.4)
        self.assert_targets(24)
        await self.echo(24)
        self.ack = f.now

    def assert_targets(self, *targets):
        self.assertEqual([call.args for call in self.f.calls.await_args_list],
                         [("climate", "set_temperature", {"entity_id": sensor.CLIMATE, "temperature": value})
                          for value in targets])

    async def echo(self, value, *, user=None):
        attrs = self.f.states[sensor.CLIMATE].attributes
        self.publish(sensor.CLIMATE, "heat", user=user, **(attrs | {"temperature": value}))
        await self.drain()

    async def reading(self, minutes, *, room=19.4, living=23, wall=23.1):
        f = self.f
        f.now = self.ack + minutes * 60
        f.state(LIVING, str(living), unit_of_measurement="°C")
        attrs = f.states[sensor.CLIMATE].attributes
        f.state(sensor.CLIMATE, "heat", **(attrs | {"current_temperature": wall}))
        await self.report_room(f.now, room)

    async def test_stall_uses_first_reachable_target_then_restores_original(self):
        for step, target in ((1, 25), (0.25, 24.25)):
            with self.subTest(step=step):
                await self.start(step=step)
                for minute in range(5, 30, 5):
                    await self.reading(minute)
                self.assert_targets(24)
                await self.reading(30)
                self.assert_targets(24, target)
                await self.echo(target)
                for minute in (35, 40, 45):
                    await self.reading(minute, room=21.5)
                self.assert_targets(24, target, 22)
                await self.echo(22)
                self.assertIsNone(self.control._cold.run)

    async def test_preheat_uses_configured_living_limit_and_waits_for_readback(self):
        await self.start(away=True)
        self.f.eta = self.ack + 76 * 60
        await self.reading(1, living=23.5)
        self.assert_targets(24)
        trip = self.control._trip
        self.assertEqual(trip.target, 25)
        await self.reading(2, living=23.4)
        self.assert_targets(24, 25)
        self.assertFalse(trip.acknowledged)
        await self.echo(25)
        self.assertTrue(trip.acknowledged)
        self.assertTrue(trip.mixed)
        self.assertFalse(trip.learn)

    async def test_preheat_never_rounds_up_past_cap(self):
        await self.start(away=True, cap=24.5)
        self.f.eta = self.ack + 76 * 60
        await self.reading(1)
        self.assertEqual(self.control._trip.target, 24)
        self.assert_targets(24)

    async def test_step_change_cannot_requantize_a_pending_retry(self):
        await self.start(step=0.25)
        for minute in range(5, 31, 5):
            await self.reading(minute)
        self.assert_targets(24, 24.25)
        attrs = self.f.states[sensor.CLIMATE].attributes
        self.f.state(sensor.CLIMATE, "heat", **(attrs | {"target_temp_step": 1}))
        await self.reading(33)
        self.assert_targets(24, 24.25)

    async def test_owner_edit_cancels_unconfirmed_raise(self):
        await self.start()
        for minute in range(5, 31, 5):
            await self.reading(minute)
        self.assert_targets(24, 25)
        await self.echo(23, user="owner")
        await self.reading(35)
        self.assertIsNone(self.control._cold.run)
        self.assert_targets(24, 25)

    async def test_early_arrival_keeps_home_setting_above_temporary_target(self):
        await self.start(away=True, home=25)
        self.publish(ARRIVAL, datetime.fromtimestamp(self.f.now + 1, timezone.utc).isoformat())
        await self.drain()
        for minute in (1, 6, 11):
            await self.reading(minute, room=21.6, wall=23)
        self.assert_targets(24, 25)
        await self.echo(25)
        self.assertIsNone(self.control._cold.run)
        self.assertIsNone(self.control._trip)

    async def test_arrival_handoff_restores_custom_home_temperature_at_wake(self):
        await self.start(away=True)
        c, f = self.control, self.f
        for minute in range(5, 45, 5):
            await self.reading(minute, wall=23)
        await self.reading(45, wall=24)
        self.publish(ARRIVAL, datetime.fromtimestamp(f.now + 1, timezone.utc).isoformat())
        await self.drain()
        await self.report_room(f.now + 1, 19.5)
        self.assertEqual(c._presence.state, "home")
        self.assert_targets(24)
        await c._night_cycle(f.now, c._night_clock())
        self.assert_targets(24, 25)
        self.assertIsNone(c._trip)
        self.assertIsNone(c._cold.run)
        await self.echo(25)
        f.now = at(8, day=3)
        await c._night_drive(c._unit(), f.now)
        self.assert_targets(24, 25, 23)
