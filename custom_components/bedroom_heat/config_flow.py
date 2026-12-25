"""User-confirmed device mapping without service calls, helper creation or Store writes."""
from homeassistant.config_entries import ConfigFlow, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers import entity_registry, selector
from homeassistant.helpers.storage import Store

from .config import vol
from .humidity_policy import percent_reading
from .learning import MODES
from .policy import PREHEAT_CAP, TARGET, setpoint, supports_targets
from .preferences import DAYS, DEFAULTS, PRIORITIES, RANGES, Preferences
from .thermostat import Grid, detect, device_attributes
from .settings import (DOMAIN, HUMIDITY_FEATURES, HUMIDITY_SENSORS, bindings, check_store,
                       legacy_ready, pending)

DOMAINS = {"thermostat": "climate", "bedroom_sensor": "sensor", "living_sensor": "sensor",
           "weather": "weather", "erv_switch": "switch", "humidifier": "humidifier",
           **dict.fromkeys(HUMIDITY_SENSORS, "sensor")}


class HumidityFloorSelector(selector.NumberSelector):
    """Do not let a boolean become a 1% floor through NumberSelector's float coercion."""

    def __call__(self, data):
        if isinstance(data, bool):
            raise vol.Invalid("Expected a humidity percentage")
        return super().__call__(data)


class ExplicitBooleanSelector(selector.BooleanSelector):
    """Never coerce a string such as 'false' into permission to act."""

    def __call__(self, data):
        if not isinstance(data, bool):
            raise vol.Invalid("Expected a boolean switch")
        return data


def fields(new, localized=True):
    schema = {}
    for key, domain in DOMAINS.items():
        required = vol.Required if key in ("thermostat", "bedroom_sensor") else vol.Optional
        schema[required(key)] = selector.EntitySelector({"filter": {"domain": domain}})
    schema[vol.Optional("away_humidity_floor", default=40)] = HumidityFloorSelector(
        {"min": 1, "max": 94, "step": 1, "unit_of_measurement": "%", "mode": "box"})
    for option in HUMIDITY_FEATURES:
        schema[vol.Optional(option, default=False)] = ExplicitBooleanSelector()
    schema[vol.Optional("refill_notification", default=False)] = ExplicitBooleanSelector()
    schema[vol.Optional("refill_notify")] = selector.EntitySelector(
        {"filter": {"domain": "notify", "integration": "mobile_app"}})
    schema[vol.Required("preheat_cap", default=PREHEAT_CAP)] = selector.NumberSelector(
        {"min": TARGET, "max": PREHEAT_CAP, "step": 0.5, "unit_of_measurement": "°C", "mode": "slider"})
    if new:
        schema[vol.Optional("reuse_helpers", default=False)] = selector.BooleanSelector()
    schema[vol.Required("localized_entities", default=localized)] = selector.BooleanSelector()
    return vol.Schema(schema)


def bind_humidity_feature(hass, data, previous, option, keys):
    """Pin each permission separately, including across the extra setpoint step."""
    legacy = option == "away_manual_mode"
    id_key = "away_manual_ids" if legacy else f"{option}_ids"
    pending_ids = data.pop(id_key, None)
    if data.get(option) is not True:
        return None
    if "bedroom_humidity_sensor" in keys and "bedroom_humidity_sensor" not in data:
        return "needs_bedroom_humidity"
    if "water_level_sensor" in keys and "water_level_sensor" not in data:
        return "needs_water_level"
    if "humidifier" not in data:
        return "needs_humidifier"
    registry = entity_registry.async_get(hass)
    items = [registry.async_get(data[key]) for key in keys]
    # The original away permission also supports YAML entities without a registry ID.
    if not legacy and any(not item or item.disabled_by or not item.id for item in items):
        return "humidity_registration_required"
    ids = [item.id if item else None for item in items]
    changed = previous and previous.get(option) and (
        previous.get(id_key) != ids or any(previous.get(key) != data[key] for key in keys))
    if changed or (pending_ids is not None and pending_ids != ids):
        # A suggested switch value is not permission to control a replacement.
        return "manual_mode_changed" if legacy else "humidity_binding_changed"
    data[id_key] = ids
    return None


