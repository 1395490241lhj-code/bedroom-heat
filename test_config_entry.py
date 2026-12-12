"""Recovery, ownership and lifecycle checks with no hardware."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from custom_components.bedroom_heat.settings import bindings, check_store, pending
from test_record_paths import ScheduledTrip, sensor


class RecoveryTests(unittest.TestCase):
    mapping = {"thermostat": "climate.zone", "bedroom_sensor": "sensor.room"}

    def test_all_pending_commands_require_both_mapping_and_owner(self):
        for name in ("trip", "departure_setback", "away_hold", "boost", "cancelled_setback_restore",
                     "night_session", "night_erv", "preheat_raised"):
            with self.subTest(name=name):
                data = {name: {"writes": {"low": 25}}}
                self.assertTrue(pending(data))
                self.assertEqual(check_store(data, self.mapping), "busy")
                data["bindings"] = bindings(self.mapping)
                self.assertEqual(check_store(data, self.mapping), "busy")
                self.assertEqual(check_store(data, self.mapping, "one"), "busy")
                data["controller_id"] = "one"
                self.assertIsNone(check_store(data, self.mapping, "one"))
                self.assertEqual(check_store(data, self.mapping, "two"), "busy")
                self.assertEqual(check_store(data, self.mapping | {"erv_switch": "switch.other"}, "one"), "busy")

    def test_yaml_cannot_take_over_pending_graphical_entry(self):
        control = sensor.HeatingStatus(**bindings(self.mapping))
        data = {"bindings": bindings(self.mapping), "controller_id": "one", "boost": {"phase": "restoring"}}
        with self.assertRaises(ValueError):
            control._check_bindings(data)
        control._check_bindings({**data, "boost": None})
        self.assertFalse(pending({"trip": None, "boost": None, "samples": 16}))


class PlatformTests(unittest.TestCase):
    def test_humidifier_platforms_load_with_or_without_legacy_helpers(self):
        from custom_components.bedroom_heat.settings import platform_groups
        self.assertEqual(platform_groups({}), [("select", "datetime", "button")])
        self.assertEqual(platform_groups({"humidifier": "humidifier.a"}),
                         [("select", "datetime", "button", "number")])
        self.assertEqual(platform_groups({"reuse_helpers": True}), [])
        self.assertEqual(platform_groups({"reuse_helpers": True, "humidifier": "humidifier.a"}),
                         [("select", "number")])

class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_queued_tick_after_unload_never_evaluates(self):
        f = ScheduledTrip()
        entity = f.controller
        entity._ready = True
        entity._lock = asyncio.Lock()
        entity._evaluate = AsyncMock()
        async with entity._lock:
            queued = asyncio.create_task(entity._tick(None))
            await asyncio.sleep(0)
            entity._ready = False
        await queued
        entity._evaluate.assert_not_awaited()
        f.calls.assert_not_awaited()

    async def test_yaml_never_starts_a_second_controller(self):
        hass = SimpleNamespace(config=SimpleNamespace(units=SimpleNamespace(temperature_unit="°C")),
                               config_entries=SimpleNamespace(async_entries=lambda domain: []), data={})
        entities = []
        await sensor.async_setup_platform(hass, RecoveryTests.mapping, entities.extend)
        with self.assertRaises(ValueError):
            await sensor.async_setup_platform(hass, RecoveryTests.mapping, entities.extend)
        hass.data.clear()
        hass.config_entries.async_entries = lambda domain: [object()]
        with self.assertRaises(ValueError):
            await sensor.async_setup_platform(hass, RecoveryTests.mapping, entities.extend)
        self.assertEqual(len(entities), 1)
