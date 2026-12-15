"""Offline first-arrival acceptance. In the pinned HA image run

    python3 -B /src/test_arrival_ha.py --scratch /evidence/ha-fixture

Mount the candidate at /src (read-only) and the assigned scratch at the writable
destination. Each case runs in its own HA process with a new package/config.
"""
import argparse
import asyncio
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


ARRIVAL = "input_button.bedroom_heat_arrival"
DEPARTURE = "input_button.bedroom_heat_departure"
PRESENCE = "居住状态"
ARRIVED = "最近实际到家时间"
READING = "实际到家卧温_°C"
HOME, AWAY, UNKNOWN = "有人在家", "全家离家", "未知"


def presence(f, expected):
    attrs = f.attributes()
    assert attrs.get(PRESENCE) == expected, (expected, attrs)


def arrival_record(f, when, degrees):
    attrs = f.attributes()
    assert datetime.fromisoformat(attrs[ARRIVED]) == when, (when, attrs)
    assert attrs.get(READING) == degrees, (degrees, attrs)


def learning(f):
    attrs = f.attributes()
    return attrs["已学习行程数"], dict(attrs["分档提前量修正_分钟"])


async def press(f, minute, button):
    from homeassistant.components import input_button

    f.at(minute)
    # Some HA releases read datetime.now(UTC) directly in the button entity.
    # Move only its clock; the registered press service and state event are real.
    class ButtonClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return f.now.astimezone(tz) if tz else f.now.astimezone().replace(tzinfo=None)

    with ExitStack() as clocks:
        if getattr(input_button, "datetime", None) is datetime:
            clocks.enter_context(patch.object(input_button, "datetime", ButtonClock))
        if hasattr(input_button, "utcnow"):
            clocks.enter_context(patch.object(input_button, "utcnow", return_value=f.now))
        await f.helper("input_button", "press", {"entity_id": button})
    # Check that the real helper received the press on the fixture clock.
    state = f.hass.states.get(button)
    assert datetime.fromisoformat(state.state) == f.now, (button, state.state, f.now)
    return f.now


async def begin_trip(f, eta=100):
    await f.eta_at(eta)
    await press(f, 1, DEPARTURE)
    presence(f, AWAY)
    f.check_command(0, 21.5)


async def early_setback(f):
    from test_cold_ha import CLIMATE

    await f.eta_at(100)
    # Use a different upper limit and fan than the other cases.
    f.at(1)
    attrs = dict(f.hass.states.get(CLIMATE).attributes, target_temp_high=28.5, fan_mode="auto")
    f.set_state(CLIMATE, "heat", attrs)
    await f.hass.async_block_till_done()
    await press(f, 2, DEPARTURE)
    await f.room(4, 22.1)
    original_learning = learning(f)
    arrived = await press(f, 5, ARRIVAL)
    expected = [("set_temperature", {"entity_id": CLIMATE, "target_temp_low": low,
                                     "target_temp_high": 28.5}) for low in (21.5, 24)]
    assert f.calls == expected, f.calls
    presence(f, HOME)
    arrival_record(f, arrived, 22.1)
    await f.room(9, 23.0)
    await press(f, 10, ARRIVAL)
    await f.room(100, 22.9)  # A normal eligible trip would learn from this shortfall.
    arrival_record(f, arrived, 22.1)
    assert learning(f) == original_learning
    unit = f.hass.states.get(CLIMATE)
    assert f.calls == expected and unit.state == "heat", f.calls
    assert unit.attributes["target_temp_low"] == 24 and unit.attributes["fan_mode"] == "auto"
    assert unit.attributes["target_temp_high"] == 28.5


async def scheduled(f, *, early):
    await begin_trip(f)
    before = learning(f)
    await f.room(40, 21.5)
    f.check_command(1, 24)
    presence(f, AWAY)
    if early:
        arrived = await press(f, 41, ARRIVAL)
        presence(f, HOME)
        arrival_record(f, arrived, 21.5)
    await f.room(100, 23.0)
    if early:
        assert learning(f) == before, "Early arrival entered ordinary lead-time learning"
    else:
        presence(f, AWAY)  # Neither ETA nor a fresh report is actual arrival.
        assert f.attributes().get(ARRIVED) is None
        assert learning(f)[0] == before[0] + 1, "Control trip did not finish normally at ETA"
        arrived = await press(f, 101, ARRIVAL)
        presence(f, HOME)
        arrival_record(f, arrived, 23.0)
    f.check_command(1, 24)


