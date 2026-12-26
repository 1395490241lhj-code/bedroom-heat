"""Offline HA integration checks. Run python3 -B /src/test_cold_ha.py with --network none."""
import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from homeassistant import bootstrap
from homeassistant.runner import RuntimeConfig
from homeassistant.util import dt as dt_util

from custom_components.bedroom_heat import presentation, sensor as controller
from custom_components.bedroom_heat.sensor import CLIMATE, ETA, MODE, ROOM

# These cases run the trip state machine at the base 24°C. test_preheat_target covers a raised preheat.
controller.preheat_target = lambda room, wall, high, prefs: prefs.home

HIGH = 30.5
FAN = "low"
CASES = ("home", "home_at_comfort", "existing_setback", "departure", "manual", "off", "pause",
         "interrupted", "restart", "handoff_above_24", "handoff_at_24", "forecast", "unacknowledged",
         "room_silent", "room_unavailable", "late_restore", "manual_high", "manual_fan",
         "resume_automatic", "resume_heat", "range_readback", "manual_then_departure")
FORECAST_KEYS = {"预计卧室温度_°C", "预测签发", "预测到期"}


class Fixture:
    """Only the physical thermostat and sensor are faked. All events use HA's state machine."""

    def __init__(self, hass, start):
        self.hass = hass
        self.start = self.now = start
        self.calls = []
        self.acknowledge = True
        self.fan = FAN
        self.controller = None

    def at(self, minute):
        when = self.start + timedelta(minutes=minute)
        assert when >= self.now, "Fixture clock moved backwards"
        self.now = when

    def set_state(self, entity_id, value, attrs, *, stamp=None, context=None):
        # HA's state machine uses epoch seconds independently of dt_util.utcnow().
        # Some releases expose timestamp only on the setter used by HA entities.
        timestamp = (self.now if stamp is None else stamp).timestamp()
        states = self.hass.states
        setter = states.async_set.__func__.__code__
        if "timestamp" in setter.co_varnames[:setter.co_argcount + setter.co_kwonlyargcount]:
            states.async_set(entity_id, str(value), attrs, context=context, timestamp=timestamp)
        else:
            states.async_set_internal(entity_id, str(value), attrs, False, context, None, timestamp)
        actual = states.get(entity_id).last_reported.timestamp()
        assert actual == timestamp, f"Fixture failed to timestamp {entity_id}: {actual} != {timestamp}"

    def climate(self, low, mode="heat", wall=23.5):
        self.set_state(CLIMATE, mode, {"current_temperature": wall, "target_temp_low": low,
                                      "target_temp_high": HIGH, "fan_mode": self.fan})

    async def service(self, call):
        data = dict(call.data)
        self.calls.append((call.service, data))
        if self.acknowledge and call.service == "set_temperature" and "target_temp_low" in data:
            current = self.hass.states.get(CLIMATE)
            attrs = dict(current.attributes)
            attrs.update({key: data[key] for key in ("target_temp_low", "target_temp_high")
                          if key in data})
            self.set_state(CLIMATE, current.state, attrs, context=call.context)

    async def tick(self, minute):
        self.at(minute)
        await self.controller._tick(self.now)
        await self.hass.async_block_till_done()
        # Check the translated view of the same real decisions, without sending a
        # second set of commands or changing the legacy fixture's state.
        status = self.controller
        code, _ = presentation.heating_state(status.native_value)
        assert code != "other", status.native_value
        log = status._night.decisions
        view = presentation.heating_attributes(status.extra_state_attributes, log[-1] if log else None)
        assert view.get("last_result") != "other", view.get("last_detail")
        assert "presence" in view and "version" in view

    async def room(self, minute, value, *, tick=True, age=0):
        self.at(minute)
        self.set_state(ROOM, value, {"unit_of_measurement": "°C"},
                       stamp=self.now - timedelta(minutes=age))
        await self.hass.async_block_till_done()
        if tick:
            await self.tick(minute)

    async def helper(self, domain, service, data):
        await self.hass.services.async_call(domain, service, data, blocking=True)
        await self.hass.async_block_till_done()

    async def depart(self):
        await self.helper("input_button", "press", {"entity_id": "input_button.bedroom_heat_departure"})

    def attributes(self):
        return self.hass.states.get(self.controller.entity_id).attributes

    async def eta_at(self, minute):
        await self.helper("input_datetime", "set_datetime", {
            "entity_id": ETA, "timestamp": (self.start + timedelta(minutes=minute)).timestamp()})

    def check_command(self, index, expected=None):
        assert len(self.calls) == index + 1, (
            f"Expected exactly {index + 1} climate command(s) at {self.now}, got {self.calls}"
        )
        service, data = self.calls[index]
        assert service == "set_temperature", self.calls
        assert set(data) == {"entity_id", "target_temp_low", "target_temp_high"}, data
        assert data["entity_id"] == CLIMATE and data["target_temp_high"] == HIGH, data
        low = data["target_temp_low"]
        if expected is None:
            assert 24 <= low <= 25.5, f"Cold boost outside 24–25.5°C: {data}"
        else:
            assert low == expected, f"Expected original heating threshold {expected}: {data}"
        state = self.hass.states.get(CLIMATE)
        assert state.state == "heat" and state.attributes["fan_mode"] == self.fan
        assert state.attributes["target_temp_high"] == HIGH
        if self.acknowledge:
            assert state.attributes["target_temp_low"] == low
        return low

    async def boost(self, *, room=20):
        # Equal numeric readings still have distinct last_reported timestamps.
        for minute in (1, 6, 11, 15.99):
            await self.room(minute, room)
            assert not self.calls, f"Command before 15 minutes of cold reports: {self.calls}"
        await self.room(16, room)
        return self.check_command(0)

    async def recover(self, original, commands_before=1):
        for minute in (21, 26, 30.99):
            await self.room(minute, 21)
            assert len(self.calls) == commands_before, "Restored before 10 minutes of warm reports"
        await self.room(31, 21)
        self.check_command(commands_before, original)


