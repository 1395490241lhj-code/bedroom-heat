"""Offline HA checks for the humidifier cold cap. Run python3 -B test_humidifier_ha.py in the HA image."""
import asyncio
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

DOMAIN = "bedroom_heat"
ROOT = Path(__file__).resolve().parent
H, W = "humidifier.fixture", "weather.fixture"
# Same device as verify_config_flow.HUMIDIFIER. Each case runs from its own directory and cannot import it.
HUMIDIFIER = {"humidity": 55, "current_humidity": 50, "mode": "auto", "min_humidity": 1, "max_humidity": 70,
              "available_modes": ["auto", "sleep", "manual_1", "manual_2", "manual_3", "manual_4", "manual_5"]}
SETTINGS = {"thermostat": "climate.fixture", "bedroom_sensor": "sensor.bedroom", "preheat_cap": 25.5,
            "weather": W, "humidifier": H}
COLD = {"temperature": -10.0, "temperature_unit": "°C"}  # 老式双层 gives a 40 % cap.
CASES = ("cold", "owner", "late_echo", "no_echo", "record_only", "manual", "missing", "restart",
         "fahrenheit", "device_range", "invalid_target", "unload_during_call", "periodic_save")
M = 60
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
    localized = not case.startswith("legacy_")
    case = case.removeprefix("legacy_")
    from homeassistant import bootstrap
    from homeassistant.config_entries import ConfigEntryState, SOURCE_USER
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers.storage import Store
    from homeassistant.runner import RuntimeConfig
    from homeassistant.util import dt as dt_util

    from custom_components.bedroom_heat.humidifier_control import HumidifierStatus

    hass = await bootstrap.async_setup_hass(RuntimeConfig(config_dir=str(ROOT), skip_pip=True))
    assert hass is not None
    calls, offset, behaviour = [], [0], ["echo"]
    called, never = asyncio.Event(), asyncio.Event()
    # Real time plus a test offset: weather reports never look newer than the controller's clock.
    HumidifierStatus._now = staticmethod(lambda: dt_util.utcnow().timestamp() + offset[0])

    def device(**changes):
        state = hass.states.get(H)
        hass.states.async_set(H, "on", {**(state.attributes if state else HUMIDIFIER), **changes})

    async def ignore(call):
        pass

    async def set_humidity(call):
        calls.append(call.data["humidity"])
        called.set()
        if behaviour[0] == "echo":
            device(humidity=call.data["humidity"])
        elif behaviour[0] == "raise":
            raise HomeAssistantError("Fixture refused the command")
        elif behaviour[0] == "block":
            await never.wait()

    try:
        for domain, action in (("climate", "set_temperature"), ("climate", "set_fan_mode"),
                               ("switch", "turn_on"), ("switch", "turn_off"), ("ai_task", "generate_data")):
            hass.services.async_register(domain, action, ignore)
        hass.services.async_register("humidifier", "set_humidity", set_humidity)
        await hass.async_start()
        await hass.async_block_till_done()
        hass.states.async_set("sensor.bedroom", "22.5", {"unit_of_measurement": "°C"})
        hass.states.async_set("climate.fixture", "heat", {
            "current_temperature": 23.0, "target_temp_low": 21.5, "target_temp_high": 31})
        hass.states.async_set(W, "cloudy", COLD)
        device()
        flow = hass.config_entries.flow
        form = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        settings = SETTINGS if localized else SETTINGS | {"localized_entities": False}
        result = await flow.async_configure(form["flow_id"], settings)
        assert result["type"] == "create_entry", result.get("errors")
        entry = result["result"]

        async def loaded():
            await hass.async_block_till_done()
            assert entry.state is ConfigEntryState.LOADED, entry.state
            return entry.runtime_data

        async def choose(key, option):
            if localized:
                option = {"自动": "automatic", "暂停": "paused", "仅记录": "record_only"}[option]
            runtime = await loaded()
            entity = runtime.controls[key] if key == "control" else runtime.humidifier[key]
            await hass.services.async_call("select", "select_option",
                                           {"entity_id": entity.entity_id, "option": option}, blocking=True)
            await hass.async_block_till_done()

        def status():
            return entry.runtime_data.humidifier_status

        async def settle(at=None):
            if at is not None:
                assert at >= offset[0]
                offset[0] = at
            await hass.async_block_till_done()
            await status().evaluate()

        async def enable():
            await choose("control", "自动")
            await choose("humidifier_control", "自动")
            await settle()

        async def reload():
            assert await hass.config_entries.async_reload(entry.entry_id)
            await loaded()

        async def cold():
            await enable()
            await settle(10 * M)
            assert calls == [40] and hass.states.get(H).attributes["humidity"] == 40, calls
            assert status().core.owner == 55

        if case == "cold":
            await cold()
        elif case == "owner":
            await cold()
            device(humidity=60)
            await settle()
            start = offset[0]
            await settle(start + 29 * M)
            assert calls == [40], calls
            await settle(start + 30 * M)
            assert calls == [40, 40], calls
        elif case == "late_echo":
            behaviour[0] = "raise"
            await enable()
            offset[0] = 90
            device(humidity=40)
            await settle(130)
            assert calls == [40], calls
            assert status().core.to_dict()["sent"] is None and status().core.owner == 55
            assert [row for row in status().log if row.get("sent") is not None][-1]["result"] == "error"
        elif case == "no_echo":
            behaviour[0] = "silent"
            await enable()
            for seconds in (120, 240, 600):
                await settle(seconds)
            assert len(calls) == 2, calls
            assert any(row["reason"] == "gave_up" for row in status().log)
            attrs = hass.states.get(status().entity_id).attributes
            if localized:
                assert attrs["retry_limit"] == "active"
            else:
                assert attrs["提示"]
        elif case == "record_only":
            await choose("control", "自动")
            await choose("humidifier_control", "仅记录")
            await settle()
            await choose("control", "暂停")
            await choose("humidifier_control", "自动")
            await settle()
            assert not calls and status().log[-1]["would_send"] == 40, (calls, status().log[-1])
        elif case == "manual":
            device(mode="manual_3")
            await enable()
            device(mode="auto")
            await settle()
            start = offset[0]
            await settle(start + 29 * M)
            assert not calls, calls
            await settle(start + 30 * M)
            assert calls == [40], calls
        elif case == "missing":
            hass.states.async_remove(H)
            await reload()
            assert entry.runtime_data.status.installed
            await enable()
            assert not calls, calls
            device(**HUMIDIFIER)
            await settle()
            # The first reading becomes the owner's value at once, with no hold.
            assert calls == [40] and status().core.owner == 55, calls
        elif case == "restart":
            behaviour[0] = "silent"
            await enable()
            assert calls == [40], calls
            await reload()
            device(humidity=40)  # Our command, applied while the entry reloaded.
            await settle()
            assert status().core.owner == 55 and calls == [40], calls
            device(humidity=60)
            await settle()
            start = offset[0]
            await reload()
            await settle(start + 10 * M)
            assert calls == [40], calls
            await settle(start + 30 * M)
            assert calls == [40, 40], calls
        elif case == "fahrenheit":
            hass.states.async_set(W, "cloudy", {"temperature": 14.0, "temperature_unit": "°F"})
            await enable()
            assert calls == [45], calls
        elif case == "device_range":
            device(humidity=55.0, min_humidity=30)
            hass.states.async_set(W, "cloudy", {"temperature": -35.0, "temperature_unit": "°C"})
            await enable()
            assert calls == [30] and type(calls[0]) is int, calls
        elif case == "invalid_target":
            behaviour[0] = "silent"
            await enable()
            assert calls == [40]
            device(humidity=None)
            await settle(180)
            device(humidity=55, min_humidity=60)
            await settle(240)
            assert calls == [40] and status().core.owner == 55
            device(min_humidity=30)
            await settle(300)
            assert calls == [40, 40], calls
        elif case == "unload_during_call":
            await choose("control", "自动")
            behaviour[0] = "block"
            await choose("humidifier_control", "自动")
            task = asyncio.ensure_future(status().evaluate())
            await asyncio.wait_for(called.wait(), 5)
            async with asyncio.timeout(5):
                assert await hass.config_entries.async_unload(entry.entry_id)
            await asyncio.gather(task, return_exceptions=True)
            assert task.done() and calls == [40], calls
        elif case == "periodic_save":
            await cold()
            first = (await Store(hass, 1, "bedroom_heat.humidifier").async_load())["state"]["cap"]["at"]
            await settle(21 * M)  # Steady: only the cap's timestamp moves.
            later = (await Store(hass, 1, "bedroom_heat.humidifier").async_load())["state"]["cap"]["at"]
            assert later - first >= 10 * M, (first, later)
        else:
            raise ValueError(case)
    finally:
        await hass.async_stop()
    print(f"PASS humidifier {case} ({'localized' if localized else 'legacy'})", flush=True)


def run():
    for case in (*CASES, *("legacy_" + name for name in CASES)):
        with TemporaryDirectory(prefix="bedroom-humidifier-") as directory:
            dest = Path(directory)
            shutil.copytree(ROOT / "custom_components" / DOMAIN, dest / "custom_components" / DOMAIN)
            shutil.copy2(__file__, dest / "test_humidifier_ha.py")
            (dest / "configuration.yaml").write_text(BASE)
            subprocess.run([sys.executable, "-B", "test_humidifier_ha.py", case], check=True, cwd=dest)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled.")
    if len(sys.argv) == 1:
        run()
    else:
        asyncio.run(exercise(sys.argv[1]))
