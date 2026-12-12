"""Celsius setpoints, thermostat capabilities and readback contracts."""
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from test_boost_reconnect import BoostControllerFixture
from test_night_control import ZONE, at
from test_record_paths import REAL_PREHEAT_TARGET, ScheduledTrip, sensor

SINGLE = {"temperature": 22, "current_temperature": 23.1, "min_temp": 7, "max_temp": 30,
          "target_temp_step": 1, "supported_features": 1}
PAIR = {"target_temp_low": 22, "target_temp_high": 29, "current_temperature": 23.1,
        "min_temp": 7, "max_temp": 30, "target_temp_step": 1, "supported_features": 2}


class DeviceTests(unittest.TestCase):
    def test_native_reporting_precision_limits_both_interfaces_without_changing_the_report(self):
        from custom_components.bedroom_heat.thermostat import command, reading, same_report

        entity = SimpleNamespace(precision=0.1, min_temp=7, max_temp=30, native_temperature_unit="°C")
        hass = SimpleNamespace(data={"climate": SimpleNamespace(get_entity=lambda key: entity)})
        for kind, attrs in (("single", SINGLE), ("range", PAIR)):
            with self.subTest(kind=kind):
                raw = SimpleNamespace(attributes=attrs | {"target_temp_step": 0.25},
                                      state="heat", entity_id="climate.fixture")
                view = reading(raw, kind, hass=hass)
                self.assertTrue(same_report(view, reading(raw, kind, hass=hass)))
                self.assertEqual(raw.attributes["target_temp_step"], 0.25)
                self.assertEqual(view.attributes["target_temp_step"], 0.5)
                high = view.attributes["target_temp_high"]
                self.assertIsNone(command(view, kind, 21.25, high))
                self.assertIsNotNone(command(view, kind, 21.5, high))
                entity.precision = 1
                self.assertIsNone(command(reading(raw, kind, hass=hass), kind, 21.5, high))
                entity.precision = 0.1
                entity.native_temperature_unit = "°F"
                self.assertIsNone(command(reading(raw, kind, hass=hass), kind, 22, high))
                entity.native_temperature_unit = "°C"

    def test_device_and_readback_grids_may_have_different_origins_or_no_intersection(self):
        from custom_components.bedroom_heat.thermostat import Grid

        for lower, step, precision, first, interval in (
                (7, 0.25, 0.1, 7, 0.5), (7, 0.1, 0.1, 7, 0.1),
                (7.25, 0.25, 0.1, 7.5, 0.5), (7.5, 0.5, 1, 8, 1),
                (7, 0.3, 0.5, 7, 1.5), (7.1, 0.3, 0.5, 8, 1.5)):
            with self.subTest(lower=lower, step=step, precision=precision):
                grid = Grid(lower, 30, step).readable(precision)
                self.assertEqual(grid, Grid(first, 30, interval))
        self.assertIsNone(Grid(7.25, 30, 0.5).readable(0.1))
        self.assertIsNone(Grid(7.5, 7.9, 0.5).readable(1))

    def test_rounded_manual_values_cannot_be_overwritten_or_applied_to_an_older_event(self):
        from custom_components.bedroom_heat.thermostat import command, reading

        for kind, attrs, prop, key in (
                ("single", SINGLE, "target_temperature", "target_temp_low"),
                ("range", PAIR, "target_temperature_low", "target_temp_low"),
                ("range", PAIR, "target_temperature_high", "target_temp_high")):
            with self.subTest(prop=prop):
                raw = SimpleNamespace(attributes=attrs | {"target_temp_step": 0.25},
                                      state="heat", entity_id="climate.fixture")
                old = SimpleNamespace(**vars(raw))
                value = 29.25 if key == "target_temp_high" else 22.25
                entity = SimpleNamespace(precision=1, min_temp=7, max_temp=30,
                                         temperature_unit="°C", **{prop: value})
                hass = SimpleNamespace(data={"climate": SimpleNamespace(get_entity=lambda _: entity)},
                                       states={"climate.fixture": raw})
                view = reading(raw, kind, hass=hass)
                self.assertEqual(view.attributes[key], value)
                self.assertIsNone(command(view, kind, 24, view.attributes.get("target_temp_high")))
                self.assertNotEqual(reading(old, kind, hass=hass).attributes[key], value)

    def test_complete_readings_choose_one_interface_and_never_change_it_on_a_dropout(self):
        from custom_components.bedroom_heat.thermostat import detect, reading

        self.assertEqual(detect(SINGLE), "single")
        self.assertEqual(detect(PAIR), "range")
        self.assertEqual(detect(PAIR | {"temperature": 23, "supported_features": 3}), "range")
        self.assertEqual(detect({"temperature": 23}), "single")
        for extra in ({"target_temp_low": 22}, {"target_temp_high": 29}, {"restored": True},
                      {"temperature": False}, {"temperature": float("nan")}, {"supported_features": 2},
                      {"temperature_unit": "°F"}, {"target_temp_step": 0}, {"max_temp": 20}):
            with self.subTest(extra=extra):
                self.assertIsNone(detect(SINGLE | extra))
        raw = SimpleNamespace(attributes=dict(SINGLE), state="heat")
        one = reading(raw, "single")
        self.assertEqual(one.attributes["target_temp_low"], 22)
        self.assertEqual(one.attributes["target_temp_high"], 30)
        self.assertEqual(raw.attributes, SINGLE)
        self.assertFalse(sensor.complete_range(reading(raw, "range").attributes))
        self.assertFalse(sensor.complete_range(reading(SimpleNamespace(attributes=PAIR), "single").attributes))

    def test_degree_grid_is_anchored_at_minimum_and_never_exceeds_a_ceiling(self):
        from custom_components.bedroom_heat.thermostat import Grid

        for step, minimum, request, up, down in ((1, 7, 24.1, 25, 24), (1, 7.5, 23.7, 24.5, 23.5),
                (0.25, 7, 24.11, 24.25, 24), (0.1, 5, 24.29, 24.3, 24.2), (0.5, 7, 24, 24, 24)):
            attrs = {"target_temp_step": step, "min_temp": minimum, "max_temp": 30}
            grid = Grid.from_attrs(attrs)
            with self.subTest(step=step, minimum=minimum):
                self.assertEqual(grid.fit(request, 22.5, 25.5, up=True), up)
                self.assertEqual(grid.fit(request, 22.5, 25.5, up=False), down)
                self.assertTrue(grid.accepts(up) and grid.accepts(down))
        grid = Grid.from_attrs(SINGLE)
        self.assertEqual(grid.fit(26, 24, 25.5, up=True), 25)
        self.assertIsNone(grid.fit(25.2, 25.1, 25.5, up=True))
        for bad in (0, -1, float("inf"), float("nan"), False, "0.5"):
            self.assertIsNone(Grid.from_attrs({"target_temp_step": bad}))

    def test_mapping_distinguishes_a_single_thermostat_from_old_dual_bound_storage(self):
        from custom_components.bedroom_heat.settings import bindings, check_store

        ids = {"thermostat": "climate.example", "bedroom_sensor": "sensor.bed", "erv_switch": None}
        self.assertEqual(bindings(ids), ids)
        new = ids | {"thermostat_type": "single"}
        self.assertEqual(bindings(new), new)
        self.assertEqual(check_store({"trip": {"left": 100}, "bindings": ids, "controller_id": "a"}, new, "a"),
                         "busy")


class DeviceWriteTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, kind="single", attrs=SINGLE):
        f = ScheduledTrip()
        f.state(sensor.CLIMATE, "heat", **attrs)
        f.controller._thermostat_type = kind
        f.controller._prefs = sensor.Preferences(away=22)
        return f

    async def test_single_setpoint_writes_never_echo_bounds_or_change_other_fields(self):
        f = self.fixture()
        await f.controller._write_range(24, 30)
        f.calls.assert_awaited_once_with("climate", "set_temperature",
                                        {"entity_id": sensor.CLIMATE, "temperature": 24}, blocking=True)
        f.calls.reset_mock()
        for value in (21.5, 24.5, 31, 6, True, float("nan")):
            await f.controller._write_range(value, 30)
        for bad in (PAIR, SINGLE | {"temperature": None}, SINGLE | {"target_temp_high": 27},
                    SINGLE | {"restored": True}, SINGLE | {"temperature_unit": "°F"},
                    SINGLE | {"max_temp": 27}, SINGLE | {"target_temp_step": 0}):
            f.state(sensor.CLIMATE, "heat", **bad)
            await f.controller._write_range(24, 30)
        f.calls.assert_not_awaited()

    async def test_coarse_preheat_is_quantized_before_it_is_journaled_and_confirmed(self):
        for kind, attrs in (("single", SINGLE), ("range", PAIR)):
            with self.subTest(kind=kind), patch.object(sensor, "preheat_target", REAL_PREHEAT_TARGET):
                f = self.fixture(kind, attrs)
                await f.tick(0, room=21.5)
                self.assertEqual(f.controller._trip.target, 25)
                self.assertEqual(f.saved["trip_target"], 25)
                actual = f.calls.await_args.args[2]
                key = "temperature" if kind == "single" else "target_temp_low"
                self.assertEqual(actual[key], 25)
                self.assertEqual("target_temp_high" in actual, kind == "range")
                f.now += 15
                f.state(sensor.CLIMATE, "heat", **(attrs | {key: 25}))
                await f.tick(15, room=21.6)
                self.assertTrue(f.controller._trip.acknowledged)
                self.assertEqual(f.calls.await_count, 1)


