"""Exercise the installed integration with real HA flows and synthetic, local devices."""
import asyncio
from datetime import timedelta
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

DOMAIN = "bedroom_heat"
ROOT = Path(__file__).resolve().parent
DEVICES = {"thermostat": "climate.fixture", "bedroom_sensor": "sensor.bedroom"}
# Preserve the original raw state assertions for installations that keep legacy values.
SETTINGS = {**DEVICES, "living_sensor": "sensor.living", "preheat_cap": 25.5, "localized_entities": False}
HUMIDIFIER = {"humidity": 55, "current_humidity": 50, "mode": "auto", "min_humidity": 1, "max_humidity": 70,
              "available_modes": ["auto", "sleep", "manual_1", "manual_2", "manual_3", "manual_4", "manual_5"]}
BASE = """homeassistant:
  name: Fixture
  latitude: 0
  longitude: 0
  elevation: 0
  unit_system: metric
  time_zone: Etc/UTC
  country: US
"""


def previous_runs(status):
    """Generate six completed observations, with the proposal frozen before each run."""
    from custom_components.bedroom_heat import learning
    from custom_components.bedroom_heat.records import RunRecords

    records = RunRecords({})
    anchor = int(status._now())
    profile = status._profile(status._unit(), 24)
    assert profile
    for i in range(6):
        at = anchor - (6 - i) * 86400
        note = learning.assess(records.completed, profile=profile, now=at, room=22.5, room_at=at,
                               prefs=status._prefs, target=24, baseline=60, mode="observe", can_shorten=True)
        records.start("scheduled", at, 24, 22.5, at, {
            "original_target": 21.5, "home_c": 24, "away_c": 21.5, "room_goal_c": 23.5, "adaptation": note,
        }, eta=at + 3600, band="60", lead=60)
        obs = records.active["scheduled"]
        obs.readback(24, at, now=at, room=22.5, room_at=at)
        for minute in range(5, 61, 5):
            t = at + 60 * minute
            obs.observe(min(23.5, 22.5 + minute / 30), t, now=t)
        records.finish("scheduled", t, "本次预热结束 · 恒温器维持 24°C", interrupted=False, at_eta=True, eta=t,
                       room=23.5, room_at=t)
    return records.completed


def suggested(form, *keys):
    """The values a form offers before anything is changed."""
    offered = {str(field): (field.description or {}).get("suggested_value") for field in form["data_schema"].schema}
    return [offered[key] for key in keys]


async def add_native_thermostat(hass, calls):
    """Exercise HA's own service dispatch and temperature rounding."""
    from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
    from homeassistant.const import UnitOfTemperature
    from homeassistant.setup import async_setup_component

    native = hasattr(ClimateEntity, "native_temperature_unit")

    class Thermostat(ClimateEntity):
        _attr_name = "Quarter degree"
        _attr_should_poll = False
        _attr_hvac_modes = [HVACMode.HEAT]
        _attr_hvac_mode = HVACMode.HEAT
        _attr_min_temp = 7.0
        _attr_max_temp = 30.0
        _attr_precision = 0.1
        _attr_target_temperature_step = 0.25
        _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
        if native:
            _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
            _attr_native_current_temperature = 23.0
            _attr_native_target_temperature = 24.0
        else:
            _attr_temperature_unit = UnitOfTemperature.CELSIUS
            _attr_current_temperature = 23.0
            _attr_target_temperature = 24.0

        async def async_set_temperature(self, **kwargs):
            assert set(kwargs) - {"entity_id"} == {"temperature"}, set(kwargs)
            calls.append(kwargs["temperature"])
            if native:
                self._attr_native_target_temperature = kwargs["temperature"]
            else:
                self._attr_target_temperature = kwargs["temperature"]
            self.async_write_ha_state()

    assert await async_setup_component(hass, "climate", {})
    device = Thermostat()
    await hass.data["climate"].async_add_entities([device])
    await hass.async_block_till_done()
    return device


