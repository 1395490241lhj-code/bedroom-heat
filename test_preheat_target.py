"""Return preheat above 24°C when the wall is too warm for 24°C to start heating.

Run locally with python3 -B -m unittest -v test_preheat_target.
"""
import unittest
from unittest.mock import patch

from custom_components.bedroom_heat import policy
from test_record_paths import REAL_PREHEAT_TARGET, ScheduledTrip, sensor


def writes(f):
    return [call.args[2]["target_temp_low"] for call in f.calls.await_args_list
            if call.args[:2] == ("climate", "set_temperature")]


class PreheatTargetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        real = patch.object(sensor, "preheat_target", REAL_PREHEAT_TARGET)
        real.start()
        self.addCleanup(real.stop)

    def trip(self, wall, **saved):
        f = ScheduledTrip(**saved)
        f.shown = []
        f.controller._show = lambda message, *rest: f.shown.append(message)
        f.thermostat = lambda low: f.state(sensor.CLIMATE, "heat", target_temp_low=low, target_temp_high=30,
                                           current_temperature=wall, fan_mode="auto")
        f.thermostat(21.5)
        return f

    def test_target_is_the_lowest_setpoint_that_heats(self):
        for room, wall, high, expected in (
                (21.5, 23.0, 30, 24.0), (21.5, 23.1, 30, 24.5), (21.5, 23.5, 30, 24.5), (21.5, 23.6, 30, 25.0),
                (21.5, 24.3, 30, 25.5), (21.5, 25.0, 30, 25.5),  # Capped at the night maximum.
                (21.5, 24.3, 25.0, 25.0),  # Never above the thermostat's upper bound.
                (23.0, 24.3, 30, 24.0), (22.9, 24.3, 30, 25.5), (None, 24.3, 30, 24.0),  # A warm or unknown bedroom gets the usual 24.
                (21.5, 24.3, 25.2, 25.0),  # On the 0.5 grid.
                (21.5, None, 30, 24.0), (21.5, 50, 30, 24.0), (21.5, float("nan"), 30, 24.0), (21.5, 24.3, None, 24.0)):
            with self.subTest(room=room, wall=wall, high=high):
                self.assertEqual(policy.preheat_target(room, wall, high), expected)

    async def test_warm_wall_raises_the_preheat_and_the_trip_follows_that_setpoint(self):
        f = self.trip(23.6)
        await f.tick(0, room=21.5)
        self.assertEqual(writes(f), [25.0])
        self.assertEqual((f.controller._trip.target, f.saved["trip_target"], f.saved["preheat_raised"]),
                         (25.0, 25.0, {"low": 25.0, "at": f.start}))
        # A reverted release loads "trip" and "trip_learning" into its own Trip, which has no target.
        self.assertNotIn("target", f.saved["trip"] | f.saved["trip_learning"])
        await f.tick(130, room=21.6, target=25.0)
        self.assertTrue(f.controller._trip.acknowledged)
        self.assertEqual(f.shown[-1], "预热中 · 已确认设定 25°C")
        for seconds in range(300, f.eta - f.start + 1, 300):
            await f.tick(seconds, room=22.4)
        self.assertIsNone(f.controller._trip)
        self.assertEqual(f.shown[-1], "本次预热结束 · 恒温器维持 25°C")
        self.assertEqual(writes(f), [25.0])
        self.assertEqual(f.controller._preheat_raised["low"], 25.0)  # 24 is put back later.

    async def test_configured_preheat_cap_bounds_first_write_and_retry(self):
        f = self.trip(24.4)
        f.controller._preheat_cap = 24.5
        await f.tick(0, room=21.5)
        await f.tick(130, room=21.5)
        self.assertEqual(writes(f), [24.5, 24.5])
        self.assertEqual(f.saved["trip_target"], 24.5)

    async def test_retry_sends_the_setpoint_chosen_first_and_a_restart_keeps_it(self):
        f = self.trip(23.6)
        await f.tick(0, room=21.5)
        f.state(sensor.CLIMATE, "heat", target_temp_low=21.5, target_temp_high=30, current_temperature=24.4,
                fan_mode="auto")
        await f.tick(130, room=21.5)
        self.assertEqual(writes(f), [25.0, 25.0])
        self.assertEqual(f.saved["trip_target"], 25.0)

    async def test_another_setpoint_during_a_raised_preheat_is_the_owners(self):
        f = self.trip(23.6)
        await f.tick(0, room=21.5)
        await f.tick(130, room=21.6, target=25.0)
        await f.tick(300, room=21.8, target=24.0)  # 24 is not this trip's setpoint.
        self.assertIsNone(f.controller._trip)
        self.assertEqual(f.shown[-1], "已让出控制")
        self.assertEqual(writes(f), [25.0])
        self.assertIsNone(f.controller._preheat_raised)  # A later 25.0 would be the owner's.

    async def test_cool_wall_or_warm_bedroom_keeps_24(self):
        for wall, room in ((23.0, 21.5), (24.3, 23.1)):
            with self.subTest(wall=wall, room=room):
                f = self.trip(wall)
                f.eta = f.start + 60
                await f.tick(0, room=room)
                self.assertEqual(writes(f), [24.0])
                self.assertEqual(f.controller._trip.target, 24.0)
                self.assertNotIn("preheat_raised", f.saved)

    def test_trip_stored_by_an_earlier_release_uses_24(self):
        self.assertEqual(sensor.Trip(left=1.0, requested=2.0).target, 24.0)


if __name__ == "__main__":
    unittest.main()
