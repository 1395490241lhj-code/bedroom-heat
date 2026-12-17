"""Synthetic refill cycles and delivery races. No HA service or network is used."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from custom_components.bedroom_heat.refill import RefillPush, store_key


class MobileRefillTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.phone = "notify.example_phone"
        self.entry = SimpleNamespace(entry_id="test", data={
            "humidifier": "humidifier.fixture", "water_level_sensor": "sensor.tank",
            "refill_notify": self.phone, "refill_notify_id": "original",
        })
        self.item = SimpleNamespace(id="original", entity_id=self.phone, platform="mobile_app", disabled_by=None)
        self.registry = SimpleNamespace(async_get=Mock(return_value=self.item))
        self.state = SimpleNamespace(state="unknown", attributes={})
        self.send = AsyncMock()
        self.hass = SimpleNamespace(config=SimpleNamespace(language="en"),
                                    states=SimpleNamespace(get=Mock(return_value=self.state)),
                                    services=SimpleNamespace(has_service=Mock(return_value=True),
                                                             async_call=self.send))
        self.saved = self.during_save = None
        self.store = SimpleNamespace(async_save=self.save, async_load=AsyncMock(side_effect=lambda: self.saved),
                                     async_remove=AsyncMock(side_effect=self.remove))
        self.now, self.level = 0, 95
        await self.restart()

    async def save(self, data):
        self.saved = data.copy()
        if action := self.during_save:
            self.during_save = None
            action()

    def remove(self):
        self.saved = None

    async def restart(self):
        self.push = RefillPush(self.hass, self.entry, self.registry, self.store, lambda: (self.now, self.level))
        await self.push.async_load()

    async def check(self, level, seconds=0):
        self.now += seconds
        self.level = level
        await self.push.async_check()

    async def test_direct_zero_bounce_interruption_and_restart(self):
        await self.check(0)
        await self.check(10, 400)
        await self.check(0, 10)
        await self.check(None, 599)
        await self.check(0, 1)
        await self.check(0, 599)
        await self.restart()
        await self.check(0, 30)
        await self.check(0, 599)
        self.assertEqual(self.send.await_count, 1)
        await self.check(0, 1)
        await self.restart()
        await self.check(10, 60)
        await self.check(0, 60)
        await self.check(0, 600)
        self.assertEqual(self.send.await_count, 2)
        for call in self.send.await_args_list:
            self.assertEqual(call.args[:2], ("notify", "send_message"))
            payload = call.args[2]
            self.assertEqual(set(payload), {"title", "message", "entity_id"})
            self.assertEqual(payload["entity_id"], self.phone)
            self.assertIn("0%", payload["message"])
            self.assertIn("refill", payload["message"])

    async def test_refill_can_end_between_minute_checks(self):
        await self.check(20)
        await self.check(30, 10)
        await self.check(10, 119)
        self.assertEqual(self.send.await_count, 1)
        await self.check(80, 1)
        await self.check(21, 119)
        await self.check(10, 2)
        self.assertEqual(self.send.await_count, 2)

    async def test_clearing_phone_forgets_old_binding_and_stage(self):
        await self.check(20)
        old = dict(self.entry.data)
        self.entry.data.pop("refill_notify")
        self.entry.data.pop("refill_notify_id")
        await self.push.async_stop()
        self.assertIsNone(self.saved)
        self.entry.data = old
        await self.restart()
        await self.check(10)
        self.assertEqual(self.send.await_count, 2)

    async def test_unavailable_service_or_wrong_registration(self):
        self.item.id = "replacement"
        await self.check(20)
        self.item.id = "original"
        self.item.platform = "group"
        await self.check(20)
        self.item.platform = "mobile_app"
        self.item.disabled_by = "user"
        await self.check(20)
        self.item.disabled_by = None
        self.state.state = "unavailable"
        await self.check(20)
        self.state.state = "unknown"
        self.state.attributes = {"restored": True}
        await self.check(20)
        self.state.attributes = {}
        self.hass.services.has_service.return_value = False
        await self.check(20)
        self.send.assert_not_awaited()
        self.assertIsNone(self.saved)
        self.hass.services.has_service.return_value = True
        self.hass.config.language = "zh-Hans"
        await self.check(20)
        self.assertIn("补水", self.send.await_args.args[2]["message"])
        self.assertIn("20%", self.send.await_args.args[2]["message"])

    async def test_recheck_after_save(self):
        self.during_save = lambda: setattr(self, "level", 100)
        await self.check(20)
        self.during_save = lambda: setattr(self.item, "id", "replacement")
        await self.check(20)
        self.item.id = "original"
        self.during_save = lambda: self.entry.data.pop("refill_notify")
        await self.check(20)
        self.send.assert_not_awaited()
        self.assertEqual(self.saved["stage"], "ready")

    async def test_storage_or_delivery_failure(self):
        self.store.async_save = AsyncMock()
        with self.assertLogs("custom_components.bedroom_heat.refill", level="WARNING"):
            await self.check(10)
        self.send.assert_not_awaited()
        self.store.async_save = self.save
        self.send.side_effect = TimeoutError
        with self.assertLogs("custom_components.bedroom_heat.refill", level="WARNING"):
            await asyncio.gather(*(self.check(10) for _ in range(6)))
        await self.restart()
        await self.check(10)
        self.send.assert_awaited_once()

    async def test_entry_and_water_change_isolate_history(self):
        self.assertNotEqual(store_key(self.entry), store_key(SimpleNamespace(entry_id="other")))
        await self.check(15)
        self.entry.data["water_level_sensor"] = "sensor.other_tank"
        await self.check(0)
        await self.check(0, 600)
        self.send.assert_awaited_once()
        await self.restart()
        await self.check(15)
        self.assertEqual(self.send.await_count, 2)
