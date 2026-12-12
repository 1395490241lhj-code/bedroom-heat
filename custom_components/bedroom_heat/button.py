"""Presence signals use the timestamp published by HA's ButtonEntity."""
from homeassistant.components.button import ButtonEntity

from .controls import Control


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([
        Signal(entry, "departure", "最后一人离家", "home-export-outline"),
        Signal(entry, "arrival", "第一人到家", "home-import-outline"),
    ])


class Signal(Control, ButtonEntity):
    async def async_press(self):
        # The controller validates and handles the state change exactly once.
        pass