async def interrupted(f):
    # An old sample, or ticks over one fresh report, must never qualify a window.
    await f.room(1, 19, age=60)
    await f.room(2, 20)
    for minute in (7, 12, 17, 22):
        await f.tick(minute)
    assert not f.calls, f"Repeated ticks armed a single sample: {f.calls}"
    await f.room(23, 20)
    assert not f.calls, "A stale gap joined two cold windows"
    await f.room(28, 19.5)
    # Interruption and return both arrive between timer evaluations.
    await f.room(32, "unavailable", tick=False)
    await f.room(33, 19.5)
    await f.room(42, 20, age=1)
    await f.tick(43)
    assert f.attributes()["低温启动进度"] == "8/15 分钟"
    assert not f.calls, "A sensor outage was counted toward the 15-minute window"
    await f.room(48, 20)
    f.check_command(0)
    assert f.attributes()["距21°C_°C"] == 1 and "距23.5°C_°C" not in f.attributes()
    async with f.controller._lock:
        f.at(48.5)
        f.set_state(ROOM, 21.2, {"unit_of_measurement": "°C"})
        f.at(49)
        f.set_state(ROOM, 21, {"unit_of_measurement": "°C"})
        await asyncio.sleep(0)
    await f.hass.async_block_till_done()
    assert f.attributes()["首次达到21°C_分钟"] == 0.5
    for minute in (54, 59, 64):
        await f.tick(minute)
    assert len(f.calls) == 1, "A single warm report restored heat on timer ticks"
    await f.room(65, 21)
    await f.room(71, 21.2)
    await f.tick(73)
    assert f.attributes()["回温确认进度"] == "6/10 分钟"
    # Queue the dip and the return before HA can evaluate either event.
    f.at(74)
    f.set_state(ROOM, 20.5, {"unit_of_measurement": "°C"})
    await f.room(75, 21)
    await f.room(78, 21)
    assert f.attributes()["卧室30分钟温升_°C"] == 1
    assert f.attributes().get("客厅30分钟温升_°C") is None
    await f.room(81, 21)
    await f.tick(84)
    assert f.attributes()["回温确认进度"] == "6/10 分钟"
    assert len(f.calls) == 1, "A dip below 21°C was counted toward recovery"
    await f.room(85, 21)
    f.check_command(1, 23)
    result = f.attributes()["最近一次加热结果"]
    assert result["卧室30分钟温升_°C"] == 1 and result.get("客厅30分钟温升_°C") is None, result


