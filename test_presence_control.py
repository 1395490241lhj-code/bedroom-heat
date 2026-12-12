"""Direct controller regressions for ordered, locally received Apple presence signals."""
import unittest
from datetime import datetime, timezone

from test_boost_reconnect import BoostControllerFixture
from test_record_paths import ScheduledTrip, sensor

ARRIVAL = "input_button.bedroom_heat_arrival"
DEPARTURE = "input_button.bedroom_heat_departure"


class PresenceControlTests(BoostControllerFixture):
    def start(self, low=24):
        self.attach(ScheduledTrip())
        self.f.state(ARRIVAL, "unknown")
        self.f.thermostat(low)
        self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")
        self.f.eta = self.f.now + 4 * 3600

    def publish_signal(self, entity, stamp=None, **attrs):
        at = self.f.now + 1 if stamp is None else stamp
        self.publish(entity, datetime.fromtimestamp(at, timezone.utc).isoformat(), **attrs)

    async def signal(self, entity, **kw):
        self.publish_signal(entity, **kw)
        await self.drain()

    async def test_home_from_unknown_only_records_room_does_not_undo_manual_setpoint(self):
        self.start(21.5)
        await self.signal(ARRIVAL)
        p = self.f.saved["presence"]
        self.assertEqual(p["state"], "home")
        self.assertEqual(p["arrivals"][-1]["room"], 20.8)
        self.assertEqual(p["arrivals"][-1]["at"], self.f.now)
        self.assertIsNone(self.control._trip)
        self.assert_commands([])

    async def test_early_arrival_advances_only_owned_trip_and_never_counts_as_eta_learning(self):
        self.start()
        await self.signal(DEPARTURE)
        self.readback(21.5)
        await self.drain()
        await self.signal(ARRIVAL)
        self.assert_commands([21.5, 24])
        self.readback(24)
        await self.drain()
        self.assertIsNone(self.control._trip)
        self.assertEqual(self.f.saved["presence"]["state"], "home")
        self.assertEqual(self.f.saved["samples"], 0)
        self.assertIsNone(self.f.saved["completed"][-1]["scheduled_room"])
        first = self.f.saved["presence"]["arrivals"].copy()
        await self.signal(ARRIVAL)
        self.assertEqual(self.f.saved["presence"]["arrivals"], first)
        self.assert_commands([21.5, 24])

    async def test_pause_off_and_stale_reading_record_only(self):
        self.start()
        self.f.now += 901
        self.f.state(sensor.MODE, "暂停")
        self.f.state(sensor.CLIMATE, "off")
        self.control._cold.blocked = True
        await self.signal(DEPARTURE)
        self.assertEqual(self.f.saved["presence"]["state"], "away")
        await self.signal(ARRIVAL)
        self.assertEqual(self.f.saved["presence"]["state"], "home")
        self.assertIsNone(self.f.saved["presence"]["arrivals"][-1]["room"])
        self.assertTrue(self.f.saved["cold_blocked"])
        self.assert_commands([])

    async def test_restored_duplicate_or_out_of_order_signal_preserves_newer_occupancy(self):
        self.start()
        await self.signal(ARRIVAL)
        await self.signal(DEPARTURE, stamp=self.f.now-3)
        await self.signal(DEPARTURE, restored=True)
        await self.signal(DEPARTURE, stamp=self.f.now-60)
        self.assertEqual(self.f.saved["presence"]["state"], "home")
        self.assert_commands([])

    async def test_arrival_while_setback_unacknowledged_waits_for_confirmed_owned_value(self):
        self.start()
        await self.signal(DEPARTURE)
        await self.signal(ARRIVAL)
        self.assert_commands([21.5])
        self.readback(21.5)
        await self.drain()
        self.assert_commands([21.5, 24])

    async def test_arrival_while_disconnected_then_readback_requires_unchanged_setback(self):
        self.start()
        await self.signal(DEPARTURE)
        self.readback(21.5)
        await self.drain()
        self.publish(sensor.CLIMATE, "unavailable")
        await self.drain()
        await self.signal(ARRIVAL)
        self.assert_commands([21.5])
        self.readback(23)
        await self.drain()
        self.assert_commands([21.5])
        self.assertIsNone(self.control._trip)
        self.assertEqual(self.f.saved["presence"]["state"], "home")

    async def test_arrival_queued_with_departure_never_sends_departure_setback(self):
        self.start()
        async with self.control._lock:
            self.publish_signal(DEPARTURE)
            self.publish_signal(ARRIVAL)
        await self.drain()
        self.assert_commands([])
        self.assertEqual(self.f.saved["presence"]["state"], "home")
        self.assertIsNone(self.control._trip)

    async def test_temporarily_missing_range_records_departure_and_can_recheck_on_recovery(self):
        self.start()
        self.f.state(sensor.CLIMATE, "heat", target_temp_low=None, target_temp_high=None,
                     current_temperature=24, fan_mode="auto")
        await self.signal(DEPARTURE)
        self.assertEqual(self.f.saved["presence"]["state"], "away")
        self.assert_commands([])
        self.readback(24)
        await self.drain()
        self.assert_commands([21.5])

    async def test_early_arrival_requires_recent_thermostat_readback(self):
        self.start()
        await self.signal(DEPARTURE)
        self.readback(21.5)
        await self.drain()
        self.f.now += 2 * 3600 + 1
        await self.signal(ARRIVAL)
        self.assert_commands([21.5])
        self.readback(21.5)
        await self.drain()
        self.assert_commands([21.5, 24])

    async def test_actual_arrival_survives_eleven_minute_readback_gap(self):
        self.start()
        await self.signal(DEPARTURE)
        self.readback(21.5)
        await self.drain()
        self.publish(sensor.CLIMATE, "unavailable")
        await self.drain()
        await self.signal(ARRIVAL)
        self.f.now += 601
        self.readback(21.5)
        await self.drain()
        self.assertIsNotNone(self.control._trip)
        self.assert_commands([21.5, 24])

    async def test_arrival_cancels_unissued_setback_during_readback_gap(self):
        self.start()
        self.f.state(sensor.CLIMATE, "unavailable")
        await self.signal(DEPARTURE)
        await self.signal(ARRIVAL)
        self.readback(24)
        await self.drain()
        self.assertIsNone(self.control._trip)
        self.assertEqual(self.f.saved["presence"]["state"], "home")
        self.assert_commands([])


if __name__ == "__main__":
    unittest.main()