class DevicePolicyTests(unittest.TestCase):
    def test_night_decisions_restore_only_owned_values_on_the_device_grid(self):
        from custom_components.bedroom_heat import night
        from custom_components.bedroom_heat.thermostat import Grid

        grid = Grid.from_attrs(SINGLE)
        normal = {"setpoint": 24, "fan": None, "reason": "local"}
        cold = night.guard(normal, low=24, high=30, fan=None, wall=23.3, fans=[], room=20, grid=grid)
        self.assertEqual((cold["setpoint"], cold["fan"]), (25, None))
        hot = night.guard(normal, low=25, high=30, fan=None, wall=23.9, fans=[], room=24, grid=grid)
        self.assertEqual(hot["setpoint"], 23)
        self.assertTrue(night.writable("low", 24, high=30, floor=24, restore=True, grid=grid))
        self.assertFalse(night.writable("low", 23.5, high=30, floor=23.5, restore=True, grid=grid))
        self.assertFalse(night.writable("low", 25, high=30, floor=24, restore=True, grid=grid))
        self.assertEqual(night.guard(normal, low=24, high=30, fan=None, wall=23.3,
                                     fans=[], room=20, living=26, grid=grid)["setpoint"], 24)
        schema = night.structure(["auto"], grid=grid)["setpoint"]["selector"]["number"]
        self.assertEqual(schema, {"min": 23, "max": 25, "step": 1})
        self.assertIsNone(night.validate(normal | {"fan": "auto", "setpoint": 24.5}, 30, ["auto"], grid=grid))

    def test_fine_controls_use_the_first_reachable_temperature(self):
        from custom_components.bedroom_heat import night
        from custom_components.bedroom_heat.cold_policy import temporary_target
        from custom_components.bedroom_heat.thermostat import Grid

        for step, wall, heat, rest in ((1, 23.1, 25, 23), (0.1, 23.14, 24.2, 23.1), (0.25, 23.3, 24.5, 23.25)):
            with self.subTest(step=step):
                grid = Grid(7, 30, step)
                self.assertEqual(temporary_target(22, wall, 30, 30, grid=grid), heat)
                self.assertEqual(night.heat_level(wall, grid), heat)
                self.assertEqual(night.rest_level(wall, grid), rest)
                self.assertEqual(temporary_target(22, 26, 30, 30, grid=grid), 25 if step == 1 else 25.5)
                self.assertIsNone(temporary_target(25, 23, 30, 30, grid=grid))
                self.assertIsNone(temporary_target(22, 23, 23, 30, grid=grid))