async def freshness(f):
    await f.room(1, 22.2)
    await f.eta_at(14)
    presence(f, UNKNOWN)
    assert f.attributes().get(ARRIVED) is None and f.attributes().get(READING) is None
    first = await press(f, 11, ARRIVAL)
    arrival_record(f, first, 22.2)  # The report is exactly ten minutes old.
    await f.eta_at(180)
    await press(f, 12, DEPARTURE)
    second = await press(f, 13, ARRIVAL)
    presence(f, HOME)
    arrival_record(f, second, None)  # Do not carry forward the previous arrival's sample.
    await f.room(14, 23.1)
    await press(f, 15, ARRIVAL)
    arrival_record(f, second, None)  # A later report or repeated arrival cannot backfill it.
    f.check_command(1, 24)


async def reordered(f):
    from test_control_races import timer_before_callbacks

    await f.room(1, 22.0)
    await f.eta_at(180)
    # An unseen older departure is delivered after two real arrivals. It is
    # still within the button freshness window and newer than the first press.
    arrived = await press(f, 2, ARRIVAL)
    await press(f, 2 + 10 / 60, ARRIVAL)
    f.at(2 + 11 / 60)
    older = arrived + timedelta(seconds=5)
    await timer_before_callbacks(f, lambda: f.set_state(DEPARTURE, older.isoformat(), {}))
    presence(f, HOME)
    arrival_record(f, arrived, 22.0)
    assert not f.calls, f.calls
    await press(f, 3, DEPARTURE)
    await press(f, 3 + 10 / 60, DEPARTURE)
    f.at(3 + 11 / 60)
    between = f.now - timedelta(seconds=5)
    f.set_state(ARRIVAL, between.isoformat(), {})
    await f.hass.async_block_till_done()
    presence(f, AWAY)
    arrival_record(f, arrived, 22.0)
    f.check_command(0, 21.5)
    current = await press(f, 4, ARRIVAL)
    presence(f, HOME)
    arrival_record(f, current, 22.0)
    f.check_command(1, 24)


async def invalid_signals(f):
    await begin_trip(f)
    f.at(5)
    for value, attrs in (
        ((f.now - timedelta(minutes=2)).isoformat(), {}),
        (f.now.isoformat(), {"restored": True}),
        ("unavailable", {}),
        ("unknown", {}),
        ((f.now + timedelta(hours=1)).isoformat(), {}),
    ):
        f.set_state(ARRIVAL, value, attrs)
        await f.hass.async_block_till_done()
        presence(f, AWAY)
        assert f.attributes().get(ARRIVED) is None
        f.check_command(0, 21.5)
    await f.room(6, "unavailable")
    current = await press(f, 7, ARRIVAL)
    presence(f, HOME)
    arrival_record(f, current, None)
    f.check_command(1, 24)


async def hold(f, occupancy, cold, warm):
    if occupancy == AWAY:
        await begin_trip(f, eta=300)
        original, count = 21.5, 1
    else:
        if occupancy == HOME:
            arrived = await press(f, 1, ARRIVAL)
            arrival_record(f, arrived, None)  # Only the thermostat's wall sensor exists.
        original, count = 24, 0
    presence(f, occupancy)
    # A whole hold just above the cold threshold must not start the boost.
    for minute in (2, 7, 12, 17):
        await f.room(minute, cold + 0.1)
    for minute in (18, 23, 28, 32.99):
        await f.room(minute, cold)
        assert len(f.calls) == count, f.calls
    await f.room(33, cold)
    target = f.check_command(count)
    assert target > original
    for minute in (34, 39, 44):
        await f.room(minute, warm - 0.1)
        f.check_command(count, target)
    for minute in (45, 50, 54.99):
        await f.room(minute, warm)
        f.check_command(count, target)
    await f.room(55, warm)
    f.check_command(count + 1, original)
    presence(f, occupancy)


