"""Local-first, paused-by-default operating mode, optional AI preference and humidifier settings."""
from homeassistant.components.select import SelectEntity

from .controls import Control
from .humidity_policy import WINDOW_TYPES
from .settings import AI_OPTIONS, CONTROL_OPTIONS, HUMIDIFIER_MODES


async def async_setup_entry(hass, entry, async_add_entities):
    entities = []
    if not entry.data.get("reuse_helpers"):
        entities += [
            Choice(entry, "control", "温控模式", "home-thermometer", CONTROL_OPTIONS),
            Choice(entry, "ai", "预热和夜间建议", "cloud-outline", AI_OPTIONS),
        ]
    if entry.data.get("humidifier"):
        entities += [
            Choice(entry, "humidifier_control", "加湿器调节", "air-humidifier", HUMIDIFIER_MODES, "humidifier"),
            Choice(entry, "window_type", "窗户类型", "window-closed-variant", list(WINDOW_TYPES), "humidifier"),
        ]
    async_add_entities(entities)


class Choice(Control, SelectEntity):
    def __init__(self, entry, key, name, icon, choices, group="controls"):
        super().__init__(entry, key, name, icon, group)
        self._attr_options = choices
        saved = entry.options.get(key)
        self._attr_current_option = saved if saved in choices else choices[0]

    async def async_select_option(self, option):
        self._attr_current_option = option
        self.persist(option)
