"""Configuration and device routing without a live Home Assistant."""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from test_record_paths import ScheduledTrip, sensor


class DeviceMappingTests(unittest.IsolatedAsyncioTestCase):
    async def configured(self, **options):
        f = ScheduledTrip()
        entities = []
        config = {"thermostat": "climate.zone_a", "bedroom_sensor": "sensor.room_a", **options}
        hass = f.controller.hass
        hass.config = SimpleNamespace(units=SimpleNamespace(temperature_unit="°C"))
        hass.data = {}
        hass.config_entries = SimpleNamespace(async_entries=lambda domain: [])
        await sensor.async_setup_platform(hass, config, entities.extend)
        c, = entities
        c.hass = hass
        c._now = lambda: f.now
        c._save = AsyncMock()
        return f, c

    async def test_configured_reads_and_writes_cannot_leak_between_instances(self):
        f, c = await self.configured(erv_switch="switch.air_a", weather="weather.station_a",
                                     living_sensor="sensor.living_a")
        f.state(sensor.ROOM, 19, unit_of_measurement="°C")
        f.state("sensor.room_a", 22.4, unit_of_measurement="°C")
        f.state("switch.air_a", "on")
        f.state("weather.station_a", "cloudy", temperature=3.2, temperature_unit="°C")
        self.assertEqual(c._room_report(), (22.4, f.now))
        self.assertEqual(c._living_sensor, "sensor.living_a")
        self.assertEqual(c._night_erv_state(), "on")
        self.assertEqual((await c._night_weather(f.now, f.now + 600))[0], 3.2)
        f.state("climate.zone_a", "heat", target_temp_low=21.5, target_temp_high=31)
        await c._write_range(24.5, 31)
        self.assertEqual(f.calls.call_args.args[2], {
            "entity_id": "climate.zone_a", "target_temp_low": 24.5, "target_temp_high": 31})
        self.assertEqual(f.controller._room_report(), (19.0, f.now))

    async def test_absent_options_disable_weather_and_switch_even_if_default_entities_exist(self):
        f, c = await self.configured()
        f.state(sensor.ERV, "on")
        f.state(sensor.WEATHER, "cloudy", temperature=2, temperature_unit="°C")
        self.assertIsNone(c._living_sensor)
        self.assertIsNone(c._night_erv_state())
        self.assertEqual(await c._night_weather(f.now, f.now + 3600), (None, None))
        await c._night_erv_send({"want": "on", "attempts": 0}, f.now, None)
        f.calls.assert_not_awaited()

    async def test_mapping_requires_a_distinct_room_and_metric_units(self):
        with self.assertRaises(ValueError):
            await self.configured(living_sensor="sensor.room_a")
        hass = SimpleNamespace(config=SimpleNamespace(units=SimpleNamespace(temperature_unit="°F")))
        with self.assertRaises(ValueError):
            await sensor.async_setup_platform(hass, {"thermostat": "climate.a",
                                                    "bedroom_sensor": "sensor.a"}, self.fail)

    async def test_previous_device_commands_are_never_replayed_on_another_device(self):
        _, c = await self.configured()
        previous = {"thermostat": "climate.previous", "bedroom_sensor": "sensor.room_a", "erv_switch": None}
        with self.assertRaises(ValueError):
            c._check_bindings({"bindings": previous, "night_session": {"writes": {"low": 25}}})
        c._check_bindings({"bindings": c._bindings})