async def boost_handoff(f):
    await begin_trip(f, eta=180)
    initial_learning = learning(f)
    for minute in (2, 7, 12, 17):
        await f.room(minute, 19.5)
    target = f.check_command(1)
    assert target > 24, "Fixture needs a distinct temporary target to observe restoration"
    await f.room(18, 21.5)
    await f.room(23, 21.5)
    arrived = await press(f, 24, ARRIVAL)
    presence(f, HOME)
    arrival_record(f, arrived, 21.5)
    assert f.attributes().get("临时加热恢复设定_°C") == 24
    # Home is occupied now. A dip below 21.5 must break recovery even
    # though every report would still satisfy the away recovery threshold.
    for minute, value in ((25, 21.4), (30, 21.4), (35, 21.4), (36, 21.5), (41, 21.5)):
        await f.room(minute, value)
        f.check_command(1, target)
    await press(f, 42, ARRIVAL)
    await f.room(45.99, 21.5)
    f.check_command(1, target)
    await f.room(46, 21.5)
    f.check_command(2, 24)
    await f.room(180, 21.5)
    assert learning(f) == initial_learning
    arrival_record(f, arrived, 21.5)
    f.check_command(2, 24)


async def boost_preheat_raise(f):
    """A warmer wall needs a higher preheat now, before the bedroom recovers."""
    from custom_components.bedroom_heat import policy
    from test_cold_ha import CLIMATE, controller

    # Other HA fixtures pin preheating at 24. Exercise the real policy here.
    with patch.object(controller, "preheat_target", policy.preheat_target):
        await begin_trip(f, eta=95)
        before = learning(f)
        f.at(2)
        f.climate(21.5, wall=23)
        for minute in (2, 7, 12, 17):
            await f.room(minute, 19.5)
        f.check_command(1, 24)
        assert f.controller._cold.run.phase == "active"

        f.at(18)
        f.climate(24, wall=23.5)
        f.set_state(f.controller._living, 23.8, {"unit_of_measurement": "°C"})
        await f.hass.async_block_till_done()
        await f.room(19.99, 19.5)
        f.check_command(1, 24)

        # ETA minus 75 minutes. Delay the hardware echo to distinguish a
        # service call from either a reservation or a confirmed setpoint.
        f.acknowledge = False
        await f.room(20, 19.5)
        f.check_command(2, 24.5)
        assert f.hass.states.get(CLIMATE).attributes["target_temp_low"] == 24
        assert not f.controller._trip.acknowledged
        await f.tick(20.5)
        f.check_command(2, 24.5)
        f.at(21)
        f.acknowledge = True
        f.climate(24.5, wall=23.5)
        await f.hass.async_block_till_done()
        await f.room(23, 19.5)  # Beyond the retry deadline.
        f.check_command(2, 24.5)

        # Warm recovery must not overwrite the raised target with 21.5 or 24.
        for minute in range(25, 96, 5):
            await f.room(minute, 22.3)
            f.check_command(2, 24.5)
            if minute == 40:
                trip = f.controller._trip
                assert trip and trip.acknowledged and trip.target == 24.5
                assert trip.mixed and not trip.learn
        assert f.controller._trip is None
        assert learning(f) == before, "Mixed boost and preheat entered normal learning"


