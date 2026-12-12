"""Owner correction for the cold-weather humidity cap."""
from homeassistant.components.number import NumberEntity, NumberMode

from .controls import Control

LOW, HIGH = -20, 5


def correction(value):
    """A stored correction, or 0 when it is not a whole number in range."""
    if type(value) in (int, float) and LOW <= value <= HIGH and value == int(value):
        return int(value)
    return 0


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.data.get("humidifier"):
        async_add_entities([CapCorrection(entry)])


class CapCorrection(Control, NumberEntity):
    _attr_native_min_value = LOW
    _attr_native_max_value = HIGH
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "%"
    _attr_mode = NumberMode.BOX

    def __init__(self, entry):
        super().__init__(entry, "cap_correction", "冷天上限修正", "tune-vertical", "humidifier")
        self._attr_native_value = correction(entry.options.get(self.key))

    async def async_set_native_value(self, value):
        self._attr_native_value = correction(round(value))
        self.persist(self._attr_native_value)
