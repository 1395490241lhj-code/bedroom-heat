"""Bedroom Heat. YAML remains a separate, mutually exclusive installation path."""
from .settings import DOMAIN, LEGACY, Runtime, bindings, check_store, legacy_ready, platform_groups


async def async_remove_entry(hass, entry):
    """Remove reminders only when their owning entry is deleted."""
    from homeassistant.helpers.storage import Store

    from .humidifier_control import REFILL_ID
    from .refill import store_key
    from .water_learning import learning_key

    await Store(hass, 1, store_key(entry)).async_remove()
    await Store(hass, 1, learning_key(entry)).async_remove()
    binding = hass.data.get(REFILL_ID)
    if binding and binding[0] == entry.entry_id:
        hass.data.pop(REFILL_ID, None)
        if hass.services.has_service("persistent_notification", "dismiss"):
            await hass.services.async_call("persistent_notification", "dismiss",
                                           {"notification_id": REFILL_ID}, blocking=True)


async def async_setup_entry(hass, entry):
    from homeassistant.core import callback
    from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
    from homeassistant.helpers.event import async_track_entity_registry_updated_event
    from homeassistant.helpers.storage import Store

    config = entry.data
    if DOMAIN in hass.data or hass.config.units.temperature_unit != "°C":
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="one_controller")
    if config.get("living_sensor") == config["bedroom_sensor"]:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="distinct_sensors")
    store = Store(hass, 1, "bedroom_heat.trip")
    saved = await store.async_load() or {}
    problem = check_store(saved, config, entry.entry_id)
    # This one-time permit is issued only by reconfigure, never by a new installation.
    replace = (problem == "mapping_conflict" and "replace_bindings" in config
               and saved["bindings"] == config["replace_bindings"])
    if problem and not replace:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="restore_mapping")
    legacy = config.get("reuse_helpers", False)
    if legacy and not legacy_ready(hass, migrating=replace or saved.get("controller_id") != entry.entry_id):
        raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="waiting_helpers")
    if DOMAIN in hass.data:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="duplicate_controller")
    hass.data[DOMAIN] = entry.entry_id
    entry.runtime_data = runtime = Runtime()
    try:
        for platforms in platform_groups(config):
            await hass.config_entries.async_forward_entry_setups(entry, platforms)
            runtime.loaded.append(platforms)
        if not legacy:
            if (runtime.controls.keys() != LEGACY.keys() or any(
                    not entity.entity_id or not (state := hass.states.get(entity.entity_id))
                    or state.state == "unavailable" or state.attributes.get("restored")
                    for entity in runtime.controls.values())):
                raise ConfigEntryError(translation_domain=DOMAIN, translation_key="enable_controls")

            @callback
            def control_changed(event):
                # Registry changes can recycle IDs. Bind again before the next decision.
                if event.data.get("old_entity_id") or event.data["action"] == "remove":
                    if runtime.status:
                        runtime.status.suspend()
                    hass.config_entries.async_schedule_reload(entry.entry_id)

            entry.async_on_unload(async_track_entity_registry_updated_event(
                hass, [entity.entity_id for entity in runtime.controls.values()], control_changed))
        if replace:
            await store.async_save({**saved, "bindings": bindings(config)})
        if "replace_bindings" in config:
            hass.config_entries.async_update_entry(
                entry, data={k: v for k, v in config.items() if k != "replace_bindings"})
        await hass.config_entries.async_forward_entry_setups(entry, ("sensor",))
        runtime.loaded.append(("sensor",))
        if runtime.status is None or not runtime.status.installed:
            raise ConfigEntryError(translation_domain=DOMAIN, translation_key="status_failed")
    except BaseException:
        await async_unload_entry(hass, entry)
        raise
    # Before the 2026.11 Marketplace transition, HA required an explicit success value.
    if not hasattr(hass.config_entries, "async_unload_platforms_or_raise"):
        return True


async def async_unload_entry(hass, entry):
    """Stop the writer before removing any input that could change its decision."""
    manager = hass.config_entries
    # Reconfigure changes entry.data first, so unload what was loaded, newest (the sensor) first.
    loaded = entry.runtime_data.loaded
    while loaded:
        if hasattr(manager, "async_unload_platforms_or_raise"):
            await manager.async_unload_platforms_or_raise(entry, loaded[-1])
        elif not await manager.async_unload_platforms(entry, loaded[-1]):
            return False
        loaded.pop()
    if hass.data.get(DOMAIN) == entry.entry_id:
        del hass.data[DOMAIN]
    if not hasattr(manager, "async_unload_platforms_or_raise"):
        return True