async def legacy_boost_night_takeover(f):
    """Night control takes over a boost with an unexecuted preheat from an earlier version."""
    from test_cold_ha import CLIMATE, HIGH, controller

    c = f.controller
    origin = f.start.replace(hour=20, minute=25, second=0)
    c._night_clock = lambda: origin + (f.now - f.start)
    assert f.hass.states.is_state(controller.AI, "仅本地")
    await f.room(1, 19.5)
    await press(f, 2, ARRIVAL)
    presence(f, HOME)

    # Seed only the prior episode after startup. The arrival helper, current
    # device reports, scheduled local decision and ACKs all go through HA.
    now = f.now.timestamp()
    started = now - 8 * 3600
    c._records.start("low_temp", started, 24, 19.4, started, {"room_goal_c": 21.5})
    obs = c._records.active["low_temp"]
    assert obs.readback(24, started, now=started, room=19.4, room_at=started)
    saved = {"boost": {"original": 21.5, "target": 24, "high": HIGH, "fan": "auto",
                       "started": started, "restore_to": 24.5, "phase": "active",
                       "attempts": 1, "last_attempt": started}}
    c._cold = controller.ColdControl(saved, now, records=c._records, away=c._prefs.away)
    c._cold.set_presence(c._presence.state, now)
    c._preheat_raised = {"low": 24.5, "at": now - 4 * 3600}

    unit = dict(f.hass.states.get(CLIMATE).attributes, current_temperature=24,
                fan_modes=["auto", "low", "medium", "high"])
    f.at(3)
    f.set_state(CLIMATE, "heat", unit)
    f.set_state(c._living, 23.7, {"unit_of_measurement": "°C"})
    await f.room(4, 19.6)
    assert c._trip is None and c._cold.run.phase == "active" and not f.calls

    # Keep both writes pending until the thermostat reports their actual values.
    f.acknowledge = False
    c._night_tick(None)
    await f.hass.async_block_till_done()
    expected = [("set_temperature", {"entity_id": CLIMATE, "target_temp_low": 25,
                                     "target_temp_high": HIGH}),
                ("set_fan_mode", {"entity_id": CLIMATE, "fan_mode": "medium"})]
    assert f.calls == expected, (f.calls, c._night.decisions[-1])
    row = c._night.decisions[-1]
    assert row["source"] == "local" and row["applied"] and c._cold.run is None
    assert set(c._night_session["writes"]) == {"low", "fan"}
    f.at(5)
    f.set_state(CLIMATE, "heat", dict(unit, target_temp_low=25, fan_mode="medium"))
    await f.hass.async_block_till_done()
    await f.room(8, 19.6)
    assert f.calls == expected and not c._night_session["writes"]
    assert c._night_session["low"] == 24  # Never restore the setback or unused 24.5.


async def cancelled(f, cause):
    from test_cold_ha import CLIMATE, MODE

    await begin_trip(f)
    f.at(3)
    if cause == "paused":
        await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "暂停"})
    else:
        f.climate(23 if cause == "manual" else 21.5, mode="off" if cause == "off" else "heat")
        await f.hass.async_block_till_done()
    if cause == "manual":
        # An already-away household can repeat its automation after the trip
        # has yielded. This is not a second departure authorizing a setback.
        await press(f, 3.5, DEPARTURE)
        presence(f, AWAY)
        assert len(f.calls) == 1, f.calls
    unit = f.hass.states.get(CLIMATE)
    await f.room(4, 22.8)
    arrived = await press(f, 5, ARRIVAL)
    presence(f, HOME)
    arrival_record(f, arrived, 22.8)
    assert len(f.calls) == 1 and f.hass.states.get(CLIMATE) is unit, f.calls
    if cause == "paused":
        assert f.hass.states.is_state(MODE, "暂停")
        await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "自动"})
    elif cause == "off":
        f.climate(21.5)
        await f.hass.async_block_till_done()
    await f.tick(100)
    assert len(f.calls) == 1, f.calls


async def manual_block(f):
    await begin_trip(f, eta=180)
    for minute in (2, 7, 12, 17):
        await f.room(minute, 19.5)
    f.check_command(1)
    f.at(18)
    f.climate(23)
    await f.hass.async_block_till_done()
    arrived = await press(f, 19, ARRIVAL)
    presence(f, HOME)
    arrival_record(f, arrived, 19.5)
    for minute in (20, 25, 30, 35, 40):
        await f.room(minute, 19.5)
    assert len(f.calls) == 2, f"Arrival defeated manual takeover: {f.calls}"