async def handoff(f, at_24):
    # At 19.5°C the schedule's lead is 75 min. Its deadline crosses at minute 20.
    await f.eta_at(95)
    f.climate(21.5, wall=23 if at_24 else 23.5)
    await f.hass.async_block_till_done()
    assert f.controller._trip is None, "A manual setback armed the schedule"
    await f.depart()
    assert f.controller._trip, "A real departure did not arm the schedule"
    left = f.controller._trip.left
    attrs = f.attributes()
    samples = attrs["已学习行程数"]
    corrections = dict(attrs["分档提前量修正_分钟"])
    target = await f.boost(room=19.5)
    if at_24:
        assert target == 24, target
    else:
        assert target > 24, target
    for minute, room in ((19, 20), (20, 20), (24, 19.9), (25, 21), (30, 21), (34.99, 21)):
        await f.room(minute, room)
        f.check_command(0, target)
        trip = f.controller._trip
        assert trip and trip.left == left, "Lost the original departure"
        if minute >= 20:
            assert trip.requested and f.attributes().get("临时加热恢复设定_°C") == 24, (
                "Due preheat did not reserve 24°C while the cold boost remained active")

    await f.room(35, 21)
    last = 0 if at_24 else 1
    f.check_command(last, 24)
    trip = f.controller._trip
    assert trip and trip.left == left and trip.acknowledged and not trip.learn, (
        "Expected original trip to own 24°C and exclude the mixed heating episode from learning")
    for minute in range(40, 96, 5):
        # At ETA this fresh, below-comfort reading would normally teach a +5 min correction.
        await f.room(minute, 22.3)
        f.check_command(last, 24)
    assert f.controller._trip is None, "Scheduled trip did not finish at its original ETA"
    attrs = f.attributes()
    assert attrs["已学习行程数"] == samples and attrs["分档提前量修正_分钟"] == corrections, (
        "Mixed trip affected learning")


async def unacknowledged(f):
    f.acknowledge = False
    await f.boost()
    first = f.calls[0]
    for minute in (16, 16, 17):
        await f.tick(minute)
        assert f.calls == [first], "An unacknowledged request caused an immediate repeat"
    for minute in range(18, 79, 2):
        await f.room(minute, 20)
    # Two unconfirmed requests, then one more pair after the 30-minute fault delay.
    assert 1 <= len(f.calls) <= 4 and all(call == first for call in f.calls), (
        f"Uninterrupted cold caused unbounded or changed requests: {f.calls}")
    count = len(f.calls)
    for minute in (80, 85, 90):
        await f.room(minute, 21)
    assert len(f.calls) == count, "Sent a restore for an unacknowledged boost"
    assert f.hass.states.get(CLIMATE).attributes["target_temp_low"] == 23


async def lost_room(f, unavailable):
    target = await f.boost()
    await f.room(22, 19.5)  # The last valid report arrives six minutes into the boost.
    if unavailable:
        await f.room(30, "unavailable")
        await f.room(66, "unavailable")
    await f.tick(66.99)
    f.check_command(0, target)
    await f.tick(67.1)
    f.check_command(1, 23)
    assert "临时加热恢复设定_°C" not in f.attributes(), "Boost remained active after restoration"
    await f.tick(72)
    f.check_command(1, 23)


