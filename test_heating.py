"""Exercise the installed HA integration entry point against an isolated fake thermostat."""
import asyncio
import shutil
import subprocess
import sys
import unittest
from tempfile import TemporaryDirectory
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from custom_components.bedroom_heat.policy import Trip, arrival, lead_minutes, learn_correction


class ArrivalTests(unittest.TestCase):
    zone = ZoneInfo("America/New_York")

    def test_weekday_cutoff_in_local_time(self):
        # In New York the same wall-clock ETA has different UTC hours across seasons.
        for month, day, utc_hour in ((11, 30, 22), (6, 1, 21)):
            morning = datetime(2026, month, day, 9, tzinfo=self.zone)
            due = datetime(2026, month, day, utc_hour, 30, tzinfo=timezone.utc).timestamp()
            for hour, minute, expected in ((9, 0, due), (17, 0, due), (17, 29, due),
                                           (17, 30, None), (17, 31, None), (18, 0, None)):
                left = morning.replace(hour=hour, minute=minute)
                with self.subTest(left=left):
                    self.assertEqual(arrival(left, None), expected)

    def test_manual_eta_including_previous_1700_arrival(self):
        monday = datetime(2026, 11, 30, 9, tzinfo=self.zone)
        for hour in (17, 19):
            override = monday.replace(hour=hour)
            self.assertEqual(arrival(monday, override), override.timestamp())
        for stale in (monday, monday - timedelta(days=1)):
            self.assertEqual(arrival(monday, stale), monday.replace(hour=17, minute=30).timestamp())

    def test_cutoff_and_weekend_wait_for_dated_override(self):
        for day, hour in ((27, 18), (28, 9), (29, 9), (30, 17)):
            left = datetime(2026, 11, day, hour, 30, tzinfo=self.zone)
            with self.subTest(left=left):
                self.assertIsNone(arrival(left, None))
                self.assertIsNone(arrival(left, left))
                latest = left + timedelta(hours=36)
                self.assertEqual(arrival(left, latest), latest.timestamp())
                self.assertIsNone(arrival(left, latest + timedelta(seconds=1)))

    def test_override_window_counts_elapsed_hours_across_dst(self):
        # Both Saturday departures span the Sunday clock change.
        for month, day, monday_hour in ((3, 7, 7), (10, 31, 5)):
            left = datetime(2026, month, day, 18, tzinfo=self.zone)
            latest = (left + timedelta(days=2)).replace(hour=monday_hour)
            with self.subTest(left=left):
                self.assertEqual(arrival(left, latest), latest.timestamp())
                self.assertIsNone(arrival(left, latest + timedelta(seconds=1)))


