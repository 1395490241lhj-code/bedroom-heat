"""Local-first, paused-by-default operating mode and optional AI preference."""
from homeassistant.components.select import SelectEntity

from .controls import Control
from .settings import AI_OPTIONS, CONTROL_OPTIONS


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([
        Choice(entry, "control", "温控模式", "home-thermometer", CONTROL_OPTIONS),
        Choice(entry, "ai", "预热和夜间建议", "cloud-outline", AI_OPTIONS),
    ])


class Choice(Control, SelectEntity):
    def __init__(self, entry, key, name, icon, choices):
        super().__init__(entry, key, name, icon)
        self._attr_options = choices
        saved = entry.options.get(key)
        self._attr_current_option = saved if saved in choices else choices[0]

    async def async_select_option(self, option):
        self._attr_current_option = option
        self.persist(option)
