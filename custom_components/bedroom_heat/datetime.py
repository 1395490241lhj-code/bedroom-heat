"""An optional, timezone-aware return date, compatible with the original input_datetime."""
from homeassistant.components.datetime import DateTimeEntity
from homeassistant.util import dt as dt_util

from .controls import Control


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([ReturnTime(entry)])


class ReturnTime(Control, DateTimeEntity):
    def __init__(self, entry):
        super().__init__(entry, "return", "本次预计到家", "home-clock")
        saved = entry.options.get(self.key)
        self._attr_native_value = dt_util.parse_datetime(saved) if saved else None

    @property
    def extra_state_attributes(self):
        return {"timestamp": self.native_value.timestamp()} if self.native_value else {}

    async def async_set_value(self, value):
        self._attr_native_value = value.replace(microsecond=0)
        self.persist(self.native_value.isoformat())