async def exercise_advice(hass, entity, climate, report, eta, flush, depart, arrive, calls):
    """Use real HA selectors, registry and service schema with offline AI replies."""
    from homeassistant.components.ai_task import services as ai_services
    from homeassistant.components.ai_task.task import GenDataTaskResult
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers import entity_registry
    from homeassistant.util import dt as dt_util

    from custom_components.bedroom_heat.sensor import ETA

    primary = 'input_select.bedroom_heat_ai'
    assert hass.states.is_state(primary, '仅本地'), 'A fresh installation must start without cloud calls'
    registry = entity_registry.async_get(hass)
    domains = ('anthropic', 'google_generative_ai_conversation', 'openai_conversation')
    ids = []
    for index, domain in enumerate(domains):
        entry = registry.async_get_or_create('ai_task', domain, str(index),
                                              suggested_object_id=f'renamed_{index}')
        ids.append(entry.entity_id)
        # An unused task reports unknown even when it is available and ready.
        hass.states.async_set(entry.entity_id, 'unknown', {'supported_features': 1})
    ai_services.async_setup_services(hass)
    seen = []
    replies = []
    async def model(*, entity_id, task_name, instructions, structure, **kwargs):
        seen.append(entity_id)
        assert '22.0' in instructions and 'sensor.' not in instructions
        assert set(kwargs) == {'hass', 'context'}
        value = replies.pop(0)
        if value == 'timeout':
            await asyncio.sleep(30)
        if value == 'error':
            raise HomeAssistantError('synthetic outage')
        if callable(value):
            value = await value()
        if value in ('start', 'wait'):
            assert structure({'decision': value}) == {'decision': value}
        return GenDataTaskResult(conversation_id='fixture', data={'decision': value})
    async def begin():
        climate(24)
        await flush()
        await arrive()
        report(22)
        await eta(78)  # Local lead is 75 min, inside the five-minute advisory window.
        climate(21.5)
        await flush()
        await depart()
    async def select(value):
        await hass.services.async_call('input_select', 'select_option',
                                      {'entity_id': primary, 'option': value}, blocking=True)
        await flush()
    with (patch.object(ai_services, 'async_generate_data', side_effect=model),
          patch.object(sys.modules[entity.__class__.__module__], 'AI_TIMEOUT', 0.1, create=True)):
        await select('Claude')
        replies[:] = ['timeout', 'bad format', 'start']
        await begin()
        assert seen == ids and len(calls) == 1 and calls[-1]['target_temp_high'] == 31
        seen.clear()
        replies[:] = ['wait']
        await select('Gemini')
        await begin()
        await entity._tick(None)
        assert seen == [ids[1]] and len(calls) == 1, 'wait must not trigger another model'
        assert (await entity._store.async_load())['trip']['ai_asked']
        await eta(74)
        assert len(calls) == 2, 'wait must release control at the local deadline'
        await select('OpenAI')
        seen.clear()
        replies[:] = ['error', 'error', 'error']
        await begin()
        assert seen == [ids[2], ids[0], ids[1]] and len(calls) == 2
        await eta(74)
        assert len(calls) == 3
        seen.clear()
        await select('Claude')
        hass.states.async_set(ids[0], 'unavailable', {'supported_features': 1})
        async def manual_change():
            climate(25)
            return 'start'
        replies[:] = [manual_change]
        await begin()
        assert seen == [ids[1]] and len(calls) == 3 and entity._trip is None
        seen.clear()
        async def reschedule():
            when = dt_util.utcnow() + timedelta(minutes=150)
            await hass.services.async_call('input_datetime', 'set_datetime',
                {'entity_id': ETA, 'timestamp': when.timestamp()}, blocking=True)
            return 'start'
        replies[:] = [reschedule]
        await begin()
        assert seen == [ids[1]] and len(calls) == 3
        save = entity._save
        async def disable_at_final_save():
            await save()
            if entity._trip and entity._trip.requested:
                await hass.services.async_call('input_select', 'select_option',
                    {'entity_id': primary, 'option': '仅本地'}, blocking=True)
        replies[:] = ['start']
        with patch.object(entity, '_save', side_effect=disable_at_final_save):
            await begin()
        assert len(calls) == 3, 'Turning off cloud during the final save must discard advice'
        assert not entity._trip.requested and entity._trip.attempts == 0
        await select('仅本地')
        seen.clear()
        await begin()
        assert not seen and len(calls) == 3
    climate(24)
    await flush()
    await arrive()
    assert len(calls) == 3, 'Leaving the AI scenario sent an extra climate command'
    calls.clear()
    for entity_id in ids:
        hass.states.async_remove(entity_id)
        registry.async_remove(entity_id)
    await select('Claude')
    print('PASS offline AI: registry, all three routes, primary selection, timeout, malformed reply, local deadline, manual change, revised ETA and local-only.')


