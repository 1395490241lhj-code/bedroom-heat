"""Load the explanation page in Home Assistant. It must follow the controller and never steer it."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

CASES = ("yaml", "entry", "broken", "taken")
ZONE = ZoneInfo("America/New_York")
MODE = "input_select.bedroom_heat_control"


def held(c):
    """Everything the controller acts on or stores."""
    return repr((c._trip, c._setback, c._away_hold, c._cold.store_fields(), c._cold.evidence, c._presence.store_fields(),
                 c._night.decisions, c._night_session, c._night_stop, c._night_erv, list(c._history), c._bands,
                 c._records.store_fields(), c._display, c._attr_native_value))


def ask(hass, controller=None, **extra):
    """Send the page's request through the registered command and its schema."""
    from custom_components.bedroom_heat import explain

    handler, schema = hass.data["websocket_api"][explain.COMMAND]
    sent = []
    connection = SimpleNamespace(send_result=lambda _id, result: sent.append(result),
                                 send_error=lambda _id, code, text: sent.append(code))
    before = held(controller) if controller else None
    handler(hass, connection, schema({"id": 1, "type": explain.COMMAND, **extra}))
    assert not controller or held(controller) == before, "Reading the page changed the controller"
    json.dumps(sent[0], allow_nan=False)
    return sent[0]


def served(hass, title):
    """The registered page, after checking that Home Assistant serves its script."""
    from custom_components.bedroom_heat import explain

    panel = hass.data["frontend_panels"][explain.PANEL]
    custom = panel.config["_panel_custom"]
    assert custom["name"] == explain.ELEMENT and not custom["embed_iframe"] and not panel.require_admin
    assert panel.sidebar_title == title, panel.sidebar_title
    routes = [resource.canonical for resource in hass.http.app.router.resources()]
    assert routes.count(custom["module_url"]) == 1, "The page script must be served once"
    return custom["module_url"]


async def follow_a_day(hass, f):
    """A night decision, a pause and a departure, seen through the page."""
    from homeassistant.helpers.translation import async_get_translations

    c = f.controller
    served(hass, "Heating explained")
    # The page asks for these labels by name. Home Assistant does not offer them unasked to a YAML installation.
    labels = await async_get_translations(hass, "en", "entity", {"bedroom_heat"})
    assert labels["component.bedroom_heat.entity.sensor.heating_status.state.preheat_finished"], "Status labels are missing"
    first = ask(hass, c)
    assert first["live"]["holder"] == "night" and first["decisions"] == [], first["live"]
    assert first["entities"]["status"] == c.entity_id and first["setpoint"] == "target_temp_low"

    # One real night decision by the local rule: a bedroom at 21.4°C, after 22:00.
    await f.room(1, 21.4, tick=False)
    await c._night_cycle(c._now(), c._night_clock())
    await hass.async_block_till_done()
    data = ask(hass, c)
    row = data["decisions"][-1]
    assert row["source"] == "local" and row["outcome"] == "changed", row
    assert row["seen"]["room"] == 21.4 and row["result"]["setpoint"] > row["seen"]["setpoint"], row
    assert f.calls[0][1]["target_temp_low"] == row["result"]["setpoint"], "The page and the device disagree"
    assert (data["period"]["decisions"], data["period"]["changes"]) == (1, 1)
    assert ask(hass, c, day=data["periods"][1]["start"])["decisions"] == []

    await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "暂停"})
    assert ask(hass, c)["live"]["holder"] == "paused"
    await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "自动"})

    # A departure: the page repeats the lead the controller computed, and its parts add up.
    f.at(660)  # 09:30 the next morning.
    f.climate(24.0)
    await f.room(660, 22.6, tick=False)
    await f.depart()
    await f.tick(661)
    f.climate(21.5)
    await f.room(662, 22.6)
    live = ask(hass, c)["live"]
    assert live["holder"] == "away" and live["presence"] == "away", live
    assert live["trip"]["due"] and live["trip"]["lead"] == f.attributes()["预计提前_分钟"], live
    assert sum(part["minutes"] for part in live["trip"]["parts"]) == live["trip"]["lead"], live

    # The owner picks another setpoint while everyone is out. The trip ends and the page must not claim the away setpoint.
    f.climate(23.0)
    await f.tick(663)
    live = ask(hass, c)["live"]
    assert (live["holder"], live["trip"], live["message"]["code"]) == ("away", None, "yielded"), live

    f.set_state(c._bedroom_sensor, "unavailable", {})
    assert ask(hass, c)["live"]["room"] is None
    c._ready = False
    assert ask(hass) == "not_ready"
    c._ready = True


async def with_yaml(hass, case):
    """The controller of the example package, on a test clock."""
    from homeassistant.util import dt as dt_util
    from custom_components.bedroom_heat import explain
    from test_cold_ha import Fixture

    start = (datetime.now(ZONE) + timedelta(days=1)).replace(hour=22, minute=30, second=0, microsecond=0)
    while start.weekday() > 3:  # The next morning has to be a weekday for the usual arrival.
        start += timedelta(days=1)
    f = Fixture(hass, start.astimezone(timezone.utc))
    for service in ("set_temperature", "set_fan_mode"):
        hass.services.async_register("climate", service, f.service)
    with patch.object(dt_util, "utcnow", side_effect=lambda: f.now), \
            patch.object(dt_util, "now", side_effect=lambda *_: f.now.astimezone(ZONE)):
        f.climate(24.0, wall=23.8)
        await hass.async_start()
        await hass.async_block_till_done()
        await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "自动"})
        status = next(s for s in hass.states.async_all("sensor") if s.attributes.get("friendly_name") == "卧室回家预热状态")
        f.controller = hass.data["entity_components"]["sensor"].get_entity(status.entity_id)
        assert f.controller._ready, "Heating did not start"
        if case == "yaml":
            await follow_a_day(hass, f)
        else:
            assert explain.PANEL not in hass.data.get("frontend_panels", {})
            await f.room(1, 21.4, tick=False)
            await f.controller._night_cycle(f.controller._now(), f.controller._night_clock())
            assert f.calls, "Heating must work without the page"


