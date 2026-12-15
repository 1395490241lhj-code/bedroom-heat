"""Reproduce a stalled temporary setpoint in a two-room home."""
from datetime import datetime, timezone
from unittest.mock import patch

from test_boost_reconnect import BoostControllerFixture
from test_record_paths import REAL_PREHEAT_TARGET, ScheduledTrip, sensor

LIVING = "sensor.synthetic_living"


class BoostReviewTests(BoostControllerFixture):
    async def start(self, *, away=False):
        self.attach(ScheduledTrip())
        f, c = self.f, self.control
        self.enterContext(patch.object(sensor, "preheat_target", REAL_PREHEAT_TARGET))
        c._night_clock = lambda: datetime(2026, 12, 1, 13, tzinfo=timezone.utc)
        c._living = LIVING
        f.state(LIVING, "23", unit_of_measurement="°C")
        c._presence.state = "away" if away else "home"
        c._cold.set_presence(c._presence.state, f.now)
        f.eta = f.now + 4 * 3600
        if away:
            c._trip = sensor.Trip(left=f.now - 60)
        f.thermostat(21.5 if away else 23)
        for minute in (1, 6, 11, 16):
            await self.report_room(f.start + minute * 60, 19.4)
        self.assert_commands([24])
        self.readback(24)
        await self.drain()
        self.ack = f.now
        self.assertEqual(c._cold.run.phase, "active")

    async def reading(self, seconds, room=19.4, living=23.8, wall=24, high=30):
        f = self.f
        f.now = self.ack + seconds
        if living is not None:
            f.state(LIVING, str(living), unit_of_measurement="°C")
        attrs = f.states[sensor.CLIMATE].attributes
        f.state(sensor.CLIMATE, "heat", **attrs | {"current_temperature": wall, "target_temp_high": high})
        await self.report_room(f.now, room)

    async def through(self, seconds=1800, **kw):
        for at in range(300, seconds + 1, 300):
            await self.reading(at, **kw)

    async def test_measured_stall_raises_only_after_half_hour_and_recovers_original(self):
        await self.start()
        await self.through(1500)
        await self.reading(1799)
        self.assert_commands([24])
        await self.reading(1800)
        self.assert_commands([24, 25])
        attrs = self.control._records.attributes(self.f.now, 19.4, self.f.now)
        self.assertEqual(attrs["本次制热设定_°C"], 24)
        self.assertEqual(attrs["最近半小时复评温升_°C"], 0)
        await self.reading(1810)
        self.assert_commands([24, 25])
        self.readback(25)
        await self.drain()
        self.assertFalse(self.control._cold.blocked)
        self.assertEqual(self.control._cold.run.target, 25)
        attrs = self.control._records.attributes(self.f.now, 19.4, self.f.now - 1)
        self.assertEqual(attrs["本次制热设定_°C"], 25)
        for sec in (2100, 2400, 2700):
            await self.reading(sec, room=21.5)
        self.assert_commands([24, 25, 23])
        self.readback(23)
        await self.drain()
        self.assertIsNone(self.control._cold.run)

    async def test_progress_skips_one_window_then_rechecks_again_with_cap(self):
        await self.start()
        await self.through(room=19.6)  # Exactly 0.2 °C of progress.
        self.assert_commands([24])
        for sec in range(2100, 3601, 300):
            await self.reading(sec, room=19.6, wall=25)
        self.assert_commands([24, 25.5])

    async def test_away_review_above_its_cold_threshold_keeps_the_original_target(self):
        await self.start(away=True)
        await self.through(room=19.55)
        self.assert_commands([24])

    async def test_away_scheduled_raise_wins_without_waiting_for_recovery(self):
        await self.start(away=True)
        self.f.eta = self.ack + 75 * 60 + 180
        await self.reading(179, wall=23.5)
        self.assert_commands([24])
        await self.reading(180, wall=23.5)
        self.assert_commands([24, 24.5])
        self.assertFalse(self.control._trip.acknowledged)
        self.readback(24.5)
        await self.drain()
        self.assertTrue(self.control._trip.acknowledged)
        self.assertFalse(self.control._trip.learn)
        self.assertTrue(self.control._trip.mixed)
        self.assertEqual(self.control._cold.run.restore_to, 24.5)

    async def test_preheat_due_on_the_recovery_report_is_still_applied(self):
        await self.start(away=True)
        for sec in (60, 360):
            await self.reading(sec, room=20.6)
        self.f.eta = self.ack + 660 + 40 * 60
        await self.reading(660, room=20.6)
        self.assert_commands([24, 25])
        self.readback(25)
        await self.drain()
        self.assertTrue(self.control._trip.acknowledged)
        self.assertIsNone(self.control._cold.run)

    async def test_late_setback_echo_cannot_bypass_the_living_limit(self):
        await self.start(away=True)
        for sec in (60, 360, 660):
            await self.reading(sec, room=20.6, living=25.6)
        self.assert_commands([24, 21.5])
        self.f.eta = self.ack + 720 + 40 * 60
        await self.reading(720, room=20.6, living=25.6)
        self.readback(21.5)
        await self.drain()
        self.assert_commands([24, 21.5])
        await self.reading(780, room=20.6, living=23.8)
        self.assert_commands([24, 21.5, 25])
        self.readback(25)
        await self.drain()
        self.assertTrue(self.control._trip.acknowledged)
        self.assertIsNone(self.control._cold.run)

    async def test_recheck_living_room_after_save_and_on_retry(self):
        await self.start()
        await self.through(1500)
        original = self.f.save

        async def save(data):
            await original(data)
            if data.get("boost") and data["boost"].get("last_attempt") == self.f.now:
                self.f.state(LIVING, "25", unit_of_measurement="°C")

        self.control._store.async_save = save
        await self.reading(1800)
        self.assert_commands([24])
        self.assertFalse(self.control._cold.blocked)

    async def test_no_blind_raises_after_missing_or_hot_readings(self):
        for kw in ({"living": 25}, {"living": None}, {"wall": 26.5}, {"wall": 23}):
            with self.subTest(kw=kw):
                await self.start()
                await self.through(**kw)
                self.assert_commands([24])

    async def test_warm_living_room_blocks_even_planned_preheat_raise(self):
        await self.start(away=True)
        self.f.eta = self.ack + 75 * 60
        await self.reading(60, living=25)
        self.assert_commands([24])
        await self.reading(120, living=24.9)
        self.assert_commands([24, 25])

    async def test_inflight_raise_survives_restart_and_late_echo_without_duplicate(self):
        await self.start()
        await self.through()
        self.assert_commands([24, 25])
        f, c = self.f, self.control
        c._records = sensor.RunRecords(f.saved)
        c._cold = sensor.ColdControl(f.saved, f.now, records=c._records)
        c._cold.set_presence("home", f.now)
        await self.reading(1840)
        self.readback(25)
        await self.drain()
        self.assert_commands([24, 25])
        self.assertEqual(c._cold.run.restore_to, 23)
        self.assertEqual(c._cold.run.target, 25)

    async def test_changed_device_controls_cancel_pending_raise(self):
        await self.start()
        await self.through()
        self.assert_commands([24, 25])
        self.publish(sensor.CLIMATE, "heat", user="owner", target_temp_low=22.5, target_temp_high=30,
                     current_temperature=24, fan_mode="auto")
        await self.drain()
        await self.reading(2000)
        self.assert_commands([24, 25])
        self.assertIsNone(self.control._cold.run)
        self.assertTrue(self.control._cold.blocked)

    async def test_hot_living_room_cannot_be_bypassed_by_a_later_higher_restore(self):
        await self.start(away=True)
        self.f.eta = self.ack + 75 * 60
        for sec, room in ((60, 19.4), (180, 20.6), (480, 20.6), (780, 20.6)):
            await self.reading(sec, room=room, living=25.4)
        self.assert_commands([24])
        self.assertIsNone(self.control._cold.run)

    async def test_no_raise_after_a_gap_of_twenty_minutes(self):
        await self.start()
        await self.reading(300)
        await self.reading(1500)
        await self.reading(1800)
        self.assert_commands([24])

    async def test_hot_living_report_cancels_the_retry_after_the_first_request(self):
        await self.start()
        await self.through()
        self.assert_commands([24, 25])
        await self.reading(1921, living=25.1)
        self.assert_commands([24, 25])
        self.assertEqual(self.control._cold.run.target, 24)
        self.assertEqual(self.control._cold.run.phase, "active")

    async def test_absent_response_cannot_hold_the_controller_forever(self):
        await self.start()
        await self.through()
        await self.reading(1920)
        self.assert_commands([24, 25, 25])
        self.f.now = self.ack + 3800
        await self.report_room(self.f.now, 19.4)
        self.assertNotEqual(getattr(self.control._cold.run, "phase", None), "raising")
        self.assert_commands([24, 25, 25])

    async def test_explicit_departure_allows_cold_protection_after_previous_home_edit(self):
        self.attach(ScheduledTrip())
        f, c = self.f, self.control
        f.thermostat(23)
        self.readback(21.5)
        await self.drain()
        self.assertTrue(c._night_stop["owner"])
        f.eta = f.now + 4 * 3600
        await self.press_departure()
        for minute in (1, 6, 11, 16):
            await self.report_room(f.start + minute * 60, 19.4)
        self.assert_commands([25])