async def late_restore(f):
    # Initial 21.5°C is a pre-existing setback. No departure has occurred.
    await f.eta_at(150)
    target = await f.boost()
    f.acknowledge = False
    await f.recover(21.5)
    await f.tick(32.99)
    f.check_command(1, 21.5)
    await f.tick(33)
    f.check_command(2, 21.5)
    for minute in (33, 35, 40, 45, 50):
        await f.room(minute, 21.5)
        f.check_command(2, 21.5)
        assert f.hass.states.get(CLIMATE).attributes["target_temp_low"] == target
        assert f.attributes().get("临时加热恢复设定_°C") == 21.5, "Lost the pending restoration"

    # The device finally reports the requested range, long after the retry interval.
    f.at(51)
    f.acknowledge = True
    f.climate(21.5)
    await f.hass.async_block_till_done()
    await f.tick(51)
    assert "临时加热恢复设定_°C" not in f.attributes()
    assert f.controller._trip is None, "Late acknowledgement at 21.5°C created a departure"
    record = (await f.controller._store.async_load())["completed"][-1]
    assert record["source"] == "low_temp" and not record["interrupted"], record
    assert record["time_to_confirmed_recovery_s"] == 15 * 60, record
    assert record["elapsed_s"] == 35 * 60, record  # Includes waiting for the restore ACK.
    await f.eta_at(65)  # A fictitious trip would now be due.
    await f.room(56, 21.5)
    f.check_command(2, 21.5)


async def manual_control(f, attribute):
    target = await f.boost()
    f.at(17)
    unit = f.hass.states.get(CLIMATE)
    attrs = dict(unit.attributes)
    attrs[attribute] = 29 if attribute == "target_temp_high" else "high"
    f.set_state(CLIMATE, unit.state, attrs)
    await f.hass.async_block_till_done()
    assert "临时加热恢复设定_°C" not in f.attributes(), f"Manual {attribute} edit did not release control"
    # A warmer wall would normally request another increase. The manual edit wins.
    f.at(18)
    attrs["current_temperature"] = 26
    f.set_state(CLIMATE, unit.state, attrs)
    await f.hass.async_block_till_done()
    for minute, room in ((19, 20), (24, 20), (29, 20), (34, 20), (35, 21), (40, 21), (45, 21)):
        await f.room(minute, room)
    assert len(f.calls) == 1, f"Automation overwrote manual {attribute} edit: {f.calls}"
    state = f.hass.states.get(CLIMATE)
    assert state.state == "heat" and state.attributes["target_temp_low"] == target
    assert state.attributes["target_temp_high"] == attrs["target_temp_high"]
    assert state.attributes["fan_mode"] == attrs["fan_mode"]


async def manual_then_departure(f):
    """A hand change made at home must not switch off the away line after everyone leaves."""
    await f.eta_at(600)
    await f.boost()
    f.at(17)
    f.climate(23.5)
    await f.hass.async_block_till_done()
    assert "低温加热最迟重新待命" in f.attributes(), "The hand change did not hold the boost"
    for minute in (18, 23, 28, 34):
        await f.room(minute, 19.5)
    assert len(f.calls) == 1, f"A boost ignored the hand change while someone was home: {f.calls}"
    f.at(35)
    await f.depart()
    f.check_command(1, 21.5)
    assert not {"低温加热最迟重新待命", "低温加热重新待命条件"} & set(f.attributes()), f.attributes()
    saved = await f.controller._store.async_load()
    assert saved["cold_blocked"] is False and saved["presence"]["state"] == "away", saved
    for minute in (36, 41, 46, 50.99):
        await f.room(minute, 19.5)
        assert len(f.calls) == 2, "Heated before 15 minutes at the away line"
    await f.room(51, 19.5)
    f.check_command(2)
    assert f.attributes()["临时加热恢复设定_°C"] == 21.5


