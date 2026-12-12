"""User-confirmed device mapping without service calls, helper creation or Store writes."""
from homeassistant.config_entries import ConfigFlow, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.storage import Store

from .config import vol
from .policy import PREHEAT_CAP, TARGET, complete_range, setpoint, supports_targets
from .preferences import DAYS, PRIORITIES, RANGES, Preferences
from .settings import DOMAIN, bindings, check_store, legacy_ready, pending

DOMAINS = {"thermostat": "climate", "bedroom_sensor": "sensor", "living_sensor": "sensor",
           "weather": "weather", "erv_switch": "switch", "humidifier": "humidifier"}


def fields(new, localized=True):
    schema = {}
    for key, domain in DOMAINS.items():
        required = vol.Required if key in ("thermostat", "bedroom_sensor") else vol.Optional
        schema[required(key)] = selector.EntitySelector({"filter": {"domain": domain}})
    schema[vol.Required("preheat_cap", default=PREHEAT_CAP)] = selector.NumberSelector(
        {"min": TARGET, "max": PREHEAT_CAP, "step": 0.5, "unit_of_measurement": "°C", "mode": "slider"})
    if new:
        schema[vol.Optional("reuse_helpers", default=False)] = selector.BooleanSelector()
    schema[vol.Required("localized_entities", default=localized)] = selector.BooleanSelector()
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

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return HouseholdOptions()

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
            if entry and not errors:
                prefs = Preferences.parse(entry.options.get("preferences", {}))
                attrs = self.hass.states.get(data["thermostat"]).attributes
                if data["preheat_cap"] < prefs.home:
                    errors["preheat_cap"] = "below_home"
                if not supports_targets(attrs, prefs.away, prefs.home):
                    errors["thermostat"] = "device_limits"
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
            data_schema=self.add_suggested_values_to_schema(
                fields(not entry, entry.data.get("localized_entities", False) if entry else True), suggested),
            errors=errors,
        )


class HouseholdOptions(OptionsFlowWithReload):
    """Collect the weekly schedule and comfort settings before a single checked save."""

    def _form(self, step, fields, values, error=None):
        placeholders = {}
        if step == "comfort":
            placeholders["preheat_cap"] = f"{self._devices['preheat_cap']:g}"
        return self.async_show_form(
            step_id=step,
            description_placeholders=placeholders,
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), values),
            errors={"base": error} if error else {},
        )

    async def async_step_init(self, user_input=None):
        if user_input is None:
            entry = self.config_entry
            self._original = entry.options.get("preferences", {})
            self._draft = Preferences.parse(self._original).as_dict()
            self._devices = entry.data
        values = {day: value + ":00" for day, value in self._draft["returns"].items()}
        error = None
        if user_input is not None:
            values = {k: v for k, v in user_input.items() if v not in (None, "")}
            try:
                self._draft["returns"] = Preferences.parse({"returns": values}).as_dict()["returns"]
            except ValueError as exc:
                error = str(exc)
            else:
                return await self.async_step_night()
        return self._form("init", {vol.Optional(day): selector.TimeSelector() for day in DAYS}, values, error)

    async def async_step_night(self, user_input=None):
        times = ("start", "switch", "wake")
        priorities = ("first_priority", "second_priority")
        values = {key: self._draft[key] + ":00" for key in times}
        values.update({key: self._draft[key] for key in priorities})
        error = None
        if user_input is not None:
            values.update(user_input)
            try:
                self._draft = Preferences.parse({**self._draft, **values}).as_dict()
            except ValueError as exc:
                error = str(exc)
            else:
                return await self.async_step_comfort()
        fields = {vol.Required(key): selector.TimeSelector() for key in times}
        fields.update({vol.Required(key): selector.SelectSelector({
            "options": list(PRIORITIES), "translation_key": "priority", "mode": "dropdown",
        }) for key in priorities})
        return self._form("night", fields, values, error)

    async def async_step_comfort(self, user_input=None):
        entry = self.config_entry
        values = {key: self._draft[key] for key in RANGES}
        error = None
        if user_input is not None:
            values.update(user_input)
            try:
                prefs = Preferences.parse({**self._draft, **values}, preheat_cap=entry.data["preheat_cap"])
            except ValueError as exc:
                error = str(exc)
            else:
                saved = await Store(self.hass, 1, "bedroom_heat.trip").async_load() or {}
                runtime = getattr(entry, "runtime_data", None)
                status = runtime.status if runtime else None
                unit = self.hass.states.get(entry.data["thermostat"])
                if entry.options.get("preferences", {}) != self._original or entry.data != self._devices:
                    return self.async_abort(reason="changed")
                if not status or not status.can_reconfigure() or pending(saved):
                    error = "busy"
                elif unit and not supports_targets(unit.attributes, prefs.away, prefs.home):
                    error = "device_limits"
                else:
                    # Preserve controls changed on the device page while the form was open.
                    return self.async_create_entry(title="", data={**entry.options, "preferences": prefs.as_dict()})
        fields = {vol.Required(key): selector.NumberSelector({
            "min": low, "max": high, "step": step, "mode": "box",
            "unit_of_measurement": "min" if key == "manual_minutes" else "°C",
        }) for key, (low, high, step) in RANGES.items()}
        return self._form("comfort", fields, values, error)