class ControllerTests(BoostControllerFixture):
    def setUp(self):
        self.attach(ScheduledTrip(start=at(22)))
        c = self.control
        c._thermostat_type = "single"
        c._prefs = sensor.Preferences(away=22)
        c._night_clock = lambda: datetime.fromtimestamp(self.f.now, ZONE)
        c._night_store = SimpleNamespace(async_save=AsyncMock())
        c._ai_entities = lambda preferred: []
        self.f.state(sensor.CLIMATE, "heat", **(SINGLE | {"temperature": 24}))
        self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")

    async def test_night_no_fan_sends_one_single_target_and_restores_only_owned_values(self):
        c, f = self.control, self.f
        await c._night_cycle(f.now, c._night_clock())
        f.calls.assert_awaited_once_with("climate", "set_temperature",
                                        {"entity_id": sensor.CLIMATE, "temperature": 25}, blocking=True)
        self.assertIsNone(c._night_session["fan"])
        f.state(sensor.CLIMATE, "heat", **(SINGLE | {"temperature": 25}))
        await c._night_drive(c._unit(), f.now)
        self.assertFalse(c._night_session["writes"])
        f.now += 11 * 3600
        await c._night_drive(c._unit(), f.now)
        self.assertEqual(f.calls.await_args.args[2], {"entity_id": sensor.CLIMATE, "temperature": 24})
        self.assertEqual(f.calls.await_count, 2)

    async def test_changed_units_or_incompatible_setpoints_cannot_start_a_departure(self):
        c, f = self.control, self.f
        c._prefs = sensor.DEFAULTS
        await c._begin_departure(f.now, c._unit())
        self.assertIsNone(c._away_hold)
        self.assertIsNone(c._trip)
        c.hass.config = SimpleNamespace(units=SimpleNamespace(temperature_unit="°F"))
        await c._write_range(25, 30)
        f.calls.assert_not_awaited()

    async def test_manual_single_setpoint_ends_the_trip_even_if_the_step_changed(self):
        c, f = self.control, self.f
        c._trip = sensor.Trip(left=f.now - 1200)
        f.state(sensor.CLIMATE, "heat", **(SINGLE | {"temperature": 23.5}))
        await f.tick(0)
        self.assertIsNone(c._trip)
        f.calls.assert_not_awaited()

    async def test_fanless_ai_schema_has_only_device_controls_and_suppresses_invalid_fan_requests(self):
        c, f = self.control, self.f
        c._ai_entities = lambda preferred: ["ai_task.fixture"]
        answer = {"setpoint": 25, "reason": "warm the room"}
        f.calls.return_value = {"data": answer}
        await c._night_cycle(f.now, c._night_clock())
        self.assertEqual(f.calls.await_count, 2)
        request, write = (call.args[2] for call in f.calls.await_args_list)
        self.assertEqual(set(request["structure"]), {"setpoint", "reason"})
        self.assertNotIn("rounded down to 0.5", request["instructions"])
        self.assertEqual(write, {"entity_id": sensor.CLIMATE, "temperature": 25})
        self.assertIsNone(sensor.night.validate({**answer, "fan": "auto"}, 30, []))
        self.assertEqual(c._night.decisions[-1]["source"], "ai")
        self.assertNotIn("None", c._night.attributes(f.now, str)["夜间调控"])

    async def test_cold_boost_and_recovery_use_one_target_and_wait_for_confirmation(self):
        c, f = self.control, self.f
        f.state(sensor.CLIMATE, "heat", **SINGLE)
        for minute in (1, 9, 16):
            await self.report_room(f.start + minute * 60, 20)
        self.assertEqual(c._cold.run.target, 25)
        self.publish(sensor.CLIMATE, "heat", **(SINGLE | {"temperature": 25}))
        await self.drain()
        self.assertEqual(c._cold.run.phase, "active")
        warm = f.now + 1
        for elapsed in (0, 300, 600):
            await self.report_room(warm + elapsed, 21)
        self.assertEqual([call.args[2] for call in f.calls.await_args_list],
                         [{"entity_id": sensor.CLIMATE, "temperature": v} for v in (25, 22)])
        self.publish(sensor.CLIMATE, "heat", **SINGLE)
        await self.drain()
        self.assertIsNone(c._cold.run)

    async def test_read_only_fan_attribute_does_not_grant_a_fan_write(self):
        c, f = self.control, self.f
        f.state(sensor.CLIMATE, "heat", **(SINGLE | {
            "temperature": 24, "fan_mode": "auto", "fan_modes": ["auto", "medium"]}))
        await c._night_cycle(f.now, c._night_clock())
        self.assertEqual([call.args[1] for call in f.calls.await_args_list], ["set_temperature"])
        self.assertEqual(c._night_session["now"]["fan"], "auto")

    async def test_fractional_origin_with_unreported_step_uses_half_degrees_from_the_minimum(self):
        c, f = self.control, self.f
        c._prefs = sensor.Preferences(away=21.75, home=23.75)
        f.state(sensor.CLIMATE, "heat", temperature=21.75, min_temp=7.25, max_temp=30,
                current_temperature=23.1, supported_features=1)
        self.assertEqual(c._preheat_target(c._unit(), 21, f.now, f.now, 30), 24.25)
