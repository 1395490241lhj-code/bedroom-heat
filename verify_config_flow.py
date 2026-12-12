"""Exercise the installed integration with real HA flows and synthetic, local devices."""
import asyncio
from datetime import timedelta
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

DOMAIN = "bedroom_heat"
ROOT = Path(__file__).resolve().parent
DEVICES = {"thermostat": "climate.fixture", "bedroom_sensor": "sensor.bedroom"}
SETTINGS = {**DEVICES, "living_sensor": "sensor.living", "preheat_cap": 25.5}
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

        if case == "restart":
            entry, = entries.async_entries(DOMAIN)
            status = await loaded(entry)
            assert status._trip and status._samples == 3
            assert hass.states.is_state(status._mode, "自动")
            assert status._due(status._trip.left) == status._trip.due
            assert not calls
            await invoke(status._mode, "select_option", option="暂停")
            assert not status._trip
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
        elif case == "humidifier":
            hass.states.async_set("humidifier.fixture", "on", HUMIDIFIER)
            hass.states.async_set("weather.fixture", "cloudy", {"temperature": -10.0, "temperature_unit": "°C"})
            choice = SETTINGS | {"weather": "weather.fixture", "humidifier": "humidifier.fixture"}
            result = await submit(await start(), choice)
            assert result["type"] == "create_entry", result.get("errors")
            entry = result["result"]
            status = await loaded(entry)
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
            ctx = {"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
            done = await submit(await flow.async_init(DOMAIN, context=ctx), choice)
            assert done["type"] == "abort" and done["reason"] == "reconfigure_successful", done
            await loaded(entry)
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
        elif case == "migrate_humidifier":
            assert (await store.async_load())["samples"] == 7
            hass.states.async_set("humidifier.fixture", "on", HUMIDIFIER)
            hass.states.async_set("weather.fixture", "cloudy", {"temperature": -10.0, "temperature_unit": "°C"})
            result = await submit(await start(), SETTINGS | {
                "reuse_helpers": True, "weather": "weather.fixture", "humidifier": "humidifier.fixture"})
            assert result["type"] == "create_entry", result.get("errors")
            status = await loaded(result["result"])
            runtime = result["result"].runtime_data
            assert status._mode == "input_select.bedroom_heat_control" and runtime.controls == {}
            assert {state.entity_id for state in hass.states.async_all("select")} == {
                runtime.humidifier[key].entity_id for key in ("humidifier_control", "window_type")}
            assert len(hass.states.async_all("select")) == 2
            assert hass.states.get(runtime.humidifier["cap_correction"].entity_id)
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
    for cases in (("new", "restart"), ("yaml", "migrate", "rollback"), ("humidifier",),
                  ("yaml", "migrate_humidifier")):
        with TemporaryDirectory(prefix="bedroom-ui-") as directory:
            dest = Path(directory)
            shutil.copytree(ROOT / "custom_components" / DOMAIN, dest / "custom_components" / DOMAIN)
            shutil.copy2(__file__, dest / "verify_config_flow.py")
            example = (ROOT / "bedroom_heat.example.yaml").read_text()
            example = (example.replace("climate.example_heating", DEVICES["thermostat"])
                       .replace("sensor.example_bedroom_temperature", DEVICES["bedroom_sensor"]))
            for case in cases:
                helpers = example.split("\nsensor:")[0] if case in ("migrate", "migrate_humidifier") else ""
                if case in ("yaml", "rollback"):
                    helpers = example
                (dest / "configuration.yaml").write_text(BASE + helpers)
                subprocess.run([sys.executable, "-B", "verify_config_flow.py", case], check=True, cwd=dest)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled.")
    if len(sys.argv) == 1:
        run()
    else:
        asyncio.run(exercise(sys.argv[1]))
