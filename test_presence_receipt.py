"""Offline receipt, ETA, and legacy trip regressions. Run python3 -B test_presence_receipt.py -v."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_boost_reconnect import BoostControllerFixture
from test_record_paths import ScheduledTrip, sensor


def utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc)


class PresenceReceiptTests(BoostControllerFixture):
    def start(self, f=None):
        self.attach(f if f is not None else ScheduledTrip())
        self.f.state(sensor.ARRIVAL, "unknown")
        self.f.state(sensor.ROOM, "21.3", unit_of_measurement="°C")
        self.f.eta = self.f.now + 4 * 3600

    def publish_arrival(self, stamp=None, **attrs):
        pressed = self.f.now + 1 if stamp is None else stamp
        self.publish(sensor.ARRIVAL, utc(pressed).isoformat(), **attrs)
        return pressed

    async def check_snapshot(self, delay):
        self.start()
        room_at = self.f.now
        async with self.control._lock:
            pressed = self.publish_arrival()
            # Let the scheduled tick actually wait on the controller lock.
            await asyncio.sleep(0)
            self.f.now += delay
            self.f.state(sensor.ROOM, "23.8", unit_of_measurement="°C")
            self.control._room_event(SimpleNamespace(data={"new_state": self.f.states[sensor.ROOM]}))
            await asyncio.sleep(0)
        await self.drain()
        presence = self.f.saved.get("presence", {})
        self.assertEqual(presence.get("state"), "home", "Press was fresh at callback receipt")
        self.assertEqual(len(presence["arrivals"]), 1)
        record = presence["arrivals"][0]
        self.assertEqual((record["at"], record["room"], record["room_at"]), (pressed, 21.3, room_at))
        self.assert_commands([])

    async def test_valid_receipt_survives_45_seconds_behind_lock(self):
        await self.check_snapshot(45)

    async def test_new_room_report_before_drain_does_not_replace_receipt_snapshot(self):
        # A short wait isolates room capture from button expiry.
        await self.check_snapshot(2)

    async def test_stale_at_receipt_restored_and_replayed_buttons_stay_rejected(self):
        self.start()
        await self.press_departure()
        left = self.f.now
        self.f.now += 60
        async with self.control._lock:
            self.publish_arrival(self.f.now - 31)  # Newer than departure but already stale.
            self.publish_arrival(restored=True)
        await self.drain()
        self.assertEqual(self.f.saved["presence"]["state"], "away")
        self.assertEqual(self.f.saved["presence"]["last_signal"], left)
        self.assertEqual(self.f.saved["presence"]["arrivals"], [])
        accepted = self.publish_arrival()
        await self.drain()
        self.readback(24)
        await self.drain()
        await self.press_departure()
        latest = self.f.now
        self.publish(sensor.ARRIVAL, "unknown")  # Reload followed by the previously accepted value.
        self.publish_arrival(accepted)
        await self.drain()
        presence = self.f.saved["presence"]
        self.assertEqual((presence["state"], presence["last_signal"]), ("away", latest))
        self.assertEqual([record["at"] for record in presence["arrivals"]], [accepted])
        self.assert_commands([24, 21.5])

    async def test_actual_alone_requests_heat_and_all_eta_fields_remain_planned(self):
        self.start()
        # Enable the real status renderer that the offline fixture normally suppresses.
        published = {}
        del self.control._show
        def publish_status():
            published.clear()
            published.update(self.control._attr_extra_state_attributes)
        self.control.async_write_ha_state = publish_status
        dt = SimpleNamespace(utc_from_timestamp=utc, as_local=lambda value: value)
        with patch.object(sensor, "dt_util", dt):
            await self.press_departure()  # Already at setback, with ETA four hours away.
            self.assert_commands([])
            self.assertEqual(datetime.fromisoformat(published["预计到家"]).timestamp(), self.f.eta)
            published.clear()
            actual = self.publish_arrival()
            await self.drain()
            self.assert_commands([24])
            trip = self.f.saved["trip"]
            self.assertEqual(trip["requested"], actual)
            record = self.f.saved["presence"]["arrivals"][-1]
            self.assertEqual(record["at"], actual)
            planned = self.f.eta
            visible = published.get("预计到家")
            self.assertEqual(
                {"trip": trip["due"], "observation": self.f.saved["observations"]["scheduled"]["eta"],
                 "arrival_record": record["expected"],
                 "visible": datetime.fromisoformat(visible).timestamp() if visible else None},
                dict.fromkeys(("trip", "observation", "arrival_record", "visible"), planned),
            )

    async def test_first_home_from_restored_pre_1_4_trip_keeps_original_departure(self):
        # Supply the base entity lifecycle hook omitted by the local HA stubs.
        class Entity:
            async def async_added_to_hass(self):
                pass

        class LocalStatus(sensor.HeatingStatus, Entity):
            pass

        left = 1_800_000_000 - 3600
        old_store = {"trip": {"left": left}, "last_departure_press": left, "samples": 3}
        with patch.object(sensor, "HeatingStatus", LocalStatus):
            self.start(ScheduledTrip(start=left + 3600, saved=old_store))
        store = self.control._store
        store.async_load = AsyncMock(return_value=old_store)
        self.control.hass.config = SimpleNamespace(path=lambda *parts: ":memory:")
        running = object()
        self.control.hass.state = running
        self.control.async_on_remove = Mock()
        with patch.multiple(sensor, Store=Mock(return_value=store), CoreState=SimpleNamespace(running=running),
                            async_track_state_change_event=Mock(), async_track_state_report_event=Mock(),
                            async_track_time_interval=Mock()):
            await self.control.async_added_to_hass()
        # The patched Store serves both the trip file and the night-advice file.
        self.assertEqual(store.async_load.await_count, 2)
        self.assertEqual(self.control._trip.left, left)
        self.assert_commands([])
        actual = self.publish_arrival()
        await self.drain()
        row = self.f.saved["presence"]["arrivals"][-1]
        self.assertEqual((row["left"], row["at"], row["expected"]), (left, actual, self.f.eta))
        self.assert_commands([24])

    async def test_unacknowledged_boost_does_not_consume_actual_return(self):
        self.start()
        await self.press_departure()
        left = self.f.now
        self.readback(21.5)  # Same range with a 24°C wall, so the cold boost requests 25°C.
        await self.drain()
        for minute in (1, 6, 11, 16):
            await self.report_room(left + minute * 60, 19.5)
        boost = self.f.saved["boost"]
        self.assertEqual((boost["phase"], boost["target"]), ("starting", 25))
        self.assert_commands([25])
        actual = self.publish_arrival()
        await self.drain()
        for seconds in (121, 241, 361, 481):
            self.f.now = actual + seconds - 1
            self.readback(21.5)  # Complete, continuing setback after the boost failed to land.
            await self.drain()
            if any(c.args[2]["target_temp_low"] == 24 for c in self.f.calls.await_args_list[1:]):
                break
        self.assert_commands([25, 24])
        self.readback(24)
        await self.drain()
        self.assertIsNone(self.f.saved["trip"])
        self.assertEqual(self.f.saved["samples"], 0)


if __name__ == "__main__":
    unittest.main()