async def thermostat_gap(f, outcome):
    from test_cold_ha import CLIMATE, MODE

    if outcome != "no_trip":
        await begin_trip(f, eta=180)
    else:
        await f.eta_at(180)
    count = len(f.calls)
    f.at(2)
    f.set_state(CLIMATE, "unavailable", {})
    await f.hass.async_block_till_done()
    if outcome == "no_trip":
        await press(f, 3, DEPARTURE)
        presence(f, AWAY)
    await f.room(4, 22.6)
    arrived = await press(f, 5, ARRIVAL)
    presence(f, HOME)
    arrival_record(f, arrived, 22.6)
    f.at(6)
    f.set_state(CLIMATE, "heat", {"current_temperature": 23.5, "fan_mode": f.fan})
    await f.hass.async_block_till_done()
    assert len(f.calls) == count, f"Write without complete range: {f.calls}"
    if outcome == "paused":
        await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "暂停"})
    f.at(7)
    f.climate(23 if outcome == "manual" else 21.5)
    await f.hass.async_block_till_done()
    await f.tick(8)
    if outcome == "eligible":
        f.check_command(count, 24)
    else:
        await f.tick(180)
        assert len(f.calls) == count, f"Arrival revived ineligible controls: {f.calls}"
    presence(f, HOME)
    arrival_record(f, arrived, 22.6)


async def missing_departure(f):
    from test_cold_ha import CLIMATE

    await f.eta_at(100)
    f.at(1)
    assert f.hass.states.async_remove(CLIMATE)
    await f.hass.async_block_till_done()
    await press(f, 2, DEPARTURE)
    presence(f, AWAY)
    assert not f.calls, f.calls
    f.at(4)
    f.climate(21.5)  # Reconnecting at setback is not evidence HA owns it.
    await f.room(40, 21.5)
    await f.room(100, 23.0)
    presence(f, AWAY)
    arrived = await press(f, 101, ARRIVAL)
    presence(f, HOME)
    arrival_record(f, arrived, 23.0)
    assert not f.calls, f.calls


async def living_balance(f):
    """Real HA state_changed and state_reported events, local control, thermostat ACK."""
    living = "sensor.example_living_temperature"
    c = f.controller
    assert c._living == living
    c._night_clock = lambda: f.now.replace(hour=20)
    c._night.add(f.now.timestamp(), {"bedroom_c": 21.9, "living_c": 25.4, "priority": "living_room",
                                    "heat_setpoint_c": 24.0, "fan": f.fan}, None)
    for minute, value in ((1, 25.4), (6, 25.4), (8, 24.9), (9, 25.4), (14, 25.4), (19, 25.4)):
        await f.room(minute, 22.1)
        f.climate(24, wall=23.5)
        f.set_state(living, value, {"unit_of_measurement": "°C"})
        await f.hass.async_block_till_done()
        c._night_tick(None)
        await f.hass.async_block_till_done()
        if minute < 19:
            assert not f.calls, f.calls
    f.check_command(0, 23.5)
    assert len(f.calls) == 1 and not c._night_session["writes"]
    assert c._night.decisions[-1].get("extra_balance")
    assert c._night.decisions[-1]["source"] == "local"
    assert c._night.due((f.start + timedelta(minutes=30)).timestamp())


CASES = {
    "living_balance": (living_balance, {}),
    "early_setback": (early_setback, {}),
    "early_preheat": (scheduled, {"early": True}),
    "after_eta": (scheduled, {"early": False}),
    "freshness": (freshness, {}),
    "reordered": (reordered, {}),
    "invalid_signals": (invalid_signals, {}),
    "home_holds": (hold, {"occupancy": HOME, "cold": 20.5, "warm": 21.5}),
    "away_holds": (hold, {"occupancy": AWAY, "cold": 19.5, "warm": 20.5}),
    "unknown_holds": (hold, {"occupancy": UNKNOWN, "cold": 20, "warm": 21}),
    "boost_handoff": (boost_handoff, {}),
    "boost_preheat_raise": (boost_preheat_raise, {}),
    "legacy_boost_night_takeover": (legacy_boost_night_takeover, {}),
    "manual_block": (manual_block, {}),
    "missing_departure": (missing_departure, {}),
    **{cause: (cancelled, {"cause": cause}) for cause in ("paused", "off", "manual")},
    **{"gap_" + value: (thermostat_gap, {"outcome": value})
       for value in ("eligible", "manual", "paused", "no_trip")},
}