async def exercise(restarting):
    from homeassistant import bootstrap
    from homeassistant.runner import RuntimeConfig
    from homeassistant.util import dt as dt_util

    from custom_components.bedroom_heat.sensor import ETA, MODE
    from custom_components.bedroom_heat.config import PLATFORM_SCHEMA, vol

    CLIMATE, ROOM = "climate.fixture_heating", "sensor.fixture_bedroom_temperature"
    required = {"platform": "bedroom_heat", "thermostat": CLIMATE, "bedroom_sensor": ROOM}
    assert PLATFORM_SCHEMA(required)["thermostat"] == CLIMATE
    for bad in ({"platform": "bedroom_heat"}, required | {"thermostat": ROOM},
                required | {"erv_switch": "light.fixture"}, required | {"weather": "sensor.invalid"},
                required | {"living_sensor": "climate.other"}, required | {"bedroom_sensor": "sensor.*"}):
        try:
            PLATFORM_SCHEMA(bad)
        except vol.Invalid:
            continue
        raise AssertionError("Invalid device mapping passed the platform schema")

    assert [lead_minutes(t, None, 0) for t in (21, 22.5, 23.5, 24, None)] == [75, 60, 30, 0, 60]
    assert lead_minutes(23.8, -0.5, 0) == 40
    assert lead_minutes(21, -0.8, 20) == 90
    assert lead_minutes(24, -0.6, 0) == 15
    example = Trip(1, due=5000, reached=3000)
    assert learn_correction(example, 24, 0) == -5
    assert learn_correction(example, 22.4, 0) == 5
    assert learn_correction(example, 22, 20) == 20
    assert learn_correction(example, 24, -10) == -10

    root = Path(__file__).resolve().parent
    hass = await bootstrap.async_setup_hass(
        RuntimeConfig(
            config_dir=str(root), skip_pip=True, verbose=False, safe_mode=False))
    assert hass is not None
    await hass.async_start()
    await hass.async_block_till_done()
    mode = hass.states.get(MODE)
    assert mode and mode.state == ("自动" if restarting else "暂停"), mode
    if not restarting:
        await hass.services.async_call('input_select', 'select_option',
                                       {'entity_id': MODE, 'option': '自动'}, blocking=True)
        await hass.async_block_till_done()
        assert hass.states.is_state(MODE, '自动')
    assert hass.states.get('input_button.bedroom_heat_departure') is not None, 'Missing departure helper'
    status = next(s for s in hass.states.async_all('sensor') if s.attributes.get('friendly_name') == '卧室回家预热状态')
    status_id = status.entity_id
    entity = hass.data['entity_components']['sensor'].get_entity(status_id)
    assert (entity._thermostat, entity._bedroom_sensor, entity._living, entity._erv_switch) == (
        CLIMATE, ROOM, "sensor.fixture_living_temperature", None)
    calls = []
    acknowledge = True
    def climate(low, high=31, mode='heat'):
        hass.states.async_set(CLIMATE, mode, {'current_temperature': 23.0,'target_temp_low': low,'target_temp_high': high})
    async def command(call):
        calls.append(dict(call.data))
        if acknowledge:
            climate(call.data['target_temp_low'], call.data['target_temp_high'])
    hass.services.async_register('climate', 'set_temperature', command)
    async def flush():
        await hass.async_block_till_done()
    async def eta(minutes):
        when = dt_util.as_local(dt_util.utcnow()) + timedelta(minutes=minutes)
        await hass.services.async_call('input_datetime','set_datetime',{'entity_id': ETA,'timestamp': when.timestamp()},blocking=True)
        await flush()
    async def depart():
        await hass.services.async_call('input_button', 'press',
            {'entity_id': 'input_button.bedroom_heat_departure'}, blocking=True)
        await flush()
    async def arrive(restores=0):
        # Each new departure follows a real return. These returns occur after
        # acknowledgement or trip completion and should never request heat.
        assert entity._trip is None or entity._trip.acknowledged
        count = len(calls)
        await hass.services.async_call('input_button', 'press',
            {'entity_id': 'input_button.bedroom_heat_arrival'}, blocking=True)
        await flush()
        assert hass.states.get(status_id).attributes['居住状态'] == '有人在家'
        # restores=1: the trip ended unconfirmed, so the arrival puts back 24 over the untouched setback.
        assert entity._trip is None and len(calls) == count + restores

    async def enabled(value):
        await hass.services.async_call('input_select','select_option',{'entity_id':MODE,'option':value},blocking=True)
        await flush()
    def report(v):
        hass.states.async_set(ROOM,str(v),{'unit_of_measurement':'°C'})

    if restarting:
        report(22)
        climate(24)
        await flush()
        assert entity._trip and entity._trip.acknowledged and not entity._trip.learn
        assert entity._samples==1 and entity._correction==5 and not calls
        assert hass.states.get(status_id).state.startswith('预热中')
        await hass.async_stop()
        print('PASS restarted HA: active trip restored; learning retained; no duplicate command.')
        return

    report(22.3)
    climate(21.5)
    await flush()
    await eta(40)
    assert entity._trip is None and not calls, 'Startup at an existing setback must not arm'
    climate(24)
    await flush()
    climate(21.5)
    await flush()
    assert entity._trip is None and not calls, 'A manual setback inside the preheat window must not arm'
    await exercise_advice(hass, entity, climate, report, eta, flush, depart, arrive, calls)
    # Dispatch through actual HA state events. The bedroom readings below represent
    # observed warming after departure, with the same setpoint and return time.
    climate(24.5)
    await flush()
    await eta(130)
    climate(21.5)
    await flush()
    await depart()
    now = dt_util.utcnow()
    entity._trip.left = now.timestamp() - 45 * 60
    report(23.4)
    entity._history.clear()
    entity._history.append((now.timestamp() - 20 * 60, 23.0))
    weather = "weather.fixture_home"
    sun = "sun.sun"
    sun_attrs = {"azimuth": 185, "elevation": 26, "next_setting": (now + timedelta(hours=3)).isoformat()}
    weather_attrs = {"cloud_coverage": 15, "temperature": 5, "temperature_unit": "°C"}
    hass.states.async_set(sun, "above_horizon", sun_attrs)
    hass.states.async_set(weather, "sunny", weather_attrs)
    await eta(25)
    assert not calls, "Solar warming should defer the normal 30-minute preheat"
    assert hass.states.get(status_id).attributes["预计提前_分钟"] == 20
    assert hass.states.get(status_id).attributes["天气修正_分钟"] == -10
    when = now.timestamp()
    due = when + 25 * 60
    adjust = entity._weather_change
    assert adjust(22.5, 0.4, when, due) == 0
    assert adjust(23.4, 0.4, when + 11 * 60, due) == 0
    assert adjust(23.4, 0.4, when, when + 4 * 3600) == 0
    for sun_state, attributes in (
        ("below_horizon", sun_attrs),
        ("above_horizon", {**sun_attrs, "next_setting": (now + timedelta(minutes=25)).isoformat()}),
        ("above_horizon", {**sun_attrs, "next_setting": "missing"}),
        ("above_horizon", {**sun_attrs, "azimuth": 310}),
        ("above_horizon", {**sun_attrs, "elevation": 3}),
    ):
        hass.states.async_set(sun, sun_state, attributes)
        assert adjust(23.4, 0.4, when, due) == 0
    hass.states.async_set(sun, "above_horizon", sun_attrs)
    for condition, coverage in (("rainy", 15), ("sunny", 80), ("unavailable", 10), ("sunny", None)):
        hass.states.async_set(weather, condition, {**weather_attrs, "cloud_coverage": coverage})
        assert adjust(23.4, 0.4, when, due) == 0
    hass.states.async_set(weather, "snowy", {**weather_attrs, "temperature": -8})
    assert adjust(23.4, -0.5, when, due) == 5
    assert adjust(23.4, 0, when, due) == 0
    hass.states.async_set(weather, "sunny", weather_attrs)
    # A new departure cannot use the rise measured while the home was occupied.
    left = entity._trip.left
    entity._trip.left = when - 2 * 60
    assert adjust(23.4, 0.4, when, due) == 0
    entity._trip.left = left
    entity._history.insert(1, (when - 5*60, 23.7))
    assert adjust(23.4, 0.4, when, due) == 0
    hass.states.async_set(weather, "cloudy", {**weather_attrs, "cloud_coverage": 90})
    await entity._tick(None)
    await flush()
    assert len(calls) == 1, "Clouding over should release a pending solar delay"
    climate(25)
    await flush()
    assert len(calls) == 1, 'Manual takeover sent an extra climate command'
    await arrive()
    calls.clear()
    entity._history.clear()
    hass.states.async_remove(weather)
    hass.states.async_remove(sun)
    report(22.3)
    climate(24.5)
    await flush()
    await eta(130)
    climate(21.5)
    await flush()
    await depart()
    assert hass.states.get(status_id).state.startswith('离家保温') and not calls
    left = entity._trip.left
    await depart()
    assert entity._trip.left == left and not calls, 'A duplicate press replaced the pending trip'
    await eta(50)
    assert len(calls)==1 and calls[0]['target_temp_low']==24 and calls[0]['target_temp_high']==31
    assert hass.states.get(status_id).state.startswith('预热中'), hass.states.get(status_id)
    await eta(45)
    assert len(calls)==1
    climate(25)
    await flush()
    assert hass.states.get(status_id).state=='已让出控制'
    await arrive()
    await enabled('暂停')
    climate(21.5)
    await flush()
    await depart()
    await enabled('自动')
    assert entity._trip is None and len(calls)==1
    await arrive()
    climate(24)
    await flush()
    await eta(110)
    climate(21.5)
    await flush()
    await depart()
    climate(24)
    await flush()
    await eta(10)
    assert len(calls)==1 and hass.states.get(status_id).state=='已手动或提前回家'
    await arrive()
    await eta(65)
    report('unavailable')
    climate(21.5)
    await flush()
    await depart()
    assert len(calls)==1
    await eta(55)
    assert len(calls)==2
    await arrive()
    await eta(120)
    climate(21.5)
    await flush()
    await depart()
    climate(21.5,mode='off')
    await flush()
    await arrive()
    await depart()
    await eta(30)
    assert entity._trip is None and len(calls)==2
    await arrive()
    # Delayed service confirmation: retry once, never once per timer tick indefinitely.
    report(22)
    climate(24)
    await flush()
    await eta(50)
    acknowledge = False
    climate(21.5)
    await flush()
    await depart()
    assert len(calls)==3
    await entity._tick(None)
    assert len(calls)==3
    entity._trip.requested -= 130
    await entity._tick(None)
    assert len(calls)==4
    entity._trip.requested -= 130
    await entity._tick(None)
    assert len(calls)==4 and entity._trip is None
    await arrive(1)
    assert calls.pop()['target_temp_low'] == 24  # Dropped so the counts below stay as they were.
    acknowledge = True
    # Invalid cooling range is preserved without sending a heating command.
    climate(24)
    await flush()
    climate(21.5,high=23)
    await flush()
    await depart()
    assert len(calls)==4 and '异常' in hass.states.get(status_id).state
    climate(24)
    await flush()
    await arrive()
    # A clean cold arrival learns once, from a real fresh bedroom measurement.
    await eta(25)
    climate(21.5)
    await flush()
    await depart()
    assert len(calls)==5 and entity._trip.acknowledged
    assert '已预热_分钟' in hass.states.get(status_id).attributes, 'Show actual elapsed time from thermostat ACK'
    near_due = dt_util.utcnow().timestamp()-2
    entity._trip.due = near_due
    with patch.object(entity, '_due', return_value=near_due):
        # A bedroom event is itself a controller evaluation, just like the timer.
        report(22.4)
        await flush()
        await entity._tick(None)
    assert entity._trip is None and entity._samples==1 and entity._correction==5
    saved = await entity._store.async_load()
    assert saved.get('completed'), 'Preserve an observed run before clearing the active trip'
    assert '最近一次加热结果' in hass.states.get(status_id).attributes
    await arrive()
    # Start a new trip; manually revising the ETA after preheating excludes it.
    await eta(35)
    climate(21.5)
    await flush()
    await depart()
    assert entity._trip.acknowledged
    await eta(90)
    assert not entity._trip.learn
    # Verify the pending trip survives a component restart with no duplicate command.
    persisted = await entity._store.async_load()
    assert persisted['trip']['acknowledged'] and persisted['correction']==5
    assert all(set(c)=={'entity_id','target_temp_low','target_temp_high'} for c in calls)
    assert all(c['entity_id']==CLIMATE for c in calls)
    await hass.async_stop()
    print('PASS isolated HA: helper registration, sensor entity, startup, departure, ETA change, range preservation, one-shot, manual, pause, early arrival, missing bedroom, off, bounded learning.')