async def resume_cold_monitoring(f, paused):
    target = await f.boost()
    f.at(17)
    if paused:
        await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "暂停"})
    else:
        f.climate(target, mode="off")
        await f.hass.async_block_till_done()
    f.at(18)
    f.climate(23.5, mode="heat" if paused else "off")
    await f.hass.async_block_till_done()
    for minute in (19, 24, 29, 34, 38):
        await f.room(minute, 20)
    f.at(39)
    if paused:
        await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "自动"})
    else:
        f.climate(23.5)
        await f.hass.async_block_till_done()
    await f.tick(39)
    for minute in (40, 45, 50, 54.99):
        await f.room(minute, 20)
        assert len(f.calls) == 1, "Cold evidence from before re-enable caused an early command"
    await f.room(55, 20)
    f.check_command(1)
    for minute in (56, 61, 66):
        await f.room(minute, 21)
    f.check_command(2, 23.5)


def issue_forecast(path, origin, target, trend, room):
    """Append the shadow runner's pending-row format to this scenario's private study DB."""
    path.parent.mkdir(exist_ok=True)
    payload = {"version": 1, "bootstrap": False, "training": 12, "daylight": False,
               "control": ["heat", target, "auto"], "room": room,
               "features": [trend - room, 23.5 - room, target - 23.5, 4 - room, 0.0],
               "forecasts": {"trend": trend, "persistence": room, "ridge": room + 0.1}}
    assert origin % 1800 == 0, "Synthetic issue should use a normal half-hour slot"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS runner (id INTEGER PRIMARY KEY, last_tick REAL, ticks INTEGER)")
        db.execute("""CREATE TABLE IF NOT EXISTS forecasts (
            slot INTEGER PRIMARY KEY, origin INTEGER NOT NULL, due INTEGER NOT NULL,
            written REAL NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL,
            scored_at REAL, result TEXT)""")
        db.execute("INSERT INTO forecasts VALUES (?,?,?,?,?,?,NULL,NULL)",
                   (origin, origin, origin + 1800, origin + 0.5, "pending", json.dumps(payload)))
    return path.read_bytes()


def assert_study_unmodified(path, before):
    assert path.read_bytes() == before, "Controller modified the forecast database"
    assert set(path.parent.iterdir()) == {path}, "Controller created a study sidecar"


def assert_forecast(f, origin, trend):
    attrs = f.attributes()
    assert attrs.get("预计卧室温度_°C") == trend, f"Missing issued trend in HA status: {attrs}"
    assert datetime.fromisoformat(attrs["预测签发"]).timestamp() == origin + 0.5
    assert datetime.fromisoformat(attrs["预测到期"]).timestamp() == origin + 1800