def bind_refill_phone(hass, data, previous):
    """Pin one Mobile App registration, including across the extra setpoint step."""
    recipient = data.get("refill_notify")
    pending_id = data.pop("refill_notify_id", None)
    if not recipient:
        return None
    if "water_level_sensor" not in data:
        return "needs_water_level"
    if not isinstance(recipient, str) or not recipient.startswith("notify."):
        return "invalid_refill_phone"
    item = entity_registry.async_get(hass).async_get(recipient)
    if not item or item.platform != "mobile_app" or item.disabled_by or item.entity_id != recipient:
        return "invalid_refill_phone"
    unchanged = previous and previous.get("refill_notify") == recipient
    if (unchanged and previous.get("refill_notify_id") != item.id
            or pending_id is not None and pending_id != item.id):
        return "refill_phone_changed"
    # A new notify entity has an unknown last-send time until the first notification.
    state = hass.states.get(recipient)
    if not unchanged and (not state or state.state == "unavailable" or state.attributes.get("restored")):
        return "invalid_refill_phone"
    data["refill_notify_id"] = item.id
    return None


def validate(hass, data, previous=None):
    errors = {}
    if hass.config.units.temperature_unit != "°C":
        return {"base": "metric"}
    for key, domain in DOMAINS.items():
        if key not in data:
            continue
        if key in HUMIDITY_SENSORS and "humidifier" not in data:
            errors[key] = "needs_humidifier"
            continue
        state = hass.states.get(data[key])
        if previous and previous.get(key) == data[key]:
            if key == "humidifier":
                continue
            if key in HUMIDITY_SENSORS and (not state or state.state in ("unknown", "unavailable")
                                             or state.attributes.get("restored")):
                continue  # Offline sensors should not prevent unrelated changes.
        if (not state or not data[key].startswith(domain + ".")
                or state.state in ("unknown", "unavailable") or state.attributes.get("restored")):
            errors[key] = "unavailable"
        elif key in HUMIDITY_SENSORS:
            attrs = state.attributes
            water = key == "water_level_sensor"
            if percent_reading(state.state, attrs.get("unit_of_measurement"), attrs.get("device_class"),
                               water=water) is None:
                errors[key] = "water_percent" if water else "humidity_percent"
        elif domain == "sensor":
            try:
                valid = 5 <= float(state.state) <= 40
            except (ValueError, TypeError):
                valid = False
            if not valid or state.attributes.get("unit_of_measurement") != "°C":
                errors[key] = "temperature"
        elif domain == "climate":
            attrs = device_attributes(hass, state)
            wall = setpoint(attrs.get("current_temperature"))
            if ((state.state != "heat" and "heat" not in (attrs.get("hvac_modes") or ()))
                    or not detect(attrs) or wall is None or not 5 <= wall <= 40):
                errors[key] = "range"
    if "humidifier" in data and "weather" not in data:
        errors["humidifier"] = "needs_weather"
    if "bedroom_humidity_sensor" in data:
        if data.get("water_level_sensor") == data["bedroom_humidity_sensor"]:
            errors["water_level_sensor"] = "duplicate_humidity"
        floor = data.get("away_humidity_floor", 40)
        if type(floor) not in (int, float) or not 1 <= floor <= 94 or floor != int(floor):
            errors["away_humidity_floor"] = "invalid_humidity_floor"
    for option, keys in HUMIDITY_FEATURES.items():
        if problem := bind_humidity_feature(hass, data, previous, option, keys):
            errors[option] = problem
    if data.get("refill_notification") and "water_level_sensor" not in data:
        errors["refill_notification"] = "needs_water_level"
    if problem := bind_refill_phone(hass, data, previous):
        errors["refill_notify"] = problem
    if data.get("living_sensor") == data["bedroom_sensor"]:
        errors["living_sensor"] = "duplicate"
    if data.get("preheat_cap") not in (24, 24.5, 25, 25.5):
        errors["preheat_cap"] = "invalid_cap"
    return errors