if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] in ('--first', '--restart'):
        asyncio.run(exercise(sys.argv[1] == '--restart'))
    else:
        if not unittest.main(argv=[sys.argv[0], "ArrivalTests"], exit=False).result.wasSuccessful():
            sys.exit(1)
        source = Path(__file__).resolve().parent
        with TemporaryDirectory(prefix='bedroom-heat-test-') as directory:
            dest = Path(directory)
            shutil.copytree(source/'custom_components', dest/'custom_components')
            # All the simulated devices have IDs different from the example and unit fixtures.
            template = (source/'bedroom_heat.example.yaml').read_text()
            (dest/'bedroom_heat.yaml').write_text(template.replace(".example_", ".fixture_"))
            shutil.copy2(source/'test_heating.py', dest/'test_heating.py')
            (dest/'configuration.yaml').write_text(
                'homeassistant:\n  name: Test\n  latitude: 40.7\n  longitude: -74.0\n'
                '  elevation: 100\n  unit_system: metric\n  time_zone: America/New_York\n'
                '  country: US\n  packages:\n    bedroom_heat: !include bedroom_heat.yaml\n')
            for step in ('--first', '--restart'):
                subprocess.run([sys.executable,'-B',str(dest/'test_heating.py'),step],check=True,cwd=dest)