async def forecast(f, directory):
    path = directory / ".bedroom-heat-study" / "forecasts-v1.sqlite3"
    await f.room(1, 22.3)
    origin = int(f.start.timestamp()) + 120
    before = issue_forecast(path, origin, 23, 22.65, 22.3)
    await f.room(3, 22.3)
    assert_forecast(f, origin, 22.65)
    assert not f.calls, "Displaying a forecast caused a climate command"
    for minute, target in ((4, 23.5), (5, 23)):
        f.at(minute)
        f.climate(target)
        await f.hass.async_block_till_done()
        await f.tick(minute)
        assert FORECAST_KEYS.isdisjoint(f.attributes()), "Obsolete forecast survived a control change"

    f.at(7)
    f.climate(23, mode="off")
    await f.hass.async_block_till_done()
    for minute in (8, 13, 18, 23):
        await f.room(minute, 19.5)
        assert FORECAST_KEYS.isdisjoint(f.attributes())
    assert not f.calls, "Off mode with auto fan received a climate command"
    await f.room(24, 22.3)
    f.fan = FAN
    f.climate(23)
    await f.hass.async_block_till_done()
    assert FORECAST_KEYS.isdisjoint(f.attributes())
    await f.eta_at(97)
    f.at(25)
    f.fan = "auto"
    f.climate(21.5)
    await f.hass.async_block_till_done()
    assert f.controller._trip is None
    await f.depart()
    assert f.controller._trip and not f.calls, "Expected a pending schedule without a climate command"
    assert_study_unmodified(path, before)

    # A newer issue is valid while awaiting preheat. At minute 37 the ordinary
    # 60-minute lead becomes due, with the forecast still 25 minutes from expiry.
    origin += 1800
    before = issue_forecast(path, origin, 21.5, 22.72, 22.3)
    await f.room(33, 22.3)
    assert_forecast(f, origin, 22.72)
    await f.room(36, 22.3)
    assert not f.calls
    living = "sensor.test_forecast_living_temperature"
    assert f.hass.states.get(living) is None
    f.controller._watch_living(living)
    degrees = {"unit_of_measurement": "°C"}
    f.set_state(living, 24.8, degrees)
    f.acknowledge = False
    await f.room(37, 22.4)
    f.check_command(0, 24)
    f.at(37.5)
    f.set_state(living, 24.1, degrees)
    await f.room(38, 22.3)
    f.acknowledge = True
    f.climate(24)
    await f.hass.async_block_till_done()
    await f.tick(38)
    attrs = f.attributes()
    assert FORECAST_KEYS.isdisjoint(attrs), "Normal preheat retained the issued prediction"
    assert attrs.get("卧室实测_°C") == 22.3 and attrs.get("本次实测温升_°C") == 0, attrs
    assert attrs["距23.5°C_°C"] == 1.2 and "距21°C_°C" not in attrs
    deadline = f.start + timedelta(minutes=97)
    assert datetime.fromisoformat(attrs["预计到家"]) == deadline
    for minute in (42, 47, 52, 57):
        await f.room(minute, 22.8)
    assert_study_unmodified(path, before)

    # This row matches the *current* control. Heating phase alone should exclude it.
    origin += 1800
    before = issue_forecast(path, origin, 24, 23.82, 22.8)
    await f.room(63, 23.1)
    await f.room(67, 23.3)
    await f.room(68, 23.6)
    assert f.attributes()["已预热_分钟"] == 30
    f.at(68.125)
    f.set_state(living, 24.5, degrees)
    f.at(68.25)
    f.set_state(living, 24.6, degrees)
    await f.hass.async_block_till_done()
    await f.tick(68.25)
    attrs = f.attributes()
    assert FORECAST_KEYS.isdisjoint(attrs), "Displayed a new prediction while actually heating"
    assert attrs.get("卧室实测_°C") == 23.6 and attrs.get("本次实测温升_°C") == 1.3, attrs
    assert attrs["卧室30分钟温升_°C"] == 1.3 and attrs["客厅30分钟温升_°C"] == 0.4, attrs
    assert datetime.fromisoformat(attrs["预计到家"]) == deadline
    f.check_command(0, 24)
    f.at(72)
    f.set_state(living, 25.1, degrees)
    for minute in (72, 77, 82, 87, 92, 97):
        await f.room(minute, 23.6)
    f.check_command(0, 24)
    result = f.attributes()["最近一次加热结果"]
    assert result["来源"] == "回家预热" and result["起始卧温_°C"] == 22.3, result
    assert result["30分钟温升_°C"] == 1.3 and result["到家卧温_°C"] == 23.6, result
    assert result["卧室30分钟温升_°C"] == 1.3 and result["客厅30分钟温升_°C"] == 0.4, result
    assert datetime.fromisoformat(result["结束"]) == deadline
    f.at(98)
    f.climate(24, mode="auto")
    await f.hass.async_block_till_done()
    for minute in (99, 104, 109, 114):
        await f.room(minute, 19.5)
    assert len(f.calls) == 1, "Auto HVAC mode received a heating command"
    assert_study_unmodified(path, before)