def target_ranges(grid, ceiling=PREHEAT_CAP):
    """Align each selector to the device origin, including fractional minimums."""
    ranges = {}
    for key in ("away", "home"):
        low, high, _ = RANGES[key]
        if key == "home":
            high = min(high, ceiling)
        first = grid.fit(low, low, high, up=True)
        last = grid.fit(high, low, high, up=False)
        if first is None or last is None:
            return None
        ranges[key] = (first, last, grid.step)
    return ranges if ranges["away"][0] < ranges["home"][1] else None


def number_fields(ranges):
    return {vol.Required(key): selector.NumberSelector({
        "min": low, "max": high, "step": step, "mode": "box",
        "unit_of_measurement": "min" if key == "manual_minutes" else "°C",
    }) for key, (low, high, step) in ranges.items()}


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

    async def async_step_targets(self, user_input=None):
        data, entry, kind, grid, original = self._pending_targets
        if user_input is not None:
            return await self._form(data, entry, user_input)
        return self._targets(data, entry, kind, grid, original)

    def _targets(self, data, entry, kind, grid, prefs, error=None):
        self._pending_targets = data, entry, kind, grid, prefs
        ranges = target_ranges(grid, data["preheat_cap"])
        away = grid.fit(prefs.away, *ranges["away"][:2], up=True)
        home = grid.fit(prefs.home, *ranges["home"][:2], up=False)
        if away >= home:
            away, home = ranges["away"][0], ranges["home"][1]
        return self.async_show_form(
            step_id="targets",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(number_fields(ranges)),
                                                            {"away": away, "home": home}),
            errors={"base": error} if error else {},
        )

    async def _form(self, data, entry, targets=None):
        errors = {}
        if data is not None:
            data = {k: v for k, v in data.items() if v is not None and v != ""}
            if entry:
                data["reuse_helpers"] = entry.data.get("reuse_helpers", False)
            saved = await Store(self.hass, 1, "bedroom_heat.trip").async_load() or {}
            errors = validate(self.hass, data, entry.data if entry else None)
            options = dict(entry.options) if entry else {}
            if not errors:
                if "bedroom_humidity_sensor" in data:
                    data["away_humidity_floor"] = int(data.get("away_humidity_floor", 40))
                else:
                    data.pop("away_humidity_floor", None)
                if "water_level_sensor" not in data:
                    data.pop("refill_notification", None)
                for option, keys in HUMIDITY_FEATURES.items():
                    if not all(key in data for key in keys):
                        data.pop(option, None)
                prefs = Preferences.parse(options.get("preferences", {}), device_targets=True)
                attrs = device_attributes(self.hass, self.hass.states.get(data["thermostat"]))
                kind, grid = detect(attrs), Grid.from_attrs(attrs)
                if kind == "single":
                    data["thermostat_type"] = kind
                else:
                    data.pop("thermostat_type", None)
                if targets is not None and (kind, grid, prefs) != self._pending_targets[2:]:
                    errors["thermostat"] = "device_limits"
                elif data["preheat_cap"] < prefs.home:
                    errors["preheat_cap"] = "below_home"
                elif not target_ranges(grid, data["preheat_cap"]):
                    errors["thermostat"] = "device_limits"
                elif targets is not None:
                    try:
                        selected = Preferences.parse({**prefs.as_dict(), **targets},
                                                     preheat_cap=data["preheat_cap"], device_targets=True)
                    except ValueError:
                        return self._targets(data, entry, kind, grid, prefs, "invalid_targets")
                    if not grid.accepts(selected.away) or not grid.accepts(selected.home):
                        return self._targets(data, entry, kind, grid, prefs, "invalid_targets")
                    options["preferences"] = selected.as_dict()
                elif not grid.accepts(prefs.away) or not grid.accepts(prefs.home):
                    # Do not silently move saved values outside a replacement device's range.
                    bounds = {"min_temp": grid.minimum, "max_temp": grid.maximum}
                    if entry and not supports_targets(bounds, prefs.away, prefs.home):
                        errors["thermostat"] = "device_limits"
                    else:
                        return self._targets(data, entry, kind, grid, prefs)
            if not errors:
                runtime = getattr(entry, "runtime_data", None)
                status = runtime.status if runtime else None
                humidity = runtime.humidifier_status if runtime else None
                if entry and (not status or not status.can_reconfigure() or pending(saved)
                              or (humidity and not humidity.can_reconfigure())):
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
                    if (data.get("humidifier") != entry.data.get("humidifier")
                            or (humidity and not humidity.controls_bound)):
                        options.pop("humidifier_control", None)  # A new or removed humidifier starts off.
                    return self.async_update_reload_and_abort(entry, data=data, options=options)
                else:
                    if self.hass.data.get(DOMAIN) == "yaml":
                        return self.async_abort(reason="yaml_active")
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title="Bedroom Heat", data=data, options=options)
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
            self._draft = Preferences.parse(self._original, device_targets=True).as_dict()
            self._devices = entry.data
            self._learning = (entry.options.get("learning_mode", "standard"), entry.options.get("learning_generation", 0))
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
                self._draft = Preferences.parse({**self._draft, **values}, device_targets=True).as_dict()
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
        values = {key: self._draft.get(key, getattr(DEFAULTS, key)) for key in RANGES}
        mode, generation = self._learning
        reset = False
        error = None
        if user_input is not None:
            values.update(user_input)
            mode = values.pop("learning_mode", mode)
            reset = values.pop("reset_learning", False)
            try:
                prefs = Preferences.parse({**self._draft, **values}, preheat_cap=entry.data["preheat_cap"],
                                          device_targets=True)
            except ValueError as exc:
                error = str(exc)
            else:
                saved = await Store(self.hass, 1, "bedroom_heat.trip").async_load() or {}
                runtime = getattr(entry, "runtime_data", None)
                status = runtime.status if runtime else None
                unit = self.hass.states.get(entry.data["thermostat"])
                attrs = device_attributes(self.hass, unit) if unit else {}
                current = (entry.options.get("learning_mode", "standard"), entry.options.get("learning_generation", 0))
                if (entry.options.get("preferences", {}) != self._original or entry.data != self._devices
                        or current != self._learning):
                    return self.async_abort(reason="changed")
                if not status or not status.can_reconfigure() or pending(saved):
                    error = "busy"
                elif (not unit or unit.state in ("unknown", "unavailable")
                      or self.hass.config.units.temperature_unit != "°C"
                      or detect(attrs) != entry.data.get("thermostat_type", "range")
                      or not (grid := Grid.from_attrs(attrs))
                      or not grid.accepts(prefs.away) or not grid.accepts(prefs.home)):
                    error = "device_limits"
                else:
                    # Preserve controls changed on the device page while the form was open.
                    options = {**entry.options, "preferences": prefs.as_dict(), "learning_mode": mode}
                    if reset:
                        options["learning_generation"] = generation + 1
                    return self.async_create_entry(title="", data=options)
        if user_input is None:
            # Keep this form stable across retries. The live device is checked above at save.
            unit = self.hass.states.get(entry.data["thermostat"])
            grid = Grid.from_attrs(device_attributes(self.hass, unit)) if unit else None
            self._ranges = target_ranges(grid) if grid else None
        fields = number_fields({**RANGES, **(self._ranges or {})})
        fields[vol.Optional("learning_mode")] = selector.SelectSelector({
            "options": list(MODES), "translation_key": "learning_mode", "mode": "dropdown",
        })
        fields[vol.Optional("reset_learning")] = selector.BooleanSelector()
        return self._form("comfort", fields, {**values, "learning_mode": mode, "reset_learning": reset}, error)