async def run_child(case, directory):
    from homeassistant import bootstrap
    from homeassistant.runner import RuntimeConfig
    from homeassistant.util import dt as dt_util
    from test_cold_ha import Fixture, MODE

    hass = await bootstrap.async_setup_hass(
        RuntimeConfig(config_dir=str(directory), skip_pip=True, verbose=False, safe_mode=False))
    assert hass is not None, "Fixture HA config did not load"
    f = Fixture(hass, datetime.now(timezone.utc).replace(microsecond=0))
    if case == "legacy_boost_night_takeover":
        f.fan = "auto"
    for name in ("set_temperature", "set_hvac_mode", "set_fan_mode", "turn_on", "turn_off"):
        hass.services.async_register("climate", name, f.service)
    with patch.object(dt_util, "utcnow", side_effect=lambda: f.now):
        try:
            f.climate(24)
            await hass.async_start()
            await hass.async_block_till_done()
            assert hass.states.is_state(MODE, "暂停") and not f.calls
            await f.helper("input_select", "select_option", {"entity_id": MODE, "option": "自动"})
            for entity, name in ((ARRIVAL, "第一人到家通知"), (DEPARTURE, "全家离家通知")):
                helper = hass.states.get(entity)
                assert helper and helper.attributes.get("friendly_name") == name, (entity, helper)
            status, = (s for s in hass.states.async_all("sensor")
                       if s.attributes.get("friendly_name") == "卧室回家预热状态")
            f.controller = hass.data["entity_components"]["sensor"].get_entity(status.entity_id)
            presence(f, UNKNOWN)
            assert not f.calls, f.calls
            scenario, kwargs = CASES[case]
            await scenario(f, **kwargs)
        finally:
            await hass.async_stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, help="Assigned writable HA fixture root")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--child", choices=CASES, help=argparse.SUPPRESS)
    parser.add_argument("cases", nargs="*", help="Optional case names (default: all)")
    args = parser.parse_args()
    if args.list:
        print("\n".join(CASES))
        return
    if not __debug__:
        parser.error("Assertions must be enabled")
    if args.child:
        asyncio.run(run_child(args.child, Path.cwd()))
        return
    selected = args.cases or list(CASES)
    if unknown := set(selected).difference(CASES):
        parser.error(f"Unknown cases: {sorted(unknown)}")
    if not args.scratch:
        parser.error("Pass --scratch pointing to the assigned fixture directory")
    script = Path(__file__).resolve()
    root = args.scratch.resolve()
    root.mkdir(parents=True, exist_ok=True)
    failed = []
    for case in selected:
        with TemporaryDirectory(prefix=case + "-", dir=root) as temporary:
            directory = Path(temporary)
            shutil.copytree(script.parent / "custom_components", directory / "custom_components",
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            shutil.copy2(script.parent / "bedroom_heat.example.yaml", directory / "bedroom_heat.yaml")
            (directory / "configuration.yaml").write_text(
                "homeassistant:\n  name: Test\n  latitude: 40.7\n  longitude: -74.0\n"
                "  elevation: 100\n  unit_system: metric\n  time_zone: America/New_York\n"
                "  country: US\n  packages:\n    bedroom_heat: !include bedroom_heat.yaml\n")
            try:
                result = subprocess.run([sys.executable, "-B", str(script), "--child", case],
                                        cwd=directory, timeout=120,
                                        env=dict(os.environ, TMPDIR=temporary, PYTHONDONTWRITEBYTECODE="1"))
                passed = result.returncode == 0
            except subprocess.TimeoutExpired:
                passed = False
            print(f"{'PASS' if passed else 'FAIL'} arrival HA: {case}", flush=True)
            if not passed:
                failed.append(case)
    print(f"{len(selected) - len(failed)}/{len(selected)} arrival HA cases passed", flush=True)
    if failed:
        sys.exit("Failed: " + ", ".join(failed))


if __name__ == "__main__":
    main()