async def run_case(directory, case, start):
    hass = await bootstrap.async_setup_hass(
        RuntimeConfig(config_dir=str(directory), skip_pip=True, verbose=False, safe_mode=False))
    assert hass is not None, "Temporary HA config failed to load"
    f = Fixture(hass, start)
    if case == "forecast":
        f.fan = "auto"
    for service in ("set_temperature", "set_hvac_mode", "set_fan_mode", "turn_on", "turn_off"):
        hass.services.async_register("climate", service, f.service)
    original = {"existing_setback": 21.5, "departure": 21.5, "late_restore": 21.5,
                "home_at_comfort": 24}.get(case, 23)
    restart = case == "resume"
    with patch.object(dt_util, "utcnow", side_effect=lambda: f.now):
        try:
            # Seed hardware state before startup so even startup commands are captured.
            if restart:
                f.at(24)
                f.climate(float((directory / "fake_thermostat_low").read_text()))
            elif case == "home_at_comfort":
                # A warm wall thermostat can mask a cold bedroom even at the usual 24°C.
                f.climate(original, wall=26)
            else:
                f.climate(original)
            await hass.async_start()
            await hass.async_block_till_done()
            if not restart:
                assert hass.states.is_state(MODE, "暂停"), "A new installation must start paused"
                assert not f.calls, f.calls
                await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "自动"})
            assert hass.states.is_state(MODE, "自动"), "Missing automatic helper"
            assert hass.states.get("input_button.bedroom_heat_departure") is not None, "Missing departure helper"
            component = hass.data["entity_components"]["sensor"]
            status = next(s for s in hass.states.async_all("sensor")
                          if s.attributes.get("friendly_name") == "卧室回家预热状态")
            f.controller = component.get_entity(status.entity_id)
            assert not f.calls, f"Unexpected startup climate command(s): {f.calls}"

            if restart:
                await f.room(25, 21)
                await f.tick(30)
                await f.room(31, 21)
                await f.tick(34)
                assert f.attributes()["回温确认进度"] == "6/10 分钟"
                assert not f.calls, "Restart duplicated the boost or counted pre-restart hold time"
                await f.room(35, 21)
                f.check_command(0, original)
                return
            if case == "interrupted":
                await interrupted(f)
                return
            if case == "range_readback":
                f.at(1)
                f.set_state(CLIMATE, "heat", {"target_temp_low": None, "target_temp_high": None,
                                              "current_temperature": 21.5, "fan_mode": FAN})
                for minute in (2, 7, 12, 17):
                    await f.room(minute, 19.9)
                attrs = f.attributes()
                assert attrs["温控范围回读"] == "等待恒温器回传温控范围"
                assert "低温启动进度" not in attrs and "回温确认进度" not in attrs
                assert not f.calls, f.calls
                return
            if case.startswith("handoff_"):
                await handoff(f, case == "handoff_at_24")
                return
            if case == "unacknowledged":
                await unacknowledged(f)
                return
            if case in ("room_silent", "room_unavailable"):
                await lost_room(f, case == "room_unavailable")
                return
            if case == "late_restore":
                await late_restore(f)
                return
            if case in ("manual_high", "manual_fan"):
                await manual_control(f, "target_temp_high" if case == "manual_high" else "fan_mode")
                return
            if case in ("resume_automatic", "resume_heat"):
                await resume_cold_monitoring(f, case == "resume_automatic")
                return
            if case == "manual_then_departure":
                await manual_then_departure(f)
                return
            if case == "forecast":
                await forecast(f, directory)
                return
            if case == "departure":
                # The ETA is outside the schedule's largest lead throughout the cold cycle.
                await f.helper("input_datetime", "set_datetime", {
                    "entity_id": ETA, "timestamp": (start + timedelta(hours=4)).timestamp()})
                assert f.controller._trip is None, "Startup at the setback armed a trip"
                await f.depart()
                assert f.controller._trip, "A real departure must arm the separate return schedule"
                left = f.controller._trip.left

            target = await f.boost(room=19.5 if case == "departure" else 20)
            assert target > original, "A cold-room command did not raise the heating threshold"
            if case == "restart":
                # The controller persists itself through its real HA Store. Only the fake
                # physical thermostat needs external state to survive the process boundary.
                await f.room(17, 21)
                await f.room(23, 21)
                assert f.attributes()["回温确认进度"] == "6/10 分钟"
                (directory / "fake_thermostat_low").write_text(str(target))
                return
            if case in ("manual", "off", "pause"):
                f.at(17)
                if case == "manual":
                    await f.room(17, 23.6)
                    f.at(18)
                    f.climate(23.5)
                elif case == "off":
                    f.climate(target, mode="off")
                else:
                    await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "暂停"})
                await hass.async_block_till_done()
                for minute, value in ((18, 20), (23, 20), (28, 20), (33, 20),
                                      (34, 21), (39, 21), (44, 21)):
                    await f.room(minute, value)
                assert len(f.calls) == 1, f"Cold control overrode {case}: {f.calls}"
                if case in ("off", "pause"):
                    assert {"低温启动进度", "回温确认进度"}.isdisjoint(f.attributes())
                if case == "manual":
                    result = f.attributes()["最近一次加热结果"]
                    assert result["来源"] == "低温临时加热" and result["首次达到21°C_分钟"] == 1, result
                    assert result["达标记录"] not in ("已回温并保持10分钟", "已达标"), result
                return

            await f.recover(original)
            await f.tick(32)
            f.check_command(1, original)
            if case == "home":
                result = f.attributes()["最近一次加热结果"]
                assert result["来源"] == "低温临时加热" and result["首次达到21°C_分钟"] == 5, result
                assert result["达标记录"] == "已回温并保持10分钟", result
            elif case == "departure":
                assert f.controller._trip and f.controller._trip.left == left, (
                    "Restoring the setback lost or replaced the actual departure")
                await f.helper("input_datetime", "set_datetime", {
                    "entity_id": ETA, "timestamp": (f.now + timedelta(minutes=25)).timestamp()})
                f.check_command(2, 24)
            elif case == "existing_setback":
                assert f.controller._trip is None, "Restoring 21.5°C created a fictitious departure"
                await f.helper("input_datetime", "set_datetime", {
                    "entity_id": ETA, "timestamp": (f.now + timedelta(minutes=25)).timestamp()})
                assert len(f.calls) == 2, "A fictitious departure issued a scheduled command"
        finally:
            await hass.async_stop()


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--child":
        asyncio.run(run_case(Path(__file__).resolve().parent, sys.argv[2],
                             datetime.fromtimestamp(float(sys.argv[3]), timezone.utc)))
        return
    assert len(sys.argv) == 1, "Run python3 -B /src/test_cold_ha.py"
    source = Path(__file__).resolve().parent
    for case in CASES:
        with TemporaryDirectory(prefix="bedroom-cold-ha-") as directory:
            dest = Path(directory)
            shutil.copytree(source / "custom_components", dest / "custom_components")
            shutil.copy2(source / "bedroom_heat.example.yaml", dest / "bedroom_heat.yaml")
            script = Path(shutil.copy2(__file__, dest))
            (dest / "configuration.yaml").write_text(
                "homeassistant:\n  name: Test\n  latitude: 40.7\n  longitude: -74.0\n"
                "  elevation: 100\n  unit_system: metric\n  time_zone: America/New_York\n"
                "  country: US\n  packages:\n    bedroom_heat: !include bedroom_heat.yaml\n")
            start = int(datetime.now(timezone.utc).timestamp()) + 1
            if case == "forecast":
                # Two minutes of startup eligibility precede the next half-hour issue.
                start = (start // 1800 + 2) * 1800 - 120
            for phase in (("restart", "resume") if case == "restart" else (case,)):
                subprocess.run([sys.executable, "-B", str(script), "--child", phase, str(start)],
                               check=True, cwd=dest, timeout=120)
            print(f"PASS cold HA: {case}", flush=True)


if __name__ == "__main__":
    main()
