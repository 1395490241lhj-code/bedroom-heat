"""Native control entities. Settings belong to this config entry, never to a reused entity ID."""
from homeassistant.helpers.device_registry import DeviceInfo

from .settings import DOMAIN


class Control:
    _attr_should_poll = False

    def __init__(self, entry, key, name, icon, group="controls"):
        self.entry = entry
        self.key = key
        self.localized = entry.data.get("localized_entities", False)
        if self.localized:
            self._attr_has_entity_name = True
            self._attr_translation_key = key
        else:
            self._attr_name = name
        self._attr_icon = "mdi:" + icon
        self._attr_unique_id = f"{DOMAIN}_{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="Bedroom Heat")
        getattr(entry.runtime_data, group)[key] = self

    @property
    def suggested_object_id(self):
        return self.key

    def persist(self, value):
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, self.key: value})
        self.async_write_ha_state()
