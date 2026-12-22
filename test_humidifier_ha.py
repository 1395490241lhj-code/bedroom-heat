"""Offline HA humidifier checks. Run python3 -B test_humidifier_ha.py in the HA image."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

DOMAIN = "bedroom_heat"
ROOT = Path(__file__).resolve().parent
H, W = "humidifier.fixture", "weather.fixture"
RH, WATER = "sensor.bedroom_humidity", "sensor.water_level"
PHONE = "notify.fixture_iphone"
# Same device as verify_config_flow.HUMIDIFIER. Each case runs from its own directory and cannot import it.
HUMIDIFIER = {"humidity": 55, "current_humidity": 50, "mode": "auto", "min_humidity": 1, "max_humidity": 70,
              "available_modes": ["auto", "sleep", "manual_1", "manual_2", "manual_3", "manual_4", "manual_5"]}
SETTINGS = {"thermostat": "climate.fixture", "bedroom_sensor": "sensor.bedroom", "preheat_cap": 25.5,
            "weather": W, "humidifier": H}
COLD = {"temperature": -10.0, "temperature_unit": "°C"}  # 老式双层 gives a 40 % cap.
WARM = {"temperature": 20.0, "temperature_unit": "°C"}
COMFORT_CASES = ("home_boost", "home_night", "home_override", "home_cancel", "home_replaced", "home_recover",
                 "home_handoff", "home_weather", "home_manual", "return_eta", "return_low", "return_replaced",
                 "return_deadline", "water_learning")
CASES = ("cold", "owner", "late_echo", "no_echo", "record_only", "manual", "missing", "restart",
         "fahrenheit", "device_range", "invalid_target", "unload_during_call", "periodic_save",
         "away_arrival", "away_floor", "away_cold", "away_stale", "away_cancel", "away_unload", "refill",
         "mobile_refill", "away_mobile_unload", "away_manual_default", "away_manual_arrival",
         "away_manual_floor", "away_manual_cold", "away_manual_change", "away_manual_off",
         "away_manual_cancel", "away_manual_late", "away_manual_replaced", "away_manual_capabilities",
         *COMFORT_CASES)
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
    errors = []
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _, context: errors.append(context))
    calls, offset, behaviour = [], [0], ["echo"]
    called, never = asyncio.Event(), asyncio.Event()
    comfort = case in COMFORT_CASES
    # A Saturday has no default return. Keep the real button, date/time and state services.
    start = datetime(2027, 1, 16, 10, tzinfo=timezone.utc)
    if case == "home_night":
        start = start.replace(hour=21, minute=30)
    elif case == "return_deadline":
        start = start.replace(hour=16, minute=50)
    clock = patch.object(dt_util, "utcnow", side_effect=lambda: start + timedelta(seconds=offset[0]))
    if not comfort:
        # Real time plus a test offset: weather reports never look newer than the controller's clock.
        HumidifierStatus._now = staticmethod(lambda: dt_util.utcnow().timestamp() + offset[0])
    away = case.startswith("away_")
    manual = case.startswith("away_manual_") or (comfort and case not in ("return_low", "return_replaced"))
    if away:
        # Keep actual button timestamps, sensor ages and local dates. Change just the hour.
        hour = [7 if case == "away_floor" else 10]
        HumidifierStatus._local = staticmethod(lambda stamp: dt_util.utc_from_timestamp(stamp).replace(hour=hour[0]))

    def report(entity, value, attrs, context=None):
        if not comfort:
            hass.states.async_set(entity, value, attrs)
            return
        # HA timestamps state reports independently of dt_util.utcnow().
        stamp = dt_util.utcnow().timestamp()
        setter = hass.states.async_set.__func__.__code__
        if "timestamp" in setter.co_varnames[:setter.co_argcount + setter.co_kwonlyargcount]:
            hass.states.async_set(entity, value, attrs, context=context, timestamp=stamp)
        else:
            hass.states.async_set_internal(entity, value, attrs, False, context, None, stamp)
        assert hass.states.get(entity).last_reported.timestamp() == stamp

    def percent(entity, value):
        report(entity, str(value), {"unit_of_measurement": "%"})

    def device(*, power="on", **changes):
        state = hass.states.get(H)
        report(H, power, {**(state.attributes if state else HUMIDIFIER), **changes})

    async def ignore(call):
        pass

    async def set_humidity(call):
        assert call.data["entity_id"] == H
        calls.append(call.data["humidity"])
        called.set()
        if behaviour[0] == "echo":
            device(humidity=call.data["humidity"])
        elif behaviour[0] == "raise":
            raise HomeAssistantError("Fixture refused the command")
        elif behaviour[0] == "block":
            await never.wait()

    async def set_mode(call):
        assert call.data["entity_id"] == H
        calls.append(call.data["mode"])
        if behaviour[0] == "echo":
            mode = call.data["mode"]
            gear = {"manual_gear": int(mode[-1])} if mode.startswith("manual_") else {}
            device(mode=mode, **gear)

    async def unexpected_power(call):
        calls.append(call.service)

    try:
        for domain, action in (("climate", "set_temperature"), ("climate", "set_fan_mode"),
                               ("switch", "turn_on"), ("switch", "turn_off"), ("ai_task", "generate_data")):
            hass.services.async_register(domain, action, ignore)
        hass.services.async_register("humidifier", "set_humidity", set_humidity)
        if manual:
            hass.services.async_register("humidifier", "set_mode", set_mode)
            for action in ("turn_on", "turn_off"):
                hass.services.async_register("humidifier", action, unexpected_power)
        await hass.async_start()
        await hass.async_block_till_done()
        if comfort:
            from homeassistant.helpers import entity_registry as er

            clock.start()
            registry = er.async_get(hass)
            for entity_id in (H, RH, WATER):
                domain, name = entity_id.split(".")
                item = registry.async_get_or_create(domain, "fixture", name, suggested_object_id=name)
                assert item.entity_id == entity_id
        report("sensor.bedroom", "22.5", {"unit_of_measurement": "°C"})
        report("climate.fixture", "heat", {
            "current_temperature": 23.0, "target_temp_low": 21.5, "target_temp_high": 31})
        weather = WARM if away or case == "mobile_refill" else COLD
        report(W, "cloudy", {"temperature": 10, "temperature_unit": "°C"} if comfort else weather)
        if manual:
            device(mode="manual_3", manual_gear=3, supported_features=1)
        else:
            device()
        flow = hass.config_entries.flow
        form = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        settings = SETTINGS if localized else SETTINGS | {"localized_entities": False}
        if comfort:
            percent(WATER, 20 if case == "return_low" else 60)
            settings = settings | {"water_level_sensor": WATER}
            if case == "water_learning":
                settings["water_learning"] = True  # No room sensor or other new permission.
            else:
                percent(RH, 50)
                settings["bedroom_humidity_sensor"] = RH
                if case.startswith("home_"):
                    settings["home_humidity_boost"] = True
                if case.startswith("return_"):
                    settings["humidity_return"] = True
                if case in ("home_handoff", "return_eta", "return_deadline"):
                    settings["away_manual_mode"] = True
                if case == "home_handoff":
                    settings.update(humidity_return=True, water_learning=True)
        if away:
            percent(RH, 46)
            settings = settings | {"bedroom_humidity_sensor": RH, "away_humidity_floor": 40}
            if manual and case != "away_manual_default":
                settings["away_manual_mode"] = True
        if case in ("refill", "mobile_refill", "away_mobile_unload"):
            from homeassistant.components import persistent_notification
            from homeassistant.core import callback
            from homeassistant.helpers import entity_registry as er

            notices, pushes = [], []
            pushing = asyncio.Event()
            registry = er.async_get(hass)
            phone = registry.async_get_or_create("notify", "mobile_app", "fixture_iphone",
                                                 suggested_object_id="fixture_iphone")
            assert phone.entity_id == PHONE
            hass.states.async_set(PHONE, "unknown")  # No previous delivery timestamp.

            async def send_message(call):
                pushes.append(dict(call.data))
                if case == "away_mobile_unload":
                    pushing.set()
                    await never.wait()

            def check_pushes(*levels):
                assert len(pushes) == len(levels), pushes
                for payload, level in zip(pushes, levels, strict=True):
                    assert set(payload) == {"entity_id", "title", "message"}, payload
                    assert payload["entity_id"] in (PHONE, [PHONE]), payload
                    assert payload["title"] and payload["message"], payload
                    assert f"{level}%" in payload["title"] + payload["message"], payload

            hass.services.async_register("notify", "send_message", send_message)

            @callback
            def notify(action, updates):
                if "bedroom_heat_refill" in updates:
                    notices.append((action, updates["bedroom_heat_refill"]))

            persistent_notification.async_register_callback(hass, notify)
            percent(WATER, 30 if away else 20)
            settings = settings | {"water_level_sensor": WATER, "refill_notification": case != "mobile_refill"}
            if case != "refill":
                settings["refill_notify"] = PHONE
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

        async def press(key):
            button = entry.runtime_data.controls[key]
            await hass.services.async_call("button", "press", {"entity_id": button.entity_id}, blocking=True)
            await hass.async_block_till_done()
            assert entry.runtime_data.status._presence.state == ("away" if key == "departure" else "home")

        async def cold():
            await enable()
            await settle(10 * M)
            assert calls == [40] and hass.states.get(H).attributes["humidity"] == 40, calls
            assert status().core.owner == 55

        async def sample(minute, humidity, level=60):
            offset[0] = minute * M
            device()
            percent(WATER, level)
            if humidity is not None:
                percent(RH, humidity)
            await settle()
            await hass.async_block_till_done()

        async def eta(minute):
            value = start + timedelta(minutes=minute)
            control = entry.runtime_data.controls["return"]
            await hass.services.async_call("datetime", "set_value", {
                "entity_id": control.entity_id, "datetime": value.isoformat()}, blocking=True)
            await hass.async_block_till_done()
            assert hass.states.get(control.entity_id).attributes["timestamp"] == value.timestamp()

        if case == "water_learning":
            from custom_components.bedroom_heat.water_learning import learning_key

            assert entry.data["water_learning_ids"] == [registry.async_get(k).id for k in (H, WATER)]
            history = Store(hass, 1, learning_key(entry))

            async def interval(start):
                for minute in range(28):
                    await sample(start + minute, None, 60 if minute < 3 else 50 if minute < 23 else 40)
                await sample(start + 28, None, 100)  # A refill must not count as another sample.

            await choose("humidifier_control", "仅记录")
            await interval(0)
            count = "water_samples" if localized else "耗水样本数"
            assert hass.states.get(status().entity_id).attributes[count] == 1
            assert await history.async_load() is None and not calls
            await enable()
            assert hass.states.get(status().entity_id).attributes[count] == 0
            await interval(30)
            await reload()
            await settle()
            attrs = hass.states.get(status().entity_id).attributes
            if localized:
                assert attrs["water_samples"] == 1, attrs
                assert attrs["water_rates"]["manual_3"]["points_per_hour"] == 30, attrs
            else:
                assert attrs["耗水样本数"] == 1, attrs
                assert attrs["各模式耗水"]["manual_3"]["百分点/小时"] == 30, attrs
            assert (await history.async_load())["samples"] == {"manual_3": [[10, 1200]]}
            await hass.config_entries.async_remove(entry.entry_id)
            await hass.async_block_till_done()
            assert await history.async_load() is None
            assert not calls, calls
        elif case.startswith("return_"):
            switched = ["auto", 43]
            restored = [*switched, 55, "manual_3"]
            await enable()
            if case != "return_deadline":
                await eta(180)
            assert not calls, calls
            await press("departure")
            if case == "return_eta":
                assert calls == switched, calls
                await eta(61)
                assert calls == switched, calls
                await eta(60)  # The ETA event itself must release the setback.
                assert calls == restored, calls
                assert entry.runtime_data.status._presence.state == "away"
                await sample(1, 49, 20)
                await reload()
                await settle()
                assert calls == restored, calls  # The same ETA stays released as water drops.
                await sample(12, 49, 40)
                await eta(15 * 60)  # Later return, valid on the following day.
                assert calls == restored + switched, calls
                await press("arrival")
                assert calls == restored * 2, calls
            elif case == "return_replaced":
                from homeassistant.config_entries import SOURCE_RECONFIGURE

                assert calls == [43] and status().core.owner == 55
                registry.async_remove(H)
                hass.states.async_remove(H)
                other = registry.async_get_or_create("humidifier", "fixture", "new", suggested_object_id="fixture")
                assert other.entity_id == H and other.id != entry.data["humidity_return_ids"][0]
                device(humidity=43)
                await sample(1, 49)
                await press("arrival")
                await choose("control", "暂停")
                form = await flow.async_init(DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id})
                result = await flow.async_configure(form["flow_id"], settings | {"humidity_return": False})
                assert result.get("reason") == "reconfigure_successful", result.get("errors")
                await loaded()
                assert not entry.options.get("humidifier_control")
                await enable()
                await sample(2, 49)
                assert calls == [43] and status().core.owner == 43, calls
            elif case == "return_low":
                assert calls == [43], calls
                await eta(2)
                await sample(1, 49, 20)
                assert calls == [43], calls
                await sample(2, 49, 20)
                assert calls == [43, 55], calls
            else:
                assert entry.runtime_data.status._due(entry.runtime_data.status._presence.departed) is None
                await sample(9, 49)
                assert calls == switched, calls
                await sample(10, 49)
                assert calls == restored, calls
        elif case.startswith("home_"):
            if case == "home_override":
                await choose("control", "自动")
                await choose("humidifier_control", "仅记录")
            else:
                await enable()
            await press("arrival")
            await sample(0, 39)
            await sample(9, 39)
            assert not calls, calls
            if case == "home_manual":
                from homeassistant.core import Context

                report(H, "on", {**hass.states.get(H).attributes, "current_humidity": 46},
                       context=Context(user_id="fixture"))
                await settle()
                device(current_humidity=45)
                await settle()
            elif case == "home_cancel":
                save = status()._save

                async def empty_during_save():
                    await save()
                    if status().borrowed_speed:
                        status()._save = save
                        percent(WATER, 0)

                status()._save = empty_during_save
            elif case in ("home_replaced", "home_recover"):
                if case == "home_recover":
                    await sample(10, 39)
                    assert status().borrowed_speed and calls == ["manual_4"]
                registry.async_remove(WATER)
                hass.states.async_remove(WATER)
                item = registry.async_get_or_create("sensor", "fixture", "replacement",
                                                    suggested_object_id="water_level")
                assert item.entity_id == WATER and item.id != entry.data["home_humidity_boost_ids"][-1]
            await sample(10, 39)
            if case == "home_manual":
                for minute in (18, 27, 36, 39, 46):
                    await sample(minute, 39)
                    assert not calls, calls
                await sample(49, 39)
                assert calls == ["manual_4"], calls
            elif case == "home_recover":
                from homeassistant.config_entries import SOURCE_RECONFIGURE

                await sample(11, 50)
                await reload()
                await choose("control", "暂停")
                form = await flow.async_init(DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id})
                result = await flow.async_configure(form["flow_id"], settings | {"home_humidity_boost": False})
                assert result.get("reason") == "reconfigure_successful", result.get("errors")
                await loaded()
                assert not status().borrowed_speed and calls == ["manual_4"], calls
                assert not entry.options.get("humidifier_control")
            elif case in ("home_cancel", "home_replaced"):
                if case == "home_cancel":
                    assert hass.states.get(WATER).state == "0"
                await reload()
                await settle()
                assert not calls and not status().borrowed_speed, calls
            elif case == "home_override":
                await choose("control", "暂停")
                await choose("humidifier_control", "自动")
                await sample(20, 39)
                assert not calls, calls
                await choose("control", "自动")
                for minute in (21, 26, 29):
                    await sample(minute, 39)
                    assert not calls, calls
                await sample(31, 39)
                assert calls == ["manual_4"], calls
                device(mode="manual_2", manual_gear=2)
                await settle()
                await reload()
                await sample(32, 50)
                assert calls == ["manual_4"] and hass.states.get(H).attributes["mode"] == "manual_2"
            else:
                assert calls == ["manual_4"] and status().borrowed_speed, calls
                if case == "home_boost":
                    await sample(18, 39)
                    await sample(24, 39)
                    assert calls == ["manual_4"], calls
                    await sample(25, 39)
                    assert calls == ["manual_4", "manual_5"], calls
                    await reload()
                    await sample(26, 48)
                    assert calls == ["manual_4", "manual_5", "manual_3"], calls
                elif case == "home_weather":
                    report(W, "cloudy", {"temperature": 999, "temperature_unit": "°C"})
                    await sample(11, 39)
                    assert calls == ["manual_4", "manual_3"], calls
                elif case == "home_night":
                    await sample(20, 39)
                    await sample(29, 39)
                    assert calls == ["manual_4"], calls
                    await sample(30, 39)
                    assert calls == ["manual_4", "manual_3"], calls
                else:
                    assert case == "home_handoff"
                    await eta(180)
                    await sample(11, 47)
                    await press("departure")
                    assert calls == ["manual_4", "manual_3", "auto", 43], calls
                    assert status().core.mode.original == "manual_3"
                    assert status().log[-1]["return_at"] == (start + timedelta(minutes=180)).isoformat()
                    await sample(12, 47)  # Arrival must be strictly later than departure.
                    await press("arrival")
                    assert calls[-2:] == [55, "manual_3"], calls
                assert not status().borrowed_speed
                assert hass.states.get(H).attributes["manual_gear"] == 3
        elif case == "cold":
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
        elif case == "away_unload":
            await enable()
            save = status()._save

            async def interrupt_before_service():
                if status().core.sent:
                    called.set()
                    await never.wait()
                await save()

            status()._save = interrupt_before_service
            button = entry.runtime_data.controls["departure"]
            await hass.services.async_call("button", "press", {"entity_id": button.entity_id}, blocking=True)
            await asyncio.wait_for(called.wait(), 5)
            async with asyncio.timeout(10):
                assert await hass.config_entries.async_unload(entry.entry_id)
            stored = (await Store(hass, 1, "bedroom_heat.humidifier").async_load())["state"]
            assert not calls and stored["sent"] is None and stored["away"] is None
        elif case == "away_mobile_unload":
            await enable()
            await press("departure")
            assert calls == [43], calls
            called.clear()
            try:
                percent(WATER, 10)
                await asyncio.wait_for(pushing.wait(), 5)
                # The phone service remains blocked while the bedroom needs its original target.
                percent(RH, 43)
                await asyncio.wait_for(called.wait(), 5)
                assert calls == [43, 55], calls
                async with asyncio.timeout(5):
                    assert await hass.config_entries.async_unload(entry.entry_id)
            finally:
                never.set()
            await hass.async_block_till_done()
            check_pushes(10)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await loaded()
            check_pushes(10)  # Ambiguous delivery at unload must not be retried.
            assert [action for action, _ in notices] == ["added"], notices
        elif case == "away_manual_replaced":
            from homeassistant.helpers import entity_registry as er

            await enable()
            hass.states.async_remove(H)
            item = er.async_get(hass).async_get_or_create("humidifier", "fixture", "new", suggested_object_id="fixture")
            assert item.entity_id == H
            device(mode="manual_3", manual_gear=3, supported_features=1)
            await reload()
            await press("departure")
            assert not calls, calls
        elif case == "away_manual_capabilities":
            await enable()
            percent(RH, 45.9)
            await press("departure")
            assert not calls
            for changes in ({"manual_gear": 2}, {"manual_gear": True}, {"supported_features": 0},
                            {"available_modes": ["auto"]}, {"mode": "MANUAL_3"},
                            {"min_humidity": None}, {"humidity": 55.5}):
                device(**(HUMIDIFIER | {"manual_gear": 3, "mode": "manual_3", "supported_features": 1} | changes))
                percent(RH, 46)
                await settle()
                assert not calls, (changes, calls)
        elif case == "away_manual_late":
            behaviour[0] = "silent"
            await choose("control", "自动")
            await choose("humidifier_control", "仅记录")
            await press("departure")
            assert not calls, calls
            await choose("humidifier_control", "自动")
            await settle()
            assert calls == ["auto"], calls
            await press("arrival")
            assert calls == ["auto"], calls
            device(mode="auto")  # The original command reached the device after arrival.
            await settle()
            assert calls == ["auto", "manual_3"], calls
        elif manual:
            await enable()
            assert not calls, calls
            if case == "away_manual_arrival":
                behaviour[0] = "silent"  # A successful service call is not a device acknowledgement.
            elif case == "away_manual_cancel":
                save = status()._save

                async def change_during_save():
                    await save()
                    status()._save = save
                    device(mode="manual_4", manual_gear=4)

                status()._save = change_during_save
            await press("departure")
            if case in ("away_manual_default", "away_manual_cancel"):
                await reload()
                await settle()
                assert not calls, calls
                mode = "manual_3" if case == "away_manual_default" else "manual_4"
                assert hass.states.get(H).attributes["mode"] == mode
            elif case == "away_manual_arrival":
                assert calls == ["auto"], calls
                await reload()
                assert calls == ["auto"], calls
                device(mode="auto")
                await settle()
                assert calls == ["auto", 43], calls
                device(humidity=43)
                await settle()
                await reload()
                await press("arrival")
                assert calls == ["auto", 43, 55], calls
                device(humidity=55)
                await settle()
                assert calls == ["auto", 43, 55, "manual_3"], calls
                device(mode="manual_3")
                await settle()
                await reload()
                assert calls == ["auto", 43, 55, "manual_3"], calls
            elif case == "away_manual_floor":
                assert calls == ["auto", 43], calls
                percent(RH, 43)
                await settle()
                assert calls == ["auto", 43, 55] and hass.states.get(H).attributes["mode"] == "auto", calls
                hour[0] = 17
                await settle()
                assert calls == ["auto", 43, 55, "manual_3"], calls
            elif case == "away_manual_cold":
                assert calls == ["auto", 43], calls
                hass.states.async_set(W, "cloudy", COLD)
                await settle()
                assert calls == ["auto", 43, 40], calls
                await press("arrival")
                assert calls == ["auto", 43, 40, "manual_3"], calls
                assert hass.states.get(H).attributes["humidity"] == 40
            else:
                assert calls == ["auto", 43], calls
                if case == "away_manual_off":
                    device(power="off")
                else:
                    assert case == "away_manual_change"
                    device(mode="manual_4", manual_gear=4)
                await settle()
                await reload()
                await press("arrival")
                assert calls == ["auto", 43], calls
        elif away:
            await enable()
            assert not calls, calls  # No explicit departure yet.
            if case == "away_cancel":
                save = status()._save

                async def dry_during_save():
                    await save()
                    if status().core.sent:
                        percent(RH, 42)

                status()._save = dry_during_save
            await press("departure")
            if case == "away_cancel":
                assert not calls and not status().core.sent and not status().core.away
                status()._save = save
                percent(RH, 46)
                await settle()
            if case == "away_floor":
                assert not calls, calls
                hour[0] = 8
                await settle()
            assert calls == [43] and status().core.owner == 55, calls
            if localized:
                attrs = hass.states.get(status().entity_id).attributes
                assert attrs["bedroom_humidity"] == 46 and attrs["away_humidity_floor"] == 40
                assert attrs["away_humidity"] == "saving"
            if case == "away_arrival":
                await reload()
                assert calls == [43] and status().core.owner == 55, calls
                await press("arrival")
                assert calls == [43, 55], calls  # No timer tick or ten-minute wait.
            elif case == "away_floor":
                percent(RH, 43.1)
                await hass.async_block_till_done()
                assert calls == [43], calls
                percent(RH, 43)
                await hass.async_block_till_done()
                assert calls == [43, 55], calls
                if localized:
                    assert hass.states.get(status().entity_id).attributes["away_humidity"] == "near_floor"
            elif case == "away_stale":
                await settle(601)
                assert calls == [43, 55], calls
            elif case == "away_cancel":
                hour[0] = 17
                await settle()
                assert calls == [43, 55], calls
            else:
                hass.states.async_set(W, "cloudy", COLD)
                await hass.async_block_till_done()
                assert calls == [43, 40], calls
                percent(RH, 39)
                await press("arrival")
                assert calls == [43, 40] and status().core.owner == 55, calls
        elif case == "refill":
            await choose("control", "自动")
            await choose("humidifier_control", "仅记录")
            await settle()
            assert not calls and not notices, (calls, notices)
            hass.states.async_set(W, "cloudy", WARM)
            await choose("humidifier_control", "自动")
            await settle()
            state = hass.states.get(status().entity_id)
            if localized:
                assert state.state == "refill" and state.attributes["water_status"] == "low"
                assert state.attributes["water_level"] == 20
            else:
                assert state.state.startswith("请补水"), state
            assert len(notices) == 1, notices
            action, data = notices[0]
            assert action == "added" and data["notification_id"] and data["message"]
            percent(WATER, "unavailable")
            await settle()
            await reload()
            percent(WATER, 10)
            await settle()
            assert len(notices) == 1 and not calls, (notices, calls)
            percent(WATER, 21)
            await settle()
            assert [action for action, _ in notices] == ["added", "removed"], notices
            assert notices[-1][1]["notification_id"] == data["notification_id"]
            if localized:
                assert hass.states.get(status().entity_id).attributes["water_status"] == "normal"
            percent(WATER, 0)
            await settle()
            assert [action for action, _ in notices] == ["added", "removed", "added"], notices
            assert not calls, calls
            await hass.config_entries.async_remove(entry.entry_id)
            await hass.async_block_till_done()
            assert [action for action, _ in notices] == ["added", "removed", "added", "removed"], notices
            check_pushes()  # Selecting a local reminder never grants mobile consent.
        elif case == "mobile_refill":
            await loaded()
            assert entry.data["refill_notify_id"] == phone.id
            check_pushes()
            await choose("control", "自动")
            await choose("humidifier_control", "仅记录")
            await choose("control", "暂停")
            await choose("humidifier_control", "自动")
            check_pushes()
            await choose("control", "自动")
            check_pushes(20)

            async def water(minute, value):
                offset[0] = minute * M
                percent(WATER, value)
                await hass.async_block_till_done()
                # An unchanged percentage may not emit a state change. Exercise the timer path too.
                await status()._push.async_check()
                await hass.async_block_till_done()

            await water(1, 0)
            await water(8, 10)
            await water(9, 0)
            await water(17, "unavailable")
            await water(18, 0)
            await water(26, 0)
            await reload()
            await water(35, 0)
            check_pushes(20)
            await water(36, 0)
            check_pushes(20, 0)
            assert pushes[0]["title"] != pushes[1]["title"], pushes
            await reload()
            await water(37, 10)
            await water(38, 0)
            await water(49, 0)
            await water(50, 21)
            await water(51, 10)
            check_pushes(20, 0)
            await water(52, 80)
            await water(54, 80)
            await water(55, 10)
            check_pushes(20, 0, 10)
            await water(56, 0)
            # Some devices keep the old water reading while the unit itself is offline.
            hass.states.async_set(H, "unavailable", HUMIDIFIER)
            await water(67, 0)
            check_pushes(20, 0, 10)
            device()
            await water(68, 0)
            await water(76, 0)
            check_pushes(20, 0, 10)
            await water(78, 0)
            check_pushes(20, 0, 10, 0)
            assert not notices and not calls, (notices, calls)
            from custom_components.bedroom_heat.refill import store_key

            history = Store(hass, 1, store_key(entry))
            assert (await history.async_load())["stage"] == "zero"
            await hass.config_entries.async_remove(entry.entry_id)
            await hass.async_block_till_done()
            assert await history.async_load() is None
        else:
            raise ValueError(case)
    finally:
        if comfort:
            clock.stop()
        await hass.async_stop()
        loop.set_exception_handler(previous_handler)
    assert not errors, errors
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