async def exercise(case):
    from homeassistant import bootstrap
    from homeassistant.config_entries import ConfigEntryState, SOURCE_RECONFIGURE, SOURCE_USER
    from homeassistant.helpers import entity_registry, translation
    from homeassistant.helpers.storage import Store
    from homeassistant.runner import RuntimeConfig
    from homeassistant.util import dt as dt_util

    hass = await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(ROOT), skip_pip=True))
    assert hass is not None
    calls = []

    async def command(call):
        calls.append((call.domain, call.service, dict(call.data)))

    try:
        for domain, action in (("climate", "set_temperature"), ("climate", "set_fan_mode"),
                               ("switch", "turn_on"), ("switch", "turn_off"), ("ai_task", "generate_data")):
            if case == "native_precision" and domain == "climate":
                continue
            hass.services.async_register(domain, action, command)
        await hass.async_start()
        await hass.async_block_till_done()
        assert not calls
        for name in ("bedroom", "living"):
            hass.states.async_set(f"sensor.{name}", "22.5", {"unit_of_measurement": "°C"})
        for name in ("fixture", "other"):
            hass.states.async_set(f"climate.{name}", "heat", {
                "current_temperature": 23.0, "target_temp_low": 21.5, "target_temp_high": 31})
        hass.states.async_set("climate.single", "heat", {"temperature": 22.0})
        flow = hass.config_entries.flow
        entries = hass.config_entries
        store = Store(hass, 1, "bedroom_heat.trip")

        async def start():
            return await flow.async_init(DOMAIN, context={"source": SOURCE_USER})

        async def submit(form, data):
            assert form["type"] == "form", form.get("reason")
            return await flow.async_configure(form["flow_id"], data)

        async def loaded(entry):
            await hass.async_block_till_done()
            assert entry.state is ConfigEntryState.LOADED, entry.state
            return entry.runtime_data.status

        async def invoke(entity_id, action, **args):
            await hass.services.async_call(entity_id.split(".")[0], action,
                                          {"entity_id": entity_id, **args}, blocking=True)
            await hass.async_block_till_done()

        if case == "single_restart":
            entry, = entries.async_entries(DOMAIN)
            status = await loaded(entry)
            assert status._thermostat_type == "single" and status._prefs.away == 22
            assert (await store.async_load())["bindings"]["thermostat_type"] == "single"
            assert not calls
            # A different interface is available, but it must be accepted in Reconfigure.
            assert "target_temp_low" not in status._unit().attributes
            ctx = {"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
            done = await submit(await flow.async_init(DOMAIN, context=ctx), SETTINGS)
            assert done["reason"] == "reconfigure_successful"
            status = await loaded(entry)
            assert status._thermostat_type == "range" and not calls
            assert "thermostat_type" not in (await store.async_load())["bindings"]
        elif case in ("single", "grid_range"):
            single = case != "grid_range"
            attrs = {"min_temp": 7, "max_temp": 30, "target_temp_step": 1, "current_temperature": 23.1,
                     "supported_features": 1 if single else 2}
            key = "temperature" if single else "target_temp_low"
            if not single:
                attrs["target_temp_high"] = 29

            def report(value, **extra):
                hass.states.async_set("climate.fixture", "heat", attrs | {key: value} | extra)

            report(24)
            form = await start()
            for extra in ({"target_temp_step": 0}, {"temperature_unit": "°F"}, {"max_temp": 18},
                          {"supported_features": 2 if single else 1}, {"current_temperature": None},
                          {"target_temp_high": 28, "target_temp_low": None}):
                report(24, **extra)
                form = await submit(form, SETTINGS)
                assert form["errors"].get("thermostat") and not calls
            report(24)
            form = await submit(form, SETTINGS)
            assert form["step_id"] == "targets" and not entries.async_entries(DOMAIN), form
            for lang in ("en", "zh-Hans"):
                texts = await translation.async_get_translations(hass, lang, "config", {DOMAIN})
                assert texts["component.bedroom_heat.config.step.targets.data.away"]
            assert {str(k): k.description.get("suggested_value") for k in form["data_schema"].schema} == {
                "home": 24, "away": 22}
            form = await submit(form, {"home": 23, "away": 23})
            assert form["errors"].get("base") and not calls
            result = await submit(form, {"home": 24, "away": 22})
            assert result["type"] == "create_entry", result.get("errors")
            entry = result["result"]
            status = await loaded(entry)
            assert status._thermostat_type == ("single" if single else "range")
            assert status._prefs.away == 22 and not calls
            assert hass.states.is_state(status._mode, "暂停") and hass.states.is_state(status._ai, "仅本地")
            # Keep the default weekday return outside this readback and actual-arrival test.
            eta = (dt_util.utcnow() + timedelta(hours=4)).replace(microsecond=0)
            await invoke(status._eta, "set_value", datetime=eta.isoformat())
            await invoke(status._mode, "select_option", option="自动")
            await invoke(status._departure, "press")
            assert len(calls) == 1 and calls[0][2][key] == 22, calls
            report(22)
            await hass.async_block_till_done()
            assert not status._setback
            # A warm bedroom needs the regular return setting, without a temporary raise.
            hass.states.async_set("sensor.bedroom", "23.1", {"unit_of_measurement": "°C"})
            await hass.async_block_till_done()
            await invoke(status._arrival, "press")
            assert [p[2][key] for p in calls] == [22, 24], calls
            for domain, service, data in calls:
                assert (domain, service) == ("climate", "set_temperature")
                assert set(data) == ({"entity_id", key} if single else {"entity_id", key, "target_temp_high"})
                assert single or data["target_temp_high"] == 29
            report(24)
            await hass.async_block_till_done()
            await invoke(status._mode, "select_option", option="暂停")
            assert not status._trip and len(calls) == 2
        elif case == "learning_restart":
            entry, = entries.async_entries(DOMAIN)
            status = await loaded(entry)
            assert status._learning_mode == "adaptive" and status._generation == 1 and not calls
            saved = await store.async_load()
            assert saved["samples"] == 7 and len(saved["completed"]) == 6
            assert hass.states.is_state(status._mode, "paused")
            # Old records are still present, but the new generation cannot consult them.
            await invoke(status._mode, "select_option", option="automatic")
            eta = (dt_util.utcnow() + timedelta(minutes=120)).replace(microsecond=0)
            await invoke(status._eta, "set_value", datetime=eta.isoformat())
            await invoke(status._departure, "press")
            attrs = hass.states.get(status.entity_id).attributes
            assert attrs["heating_rate_samples"] == 0 and attrs["learning_status"] == "collecting"
            assert attrs["standard_lead_minutes"] == 60 and attrs["adaptive_adjustment_minutes"] == 0
            assert not calls
        elif case in ("learning", "adaptive_start"):
            result = await submit(await start(), DEVICES | {"preheat_cap": 25.5})
            entry = result["result"]
            status = await loaded(entry)
            assert status._learning_mode == "standard"
            options = entries.options

            async def open_learning():
                f = await options.async_init(entry.entry_id)
                f = await options.async_configure(f["flow_id"], {})
                f = await options.async_configure(f["flow_id"], {
                    "start": "17:00:00", "switch": "22:00:00", "wake": "08:00:00",
                    "first_priority": "living_room", "second_priority": "bedroom"})
                assert f["step_id"] == "comfort"
                values = {str(k): (k.description or {}).get("suggested_value") for k in f["data_schema"].schema}
                assert values["learning_mode"] == status._learning_mode and not values.get("reset_learning")
                return f, values

            form, values = await open_learning()
            for language in ("en", "zh-Hans"):
                strings = await translation.async_get_translations(hass, language, "selector", {DOMAIN})
                for mode in ("standard", "observe", "adaptive"):
                    assert strings["component.bedroom_heat.selector.learning_mode.options." + mode]
            done = await options.async_configure(form["flow_id"], values | {"learning_mode": "observe"})
            assert done["type"] == "create_entry"
            status = await loaded(entry)
            assert status._learning_mode == "observe" and not calls
            assert hass.states.get(status.entity_id).attributes["learning_mode"] == "observe"
            form, values = await open_learning()
            await invoke(status._mode, "select_option", option="automatic")
            request = {**values, "learning_mode": "adaptive", "reset_learning": True}
            blocked = await options.async_configure(form["flow_id"], request)
            assert blocked["errors"]["base"] == "busy" and status._generation == 0
            await invoke(status._mode, "select_option", option="paused")
            saved = await store.async_load()
            await store.async_save({**saved, "samples": 7, "completed": previous_runs(status)})
            if case == "adaptive_start":
                request["reset_learning"] = False
            done = await options.async_configure(form["flow_id"], request)
            assert done["type"] == "create_entry" and "reset_learning" not in entry.options
            status = await loaded(entry)
            assert status._generation == int(case == "learning") and status._learning_mode == "adaptive" and not calls
            assert len(status._records.completed) == 6 and status._samples == 7
            form, _ = await open_learning()
            options.async_abort(form["flow_id"])
            if case == "adaptive_start":
                await invoke(status._mode, "select_option", option="automatic")
                eta = (dt_util.utcnow() + timedelta(minutes=55)).replace(microsecond=0)
                await invoke(status._eta, "set_value", datetime=eta.isoformat())
                await invoke(status._departure, "press")
                attrs = hass.states.get(status.entity_id).attributes
                assert attrs["learning_status"] == "applied" and attrs["verified_predictions"] == 3
                assert attrs["heating_rate_samples"] == 6 and attrs["heating_rate_c_per_hour"] == 2
                assert attrs["standard_lead_minutes"] == 60 and attrs["suggested_lead_minutes"] == 50
                assert attrs["adaptive_adjustment_minutes"] == -10 and not calls
                assert not any(key in attrs for key in ("issued_at", "profile", "weather_adjustment"))
                # Cross the adjusted boundary, while still earlier than an actual return.
                eta -= timedelta(minutes=6)
                await invoke(status._eta, "set_value", datetime=eta.isoformat())
                assert len(calls) == 1 and calls[0][2]["target_temp_low"] == 24
                saved = await store.async_load()
                note = saved["observations"]["scheduled"]["conditions"]["adaptation"]
                assert note["adjustment"] == -10 and not saved["trip"]["learn"]
        elif case in ("fine_grid", "native_precision"):
            attrs = {"min_temp": 7, "max_temp": 30, "target_temp_step": 0.25, "current_temperature": 23.1,
                     "supported_features": 1, "temperature": 24}
            if case == "native_precision":
                device = await add_native_thermostat(hass, calls)
                unit = device.entity_id
                assert hass.states.get(unit).attributes["target_temp_step"] == 0.25
            else:
                unit = "climate.fixture"
                hass.states.async_set(unit, "heat", attrs)
            result = await submit(await start(), SETTINGS | {"thermostat": unit})
            entry = result["result"]
            await loaded(entry)
            options = entries.options
            f = await options.async_init(entry.entry_id)
            f = await options.async_configure(f["flow_id"], {})
            f = await options.async_configure(f["flow_id"], {
                "start": "17:00:00", "switch": "22:00:00", "wake": "08:00:00",
                "first_priority": "living_room", "second_priority": "bedroom"})
            step = 0.5 if case == "native_precision" else 0.25
            steps = {str(k): spec.config["step"] for k, spec in f["data_schema"].schema.items()
                     if str(k) in ("away", "home")}
            assert steps == {"away": step, "home": step}, steps
            temps = {"away": 21.25, "home": 23.75, "sleep_low": 22, "sleep_high": 23, "cold_line": 0, "cold_add": 0,
                     "living_limit": 25, "bedroom_limit": 25.2, "manual_minutes": 30}
            if case == "fine_grid":
                hass.states.async_set(unit, "heat", attrs | {"target_temp_step": 1})
            f = await options.async_configure(f["flow_id"], temps)
            assert f["errors"]["base"] == "device_limits" and not calls
            if case == "fine_grid":
                hass.states.async_set(unit, "heat", attrs)
            else:
                temps.update(away=21.5, home=24)
            result = await options.async_configure(f["flow_id"], temps)
            assert result["type"] == "create_entry", result.get("errors")
            status = await loaded(entry)
            assert status._prefs.home == temps["home"] and status._prefs.away == temps["away"] and not calls
            if case == "native_precision":
                assert status._unit().attributes["target_temp_step"] == 0.5
                await status._write_range(21.25, 30)
                assert not calls
                eta = (dt_util.utcnow() + timedelta(hours=4)).replace(microsecond=0)
                await invoke(status._eta, "set_value", datetime=eta.isoformat())
                await invoke(status._mode, "select_option", option=status._automatic)
                await invoke(status._departure, "press")
                assert calls == [21.5] and status._trip and not status._setback
                assert hass.states.get(unit).attributes["temperature"] == 21.5
                await invoke(status._arrival, "press")
                assert calls == [21.5, 24] and not status._trip and not status._setback
                assert hass.states.get(unit).attributes["temperature"] == 24
                # The user can set 24.25 on the device while HA still shows 24.
                # A rounded match must not be taken as permission to overwrite it.
                device._attr_precision = 1
                await invoke(unit, "set_temperature", temperature=24.25)
                assert hass.states.get(unit).attributes["temperature"] == 24
                await status._write_range(21, 30)
                assert calls == [21.5, 24, 24.25], calls
        elif case in ("localized", "localized_restart"):
            hass.states.async_set("weather.fixture", "cloudy", {"temperature": -10, "temperature_unit": "°C"})
            hass.states.async_set("humidifier.fixture", "on", HUMIDIFIER)
            devices = {**DEVICES, "weather": "weather.fixture", "humidifier": "humidifier.fixture",
                       "preheat_cap": 25.5}
            if case == "localized":
                result = await submit(await start(), devices)
                entry = result["result"]
            else:
                entry, = entries.async_entries(DOMAIN)
                await hass.config.async_update(language="zh-Hans")
                await hass.async_block_till_done()
                # Both status entities started before the first reload. A stale
                # cancellation of a fired startup listener logs a core error.
                with TestCase().assertNoLogs("homeassistant.core", level="ERROR"):
                    assert await entries.async_reload(entry.entry_id)
                    await hass.async_block_till_done()
            status = await loaded(entry)
            assert entry.data.get("localized_entities") is True
            runtime = entry.runtime_data
            entities = {**runtime.controls, **runtime.humidifier, "heating_status": status,
                        "humidifier_status": runtime.humidifier_status}
            registry = entity_registry.async_get(hass)
            chinese = case == "localized_restart"
            assert hass.config.language == ("zh-Hans" if chinese else "en")
            assert registry.async_get(status._mode).original_name == ("温控模式" if chinese else "Heating control")
            notifications = []

            async def notify(call):
                notifications.append(dict(call.data))

            hass.services.async_register("persistent_notification", "create", notify)
            status._alert("已暂停", status._now())
            status._alert("夜间恢复原设定未获确认 · 本次停止 · 调控前为 24.5°C low", status._now())
            await hass.async_block_till_done()
            notice, = notifications
            assert notice["notification_id"] == "bedroom_heat_alert"
            assert "24.5" in notice["message"] and ("低" if chinese else "Low") in notice["message"]
            assert ("未获确认" if chinese else "confirm") in notice["message"].lower()
            assert ("卧室" if chinese else "Bedroom Heat") in notice["title"]
            for language in ("en", "zh-Hans"):
                errors = await translation.async_get_translations(hass, language, "exceptions", {DOMAIN})
                assert errors[f"component.{DOMAIN}.exceptions.enable_controls.message"]
                texts = await translation.async_get_translations(hass, language, "entity", {DOMAIN})
                for key, entity in entities.items():
                    record = registry.async_get(entity.entity_id)
                    assert record.translation_key == key and record.has_entity_name, key
                    domain = entity.entity_id.split(".")[0]
                    prefix = f"component.{DOMAIN}.entity.{domain}.{key}"
                    assert texts[prefix + ".name"]
                    for option in getattr(entity, "options", []) or []:
                        assert texts[prefix + ".state." + option], (language, key, option)
                assert texts[f"component.{DOMAIN}.entity.select.control.state.automatic"] == (
                    "Automatic" if language == "en" else "自动")
            assert hass.states.is_state(status._mode, "paused") and hass.states.is_state(status._ai, "local")
            assert hass.states.is_state(status.entity_id, "paused")
            assert hass.states.is_state(runtime.humidifier_status.entity_id, "off")
            assert status.can_reconfigure() and not calls
            if case == "localized":
                for provider, key in (("anthropic", "claude"), ("openai_conversation", "openai")):
                    task = registry.async_get_or_create("ai_task", provider, key, suggested_object_id=key)
                    hass.states.async_set(task.entity_id, "unknown", {"supported_features": 1})
                assert not status._ai_entities("local") and not status._ai_entities("Claude")
                assert status._ai_entities("openai") == ["ai_task.openai", "ai_task.claude"]
                assert status._ai_entities("claude") == ["ai_task.claude", "ai_task.openai"]
                await invoke(entities["window_type"].entity_id, "select_option", option="low_e")
                assert entry.options["window_type"] == "Low-E"
                await invoke(entities["humidifier_control"].entity_id, "select_option", option="record_only")
                await runtime.humidifier_status.evaluate()
                hs = hass.states.get(runtime.humidifier_status.entity_id)
                assert hs.attributes["window_type"] == "low_e" and not calls
                await invoke(status._ai, "select_option", option="claude")
                assert not status.can_reconfigure() and entry.options["ai"] == "Claude"
                await invoke(status._ai, "select_option", option="local")
                hass.states.async_set("climate.fixture", "heat", {
                    "current_temperature": 23.0, "target_temp_low": 24.0, "target_temp_high": 31})
                await invoke(status._mode, "select_option", option="automatic")
                assert status._automatic_heat() and not status.can_reconfigure()
                await invoke(status._departure, "press")
                assert len(calls) == 1 and calls[0][2]["target_temp_low"] == 21.5, calls
                assert hass.states.get(status.entity_id).attributes["presence"] == "away"
                hass.states.async_set("climate.fixture", "heat", {
                    "current_temperature": 23.0, "target_temp_low": 21.5, "target_temp_high": 31})
                await hass.async_block_till_done()
                await invoke(status._mode, "select_option", option="paused")
                assert not status._automatic_heat()
                await invoke(entities["humidifier_control"].entity_id, "select_option", option="off")
                entity_registry.async_get(hass).async_update_entity(status._mode, new_entity_id="select.renamed_mode")
                await loaded(entry)
            else:
                assert status._mode == "select.renamed_mode"
                assert hass.states.is_state(entities["window_type"].entity_id, "low_e")
                assert entry.options["control"] == "暂停" and entry.options["ai"] == "仅本地"
                assert not calls
        elif case == "localized_upgrade":
            entry = (await submit(await start(), SETTINGS))["result"]
            status = await loaded(entry)
            registry = entity_registry.async_get(hass)
            registry.async_update_entity(status._mode, new_entity_id="select.custom_heating")
            # Simulate an existing entry saved before the display setting existed.
            await loaded(entry)
            entries.async_update_entry(entry, data={k: v for k, v in entry.data.items() if k != "localized_entities"})
            assert await entries.async_reload(entry.entry_id)
            status = await loaded(entry)
            original_id = status.entity_id
            assert hass.states.is_state(status._mode, "暂停") and hass.states.is_state(original_id, "已暂停")
            ctx = {"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
            form = await flow.async_init(DOMAIN, context=ctx)
            field = next(k for k in form["data_schema"].schema if str(k) == "localized_entities")
            assert field.default() is False
            await invoke(status._ai, "select_option", option="Claude")
            form = await submit(form, SETTINGS | {"localized_entities": True})
            assert form["errors"]["base"] == "busy" and "localized_entities" not in entry.data
            await invoke(status._ai, "select_option", option="仅本地")
            for localized in (True, False):
                result = await submit(form, SETTINGS | {"localized_entities": localized})
                assert result["reason"] == "reconfigure_successful", result
                status = await loaded(entry)
                assert status._mode == "select.custom_heating" and status.entity_id == original_id
                assert hass.states.is_state(status._mode, "paused" if localized else "暂停")
                assert hass.states.is_state(original_id, "paused" if localized else "已暂停")
                assert status.can_reconfigure() and not calls
                if localized:
                    form = await flow.async_init(DOMAIN, context=ctx)
        elif case == "preferences":
            hass.states.async_set("weather.fixture", "cloudy", {"temperature": -10, "temperature_unit": "°C"})
            hass.states.async_set("humidifier.fixture", "on", HUMIDIFIER)
            devices = SETTINGS | {"weather": "weather.fixture", "humidifier": "humidifier.fixture", "preheat_cap": 24.5}
            result = await submit(await start(), devices)
            entry = result["result"]
            status = await loaded(entry)
            options = entries.options
            form = await options.async_init(entry.entry_id)
            assert form["step_id"] == "init"

            async def check_labels(current):
                for language in ("en", "zh-Hans"):
                    texts = await translation.async_get_translations(hass, language, "options", {DOMAIN})
                    prefix = "component.bedroom_heat.options.step." + current["step_id"] + ".data."
                    for field in current["data_schema"].schema:
                        assert texts[prefix + str(field)]
                    assert texts["component.bedroom_heat.options.error.busy"]
                    if current["step_id"] == "comfort":
                        description = texts["component.bedroom_heat.options.step.comfort.description"]
                        assert "24.5" in description.format(**current["description_placeholders"])

            await check_labels(form)
            for language in ("en", "zh-Hans"):
                texts = await translation.async_get_translations(hass, language, "selector", {DOMAIN})
                for room in ("living_room", "bedroom"):
                    assert texts["component.bedroom_heat.selector.priority.options." + room]
            weekly = {"mon": "16:45:00", "sat": "12:15:00"}
            window = {"start": "21:05:00", "switch": "01:15:00", "wake": "09:15:00",
                      "first_priority": "bedroom", "second_priority": "living_room"}
            temps = {"away": 20.0, "home": 23.0, "sleep_low": 21.0, "sleep_high": 22.5, "cold_line": -5, "cold_add": 1,
                     "living_limit": 23.5, "bedroom_limit": 24.3, "manual_minutes": 45}

            async def step(data):
                return await options.async_configure(form["flow_id"], data)

            form = await step(weekly)
            assert form["step_id"] == "night"
            await check_labels(form)
            form = await step({**window, "switch": "12:45:00"})
            assert form["errors"].get("base") and form["step_id"] == "night", form
            form = await step(window)
            assert form["step_id"] == "comfort" and not entry.options.get("preferences")
            assert form["description_placeholders"]["preheat_cap"] == "24.5"
            assert suggested(form, "cold_line", "cold_add") == [0, 0]
            await check_labels(form)
            form = await step(temps | {"sleep_high": 21.0})
            assert form["errors"].get("base") and not entry.options.get("preferences")
            form = await step(temps | {"home": 22.5, "away": 22.5})
            assert form["errors"].get("base") and not calls
            form = await step(temps | {"home": 25})
            assert form["errors"]["base"] == "invalid_home" and not calls
            attrs = dict(hass.states.get("climate.fixture").attributes)
            hass.states.async_set("climate.fixture", "heat", attrs | {"min_temp": 21})
            form = await step(temps)
            assert form["errors"]["base"] == "device_limits" and not entry.options.get("preferences")
            hass.states.async_set("climate.fixture", "heat", attrs)
            await invoke(entry.runtime_data.humidifier["window_type"].entity_id, "select_option", option="Low-E")
            await invoke(status._mode, "select_option", option="自动")
            form = await step(temps)
            assert form["errors"]["base"] == "busy" and not entry.options.get("preferences")
            await invoke(status._mode, "select_option", option="暂停")
            done = await step(temps)
            assert done["type"] == "create_entry", done
            changed = await loaded(entry)
            assert changed is not status and not calls and entry.options["window_type"] == "Low-E"
            assert changed._prefs.away == 20 and changed._prefs.home == 23 and changed._prefs.manual_minutes == 45
            assert hass.states.is_state(changed._mode, "暂停") and hass.states.is_state(changed._ai, "仅本地")
            assert entry.options["preferences"]["returns"] == {"mon": "16:45", "sat": "12:15"}
            assert [entry.options["preferences"][key] for key in ("cold_line", "cold_add")] == [-5, 1]
            assert [changed._prefs.tonight(low).sleep_high for low in (-4.5, -5)] == [22.5, 23.5]
            # A new thermostat must also support the saved home and away pair.
            ctx = {"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
            hass.states.async_set("climate.other", "heat", attrs | {"min_temp": 20.5})
            bad = await submit(await flow.async_init(DOMAIN, context=ctx), devices | {"thermostat": "climate.other"})
            assert bad["errors"]["thermostat"] == "device_limits" and not calls
            flow.async_abort(bad["flow_id"])
            form = await options.async_init(entry.entry_id)
            assert {str(k): k.description.get("suggested_value") for k in form["data_schema"].schema
                    if k.description and k.description.get("suggested_value")} == weekly
            # An intentionally empty week disables routine preheating. Cancelling before Save preserves it.
            form = await step({})
            options.async_abort(form["flow_id"])
            assert len(entry.options["preferences"]["returns"]) == 2
            form = await options.async_init(entry.entry_id)
            form = await step({})
            form = await step(window)
            assert suggested(form, "cold_line", "cold_add") == [-5, 1]
            done = await step(temps)
            assert done["type"] == "create_entry"
            changed = await loaded(entry)
            assert entry.options["preferences"]["returns"] == {} and not calls
            await invoke(changed._mode, "select_option", option="自动")
            await invoke(changed._departure, "press")
            assert changed._trip and changed._due(changed._trip.left) is None
            assert len(calls) == 1 and calls[0][:2] == ("climate", "set_temperature"), calls
            assert calls[0][2]["target_temp_low"] == 20 and calls[0][2]["target_temp_high"] == 31
            hass.states.async_set("climate.fixture", "heat", {
                "current_temperature": 21.0, "target_temp_low": 20.0, "target_temp_high": 31})
            await hass.async_block_till_done()
            await invoke(changed._arrival, "press")
            assert [p[2]["target_temp_low"] for p in calls] == [20, 23], calls
        elif case == "preferences_guards":
            result = await submit(await start(), SETTINGS)
            entry = result["result"]
            status = await loaded(entry)
            options = entries.options

            async def comfort_form():
                form = await options.async_init(entry.entry_id)
                form = await options.async_configure(form["flow_id"], {"fri": "18:00:00"})
                return await options.async_configure(form["flow_id"], {
                    "start": "19:00:00", "switch": "22:30:00", "wake": "07:00:00",
                    "first_priority": "living_room", "second_priority": "bedroom"})

            comfort = {"away": 21, "home": 25, "sleep_low": 22, "sleep_high": 23, "cold_line": 0, "cold_add": 0,
                       "living_limit": 24, "bedroom_limit": 25, "manual_minutes": 60}
            form = await comfort_form()
            old = await store.async_load()
            await store.async_save(old | {"night_erv": {"want": "on"}})
            blocked = await options.async_configure(form["flow_id"], comfort)
            assert blocked["errors"]["base"] == "busy" and "preferences" not in entry.options
            await store.async_save(old)
            done = await options.async_configure(form["flow_id"], comfort)
            assert done["type"] == "create_entry"
            status = await loaded(entry)
            assert status._prefs.home == 25
            # Unused cold-night settings are not stored: 1.16.0b6 rejects preferences it does not know.
            assert not {"cold_line", "cold_add"} & set(entry.options["preferences"])
            ctx = {"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
            form = await submit(await flow.async_init(DOMAIN, context=ctx), SETTINGS | {"preheat_cap": 24})
            assert form["errors"]["preheat_cap"] == "below_home"
            draft = await comfort_form()
            assert suggested(draft, "cold_line", "cold_add") == [0, 0]
            done = await submit(form, SETTINGS | {"thermostat": "climate.other"})
            assert done["reason"] == "reconfigure_successful"
            await loaded(entry)
            stale = await options.async_configure(draft["flow_id"], comfort | {"home": 24})
            assert stale["type"] == "abort" and stale["reason"] == "changed"
            assert entry.options["preferences"]["home"] == 25 and not calls
        elif case == "preferences_restart":
            entry, = entries.async_entries(DOMAIN)
            status = await loaded(entry)
            assert status._prefs.home == 23 and status._prefs.away == 20 and status._prefs.manual_minutes == 45
            assert (status._prefs.cold_line, status._prefs.cold_add) == (-5, 1)
            assert not entry.options["preferences"]["returns"] and entry.options["window_type"] == "Low-E"
            assert not calls, calls
        elif case == "restart":
            entry, = entries.async_entries(DOMAIN)
            status = await loaded(entry)
            assert status._trip and status._samples == 3
            assert hass.states.is_state(status._mode, "自动")
            assert status._due(status._trip.left) == status._trip.due
            assert not calls
            await invoke(status._mode, "select_option", option="暂停")
            assert not status._trip
        elif case == "yaml_single":
            assert (await start())["reason"] == "yaml_active" and not calls
            hass.states.async_set("climate.fixture", "heat", {"temperature": 24, "current_temperature": 22.3,
                                  "target_temp_step": 1, "min_temp": 7, "max_temp": 30, "supported_features": 1})
            await invoke("input_select.bedroom_heat_control", "select_option", option="自动")
            await invoke("input_button.bedroom_heat_departure", "press")
            assert calls == [("climate", "set_temperature", {"entity_id": "climate.fixture", "temperature": 22})]
            saved = await store.async_load()
            assert saved["bindings"]["thermostat_type"] == "single"
            assert saved["learning_mode"] == "observe" and saved["learning_generation"] == 2
        elif case in ("yaml_preferences", "yaml_localized"):
            assert (await start())["reason"] == "yaml_active" and not calls
            if case == "yaml_localized":
                control, = [s for s in hass.states.async_all("sensor") if "learned_trips" in s.attributes]
                assert control.state == "paused"
            await invoke("input_select.bedroom_heat_control", "select_option", option="自动")
            await invoke("input_button.bedroom_heat_departure", "press")
            assert len(calls) == 1 and calls[0][2]["target_temp_low"] == 20
            if case == "yaml_localized":
                assert hass.states.get(control.entity_id).attributes["presence"] == "away"
            saved = await store.async_load()
            assert saved["preferences"]["returns"] == {"fri": "16:30"}
            assert saved["preferences"]["home"] == 23 and saved["preferences"]["manual_minutes"] == 45
            assert saved["preferences"]["cold_add"] == 0.5 and "cold_line" not in saved["preferences"]
        elif case in ("yaml", "rollback"):
            assert (await start())["reason"] == "yaml_active"
            control = next(s for s in hass.states.async_all("sensor")
                           if "已学习行程数" in s.attributes)
            if case == "yaml":
                await store.async_save({"samples": 7, "bindings": {**DEVICES, "erv_switch": None}})
                await asyncio.to_thread((ROOT / "status-id").write_text, control.entity_id)
            else:
                assert control.attributes["已学习行程数"] == 7 and not calls
                assert control.attributes["居住状态"] == "有人在家"
        elif case == "migrate":
            assert (await store.async_load())["samples"] == 7
            result = await submit(await start(), SETTINGS | {"reuse_helpers": True})
            assert result["type"] == "create_entry", result.get("errors")
            status = await loaded(result["result"])
            assert status._samples == 7 and status._mode == "input_select.bedroom_heat_control"
            assert status.entity_id == await asyncio.to_thread((ROOT / "status-id").read_text)
            assert not hass.states.async_all("select")
            await invoke("input_button.bedroom_heat_arrival", "press")
            assert status._presence.state == "home" and not calls
            # Remove only the test entry. Its YAML controls and idle Store must remain.
            await entries.async_remove(result["result"].entry_id)
            await hass.async_block_till_done()
            assert hass.states.is_state(status._mode, "暂停") and not calls
        elif case == "humidity_features":
            from unittest.mock import patch

            from custom_components.bedroom_heat.config import vol

            registry = entity_registry.async_get(hass)
            options = ("home_humidity_boost", "humidity_return", "water_learning")
            enabled = dict.fromkeys(options, True)
            hass.states.async_set("weather.fixture", "sunny", {"temperature": 8.0, "temperature_unit": "°C"})
            for action in ("set_mode", "set_humidity", "turn_on", "turn_off"):
                hass.services.async_register("humidifier", action, command)

            def register(domain, name, uid):
                item = registry.async_get_or_create(domain, "fixture", uid, suggested_object_id=name)
                if domain == "humidifier":
                    hass.states.async_set(item.entity_id, "on", HUMIDIFIER)
                else:
                    hass.states.async_set(item.entity_id, "47", {"unit_of_measurement": "%"})
                return item

            unit = register("humidifier", "fixture", "first_unit")
            room = register("sensor", "room_rh", "first_room")
            tank = register("sensor", "tank", "first_tank")
            choice = SETTINGS | {"weather": "weather.fixture", "humidifier": unit.entity_id}
            inputs = {"bedroom_humidity_sensor": room.entity_id, "water_level_sensor": tank.entity_id}
            selected = choice | inputs | enabled
            form = await start()
            schema = form["data_schema"]
            for option in options:
                assert schema(choice | inputs)[option] is False
                for bad in ({option: "true"}, {option: 1}, {f"{option}_ids": [unit.id, tank.id]}):
                    with TestCase().assertRaises(vol.Invalid):
                        schema(choice | inputs | bad)
                form = await submit(form, choice | {"bedroom_humidity_sensor": room.entity_id, option: True})
                assert form["errors"].get(option) == "needs_water_level", form.get("errors")
            for option in options[:2]:
                form = await submit(form, choice | {"water_level_sensor": tank.entity_id, option: True})
                assert form["errors"].get(option) == "needs_bedroom_humidity", form.get("errors")
            hass.states.async_set("sensor.temporary", "55", {"unit_of_measurement": "%"})
            disabled = register("sensor", "disabled", "disabled")
            registry.async_update_entity(disabled.entity_id, disabled_by=entity_registry.RegistryEntryDisabler.USER)
            for bad in ("sensor.temporary", disabled.entity_id):
                form = await submit(form, selected | {"water_level_sensor": bad})
                assert all(form["errors"].get(k) == "humidity_registration_required" for k in options)
                assert not entries.async_entries(DOMAIN) and not calls

            # Replacing a registered tank under the same entity ID during the
            # extra temperature step must invalidate all three permissions.
            hass.states.async_set("climate.other", "heat", {
                "min_temp": 7, "max_temp": 30, "target_temp_step": 1, "current_temperature": 23.1,
                "supported_features": 1, "temperature": 24})
            form = await submit(form, selected | {"thermostat": "climate.other"})
            assert form["step_id"] == "targets", form.get("errors")
            hass.states.async_remove(tank.entity_id)
            registry.async_remove(tank.entity_id)
            new_tank = register("sensor", "tank", "replacement")
            assert new_tank.id != tank.id and new_tank.entity_id == tank.entity_id
            form = await submit(form, {"home": 24, "away": 22})
            assert all(form["errors"].get(k) == "humidity_binding_changed" for k in options)
            assert not entries.async_entries(DOMAIN) and not calls

            done = await submit(form, selected)
            assert done["type"] == "create_entry", done.get("errors")
            entry = done["result"]
            await loaded(entry)
            assert entry.data["away_manual_mode"] is False
            assert all(entry.data[k] is True for k in options)
            for key in options[:2]:
                assert entry.data[f"{key}_ids"] == [unit.id, room.id, new_tank.id]
            assert entry.data["water_learning_ids"] == [unit.id, new_tank.id]
            ctx = {"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
            form = await flow.async_init(DOMAIN, context=ctx)
            # Simulate a borrowed speed while heating itself is already paused.
            with patch.object(type(entry.runtime_data.humidifier_status), "borrowed_speed", True):
                form = await submit(form, choice | inputs)
                assert form["errors"].get("base") == "busy" and entry.data["home_humidity_boost"]
            other = register("humidifier", "other", "other_unit")
            form = await submit(form, selected | {"humidifier": other.entity_id})
            assert all(form["errors"].get(k) == "humidity_binding_changed" for k in options)
            hass.states.async_remove(room.entity_id)
            registry.async_remove(room.entity_id)
            new_room = register("sensor", "room_rh", "new_room")
            assert new_room.id != room.id and new_room.entity_id == room.entity_id
            form = await submit(form, selected)
            assert all(form["errors"].get(k) == "humidity_binding_changed" for k in options[:2])
            assert "water_learning" not in form["errors"] and not calls
            # Learning alone needs no room or speed permission.
            done = await submit(form, choice | {"water_level_sensor": new_tank.entity_id, "water_learning": True})
            assert done["reason"] == "reconfigure_successful", done
            await loaded(entry)
            assert entry.data["water_learning_ids"] == [unit.id, new_tank.id]
            for key in options[:2]:
                assert key not in entry.data and f"{key}_ids" not in entry.data
            # Either control may be enabled without opting in to learning or the other control.
            for option in options[:2]:
                done = await submit(await flow.async_init(DOMAIN, context=ctx), choice | inputs | {option: True})
                assert done["reason"] == "reconfigure_successful", done
                await loaded(entry)
                assert entry.data[f"{option}_ids"] == [unit.id, new_room.id, new_tank.id]
                assert all(entry.data[k] is False and f"{k}_ids" not in entry.data for k in options if k != option)
                assert entry.data["away_manual_mode"] is False and not calls
        elif case == "humidifier":
            hass.states.async_set("humidifier.fixture", "on", HUMIDIFIER)
            hass.states.async_set("weather.fixture", "cloudy", {"temperature": -10.0, "temperature_unit": "°C"})
            choice = SETTINGS | {"weather": "weather.fixture", "humidifier": "humidifier.fixture"}
            rh, water = "sensor.bedroom_rh", "sensor.tank"
            percent = {"unit_of_measurement": "%"}
            hass.states.async_set(rh, "47.5", percent | {"device_class": "humidity"})
            hass.states.async_set(water, "0", percent)  # Zero is valid and some tanks have no device class.
            hass.states.async_set("sensor.battery", "90", percent | {"device_class": "battery"})
            hass.states.async_set("sensor.restored", "52", percent | {"restored": True})
            hass.states.async_set("sensor.invalid", "nan", percent)
            hass.states.async_set("sensor.high", "101", percent)
            inputs = {"bedroom_humidity_sensor": rh, "water_level_sensor": water}
            registry = entity_registry.async_get(hass)
            hass.services.async_register("notify", "send_message", command)

            def register_room(uid):
                hass.states.async_remove(rh)
                if registry.async_get(rh):
                    registry.async_remove(rh)
                item = registry.async_get_or_create("sensor", "fixture", uid, suggested_object_id="bedroom_rh")
                assert item.entity_id == rh
                hass.states.async_set(rh, "47.5", percent | {"device_class": "humidity"})
                return item

            def phone(name, uid, platform="mobile_app", state="unknown", **attrs):
                item = registry.async_get_or_create("notify", platform, uid, suggested_object_id=name)
                hass.states.async_set(item.entity_id, state, attrs)
                return item

            mobile = phone("fixture_phone", "first")
            recipient = {"refill_notify": mobile.entity_id}
            group = phone("fixture_group", "fixture_group", platform="group")
            offline = phone("offline", "offline", state="unavailable")
            restored = phone("restored", "restored", restored=True)
            disabled = phone("disabled", "disabled")
            registry.async_update_entity(disabled.entity_id, disabled_by=entity_registry.RegistryEntryDisabler.USER)
            hass.states.async_set("notify.unregistered", "unknown")
            form = await start()
            from custom_components.bedroom_heat.config import vol

            assert "refill_notify" not in form["data_schema"](choice | inputs)
            assert form["data_schema"](choice | inputs)["away_manual_mode"] is False
            phone_selector = next(v for k, v in form["data_schema"].schema.items() if str(k) == "refill_notify")
            assert not phone_selector.config["multiple"]
            filters = phone_selector.config["filter"]
            assert len(filters) == 1 and filters[0]["integration"] == "mobile_app"
            assert filters[0]["domain"] in ("notify", ["notify"])
            for bad in ({"away_humidity_floor": True}, {"away_humidity_floor": 0},
                        {"away_humidity_floor": 95}, {"refill_notification": "false"},
                        {"away_manual_mode": "false"}, {"away_manual_mode": 1},
                        {"away_manual_ids": [None, None]},
                        {"refill_notify": [mobile.entity_id]}, {"refill_notify_id": mobile.id}):
                with TestCase().assertRaises(vol.Invalid):
                    form["data_schema"](choice | inputs | bad)
            for invalid in (group.entity_id, offline.entity_id, restored.entity_id, disabled.entity_id,
                            "notify.unregistered", "notify.missing", "notify.notify", "sensor.bedroom"):
                form = await submit(form, choice | inputs | {"refill_notify": invalid})
                assert form["errors"].get("refill_notify") == "invalid_refill_phone", form.get("errors")
                assert not entries.async_entries(DOMAIN) and not calls
            for change, field, error in (
                (SETTINGS | inputs, "bedroom_humidity_sensor", "needs_humidifier"),
                (choice | {"away_manual_mode": True}, "away_manual_mode", "needs_bedroom_humidity"),
                (SETTINGS | inputs | {"away_manual_mode": True}, "bedroom_humidity_sensor", "needs_humidifier"),
                (SETTINGS | inputs | {"humidifier": "humidifier.fixture", "away_manual_mode": True},
                 "humidifier", "needs_weather"),
                (choice | {"refill_notification": True}, "refill_notification", "needs_water_level"),
                (choice | recipient, "refill_notify", "needs_water_level"),
                (choice | {"water_level_sensor": rh}, "water_level_sensor", "water_percent"),
                (choice | {"water_level_sensor": "sensor.high"}, "water_level_sensor", "water_percent"),
                (choice | {"water_level_sensor": "sensor.battery"}, "water_level_sensor", "water_percent"),
                (choice | {"bedroom_humidity_sensor": "sensor.battery"}, "bedroom_humidity_sensor", "humidity_percent"),
                (choice | {"bedroom_humidity_sensor": "sensor.restored"}, "bedroom_humidity_sensor", "unavailable"),
                (choice | {"bedroom_humidity_sensor": "sensor.invalid"}, "bedroom_humidity_sensor", "humidity_percent"),
                (choice | {"bedroom_humidity_sensor": "sensor.bedroom"}, "bedroom_humidity_sensor", "humidity_percent"),
                (choice | inputs | {"water_level_sensor": rh}, "water_level_sensor", "duplicate_humidity"),
                (choice | inputs | {"away_humidity_floor": 40.25}, "away_humidity_floor", "invalid_humidity_floor"),
            ):
                form = await submit(form, change)
                assert form["errors"].get(field) == error, form.get("errors")
                assert not entries.async_entries(DOMAIN) and not calls
            # The extra thermostat confirmation must not silently accept a different phone.
            hass.states.async_set("climate.other", "heat", {
                "min_temp": 7, "max_temp": 30, "target_temp_step": 1, "current_temperature": 23.1,
                "supported_features": 1, "temperature": 24})
            form = await submit(form, choice | inputs | recipient | {"thermostat": "climate.other"})
            assert form["step_id"] == "targets", form.get("errors")
            hass.states.async_remove(mobile.entity_id)
            registry.async_remove(mobile.entity_id)
            replacement = phone("fixture_phone", "second")
            assert replacement.entity_id == mobile.entity_id and replacement.id != mobile.id
            form = await submit(form, {"home": 24, "away": 22})
            assert form["errors"].get("refill_notify") == "refill_phone_changed", form.get("errors")
            assert not entries.async_entries(DOMAIN) and not calls
            # A new registration under the same entity ID invalidates the first step's permission.
            form = await submit(form, choice | inputs | {"away_manual_mode": True, "thermostat": "climate.other"})
            assert form["step_id"] == "targets", form.get("errors")
            room_item = register_room("first_room")
            form = await submit(form, {"home": 24, "away": 22})
            assert form["errors"].get("away_manual_mode") == "manual_mode_changed", form.get("errors")
            assert not entries.async_entries(DOMAIN) and not calls
            result = await submit(form, choice | inputs)
            assert result["type"] == "create_entry", result.get("errors")
            entry = result["result"]
            status = await loaded(entry)
            assert entry.data["away_humidity_floor"] == 40 and entry.data["refill_notification"] is False
            assert entry.data["away_manual_mode"] is False
            assert "away_manual_ids" not in entry.data
            assert not {"refill_notify", "refill_notify_id"}.intersection(entry.data)
            ctx = {"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
            changes = choice | inputs | recipient | {
                "away_humidity_floor": 45.0, "away_manual_mode": True, "refill_notification": True}
            done = await submit(await flow.async_init(DOMAIN, context=ctx), changes)
            assert done["reason"] == "reconfigure_successful", done
            status = await loaded(entry)
            assert type(entry.data["away_humidity_floor"]) is int and entry.data["away_humidity_floor"] == 45
            assert entry.data["refill_notification"] is True
            assert entry.data["refill_notify_id"] == replacement.id and not calls
            assert entry.data["away_manual_mode"] is True  # Can opt in while the device is automatic.
            assert entry.data["away_manual_ids"] == [None, room_item.id]
            hass.states.async_set("humidifier.other", "on", HUMIDIFIER)
            hass.states.async_set("sensor.other_rh", "50", percent)
            form = await flow.async_init(DOMAIN, context=ctx)
            for swap in ({"humidifier": "humidifier.other"}, {"bedroom_humidity_sensor": "sensor.other_rh"}):
                form = await submit(form, changes | swap)
                assert form["errors"].get("away_manual_mode") == "manual_mode_changed", form.get("errors")
                assert entry.data["humidifier"] == "humidifier.fixture" and entry.data["bedroom_humidity_sensor"] == rh
                assert entry.data["away_manual_mode"] is True and not calls
            new_room = register_room("second_room")
            assert new_room.id != room_item.id
            form = await submit(form, changes)
            assert form["errors"].get("away_manual_mode") == "manual_mode_changed", form.get("errors")
            assert entry.data["away_manual_ids"] == [None, room_item.id] and not calls
            done = await submit(form, changes | {"away_manual_mode": False})
            assert done["reason"] == "reconfigure_successful", done
            await loaded(entry)
            assert "away_manual_ids" not in entry.data
            done = await submit(await flow.async_init(DOMAIN, context=ctx), changes)
            assert done["reason"] == "reconfigure_successful", done
            status = await loaded(entry)
            assert entry.data["away_manual_ids"] == [None, new_room.id] and not calls
            runtime = entry.runtime_data
            assert set(runtime.controls) == {"control", "ai", "departure", "arrival", "return"}
            assert set(runtime.humidifier) == {"humidifier_control", "window_type", "cap_correction"}
            control, window, correction = (runtime.humidifier[key].entity_id
                                           for key in ("humidifier_control", "window_type", "cap_correction"))
            assert hass.states.is_state(control, "关闭") and hass.states.is_state(window, "老式双层")
            assert float(hass.states.get(correction).state) == 0
            await invoke(control, "select_option", option="自动")
            await invoke(window, "select_option", option="Low-E")
            await invoke(correction, "set_value", value=-5)
            assert [entry.options[key] for key in ("humidifier_control", "window_type", "cap_correction")] == [
                "自动", "Low-E", -5]
            # Renaming a humidifier setting must not reload the heating controller.
            entity_registry.async_get(hass).async_update_entity(control, new_entity_id="select.fixture_humidifier")
            await hass.async_block_till_done()
            assert entry.runtime_data.status is status
            # Other settings can change while the same humidifier is offline.
            assert hass.states.is_state(status._mode, "暂停")
            hass.states.async_set("humidifier.fixture", "unavailable")
            hass.states.async_set(rh, "unavailable")
            hass.states.async_set(water, "unavailable")
            hass.states.async_set(replacement.entity_id, "unavailable")
            done = await submit(await flow.async_init(DOMAIN, context=ctx), changes | {"preheat_cap": 25})
            assert done["reason"] == "reconfigure_successful", done
            await loaded(entry)
            assert entry.data["away_manual_mode"] is True
            assert entry.data["refill_notify_id"] == replacement.id and not calls
            hass.states.async_remove(replacement.entity_id)
            registry.async_remove(replacement.entity_id)
            third = phone("fixture_phone", "third")
            assert third.entity_id == replacement.entity_id and third.id != replacement.id
            form = await submit(await flow.async_init(DOMAIN, context=ctx), changes)
            assert form["errors"].get("refill_notify") == "refill_phone_changed", form.get("errors")
            assert entry.data["refill_notify_id"] == replacement.id and not calls
            # Clearing just one optional sensor removes its dependent settings.
            done = await submit(form, choice | {"water_level_sensor": water, "refill_notification": True})
            assert done["reason"] == "reconfigure_successful", done
            await loaded(entry)
            assert "bedroom_humidity_sensor" not in entry.data and "away_humidity_floor" not in entry.data
            assert "away_manual_mode" not in entry.data
            assert "away_manual_ids" not in entry.data
            assert entry.data["water_level_sensor"] == water and entry.data["refill_notification"] is True
            assert not {"refill_notify", "refill_notify_id"}.intersection(entry.data) and not calls
            done = await submit(await flow.async_init(DOMAIN, context=ctx), choice)
            assert done["type"] == "abort" and done["reason"] == "reconfigure_successful", done
            await loaded(entry)
            assert "water_level_sensor" not in entry.data and "refill_notification" not in entry.data
            # Removing the humidifier forgets only its operating mode.
            done = await submit(await flow.async_init(DOMAIN, context=ctx), SETTINGS | {"weather": "weather.fixture"})
            assert done["reason"] == "reconfigure_successful", done
            await loaded(entry)
            assert "humidifier_control" not in entry.options and entry.options["window_type"] == "Low-E"
            assert entry.runtime_data.humidifier == {}
            assert await entries.async_unload(entry.entry_id)
            assert await entries.async_setup(entry.entry_id)
            await loaded(entry)
            hass.states.async_set("humidifier.fixture", "on", HUMIDIFIER)
            done = await submit(await flow.async_init(DOMAIN, context=ctx), choice)
            assert done["reason"] == "reconfigure_successful", done
            await loaded(entry)
            assert hass.states.is_state(entry.runtime_data.humidifier["humidifier_control"].entity_id, "关闭")
            assert not calls
        elif case in ("migrate_humidifier", "migrate_localized"):
            localized = case == "migrate_localized"
            assert (await store.async_load())["samples"] == 7
            hass.states.async_set("humidifier.fixture", "on", HUMIDIFIER)
            hass.states.async_set("weather.fixture", "cloudy", {"temperature": -10.0, "temperature_unit": "°C"})
            result = await submit(await start(), SETTINGS | {
                "reuse_helpers": True, "weather": "weather.fixture", "humidifier": "humidifier.fixture",
                "localized_entities": localized})
            assert result["type"] == "create_entry", result.get("errors")
            status = await loaded(result["result"])
            runtime = result["result"].runtime_data
            assert status._mode == "input_select.bedroom_heat_control" and runtime.controls == {}
            assert {state.entity_id for state in hass.states.async_all("select")} == {
                runtime.humidifier[key].entity_id for key in ("humidifier_control", "window_type")}
            assert len(hass.states.async_all("select")) == 2
            assert hass.states.get(runtime.humidifier["cap_correction"].entity_id)
            assert hass.states.is_state(status.entity_id, "paused" if localized else "已暂停")
            assert hass.states.is_state(runtime.humidifier["humidifier_control"].entity_id,
                                        "off" if localized else "关闭")
            assert status.can_reconfigure() and status._samples == 7
            await invoke(status._mode, "select_option", option="自动")
            assert status._automatic_heat() and runtime.humidifier_status._heating() == "自动"
            await invoke(status._mode, "select_option", option="暂停")
            await entries.async_remove(result["result"].entry_id)
            await hass.async_block_till_done()
            assert hass.states.is_state(status._mode, "暂停") and not calls
        else:
            # A brand new entry must never pick up someone else's helpers or stale restore state.
            hass.states.async_set("input_select.bedroom_heat_control", "自动")
            hass.states.async_set("input_select.bedroom_heat_ai", "Claude")
            hass.states.async_set("select.bedroom_heat_control", "自动")
            hass.states.async_set("humidifier.fixture", "on", HUMIDIFIER)
            hass.states.async_set("weather.fixture", "cloudy", {"temperature": -10.0, "temperature_unit": "°C"})
            form = await start()
            assert form["type"] == "form" and form["step_id"] == "user"
            for change, field in (({"living_sensor": "sensor.bedroom"}, "living_sensor"),
                                  ({"thermostat": "climate.single"}, "thermostat"),
                                  ({"bedroom_sensor": "sensor.missing"}, "bedroom_sensor"),
                                  ({"reuse_helpers": True}, "base")):
                form = await submit(form, SETTINGS | change)
                assert field in form["errors"], form
            form = await submit(form, SETTINGS | {"humidifier": "humidifier.fixture"})
            assert form["errors"]["humidifier"] == "needs_weather", form
            form = await submit(form, SETTINGS | {"weather": "weather.fixture", "humidifier": "humidifier.missing"})
            assert form["errors"]["humidifier"] == "unavailable", form
            for snapshot in ({"night_session": {"writes": {"low": 25}}},
                             {"night_erv": {"want": "off"}, "bindings": {**DEVICES, "erv_switch": None}},
                             {"bindings": {**DEVICES, "thermostat": "climate.other", "erv_switch": None}}):
                await store.async_save(snapshot)
                form = await submit(form, SETTINGS)
                assert form["errors"].get("base") and await store.async_load() == snapshot
                assert not entries.async_entries(DOMAIN) and not calls
            await store.async_save({"samples": 3})
            result = await submit(form, SETTINGS)
            assert result["type"] == "create_entry", result.get("errors")
            entry = result["result"]
            status = await loaded(entry)
            assert hass.states.is_state(status._mode, "暂停")
            assert hass.states.is_state(status._ai, "仅本地")
            assert status._mode != "select.bedroom_heat_control"
            assert not calls and (await start())["type"] == "abort"
            assert status._living == "sensor.living"
            for language in ("en", "zh-Hans"):
                texts = await translation.async_get_translations(hass, language, "config", {DOMAIN})
                assert texts["component.bedroom_heat.config.step.user.data.thermostat"]
                assert texts["component.bedroom_heat.config.error.busy"]
                assert texts["component.bedroom_heat.config.step.user.data.humidifier"]
                assert texts["component.bedroom_heat.config.step.reconfigure.data.humidifier"]
                assert texts["component.bedroom_heat.config.error.needs_weather"]
            # A renamed entity keeps its role, while the old ID can be occupied by a stranger.
            old_id = status._mode
            entity_registry.async_get(hass).async_update_entity(old_id, new_entity_id="select.fixture_mode")
            await hass.async_block_till_done()
            status = await loaded(entry)
            assert status._mode == "select.fixture_mode" and hass.states.is_state(status._mode, "暂停")
            hass.states.async_set(old_id, "自动")
            assert not status._automatic_heat() and not calls
            assert await entries.async_unload(entry.entry_id)
            assert not status._ready
            # HA keeps an unavailable placeholder for a registered, unloaded entity.
            assert hass.states.is_state(status._mode, "unavailable")
            assert hass.states.get(status._mode).attributes["restored"]
            await status._tick(None)
            assert not calls and await entries.async_setup(entry.entry_id)
            status = await loaded(entry)
            ctx = {"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
            form = await flow.async_init(DOMAIN, context=ctx)
            done = await submit(form, DEVICES | {"thermostat": "climate.other", "preheat_cap": 24.5})
            assert done["type"] == "abort" and done["reason"] == "reconfigure_successful", done
            status = await loaded(entry)
            assert status._thermostat == "climate.other" and status._living is None
            assert status._preheat_cap == 24.5 and not calls
            assert "replace_bindings" not in entry.data
            assert (await store.async_load())["bindings"]["thermostat"] == "climate.other"
            await invoke(status._mode, "select_option", option="自动")
            eta = (dt_util.utcnow() + timedelta(minutes=150)).replace(microsecond=0)
            await invoke(status._eta, "set_value", datetime=eta.isoformat())
            await invoke(status._departure, "press")
            assert status._trip and status._due(status._trip.left) == eta.timestamp()
            assert not calls
            form = await flow.async_init(DOMAIN, context=ctx)
            blocked = await submit(form, SETTINGS)
            assert blocked["errors"]["base"] == "busy"
            flow.async_abort(blocked["flow_id"])
            assert status._thermostat == "climate.other"
            status._trip.due = eta.timestamp()
            await status._save()
            assert await entries.async_reload(entry.entry_id)
            again = await loaded(entry)
            assert again is not status and not status._ready and again._trip and not calls
    finally:
        await hass.async_stop()
    print(f"PASS config flow {case}", flush=True)


def run():
    for cases in (("new", "restart"), ("yaml", "migrate", "rollback"), ("humidifier",), ("humidity_features",),
                  ("yaml", "migrate_humidifier"), ("preferences", "preferences_restart"),
                  ("preferences_guards",), ("yaml_preferences",), ("localized", "localized_restart"),
                  ("localized_upgrade",), ("yaml", "migrate_localized"), ("yaml_localized",),
                  ("single", "single_restart"), ("grid_range",), ("fine_grid",), ("yaml_single",),
                  ("native_precision",), ("learning", "learning_restart"), ("adaptive_start",)):
        with TemporaryDirectory(prefix="bedroom-ui-") as directory:
            dest = Path(directory)
            shutil.copytree(ROOT / "custom_components" / DOMAIN, dest / "custom_components" / DOMAIN)
            shutil.copy2(__file__, dest / "verify_config_flow.py")
            example = (ROOT / "bedroom_heat.example.yaml").read_text()
            example = (example.replace("climate.example_heating", DEVICES["thermostat"])
                       .replace("sensor.example_bedroom_temperature", DEVICES["bedroom_sensor"]))
            for case in cases:
                helpers = example.split("\nsensor:")[0] if case.startswith("migrate") else ""
                if case in ("yaml", "rollback"):
                    helpers = example
                elif case == "yaml_single":
                    helpers = example + """
    thermostat_type: single
    learning_mode: observe
    learning_generation: 2
    preferences: {away: 22, home: 24}
"""
                elif case in ("yaml_preferences", "yaml_localized"):
                    helpers = example + ("\n    localized_entities: true" if case == "yaml_localized" else "") + """
    preferences:
      returns: {fri: "16:30"}
      away: 20
      home: 23
      manual_minutes: 45
      cold_add: 0.5
"""
                (dest / "configuration.yaml").write_text(BASE + helpers)
                subprocess.run([sys.executable, "-B", "verify_config_flow.py", case], check=True, cwd=dest)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled.")
    if len(sys.argv) == 1:
        run()
    else:
        asyncio.run(exercise(sys.argv[1]))
