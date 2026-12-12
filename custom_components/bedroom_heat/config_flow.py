"""User-confirmed device mapping without service calls, helper creation or Store writes."""
from homeassistant.config_entries import ConfigFlow
from homeassistant.helpers import selector
from homeassistant.helpers.storage import Store

from .config import vol
from .policy import PREHEAT_CAP, TARGET, complete_range, setpoint
from .settings import DOMAIN, bindings, check_store, legacy_ready, pending

DOMAINS = {"thermostat": "climate", "bedroom_sensor": "sensor", "living_sensor": "sensor",
           "weather": "weather", "erv_switch": "switch", "humidifier": "humidifier"}


def fields(new):
    schema = {}
    for key, domain in DOMAINS.items():
        required = vol.Required if key in ("thermostat", "bedroom_sensor") else vol.Optional
        schema[required(key)] = selector.EntitySelector({"filter": {"domain": domain}})
    schema[vol.Required("preheat_cap", default=PREHEAT_CAP)] = selector.NumberSelector(
        {"min": TARGET, "max": PREHEAT_CAP, "step": 0.5, "unit_of_measurement": "°C", "mode": "slider"})
    if new:
        schema[vol.Optional("reuse_helpers", default=False)] = selector.BooleanSelector()
    return vol.Schema(schema)


def validate(hass, data, previous=None):
    errors = {}
    if hass.config.units.temperature_unit != "°C":
        return {"base": "metric"}
    for key, domain in DOMAINS.items():
        if key not in data:
            continue
        if key == "humidifier" and previous and previous.get(key) == data[key]:
            continue  # An unchanged humidifier may be offline while other settings change.
        state = hass.states.get(data[key])
        if (not state or not data[key].startswith(domain + ".")
                or state.state in ("unknown", "unavailable") or state.attributes.get("restored")):
            errors[key] = "unavailable"
        elif domain == "sensor":
            try:
                valid = 5 <= float(state.state) <= 40
            except (ValueError, TypeError):
                valid = False
            if not valid or state.attributes.get("unit_of_measurement") != "°C":
                errors[key] = "temperature"
        elif domain == "climate":
            attrs = state.attributes
            if ((state.state != "heat" and "heat" not in attrs.get("hvac_modes", []))
                    or not complete_range(attrs) or setpoint(attrs.get("current_temperature")) is None):
                errors[key] = "range"
    if "humidifier" in data and "weather" not in data:
        errors["humidifier"] = "needs_weather"
    if data.get("living_sensor") == data["bedroom_sensor"]:
        errors["living_sensor"] = "duplicate"
    if data.get("preheat_cap") not in (24, 24.5, 25, 25.5):
        errors["preheat_cap"] = "invalid_cap"
    return errors


class BedroomHeatFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if self.hass.data.get(DOMAIN) == "yaml":
            return self.async_abort(reason="yaml_active")
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self._form(user_input, None)

    async def async_step_reconfigure(self, user_input=None):
        return await self._form(user_input, self._get_reconfigure_entry())

    async def _form(self, data, entry):
        errors = {}
        if data is not None:
            data = {k: v for k, v in data.items() if v is not None and v != ""}
            if entry:
                data["reuse_helpers"] = entry.data.get("reuse_helpers", False)
            errors = validate(self.hass, data, entry.data if entry else None)
            if not errors:
                saved = await Store(self.hass, 1, "bedroom_heat.trip").async_load() or {}
                runtime = getattr(entry, "runtime_data", None)
                status = runtime.status if runtime else None
                if entry and (not status or not status.can_reconfigure() or pending(saved)):
                    errors["base"] = "busy"
                elif data.get("reuse_helpers") and not legacy_ready(self.hass, migrating=True):
                    errors["base"] = "helpers"
                elif entry and saved.get("bindings", bindings(entry.data)) != bindings(entry.data):
                    errors["base"] = "mapping_conflict"
                elif not entry and (problem := check_store(saved, data)):
                    errors["base"] = problem
                elif entry:
                    if bindings(data) != bindings(entry.data):
                        data["replace_bindings"] = bindings(entry.data)
                    options = dict(entry.options)
                    if data.get("humidifier") != entry.data.get("humidifier"):
                        options.pop("humidifier_control", None)  # A new or removed humidifier starts off.
                    return self.async_update_reload_and_abort(entry, data=data, options=options)
                else:
                    if self.hass.data.get(DOMAIN) == "yaml":
                        return self.async_abort(reason="yaml_active")
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title="Bedroom Heat", data=data)
        suggested = data if data is not None else (entry.data if entry else {})
        return self.async_show_form(
            step_id="reconfigure" if entry else "user",
            data_schema=self.add_suggested_values_to_schema(fields(not entry), suggested),
            errors=errors,
        )