async def with_entry(hass, case):
    """The graphical setup: the page follows reloads and leaves with the entry."""
    from homeassistant.components import frontend
    from homeassistant.config_entries import ConfigEntryState, SOURCE_USER
    from custom_components.bedroom_heat import explain

    await hass.async_start()
    await hass.async_block_till_done()
    panels = hass.data["frontend_panels"]
    if case == "taken":  # A dashboard of the user already has this address.
        frontend.async_register_built_in_panel(hass, "lovelace", "Mine", frontend_url_path=explain.PANEL)
    mine = panels.get(explain.PANEL)
    hass.states.async_set("sensor.bedroom", "22.5", {"unit_of_measurement": "°C"})
    hass.states.async_set("climate.fixture", "heat", {"temperature": 24, "current_temperature": 23.4, "min_temp": 7, "max_temp": 30,
                                                       "target_temp_step": 0.5, "supported_features": 1})
    hass.states.async_set("weather.fixture", "cloudy", {"temperature": -10, "temperature_unit": "°C"})
    hass.states.async_set("humidifier.fixture", "on", {
        "humidity": 55, "current_humidity": 50, "mode": "auto", "min_humidity": 1, "max_humidity": 70, "available_modes": ["auto"]})
    flow = await hass.config_entries.flow.async_init("bedroom_heat", context={"source": SOURCE_USER})
    done = await hass.config_entries.flow.async_configure(flow["flow_id"], {
        "thermostat": "climate.fixture", "bedroom_sensor": "sensor.bedroom", "weather": "weather.fixture",
        "humidifier": "humidifier.fixture", "preheat_cap": 25.5})
    assert done["type"] == "create_entry", done
    entry = done["result"]
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    status = entry.runtime_data.status
    if case == "taken":
        assert panels[explain.PANEL] is mine and status._ready, "Heating must start and leave the dashboard alone"
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert panels[explain.PANEL] is mine
        return

    url = served(hass, "Heating explained")
    data = ask(hass, status)
    assert data["live"]["holder"] == "paused" and data["setpoint"] == "temperature", data["live"]
    assert data["live"]["room"] == 22.5 and data["entities"]["mode"] == status._mode and data["humidity"] is None

    async def select(entity, option):
        await hass.services.async_call("select", "select_option", {"entity_id": entity, "option": option}, blocking=True)
        await hass.async_block_till_done()

    await select(status._mode, "automatic")
    await select(entry.runtime_data.humidifier["humidifier_control"].entity_id, "record_only")
    await entry.runtime_data.humidifier_status.evaluate()
    data = ask(hass, status)
    assert data["live"]["holder"] in ("night", "idle"), data["live"]
    humidity = hass.states.get(data["entities"]["humidity"])
    assert data["humidity"]["code"] == humidity.state and data["humidity"]["cap"] == humidity.attributes["cap"], data["humidity"]
    await select(status._mode, "paused")

    await hass.config.async_update(language="zh-Hans")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert served(hass, "温控说明") == url
    again = entry.runtime_data.status
    assert again is not status and ask(hass, again)["live"]["holder"] == "paused"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert explain.PANEL not in panels and ask(hass) == "not_ready"
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert served(hass, "温控说明") == url
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert explain.PANEL not in panels and ask(hass) == "not_ready"


async def run_case(directory, case):
    from homeassistant import bootstrap
    from homeassistant.runner import RuntimeConfig

    if case == "broken":
        patch("custom_components.bedroom_heat.explain.async_register", side_effect=RuntimeError("synthetic")).start()
    hass = await bootstrap.async_setup_hass(
        RuntimeConfig(config_dir=str(directory), skip_pip=True, verbose=False, safe_mode=False))
    assert hass is not None and not hass.config.recovery_mode
    try:
        await (with_yaml if case in ("yaml", "broken") else with_entry)(hass, case)
    finally:
        await hass.async_stop(force=True)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        asyncio.run(run_case(Path(__file__).resolve().parent, sys.argv[2]))
        return
    source = Path(__file__).resolve().parent
    for case in CASES:
        with TemporaryDirectory(prefix="bedroom-panel-ha-") as directory:
            dest = Path(directory)
            shutil.copytree(source / "custom_components", dest / "custom_components")
            shutil.copy2(source / "test_cold_ha.py", dest)
            script = Path(shutil.copy2(__file__, dest))
            package = "  packages:\n    bedroom_heat: !include bedroom_heat.yaml\n" if case in ("yaml", "broken") else ""
            if package:
                shutil.copy2(source / "bedroom_heat.example.yaml", dest / "bedroom_heat.yaml")
            (dest / "configuration.yaml").write_text(
                "homeassistant:\n  name: Test\n  latitude: 40.7\n  longitude: -74.0\n  elevation: 100\n"
                "  unit_system: metric\n  time_zone: America/New_York\n  country: US\n" + package + "http:\nfrontend:\n")
            subprocess.run([sys.executable, "-B", str(script), "--child", case], check=True, cwd=dest, timeout=120)
        print(f"PASS panel HA: {case}", flush=True)


if __name__ == "__main__":
    main()
