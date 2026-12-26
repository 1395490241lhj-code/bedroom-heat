"""Schedule bedroom preheat after an explicit departure from Apple Home."""
import asyncio
from collections import deque
from dataclasses import asdict
from datetime import timedelta
from functools import partial
import json
import logging
import math
from pathlib import Path

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import CoreState, callback
from homeassistant.helpers import entity_registry
from homeassistant.helpers.event import (async_track_state_change_event, async_track_state_report_event,
                                         async_track_time_interval)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import learning, night, presentation, thermostat as climate
from .boost import ColdControl
from .cold_policy import COLD_MINUTES, WARM_MINUTES
from .observations import forecast_attributes
from .preferences import DEFAULTS, Preferences
from .policy import (MAX_TRIP_SECONDS, Trip, arrival, lead_minutes, preheat_target,
                     learning_band, validate_band_corrections, learn_band_corrections,
                     complete_range, setpoint)
from .presence import HouseholdPresence, LABELS, button_time
from .config import PLATFORM_SCHEMA
from .records import RunRecords
from .settings import (AI_OPTIONS, CONTROL_OPTIONS, DOMAIN, LEGACY, bindings, check_store, choice_values,
                       pending, saved_choice)

CLIMATE = "climate.example_heating"
ERV = "switch.example_ventilation"  # Fresh-air unit on the same thermostat.
ROOM = "sensor.example_bedroom_temperature"
WEATHER = "weather.example_home"
SUN = "sun.sun"
MODE = LEGACY["control"]
DEPARTURE = LEGACY["departure"]
ARRIVAL = LEGACY["arrival"]
ETA = LEGACY["return"]
AI = LEGACY["ai"]
AI_TIMEOUT = 8
PROVIDERS = {"Claude": "anthropic", "Gemini": "google_generative_ai_conversation",
             "OpenAI": "openai_conversation"}
DECISION = {"decision": {"required": True, "selector": {"select": {"options": ["start", "wait"]}}}}
_LOGGER = logging.getLogger(__name__)
VERSION = json.loads((Path(__file__).parent / "manifest.json").read_text())["version"]
# The away setpoint stays the controller's to undo for this long after a departure.
HOLD_SECONDS = 14 * 86400
PREHEAT_END = "回家预热结束"  # Names the session that puts the normal setpoint back after a raised return preheat.
ALERT_WORDS = ("未执行", "未获确认", "未确认", "未启动", "回读不足")


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    if hass.config.units.temperature_unit != "°C":
        raise ValueError("Bedroom Heat requires a Celsius installation")
    if config.get("living_sensor") == config["bedroom_sensor"]:
        raise ValueError("Use different bedroom and living room sensors")
    if DOMAIN in hass.data or hass.config_entries.async_entries(DOMAIN):
        raise ValueError("Bedroom Heat already configured. Use either YAML or one config entry.")
    prefs = Preferences.parse(config.get("preferences", {}), device_targets=True)
    hass.data[DOMAIN] = "yaml"
    status = HeatingStatus(
        thermostat=config["thermostat"], bedroom_sensor=config["bedroom_sensor"],
        thermostat_type=config.get("thermostat_type", "range"),
        learning_mode=config.get("learning_mode", "standard"),
        learning_generation=config.get("learning_generation", 0),
        living_sensor=config.get("living_sensor"), weather=config.get("weather"),
        erv_switch=config.get("erv_switch"), prefs=prefs, localized=config.get("localized_entities", False),
    )
    async_add_entities([status])
    await _explain(hass, status)


async def async_setup_entry(hass, entry, async_add_entities):
    config = entry.data
    runtime = entry.runtime_data
    controls = (LEGACY if config.get("reuse_helpers") else
                {key: entity.entity_id for key, entity in runtime.controls.items()})
    status = HeatingStatus(
        thermostat=config["thermostat"], bedroom_sensor=config["bedroom_sensor"],
        thermostat_type=config.get("thermostat_type", "range"),
        living_sensor=config.get("living_sensor"), weather=config.get("weather"),
        erv_switch=config.get("erv_switch"), controls=controls, entry_id=entry.entry_id,
        preheat_cap=config["preheat_cap"], localized=config.get("localized_entities", False),
        learning_mode=entry.options.get("learning_mode", "standard"),
        learning_generation=entry.options.get("learning_generation", 0),
        prefs=Preferences.parse(entry.options.get("preferences", {}), preheat_cap=config["preheat_cap"],
                                device_targets=True),
    )
    runtime.status = status
    async_add_entities([status])
    if config.get("humidifier"):
        # Imported here so the offline sensor test doubles need no humidifier stubs. The heating
        # status is added first, and this constructor does nothing that can fail.
        from .humidifier_control import HumidifierStatus
        runtime.humidifier_status = HumidifierStatus(entry, controls["control"])
        if config.get("bedroom_humidity_sensor"):
            status._humidity_changed = runtime.humidifier_status.schedule
        async_add_entities([runtime.humidifier_status])
    if await _explain(hass, status, runtime.humidifier_status):
        from .explain import async_unregister
        entry.async_on_unload(partial(async_unregister, hass))


async def _explain(hass, status, humidifier=None):
    """Add the page that explains decisions. Heating must keep working without it."""
    try:
        from .explain import async_register
        return await async_register(hass, status, version=VERSION, humidifier=humidifier)
    except Exception:
        _LOGGER.exception("The page that explains heating decisions is unavailable")
        return False


class HeatingStatus(SensorEntity):
    _attr_unique_id = "bedroom_heat_trip_status"
    _attr_icon = "mdi:home-thermometer-outline"
    _attr_should_poll = False

    def __init__(self, *, thermostat=CLIMATE, bedroom_sensor=ROOM, living_sensor=None,
                 weather=WEATHER, erv_switch=ERV, controls=LEGACY, entry_id=None, preheat_cap=25.5,
                 prefs=DEFAULTS, localized=False, thermostat_type="range",
                 learning_mode="standard", learning_generation=0):
        super().__init__()
        self.installed = False
        self._ready = False
        self._entry_id = entry_id
        self._localized = localized
        # Input helpers are managed outside this integration, even after a UI migration.
        self._native_codes = localized and controls is not LEGACY
        self._paused, self._automatic = choice_values("control", CONTROL_OPTIONS, self._native_codes)
        self._local_ai = choice_values("ai", AI_OPTIONS, self._native_codes)[0]
        if localized:
            from homeassistant.components.sensor import SensorDeviceClass

            self._attr_has_entity_name = True
            self._attr_translation_key = "heating_status"
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = presentation.HEATING_OPTIONS
        else:
            self._attr_name = "卧室回家预热状态"
        self._mode, self._ai, self._eta = controls["control"], controls["ai"], controls["return"]
        self._departure, self._arrival = controls["departure"], controls["arrival"]
        self._preheat_cap = preheat_cap
        self._prefs = prefs
        self._learning_mode = learning_mode if learning_mode in learning.MODES else "standard"
        self._generation = learning_generation
        self._adaptation = None
        if entry_id:
            self._attr_device_info = {"identifiers": {(DOMAIN, entry_id)}, "name": "Bedroom Heat"}
        self._thermostat_type = thermostat_type
        self._thermostat = thermostat
        self._bedroom_sensor = bedroom_sensor
        self._living_sensor = living_sensor
        self._weather_entity = weather
        self._erv_switch = erv_switch
        self._bindings = bindings({"thermostat": thermostat, "bedroom_sensor": bedroom_sensor,
                                   "erv_switch": erv_switch, "thermostat_type": thermostat_type})
        self._control_events = deque()
        self._humidity_changed = None
        self._automatic_at_event = None
        self._setback = None
        self._last_departure_press = 0
        self._presence = HouseholdPresence()
        self._deferred_departure = None
        self._away_hold = None
        self._shown_at = None
        self._night = night.NightLog()
        self._night_task = None
        self._night_session = None
        self._night_stop = None
        self._night_erv = None
        self._night_erv_stop = None
        self._night_erv_aired = None
        self._night_hot = False
        self._night_low = None  # (start of the night, lowest outside temperature seen or forecast)
        self._living_heat = night.LivingHeat(prefs)
        self._preheat_raised = None

    def can_reconfigure(self):
        return (self._ready and not self._lock.locked() and not self._control_events
                and not self._deferred_departure and not self._trip and not self._away_hold and not self._setback
                and not self._night_session and not self._night_erv and not self._cold.run
                and not self._cold.cancelled_restore and not self._preheat_raised
                and self.hass.states.is_state(self._mode, self._paused)
                and self.hass.states.is_state(self._ai, self._local_ai))

    def _check_bindings(self, data):
        if pending(data) and (
                Preferences.parse(data.get("preferences", {}), device_targets=True) != self._prefs
                or data.get("learning_mode", "standard") != self._learning_mode
                or data.get("learning_generation", 0) != self._generation):
            raise ValueError("Finish pending operations with the previous Bedroom Heat preferences first.")
        # Never replay pending commands or restore a setpoint on a newly mapped device.
        if (self._entry_id and check_store(data, self._bindings, self._entry_id)
                or not self._entry_id and data.get("controller_id") and pending(data)
                or data.get("bindings", self._bindings) != self._bindings):
            raise ValueError("Bedroom Heat device mapping changed. Restore the original mapping first.")

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._store = Store(self.hass, 1, "bedroom_heat.trip")
        data = await self._store.async_load() or {}
        self._check_bindings(data)
        self._trip = (Trip(**(data["trip"] | data.get("trip_learning", {})), target=data.get("trip_target", self._prefs.home))
                      if data.get("trip") else None)
        self._setback = data.get("departure_setback") if self._trip else None
        # A trip stored by an earlier release still marks the away setpoint as the controller's.
        self._away_hold = data.get("away_hold") or ({"at": self._trip.left} if self._trip else None)
        self._last_departure_press = data.get("last_departure_press", 0)
        self._correction = data.get("correction", 0)
        self._bands = validate_band_corrections(data.get("bands"), self._correction)
        self._samples = data.get("samples", 0)
        self._records = RunRecords(data)
        self._presence = HouseholdPresence(data.get("presence"))
        self._night_load(data)
        self._night_store = Store(self.hass, 1, "bedroom_heat.night")
        self._night = night.NightLog(await self._night_store.async_load())
        self._cold = ColdControl(data, self._now(), records=self._records, away=self._prefs.away)
        self._cold.set_presence(self._presence.state, self._now())
        legacy_block = data.get("cold_blocked") and not data.get("cold_block")
        self._forecast = {}
        # Changes while HA was down cannot be verified against an earlier forecast.
        self._forecast_floor = self._now()
        self._forecast_db = self.hass.config.path(".bedroom-heat-study", "forecasts-v1.sqlite3")
        self._living = None
        self._history = deque()
        self._lock = asyncio.Lock()
        self._advice_task = None
        self._ready = self.hass.state is CoreState.running
        self._attr_native_value = "waiting_departure" if self._localized else "等待离家"
        self._attr_extra_state_attributes = {}
        self._display = ("等待离家", None, None, 0)
        self.async_on_remove(async_track_state_change_event(
            self.hass, [self._thermostat, self._mode, self._eta, self._departure, self._arrival], self._control_event))
        self.async_on_remove(async_track_state_change_event(self.hass, self._bedroom_sensor, self._room_event))
        self.async_on_remove(async_track_state_report_event(self.hass, self._bedroom_sensor, self._room_event))
        self.async_on_remove(async_track_time_interval(
            self.hass, self._tick, timedelta(minutes=1)))
        self.async_on_remove(async_track_time_interval(
            self.hass, self._night_tick, timedelta(minutes=1)))
        if legacy_block:
            # Persist the start of a block inherited from 1.4.0, or each restart renews it.
            await self._save()
        elif self._entry_id and data.get("controller_id") != self._entry_id:
            # Attach ownership without rewriting existing history during migration.
            await self._store.async_save({**data, "bindings": self._bindings, "controller_id": self._entry_id})
        if self._ready:
            await self._initial_tick()
            self.installed = True
        else:
            # HA may have started during the Store write. The helper can then
            # invoke _start immediately, so the installation must be complete.
            self.installed = True
            self.async_on_remove(async_at_started(self.hass, self._start))

    @callback
    def suspend(self):
        self._ready = False

    async def async_will_remove_from_hass(self):
        self.suspend()
        self.installed = False
        # Let a command already under the lock finish its acknowledgement bookkeeping.
        # Queued ticks recheck readiness inside the lock before doing any work.
        async with self._lock:
            tasks = [task for task in (self._advice_task, self._night_task) if task and not task.done()]
            for task in tasks:
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await super().async_will_remove_from_hass()

    async def _start(self, _hass):
        if not self.installed:
            return
        self._ready = True
        self._cold.reset_reports(self._now())
        await self._initial_tick()

    def _night_rekey(self):
        """1.8.0 named a night by its 20:00 start. Tonight's records carry on under the 17:00 start."""
        if self._prefs.start == DEFAULTS.start and (self._night_session or self._night_erv):
            start = night.window_start(self._night_clock(), self._prefs).timestamp()
            for stored in (self._night_session, self._night_erv):
                if stored and stored["key"] == start + 3 * 3600:
                    stored["key"] = start

    async def _initial_tick(self):
        self._night_rekey()
        self._automatic_at_event = self.hass.states.is_state(self._mode, self._automatic)
        self._watch_living(self._living_sensor)
        if self._cold.reconcile_startup(self._unit()):
            await self._save()
        await self._tick(None)
        if self._humidity_changed:
            self._humidity_changed()

    def humidity_presence(self):
        """Only use ordered occupancy, never the trip schedule or a pending button."""
        if not self.installed or not self._ready or any(signal for _, signal in self._control_events):
            return None
        p = self._presence
        # A duplicate departure refreshes last_signal but must not undo a manual takeover.
        return p.state, p.last_signal, p.departed if p.state == "away" else None

    @staticmethod
    def _now():
        return dt_util.utcnow().timestamp()

    async def _save(self):
        trip = asdict(self._trip) if self._trip else None
        # The prior component still accepts the active trip if a release must be reverted.
        learning = {k: trip.pop(k) for k in ("band", "mixed")} if trip else {}
        target = trip.pop("target") if trip else None
        await self._store.async_save({
            "bindings": self._bindings,
            **({"preferences": self._prefs.as_dict()} if self._prefs != DEFAULTS else {}),
            **({"learning_mode": self._learning_mode} if self._learning_mode != "standard" else {}),
            **({"learning_generation": self._generation} if self._generation else {}),
            **({"controller_id": self._entry_id} if self._entry_id else {}),
            "trip": trip, "trip_learning": learning, "departure_setback": self._setback,
            "last_departure_press": self._last_departure_press, "away_hold": self._away_hold,
            "correction": self._correction, "bands": self._bands, "samples": self._samples,
            **self._records.store_fields(), **self._cold.store_fields(), **self._presence.store_fields(),
            **{key: value for key, value in (("night_session", self._night_session),
                                             ("night_stop", self._night_stop),
                                             ("night_erv", self._night_erv),
                                             ("night_erv_stop", self._night_erv_stop),
                                             ("night_erv_aired", self._night_erv_aired),
                                             ("preheat_raised", self._preheat_raised),
                                             ("trip_target", target)) if value},
        })

    def _show(self, message, due=None, lead=None, weather_change=0):
        changed = self._shown_at is None or message != self._display[0]
        self._display = (message, due, lead, weather_change)
        now = self._now()
        room, stamp = self._room_report()
        if changed:
            self._shown_at = now
            self._alert(message, now)
        attrs = {"版本": VERSION, "状态更新时间": self._local(self._shown_at),
                 "已学习行程数": self._samples, "分档提前量修正_分钟": dict(self._bands),
                 **self._night.attributes(now, self._local, self._night_mode()),
                 **({"夜间调控恢复时间": self._local(self._hold_until(stop))}
                    if night.ACTUATE and (stop := self._night_stopped()) and stop["owner"] and night.in_window(
                        self._night_clock() + timedelta(seconds=self._hold_until(stop) - now), self._prefs) else {}),
                 **self._forecast, **self._records.attributes(now, room, stamp)}
        if span := self._cold_range():
            attrs.update(zip(("卧室目标下限_°C", "卧室目标上限_°C"), span["cold" if span["active"] else "usual"]))
            attrs["卧室目标依据"] = "冷夜" if span["active"] else "平时"
            if span["coldest"] is not None:
                attrs["今晚最低气温_°C"] = span["coldest"]
        low, warm = self._cold.thresholds
        attrs.update({"居住状态": LABELS[self._presence.state], "卧室低温启动线_°C": low,
                      "卧室回温结束线_°C": warm})
        if self._presence.arrivals:
            last = self._presence.arrivals[-1]
            attrs["最近实际到家时间"] = dt_util.as_local(dt_util.utc_from_timestamp(last["at"])).isoformat()
            if last["room"] is not None:
                attrs["实际到家卧温_°C"] = last["room"]
        unit = self._unit()
        attrs["恒温器设定方式"] = "单设定" if self._thermostat_type == "single" else "上下限"
        if unit and (grid := climate.Grid.from_attrs(unit.attributes)):
            attrs["温度步长_°C"] = grid.step
        if self._automatic_heat():
            if not complete_range(unit.attributes):
                attrs["温控范围回读"] = "等待恒温器回传温控范围"
            elif not self._cold.blocked:
                boost = self._cold.run
                if boost is None or boost.phase == "active":
                    recovering = boost is not None
                    minutes = self._cold.evidence.progress_minutes(room, stamp, now, recovering=recovering)
                    if minutes is not None:
                        label, limit = ("回温确认进度", WARM_MINUTES) if recovering else ("低温启动进度", COLD_MINUTES)
                        attrs[label] = f"{minutes}/{limit} 分钟"
        if room is not None and 0 <= now - stamp <= 600:
            attrs["卧室实测_°C"] = room
            if unit and 0 <= now - unit.last_reported.timestamp() <= 2 * 3600:
                wall, low = unit.attributes.get("current_temperature"), unit.attributes.get("target_temp_low")
                if isinstance(wall, (float, int)) and 5 <= wall <= 40:
                    attrs["墙温比卧室高_°C"] = round(wall - room, 2)
                    if unit.state == "heat" and isinstance(low, (float, int)) and math.isfinite(low):
                        attrs["墙温减制热设定_°C"] = round(wall - low, 2)
            living, reported = self._temperature(self._living) if self._living else (None, None)
            if living is not None and 0 <= now - reported <= 600:
                attrs["客厅比卧室高_°C"] = round(living - room, 2)
        if self._cold.run:
            attrs["临时加热恢复设定_°C"] = self._cold.run.restore_to
        if self._cold.blocked:
            attrs["低温加热重新待命条件"] = "卧温至少 21°C 持续 10 分钟"
            if self._cold.blocked_at is not None and self._cold.block_ends() > now:
                attrs["低温加热最迟重新待命"] = self._local(self._cold.block_ends())
        elif self._cold.skip_reason and not self._cold.run and self._automatic_heat():
            attrs["低温加热未启动原因"] = self._cold.skip_reason
        scheduled = self._records.active.get("scheduled")
        note = scheduled.conditions.get("adaptation") if scheduled else self._adaptation
        attrs.update(presentation.learning_attributes(self._learning_mode, note if self._trip else None))
        if due:
            attrs["预计到家"] = dt_util.as_local(dt_util.utc_from_timestamp(due)).isoformat()
        if lead is not None:
            attrs["预计提前_分钟"] = lead
        if weather_change:
            attrs["天气修正_分钟"] = weather_change
        if self._localized:
            message, details = presentation.heating_state(message)
            decision = self._night.decisions[-1] if self._night.decisions else None
            attrs = presentation.heating_attributes(attrs, decision) | details
        if self._attr_native_value != message or self._attr_extra_state_attributes != attrs:
            self._attr_native_value = message
            self._attr_extra_state_attributes = attrs
            self.async_write_ha_state()

    @staticmethod
    def _local(stamp):
        return dt_util.as_local(dt_util.utc_from_timestamp(stamp)).isoformat(timespec="seconds")

    def _alert(self, message, now):
        """Raise one replaceable HA notification for an outcome that needs the owner."""
        if not any(word in message for word in ALERT_WORDS):
            return
        try:
            if self.hass.services.has_service("persistent_notification", "create"):
                title = "卧室预热需要留意"
                if self._localized:
                    from homeassistant.helpers.translation import async_get_cached_translations

                    language = self.hass.config.language
                    if language != "zh-Hans":
                        title = "Bedroom Heat needs attention"
                    labels = async_get_cached_translations(self.hass, language, "entity", DOMAIN)
                    message = presentation.alert_message(message, labels)
                self.hass.async_create_task(self.hass.services.async_call(
                    "persistent_notification", "create",
                    {"title": title, "message": f"{message}（{self._local(now)}）",
                     "notification_id": "bedroom_heat_alert"}), "bedroom heat alert")
        except Exception:
            _LOGGER.exception("Could not raise the bedroom heating notification")

    def _announce(self, message):
        """Show an outcome of a new event, even when its wording repeats the last one."""
        self._shown_at = None
        self._show(message)

    def _invalidate(self, now):
        self._forecast_floor = max(self._forecast_floor, now)
        self._forecast = {}

    def _unit(self):
        units = getattr(getattr(self.hass, "config", None), "units", None)
        if units is not None and units.temperature_unit != "°C":
            return None
        return climate.reading(self.hass.states.get(self._thermostat), self._thermostat_type, hass=self.hass)

    def _reports(self, event):
        return tuple(climate.reading(event.data.get(key), self._thermostat_type, hass=self.hass)
                     for key in ("old_state", "new_state"))

    def _automatic_heat(self):
        unit = self._unit()
        return unit if unit and unit.state == "heat" and self.hass.states.is_state(self._mode, self._automatic) else None

    def _setpoint_revision(self):
        if self._control_events:
            return None
        return tuple(state.last_updated if (state := self.hass.states.get(key)) else None
                     for key in (self._thermostat, self._mode, self._eta))

    def _begin_observation(self, source, now, target, room, stamp, unit, **schedule):
        self._invalidate(now)
        conditions = {"original_target": unit.attributes.get("target_temp_low"),
                      "wall": unit.attributes.get("current_temperature"),
                      "fan": unit.attributes.get("fan_mode"), **schedule.pop("conditions", {})}
        if source == "scheduled":
            conditions.update(home_c=self._prefs.home, away_c=self._prefs.away, room_goal_c=self._prefs.home - 0.5)
        self._records.start(source, now, target, room, stamp, conditions, **schedule)

    def _mark_mixed(self):
        if self._trip:
            self._trip.mixed, self._trip.learn = True, False
        if obs := self._records.active.get("scheduled"):
            obs.conditions["mixed"] = True

    def _mark_control_gap(self, unit):
        """A preserved trip can resume control, but cannot teach a heating rate across a gap."""
        if not self._trip or not self._trip.requested:
            return False
        obs = self._records.active.get("scheduled")
        if obs is None or obs.conditions.get("control_gap"):
            return False
        if unit and unit.state not in ("unknown", "unavailable") and complete_range(unit.attributes):
            note = obs.conditions.get("adaptation")
            if not note or note.get("profile") == self._profile(unit, obs.target):
                return False
        self._trip.learn = False
        obs.conditions["control_gap"] = True
        return True

    async def _end(self, message, *, at_eta=False, unconfirmed=False, keep_hold=False):
        """keep_hold=True leaves an untouched away setback for the next arrival to undo."""
        if not (at_eta or message.startswith("实际到家")):
            # The preheat was given up or never confirmed: that setpoint, if seen later, is the owner's.
            self._preheat_raised = None
        room, stamp = self._room_report()
        if "scheduled" in self._records.active:
            self._invalidate(self._now())
            self._records.finish("scheduled", self._now(), message, interrupted=not at_eta,
                                 at_eta=at_eta, eta=self._trip.due if self._trip else None,
                                 room=room, room_at=stamp, unconfirmed=unconfirmed)
        self._trip = None
        self._setback = None
        if not keep_hold:
            self._away_hold = None
        await self._save()
        self._show(message)

    def _hold_valid(self, unit):
        """True while nobody else has moved the thermostat off the away setpoint."""
        if not unit or unit.state in ("unknown", "unavailable") or unit.attributes.get("restored"):
            return True
        if unit.state != "heat" or unit.context.user_id:
            return False
        if any(key in self._away_hold and unit.attributes.get(name) not in (None, self._away_hold[key])
               for key, name in (("high", "target_temp_high"), ("fan", "fan_mode"))):
            return False
        return bool(self._cold.run) or setpoint(unit.attributes.get("target_temp_low")) in (None, self._prefs.away)

    @staticmethod
    def _new_hold(pressed, unit):
        hold = {"at": pressed}
        if unit and complete_range(unit.attributes):
            hold.update(high=unit.attributes["target_temp_high"], fan=unit.attributes.get("fan_mode"))
        return hold

    def _hold_returned(self, unit):
        """The normal return setpoint has been read back."""
        return bool(self._away_hold.get("sent_at") and unit and unit.state == "heat"
                    and not unit.context.user_id
                    and setpoint(unit.attributes.get("target_temp_low")) == self._prefs.home)

    async def _hold_step(self, unit, now):
        """Without a trip, an arrival still undoes an away setback that only the controller set."""
        hold = self._away_hold
        if hold.get("return_at") is not None and self._hold_returned(unit):
            self._away_hold = None
            await self._save()
            self._show(f"实际到家 · 恒温器已恢复 {self._prefs.home:g}°C")
            return
        if now - hold["at"] > HOLD_SECONDS or not self._hold_valid(unit):
            self._away_hold = None
            await self._save()
            return
        if hold.get("return_at") is None or self._cold.run or self._presence.state != "home":
            return
        if (not unit or unit.state != "heat" or not complete_range(unit.attributes)
                or not 0 <= now - unit.last_reported.timestamp() <= 2 * 3600):
            self._show("实际到家 · 等待新的恒温器回读")
            return
        high = unit.attributes["target_temp_high"]
        if not climate.command(unit, self._thermostat_type, self._prefs.home, high):
            self._away_hold = None
            await self._save()
            self._show("恒温器温度范围异常 · 保留原设定")
            return
        if hold.get("sent_at") and now - hold["sent_at"] < 120:
            return
        if hold.get("attempts", 0) >= 2:
            self._away_hold = None
            await self._save()
            self._show(f"到家恢复 {self._prefs.home:g}°C 未获确认 · 本次停止")
            return
        revision = self._setpoint_revision()
        previous = hold.get("attempts", 0), hold.get("sent_at")
        hold["attempts"], hold["sent_at"] = previous[0] + 1, now
        await self._save()
        # Saving can yield to a manual change. Only an unchanged away setback is undone.
        unit = self._automatic_heat()
        if (revision is None or revision != self._setpoint_revision() or self._away_hold is not hold
                or not unit or not complete_range(unit.attributes)
                or unit.attributes["target_temp_low"] != self._prefs.away or unit.attributes["target_temp_high"] != high):
            hold["attempts"], hold["sent_at"] = previous
            await self._save()
            return
        self._show(f"实际到家 · 已请求 {self._prefs.home:g}°C")
        await self._write_range(self._prefs.home, high)

    @staticmethod
    def _degrees(s):
        try:
            value = float(s.state) if s and s.attributes.get("unit_of_measurement") == "°C" else None
        except (TypeError, ValueError):
            value = None
        if value is None or not 5 <= value <= 40:
            return None
        return value

    def _temperature(self, entity_id):
        s = self.hass.states.get(entity_id)
        value = self._degrees(s)
        if value is None:
            return None, None
        return value, s.last_reported.timestamp()

    def _watch_living(self, entity_id):
        self._living = entity_id
        if entity_id:
            self.async_on_remove(async_track_state_change_event(self.hass, entity_id, self._living_event))
            self.async_on_remove(async_track_state_report_event(self.hass, entity_id, self._living_event))

    @callback
    def _living_event(self, event):
        after = event.data.get("new_state")
        now, local = self._now(), self._night_clock()
        value = self._degrees(after) if after and not after.attributes.get("restored") else None
        stamp = event.data.get("last_reported") or (after.last_updated if after else None)
        eligible = (night.in_window(local, self._prefs) and self.hass.states.is_state(self._mode, self._automatic)
                    and self._presence.state != "away")
        self._living_heat.observe(value if eligible else None, stamp.timestamp() if stamp else None,
                                  now, night.living_first(local, self._prefs))
        if after and self._records.active:
            at = event.data.get("last_reported") or after.last_updated
            self._records.report(self._degrees(after), at.timestamp(), self._now(), living=True)

    def _room_report(self):
        return self._temperature(self._bedroom_sensor)

    def _fresh_living(self, now):
        if self._living:
            value, stamp = self._temperature(self._living)
            if stamp is not None and 0 <= now - stamp <= night.FRESH:
                return value
        return None

    def _balance_target(self, unit, now, local, *, retry=False):
        """A local stop needs fresh, independent measurements from both rooms and the wall."""
        if (not unit or not self._living or not night.in_window(local, self._prefs) or unit.attributes.get("restored")
                or not 0 <= now - unit.last_reported.timestamp() <= night.FRESH):
            return None
        for key in (self._bedroom_sensor, self._living):
            state = self.hass.states.get(key)
            if not state or state.attributes.get("restored"):
                return None
        room, stamp = self._room_report()
        if stamp is None or not 0 <= now - stamp <= night.FRESH:
            return None
        grid = climate.Grid.from_attrs(unit.attributes)
        if grid is None:
            return None
        return self._living_heat.target(
            now, evening=night.living_first(local, self._prefs), room=room, living=self._fresh_living(now),
            wall=unit.attributes.get("current_temperature"), low=unit.attributes.get("target_temp_low"),
            high=unit.attributes.get("target_temp_high"), retry=retry, prefs=self._tonight(local), grid=grid)

    def _room(self, now):
        value, stamp = self._room_report()
        if value is None or not 0 <= now - stamp <= 45 * 60:
            self._history.clear()
            return None, None
        if not self._history or stamp > self._history[-1][0]:
            self._history.append((stamp, value))
        while self._history and now - self._history[0][0] > 30 * 60:
            self._history.popleft()
        trend = None
        if self._history and stamp - self._history[0][0] >= 10 * 60:
            trend = value - self._history[0][1]
        return value, trend

    @callback
    def _room_event(self, event):
        if not self._ready:
            return
        after = event.data.get("new_state")
        now = self._now()
        if after and self._automatic_heat():
            value = self._degrees(after)
            # A repeat report mutates State.last_reported in place. The event's own
            # timestamp preserves the order of rapid cold/warm/cold reports.
            at = event.data.get("last_reported") or after.last_updated
            self._cold.evidence = self._cold.evidence.observe(value, at.timestamp(), now)
            self._records.report(value, at.timestamp(), now)
        else:
            self._cold.reset_reports(now)
        self.hass.async_create_task(self._tick(None), "bedroom temperature report")

    @callback
    def _control_event(self, event):
        if not self._ready:
            return
        before, after = event.data.get("old_state"), event.data.get("new_state")
        if event.data["entity_id"] in (self._thermostat, self._mode) and (not before or not after or before.state != after.state):
            self._cold.reset_reports(self._now())
        # A timer may already be waiting for the lock. Give it the same ordered
        # control history before it evaluates the latest state or issues a command.
        signal = None
        if event.data["entity_id"] in (self._departure, self._arrival):
            pressed = button_time(before, after, self._now())
            if pressed is not None:
                signal = (pressed, *self._room_report())
        self._control_events.append((event, signal))
        self.hass.async_create_task(self._tick(None), "bedroom heating control change")

    async def _confirm_report(self, unit, now, *, check_boost):
        if (not unit or unit.state != "heat" or unit.context.user_id
                or not complete_range(unit.attributes)):
            return
        reported_at = unit.last_updated.timestamp()
        trip = self._trip
        scheduled = (trip and trip.requested and not trip.acknowledged
                     and reported_at >= trip.requested and unit.attributes["target_temp_low"] == trip.target)
        boost = check_boost and self._cold.run and self._cold.run.confirms_command(unit)
        if not scheduled and not boost:
            return
        room, room_at = self._room_report()
        living, living_at = self._temperature(self._living) if self._living else (None, None)
        self._records.readback(now, unit, reported_at, room, room_at, living=living, living_at=living_at)
        if scheduled:
            trip.acknowledged = True
        if boost:
            await self._cold.confirm(self, now, unit)
        else:
            await self._save()

    def _pending_departure_controls(self):
        for event, signal in self._control_events:
            entity = event.data["entity_id"]
            if entity == self._mode:
                return True
            if entity == self._arrival and signal and signal[0] > self._presence.last_signal:
                return True
            if entity == self._thermostat:
                before, after = self._reports(event)
                if self._cold.run and after and self._cold.run.confirms_command(after) and after.state == "heat":
                    continue
                if (not before or not after or before.state != after.state or
                        any(before.attributes.get(k) != after.attributes.get(k)
                            for k in ("target_temp_low", "target_temp_high", "fan_mode", "restored"))):
                    return True
        return False

    async def _presence_press(self, entity, signal, now):
        if not signal or signal[0] <= max(self._last_departure_press, self._presence.last_signal):
            return
        pressed, room, stamp = signal
        state = "away" if entity == self._departure else "home"
        left = self._trip.left if self._trip else self._presence.departed
        expected = self._due(left) if state == "home" and left is not None else None
        changed = self._presence.record(state, pressed, room, stamp, expected, left=left,
                                        renew=self._trip is None and self._setback is None)
        if state == "away":
            self._last_departure_press = pressed
        if not changed:
            await self._save()
            return
        self._deferred_departure = None
        self._cold.set_presence(state, now)
        if state == "away" and self.hass.states.is_state(self._mode, self._automatic):
            self._cold.leave_home(now)  # Every path below saves this together with the departure.
        self._invalidate(now)
        if state == "home":
            if self._trip and now - self._trip.left > MAX_TRIP_SECONDS:
                await self._end("离家记录已过期", keep_hold=True)
            if self._trip:
                self._trip.learn = False
                if self._cold.run:
                    # Keep the trip until the boost has actually returned the setpoint.
                    self._cold.run.restore_to = self._trip.target
            elif self._away_hold and self._hold_valid(self._unit()):
                if self._cold.run:
                    if self._cold.run.restore_to == self._prefs.away:
                        self._cold.run.restore_to = self._prefs.home
                    self._away_hold = None
                else:
                    self._away_hold["return_at"] = pressed
            await self._save()
            return
        if self._away_hold and self._away_hold.get("return_at") is not None:
            # The home just emptied again. Never finish an arrival restore into it.
            in_flight = self._away_hold.get("sent_at") is not None
            self._away_hold = None
            if in_flight:
                await self._save()
                self._announce(f"离家通知未执行 · 到家恢复 {self._prefs.home:g}°C 尚未回读")
                return
        unit = self._automatic_heat()
        prior = self._trip
        if prior:
            # An upgraded trip can predate explicit presence. Its first away
            # signal still belongs to that trip unless someone actually returned.
            if not self._presence.arrivals or self._presence.arrivals[-1]["at"] < prior.left:
                await self._save()
                return
            self._records.finish("scheduled", now, "再次离家 · 上次行程结束", eta=prior.due or None)
            self._trip = Trip(left=pressed, target=self._prefs.home)
            self._away_hold = self._new_hold(pressed, unit)
            if self._setback:
                # The prior write already requested the new departure's destination.
                self._setback.setdefault("sent_at", prior.left)
                await self._save()
                return
            if prior.requested and not prior.acknowledged and not self._cold.run:
                # A queued climate change may already be visible in hass.states.
                # Bind the handoff to the range/fan before that event is applied.
                before_echo = next((self._reports(event)[0] for event, _ in self._control_events
                                    if event.data["entity_id"] == self._thermostat), unit)
                if (not unit or self._automatic_at_event is False or not before_echo
                        or before_echo.state != "heat" or not complete_range(before_echo.attributes)
                        or before_echo.attributes["target_temp_low"] not in (self._prefs.away, prior.target)):
                    await self._end("再次离家 · 温控回读不足")
                    return
                self._setback = {"original": prior.target, "high": before_echo.attributes["target_temp_high"],
                                 "fan": before_echo.attributes.get("fan_mode"), "sent_at": prior.requested,
                                 "awaiting_return": True}
                await self._save()
                return
            self._trip = None
        if (self._automatic_at_event is False or not unit
                or not 0 <= now - unit.last_reported.timestamp() <= 2 * 3600
                or self._pending_departure_controls()):
            await self._save()
            self._announce("离家通知未执行 · 请核对制热模式和温控范围")
            return
        if not complete_range(unit.attributes):
            if not unit.attributes.get("restored"):
                self._deferred_departure = (pressed, {k: unit.attributes[k]
                    for k in ("fan_mode", "target_temp_low", "target_temp_high")
                    if unit.attributes.get(k) is not None})
            await self._save()
            self._show("已记录离家 · 等待温控回读")
            return
        await self._begin_departure(pressed, unit)

    async def _retry_departure(self, unit, now):
        # Only a press received in automatic heat can wait for missing bounds. A
        # restart, mode change, manual edit, arrival or five-minute timeout cancels it.
        pressed, known = self._deferred_departure
        if (now - pressed > 300 or not unit or unit.state != "heat" or unit.context.user_id
                or unit.attributes.get("restored") or self._presence.state != "away"
                or any(unit.attributes.get(k) not in (None, v) for k, v in known.items())):
            self._deferred_departure = None
            if now - pressed > 300 and self._presence.state == "away" and not self._trip:
                self._announce("离家通知未执行 · 温控回读超时")
        elif complete_range(unit.attributes):
            self._deferred_departure = None
            if (climate.same_report(unit, self._automatic_heat()) and unit.attributes["target_temp_low"] != self._prefs.away
                    and not self._pending_departure_controls()):
                await self._begin_departure(pressed, unit)

    async def _begin_departure(self, pressed, unit):
        low, high = unit.attributes["target_temp_low"], unit.attributes["target_temp_high"]
        if high < self._prefs.away:
            await self._save()
            self._show(f"离家通知未执行 · 温控上限低于 {self._prefs.away:g}°C")
            return
        if (not climate.command(unit, self._thermostat_type, self._prefs.away, high)
                or not climate.command(unit, self._thermostat_type, self._prefs.home, high)):
            await self._save()
            self._show("恒温器温度范围异常 · 保留原设定")
            return
        self._trip = Trip(left=pressed, target=self._prefs.home)
        self._away_hold = self._new_hold(pressed, unit)
        self._preheat_raised = None
        origin = {"original": low, "fan": unit.attributes.get("fan_mode")}
        if session := self._night_session:
            # The departure owns the setpoint from here and records the values from before the
            # night. Night control only puts its fan back; "night" lists what it may have left.
            self._night_end("全家离家")
            written = {field: [value, *session["writes"].get(field, {}).get("from", [])]
                       for field, value in (("low", low), ("fan", origin["fan"]))}
            origin = {"original": session["low"], "fan": session["fan"], "night": written}
            self._away_hold["fan"] = session["fan"]
        if boost := self._cold.run:
            # A departure during temporary heating changes its destination after recovery.
            boost.restore_to = self._prefs.away
            self._mark_mixed()
        elif low != self._prefs.away:
            self._setback = {**origin, "high": high, "sent_at": self._now()}
        await self._save()
        if self._setback:
            if not climate.same_report(self._automatic_heat(), unit) or self._pending_departure_controls():
                await self._end("离家保温未启动 · 控温状态已变化")
                return
            # The intent was journaled before yielding to Store. Start the ACK
            # deadline at dispatch, including when the Store write was slow.
            before_save = self._setback["sent_at"]
            self._setback["sent_at"] = self._now()
            await self._write_range(self._prefs.away, high)
            if self._setback["sent_at"] != before_save:
                await self._save()

    async def _settle_setback(self, unit, now):
        """Wait for the single departure write. A restart only resumes observation."""
        pending = self._setback
        sent_at = pending.get("sent_at", self._trip.left)
        waiting_return = pending.get("awaiting_return", False)
        if unit and unit.state not in ("unknown", "unavailable") and not unit.attributes.get("restored"):
            attrs = unit.attributes
            low = setpoint(attrs.get("target_temp_low"))
            high = setpoint(attrs.get("target_temp_high"))
            fan = attrs.get("fan_mode")
            elapsed = unit.last_updated.timestamp() - sent_at
            # A departure that ended night control may still read that night's setpoint or fan.
            left = pending.get("night", {"low": [], "fan": []})
            fans = (pending["fan"], *left["fan"])
            if (unit.state != "heat" or low not in (None, self._prefs.away, pending["original"], *left["low"])
                    or high not in (None, pending["high"]) or fan not in (None, *fans)
                    or (unit.context.user_id and elapsed > 0)):
                self._night_foreign(now)
                await self._end("离家保温已让出控制")
                return
            destination = pending["original"] if waiting_return else self._prefs.away
            if (complete_range(attrs) and low == destination and high == pending["high"] and fan in fans
                    and not unit.context.user_id and 0 <= elapsed <= 120):
                if not waiting_return:
                    self._setback = None
                    await self._save()
                    return
                if self._presence.state == "home":
                    await self._end(f"实际到家 · 恒温器维持 {low:g}°C")
                    return
                if (0 <= now - unit.last_reported.timestamp() <= 2 * 3600
                        and now - self._trip.left <= MAX_TRIP_SECONDS):
                    if climate.same_report(self._automatic_heat(), unit) and not self._pending_departure_controls():
                        await self._begin_departure(self._trip.left, unit)
                    return
        if now - sent_at > 120 and not self._control_events:
            await self._end("离家保温未获确认 · 本次停止", keep_hold=True)

    async def _apply_control_event(self, event, signal):
        entity = event.data["entity_id"]
        before, after = event.data.get("old_state"), event.data.get("new_state")
        now = self._now()
        if entity in (self._departure, self._arrival):
            await self._presence_press(entity, signal, now)
            if self._humidity_changed:
                self._humidity_changed()
            return
        if entity == self._mode:
            self._automatic_at_event = bool(after and after.state == self._automatic)
            if not self._automatic_at_event:
                self._deferred_departure = None
                if self._away_hold and not self._trip:
                    self._away_hold = None
                    await self._save()
            if before and after and before.state == after.state:
                return
            self._invalidate(now)
            if after and after.state == self._paused:
                if self._cold.run:
                    await self._cold.pause(self, now)
                if self._trip:
                    await self._end("已暂停")
            elif before and before.state == self._paused and self._automatic_at_event and self._cold.blocked:
                self._cold.unblock()
                await self._save()
            return
        if entity == self._eta and self._humidity_changed:
            self._humidity_changed()
        if entity == self._eta and self._trip and self._trip.requested and before and after:
            obs = self._records.active.get("scheduled")
            if (obs and not obs.conditions.get("rescheduled")
                    and self._arrival_for(self._trip.left, before) != self._arrival_for(self._trip.left, after)):
                self._trip.learn = False
                obs.conditions["rescheduled"] = True
                await self._save()
        if entity != self._thermostat:
            return
        before, after = self._reports(event)
        mark = self._preheat_raised
        if (mark and after and after.state not in ("unknown", "unavailable") and not after.attributes.get("restored")
                and not (self._trip or self._setback or self._cold.run or self._cold.cancelled_restore
                         or self._night_session)
                and (after.state != "heat"
                     or setpoint(after.attributes.get("target_temp_low")) not in (None, mark["low"]))):
            # Another setpoint or mode after the raised preheat: from here the setpoint is the owner's.
            self._preheat_raised = None
            await self._save()
        if self._night_watch(before, after, now):
            await self._save()
        if (self._away_hold and not self._trip and not self._hold_valid(after)
                and not (after and self._hold_returned(after))):
            self._away_hold = None
            self._night_foreign(now)
            await self._save()
        if self._deferred_departure:
            await self._retry_departure(after, now)
            if self._setback:
                return
        if self._setback:
            await self._settle_setback(after, now)
            return
        if self._mark_control_gap(after):
            await self._save()
        if not before or not after:
            await self._confirm_report(after, now, check_boost=True)
            return
        fields = ("target_temp_low", "target_temp_high", "fan_mode")
        changed = [key for key in fields if before.attributes.get(key) != after.attributes.get(key)]
        if before.state == after.state and not changed:
            await self._confirm_report(after, now, check_boost=True)
            return
        self._invalidate(now)
        if after.state in ("unknown", "unavailable") or after.attributes.get("restored"):
            return
        if (self._cold.blocked and after.state == "heat"
                and before.state not in ("heat", "unknown", "unavailable")):
            self._cold.unblock()
            await self._save()

        cancelled_restore = self._cold.cancelled_restore
        cold_handled = self._cold.handles_event(before, after)
        if self._cold.cancelled_restore is not cancelled_restore:
            await self._save()
        if cold_handled:
            await self._confirm_report(after, now, check_boost=True)
            return
        if self._cold.run:
            await self._cold.yield_to_owner(self, now)

        low = setpoint(after.attributes.get("target_temp_low"))
        manual = after.context.user_id and any(after.attributes.get(key) is not None for key in changed)
        trip = self._trip
        if trip:
            if (after.state != "heat" or low not in (None, self._prefs.away, trip.target)
                    or (low == trip.target and not trip.requested)
                    or (trip.requested and (manual or (trip.acknowledged and low == self._prefs.away)))):
                self._night_foreign(now)
                await self._end("已手动或提前回家" if low == trip.target and not trip.requested else "已让出控制")
            elif (trip.requested and before.state == after.state == "heat"
                  and complete_range(before.attributes) and complete_range(after.attributes)
                  and ("fan_mode" in changed or "target_temp_high" in changed)
                  and not self._night_fan_back(changed, after)):
                self._night_foreign(now)  # Night control waits its half hour after the preheat too.
                trip.learn = False
                if obs := self._records.active.get("scheduled"):
                    obs.conditions["controls_changed"] = True
                await self._save()
        await self._confirm_report(after, now, check_boost=False)

    async def _tick(self, _now):
        if self._ready:
            async with self._lock:
                if self._ready:
                    await self._evaluate()

    def humidity_return(self, left):
        """Resolve the current departure with the same dated override and weekly preferences."""
        if left is None:
            return None
        try:
            return self._due(left)
        except (OverflowError, ValueError, OSError):
            return None

    def _due(self, left):
        return self._arrival_for(left, self.hass.states.get(self._eta))

    def _arrival_for(self, left, state):
        stamp = state.attributes.get("timestamp") if state else None
        override = dt_util.as_local(dt_util.utc_from_timestamp(stamp)) if isinstance(stamp, (int, float)) else None
        return arrival(dt_util.as_local(dt_util.utc_from_timestamp(left)), override, self._prefs)

    def _weather_change(self, room, trend, now, due):
        """Adjust the lead only when recent indoor measurements support the weather."""
        if room is None or room >= self._prefs.home or trend is None or not self._history:
            return 0
        if now - self._history[-1][0] > 10 * 60:
            return 0
        weather = self.hass.states.get(self._weather_entity) if self._weather_entity else None
        if (not weather or weather.state in ("unknown", "unavailable")
                or now - weather.last_reported.timestamp() > 2 * 3600):
            return 0
        outside = weather.attributes.get("temperature")
        if (trend <= -0.4 and weather.attributes.get("temperature_unit") == "°C"
                and isinstance(outside, (int, float)) and -60 <= outside <= -5):
            return 5

        clouds = weather.attributes.get("cloud_coverage")
        if (room < self._prefs.comfort or weather.state not in ("sunny", "partlycloudy")
                or not isinstance(clouds, (int, float)) or not 0 <= clouds <= 50):
            return 0
        # Exclude pre-departure heating, stale battery reports and a room that has
        # already started cooling from its peak. A forecast alone cannot defer heat.
        samples = [(t, v) for t, v in self._history if t >= self._trip.left]
        if (len(samples) < 2 or samples[-1][0] - samples[0][0] < 10 * 60
                or round(room - samples[0][1], 2) < 0.3 or round(max(v for _, v in samples) - room, 2) > 0.1):
            return 0
        sun = self.hass.states.get(SUN)
        if (not sun or sun.state != "above_horizon"
                or now - sun.last_reported.timestamp() > 20 * 60):
            return 0
        azimuth = sun.attributes.get("azimuth")
        elevation = sun.attributes.get("elevation")
        if not (isinstance(azimuth, (float, int)) and 90 < azimuth < 270
                and isinstance(elevation, (float, int)) and 5 <= elevation <= 90):
            return 0
        setting = sun.attributes.get("next_setting")
        sunset = dt_util.parse_datetime(setting) if isinstance(setting, str) else None
        if not sunset or not sunset.tzinfo:
            return 0
        if sunset.timestamp() - now < 30 * 60 or due > sunset.timestamp() + 30 * 60:
            return 0
        return -10

    def _ai_entities(self, preferred):
        preferred = saved_choice("ai", preferred, self._native_codes)
        if preferred not in PROVIDERS or not self.hass.services.has_service("ai_task", "generate_data"):
            return []
        eligible = {}
        registry = entity_registry.async_get(self.hass)
        for state in sorted(self.hass.states.async_all("ai_task"), key=lambda s: s.entity_id):
            if state.state == "unavailable" or not (state.attributes.get("supported_features", 0) & 1):
                continue
            entry = registry.async_get(state.entity_id)
            if entry and not entry.disabled_by:
                eligible.setdefault(entry.platform, state.entity_id)
        order = [preferred, *(name for name in PROVIDERS if name != preferred)]
        return [eligible[PROVIDERS[name]] for name in order if PROVIDERS[name] in eligible]

    def _control_snapshot(self):
        # Timestamps also detect a manual change followed by a change back.
        return tuple(state.last_updated if (state := self.hass.states.get(key)) else None
                     for key in (self._thermostat, self._mode, self._eta, self._ai, self._bedroom_sensor,
                                 self._weather_entity, SUN, self._departure, self._arrival) if key)

    async def _ask(self, trip, controls, entities, inputs):
        room, trend, weather_change, lead = inputs
        prompt = (
            f"Goal {self._prefs.home:g} C. Bedroom {room} C. Recent temperature change (C over 10-30 minutes, "
            f"None if unknown): {trend}. Local preheat lead: {lead} min. Weather adjustment "
            f"already included: {weather_change} min (negative means confirmed solar warming; "
            "positive means cold and falling). Local preheat is due within five minutes. "
            "Choose start to heat slightly earlier if the room risks being cold, otherwise wait "
            "for the local schedule. Favor wait if the room is warming in sunlight."
        )
        for entity_id in entities:
            if self._trip is not trip or trip.requested or controls != self._control_snapshot():
                return
            try:
                async with asyncio.timeout(AI_TIMEOUT):
                    result = await self.hass.services.async_call("ai_task", "generate_data", {
                        "entity_id": entity_id, "task_name": "preheat_timing",
                        "instructions": prompt, "structure": DECISION,
                    }, blocking=True, return_response=True)
                data = result.get("data") if isinstance(result, dict) else None
                if not isinstance(data, dict) or set(data) != {"decision"}:
                    continue
                if data["decision"] == "wait":
                    return
                if data["decision"] != "start":
                    continue
            except Exception:
                # Each configured provider gets at most one attempt per departure.
                continue
            async with self._lock:
                if self._trip is trip and not trip.requested and controls == self._control_snapshot():
                    await self._evaluate(early=inputs)
            return

    @staticmethod
    def _night_clock():
        return dt_util.now()

    def _coldest(self, local):
        """Lowest outside temperature of this night so far, measured or forecast until wake-up. None: unknown.

        It can only fall, so a cold night stays cold until wake-up. The stored decisions carry it across a restart.
        """
        if not night.in_window(local, self._prefs):
            return None
        key = night.window_start(local, self._prefs).timestamp()
        seen = [self._night.coldest(key), self._night_low[1] if self._night_low and self._night_low[0] == key else None]
        return min((value for value in seen if value is not None), default=None)

    def _tonight(self, local=None):
        """The preferences with the bedroom range in force. Every rule that uses the range reads it here."""
        return self._prefs.tonight(self._coldest(local or self._night_clock()))

    def _cold_range(self):
        """The usual and the cold-night range for the status and the page. None: a cold night changes nothing."""
        cold = self._prefs.tonight(self._prefs.cold_line)
        if cold == self._prefs:
            return None
        coldest = self._coldest(self._night_clock())
        return {"usual": [self._prefs.sleep_low, self._prefs.sleep_high], "cold": [cold.sleep_low, cold.sleep_high],
                "line": self._prefs.cold_line, "coldest": coldest, "active": self._prefs.tonight(coldest) == cold}

    def _room_warm(self, now, prefs):
        """True for a fresh bedroom reading at or above the upper edge in force."""
        room, stamp = self._room_report()
        return room is not None and 0 <= now - stamp <= night.FRESH and room >= prefs.sleep_high

    @callback
    def _night_tick(self, _now):
        """Decide once per half hour. The model is asked on its own task, outside the control lock."""
        now, local = self._now(), self._night_clock()
        if (not self._ready or (self._night_task and not self._night_task.done())
                or not night.in_window(local, self._prefs)):
            return
        due = self._night.due(now) or self._night_handover(now, local)
        if not due and not self._night_over(now, local):
            return
        self._night_task = self.hass.async_create_task(
            self._night_cycle(now, local, ask=due), "bedroom night control")

    def _night_handover(self, now, local):
        """Reassess a priority change without waiting for the next half-hour slot."""
        last = self._night.decisions[-1] if self._night.decisions else None
        previous = (last.get("inputs") or {}).get("priority") if last else None
        return bool(previous in ("living_room", "bedroom") and now - last["at"] >= night.RETRY_SECONDS
                    and (previous == "living_room") != night.living_first(local, self._prefs))

    def _night_over(self, now, local):
        """True for an overheated bedroom or sustained living-room heat with a comfortable bedroom.

        Once the stop is in place _night_cycle marks the spell, and it is not repeated until the
        reading has clearly fallen. A stop that could not be made is tried again ten minutes later.

        The stop then does not wait for the next half hour. It is the local rule, so no model is asked.
        """
        prefs = self._tonight(local)
        room, room_at = self._room_report()
        fresh = room is not None and room_at is not None and 0 <= now - room_at <= night.FRESH
        hot = fresh and room >= prefs.sleep_high
        if not fresh or room < prefs.sleep_high - night.BAND:
            self._night_hot = False  # Armed again only once the bedroom has clearly cooled.
        if not night.ACTUATE or not fresh or room < prefs.sleep_low:
            return False
        unit = self._unit()
        if (self._presence.state == "away" or not unit or unit.state != "heat"
                or not complete_range(unit.attributes)):
            return False
        if not (hot and not self._night_hot) and self._balance_target(unit, now, local) is None:
            return False
        wall, low = setpoint(unit.attributes.get("current_temperature")), unit.attributes["target_temp_low"]
        last = self._night.decisions[-1]["at"] if self._night.decisions else 0
        # A setpoint outside the night range is the owner's: the limits leave it, so nothing would stop.
        grid = climate.Grid.from_attrs(unit.attributes)
        return not (grid is None or wall is None or low <= night.rest_level(wall, grid) or now - last < night.FRESH
                    or not night.LOW_MIN <= low <= night.LOW_MAX or not grid.accepts(low)
                    or self._night_gate(now, local, unit))

    async def _night_weather(self, now, until):
        """Current outside temperature and the coldest hourly forecast until wake-up, in °C."""
        weather = self.hass.states.get(self._weather_entity) if self._weather_entity else None
        if (not weather or weather.state in ("unknown", "unavailable")
                or weather.attributes.get("temperature_unit") != "°C"):
            return None, None
        age = now - weather.last_reported.timestamp()
        outside = weather.attributes.get("temperature") if 0 <= age <= 2 * 3600 else None
        try:
            async with asyncio.timeout(10):
                result = await self.hass.services.async_call(
                    "weather", "get_forecasts", {"entity_id": self._weather_entity, "type": "hourly"},
                    blocking=True, return_response=True)
            forecast = result[self._weather_entity]["forecast"]
        except Exception:  # The forecast is optional; the current reading still helps.
            return outside, None
        return outside, night.forecast_low(forecast, now, until)

    async def _night_cycle(self, now, local, ask=True):
        """Get one proposal, apply it within the local limits, and record the decision.

        ask=False skips the model: the local rule and the limits decide.
        """
        preferred = self.hass.states.get(self._ai)
        unit = self._unit()
        if (self._presence.state == "away" or not unit or unit.state != "heat"
                or not complete_range(unit.attributes)):
            return
        grid = climate.Grid.from_attrs(unit.attributes)
        if grid is None or night.limits(grid, unit.attributes["target_temp_high"])[0] is None:
            return
        balance = night.ACTUATE and self._balance_target(unit, now, local) is not None
        extra_balance = balance and not ask
        if balance:
            ask = False
        entities = self._ai_entities(preferred.state if preferred else None) if ask else []
        if not entities and not night.ACTUATE:
            return
        room, room_at = self._room_report()
        living, living_at = self._temperature(self._living) if self._living else (None, None)
        outside, outside_low = ((None, None) if balance else
                                await self._night_weather(now, now + night.minutes_to_wake(local, self._prefs) * 60))
        # Kept before the model is asked: the advice, the limits and the recorded row use one range.
        seen = [v for v in (self._coldest(local), outside, outside_low) if setpoint(v) is not None]
        self._night_low = (night.window_start(local, self._prefs).timestamp(), min(seen, default=None))
        prefs = self._tonight(local)
        if not ask and not balance and (room is None or room < prefs.sleep_high):
            return  # A local stop became unnecessary: the task started late, or this night turned out to be cold.
        low, high = unit.attributes["target_temp_low"], unit.attributes["target_temp_high"]
        inputs = night.snapshot(
            now, local, room=room, room_at=room_at, wall=unit.attributes.get("current_temperature"),
            low=low, high=high, fan=unit.attributes.get("fan_mode"), living=living, living_at=living_at,
            outside=outside, presence=self._presence.state, outside_low=outside_low,
            erv=self._night_erv_state(), prefs=prefs)
        if inputs is None:
            return
        fans = night.allowed_fans(unit.attributes.get("fan_modes")) if climate.can_set_fan(unit.attributes) else []
        # Asked only when night control could act: the unit is on, or it switched it off itself.
        # An early stop takes no fresh-air decision: the unit stays as the last decision left it.
        erv = (ask and self._night_erv_free(local)
               and (inputs.get("erv") == "on" or bool(self._night_erv and "erv" in inputs)))
        instructions = None
        if entities:
            language = self.hass.config.language if self._localized else "zh-Hans"
            instructions = night.prompt(inputs, self._night.history(now), erv, prefs, language=language,
                                        grid=grid, fan_control=bool(fans))
        proposal = entity = None
        error = "无可用回答" if entities else None
        for entity in entities:
            try:
                async with asyncio.timeout(night.TIMEOUT):
                    result = await self.hass.services.async_call("ai_task", "generate_data", {
                        "entity_id": entity, "task_name": "night_heating",
                        "instructions": instructions, "structure": night.structure(fans, erv, grid=grid, high=high),
                    }, blocking=True, return_response=True)
                proposal = night.validate(result.get("data") if isinstance(result, dict) else None, high, fans, erv, grid=grid)
                if proposal:
                    error = None
                    break
                error = "回答超出本地限制"
            except Exception as failure:  # A cloud failure falls back to the local rule.
                error = type(failure).__name__
        source = "ai" if proposal else None
        applied, why, raw = False, "仅记录", None
        if night.ACTUATE:
            if proposal is None and not ask:
                # The early stop asks for the setpoint only.
                proposal, source = {"setpoint": float(low), "fan": inputs["fan"], "reason": "本地规则"}, "local"
            elif proposal is None:
                proposal = night.fallback(inputs, self._night.drop(now, inputs["bedroom_c"]), fans, prefs, grid=grid)
                source = "local"
            raw = proposal
            proposal, applied, why = await self._night_apply(local, inputs, proposal, fans, grid, balance=balance)
            # The stop of this warm spell counts only once it was written or already in place.
            # A reading inside the hysteresis band leaves the mark as it is: _night_over clears it.
            settled = applied or why == "无需改动"
            if inputs["bedroom_c"] >= prefs.sleep_high:
                self._night_hot = settled
            proposal = {key: value for key, value in proposal.items() if key != "erv"}
            if erv:
                proposal["erv"], switched = await self._night_erv_apply(local, inputs, raw.get("erv"))
                if switched and not applied:
                    # Only the fresh-air unit changed: the row shows the thermostat as it is.
                    proposal["setpoint"], proposal["fan"] = inputs["heat_setpoint_c"], inputs["fan"]
                applied, why = applied or switched, None if switched else why
            # The local rule gives no fresh-air value, so that field is not a difference.
            raw = None if raw == {key: value for key, value in proposal.items() if key in raw} else raw
        self._night.add(now, inputs, proposal, entity=entity, error=error, source=source, applied=applied,
                        why=why, raw=raw, extra_balance=extra_balance)
        await self._night_store.async_save(self._night.store_fields())
        self._show(*self._display)

    def _night_load(self, data):
        session = data.get("night_session")
        complete = isinstance(session, dict) and {"key", "low", "high", "fan", "now", "writes", "ending"} <= set(session)
        self._night_session = session if complete else None
        self._night_stop = data.get("night_stop")
        self._preheat_raised = data.get("preheat_raised")
        record = data.get("night_erv")
        whole = isinstance(record, dict) and {"key", "original", "want", "since", "sent", "attempts", "seen",
                                              "ending"} <= set(record)
        self._night_erv = record if whole else None
        self._night_erv_stop = data.get("night_erv_stop")
        self._night_erv_aired = data.get("night_erv_aired")

    def _night_erv_state(self):
        state = self.hass.states.get(self._erv_switch) if self._erv_switch else None
        return state.state if state and state.state in ("on", "off") else None

    def _night_erv_allowed(self, local):
        """True while night control may hold the fresh-air unit off: same night, not paused, not away,
        and neither thermostat control nor fresh-air control was stopped tonight."""
        key = night.window_start(local, self._prefs).timestamp()
        return (night.ACTUATE and night.in_window(local, self._prefs)
                and (local.hour >= night.ERV_START_HOUR or local.hour < night.ERV_END_HOUR)
                and self.hass.states.is_state(self._mode, self._automatic)
                and self._presence.state != "away" and not self._night_holds(self._night_erv_stop, local)
                and not self._night_stopped(local)
                and not (self._night_erv and self._night_erv["key"] != key))

    def _night_erv_free(self, local):
        """True when a new fresh-air decision may be taken now."""
        record = self._night_erv
        return self._night_erv_allowed(local) and not (record and (record["ending"] or not record["seen"]))

    async def _night_erv_apply(self, local, inputs, asked):
        """Choose the fresh-air state within the local limits. Returns (state in force, switched)."""
        async with self._lock:
            now, state, record = self._now(), self._night_erv_state(), self._night_erv
            if state != inputs["erv"] or not self._night_erv_free(local) or not self._same_phase(local):
                return inputs["erv"], False
            if record and state != record["want"]:
                await self._night_erv_drive(now)  # Changed by someone else since the last tick.
                return state, False
            if not record and now - (self._night_erv_aired or 0) < night.ERV_AIR - 60:
                return state, False
            # The answer took a while: the limit is checked against the bedroom reading of this moment.
            room, room_at = self._room_report()
            if room is None or room_at is None or not 0 <= now - room_at <= night.FRESH:
                return state, False
            wanted = night.erv_guard(asked, state=state, record=record, room=room, now=now, prefs=self._tonight(local))
            if wanted == state:
                return state, False
            if record:
                record.update(want=wanted, since=now, sent=0, attempts=0, seen=False, delivered=False,
                              on_since=None, stable=False, flips=0)
            else:
                # The first switch-off of a night records what to put back.
                self._night_erv = {"key": night.window_start(local, self._prefs).timestamp(), "original": state, "want": wanted,
                                   "since": now, "sent": 0, "attempts": 0, "seen": False, "ending": False}
            await self._save()
            await self._night_erv_drive(now)
            return wanted, True

    async def _night_erv_drive(self, now):
        """Advance the fresh-air record: confirm by the reported state, resend, and turn the unit back on.

        Night control only ever switches off a unit that was on. This switch drops out for minutes
        and may then report an old value, so a reported "on" alone is not trusted: turning back on
        always sends the command, and the record is kept until "on" has been read for ten minutes
        without a gap. Until then every "off" reading is answered with another turn-on.
        """
        record, state, local = self._night_erv, self._night_erv_state(), self._night_clock()
        off = record["want"] == "off"
        # The half-hourly decision turns the unit back on. This also holds when no decision is taken.
        overdue = off and record["seen"] and now - record["since"] >= night.ERV_OFF_MAX + night.FRESH
        # "on" after a confirmed switch-off: someone else's change, or an old value after a dropout.
        foreign = off and record["seen"] and state == "on"
        # A switch-off that is not read back is dropped rather than repeated on an old decision.
        failed = off and not record["seen"] and state == "on" and (
            now - record["since"] >= night.FRESH
            or (record["attempts"] >= night.ATTEMPTS and now - record["sent"] >= night.RETRY_SECONDS))
        ending = not record["ending"] and (foreign or failed or not self._night_erv_allowed(local))
        # A switch-off not yet read back is withdrawn once the bedroom is no longer below the goal.
        warm = off and not record["seen"] and not self._night_erv_cold(now)
        if ending or overdue or warm:
            record["ending"] = record["ending"] or ending
            if foreign or failed:
                held = (stop := self._night_erv_stop) and not stop["owner"] and self._night_holds(stop)
                if not held:
                    self._night_erv_stop = self._manual_stop(now) if foreign else {"at": now, "owner": False}
            if off:
                record.update(want="on", since=now, sent=0, attempts=0, seen=False, delivered=False, on_since=None,
                              stable=False, flips=0)
            await self._save()
            if failed:
                self._announce("新风关闭未获确认 · 今晚不再控制新风")
        if state is None:
            if record.get("on_since"):
                record["on_since"] = None  # A gap: the ten minutes start again.
                await self._save()
            return
        if record["want"] == "off":
            if state == "off":
                record["seen"] = True
                await self._save()
            elif now - record["sent"] >= night.RETRY_SECONDS:
                await self._night_erv_send(record, now, state)
            return
        pause = night.RETRY_SECONDS if record["attempts"] < night.ATTEMPTS else night.FRESH
        if state == "on" and record.get("delivered"):
            if not record.get("on_since"):
                record["on_since"] = now
                if not record["seen"]:
                    record.update(seen=True, since=now)  # The half hour of fresh air starts here.
            elif now - record["on_since"] < night.FRESH and not record.get("stable"):
                return
            elif record["ending"]:
                # The half hour of fresh air still counts after the record is gone.
                self._night_erv, self._night_erv_aired = None, record["since"]
            elif record.get("stable"):
                return
            else:
                record["stable"] = True
            await self._save()
            return
        if state == "off" and (record.get("stable") or record.get("flips", 0) >= 2):
            # It stayed on for ten minutes, or was switched off again twice: someone wants it off.
            self._night_erv = None
            if not ((stop := self._night_erv_stop) and not stop["owner"] and self._night_holds(stop)):
                self._night_erv_stop = self._manual_stop(now)
            await self._save()
            return
        if record.get("on_since"):
            record["on_since"], record["flips"] = None, record.get("flips", 0) + 1
            await self._save()
        if now - record["sent"] < pause:
            return
        if record["attempts"] == night.ATTEMPTS:
            self._announce("新风开回未获确认 · 继续重试，请查看新风开关")
        await self._night_erv_send(record, now, state)

    def _night_erv_cold(self, now):
        """True while a fresh bedroom reading is below the fresh-air line: the unit may only be switched off then."""
        room, room_at = self._room_report()
        return (room is not None and room_at is not None and 0 <= now - room_at <= night.FRESH
                and room < self._tonight().erv_below)

    async def _night_erv_send(self, record, now, state):
        if not self._erv_switch:
            return
        if record["want"] == "off" and not self._night_erv_cold(now):
            return  # Every switch-off command passes this check, also a repeat.
        record["attempts"], record["sent"] = record["attempts"] + 1, now
        await self._save()
        if (self._night_erv is not record or self._night_erv_state() != state
                or (record["want"] == "off" and (not self._night_erv_cold(self._now())
                                                or not self._night_erv_allowed(self._night_clock())))):
            return  # Saving yielded to a change.
        try:
            await self.hass.services.async_call("switch", "turn_" + record["want"], {"entity_id": self._erv_switch}, blocking=True)
        except Exception:
            _LOGGER.exception("The fresh-air switch did not accept the command")
            return
        if record["want"] == "on":
            record["delivered"] = True
            await self._save()

    def _manual_stop(self, now):
        stop = {"at": now, "owner": True}
        if self._prefs.manual_minutes != DEFAULTS.manual_minutes:
            stop["until"] = now + self._prefs.manual_minutes * 60
        return stop

    @staticmethod
    def _hold_until(stop):
        # Older records and unchanged installs always granted 30 minutes.
        return stop.get("until", stop["at"] + DEFAULTS.manual_minutes * 60)

    def _night_holds(self, stop, local=None):
        """The stop if it still holds, else None.

        A manual change starts a timed hold. Night control then takes over
        again from the values it finds. An unconfirmed command holds until the next window.
        """
        if not stop:
            return None
        if stop["owner"]:
            return stop if self._now() < self._hold_until(stop) else None
        return stop if stop["at"] >= night.window_start(local or self._night_clock(), self._prefs).timestamp() else None

    def _night_stopped(self, local=None):
        return self._night_holds(self._night_stop, local)

    def _night_mode(self):
        if not night.ACTUATE:
            return "仅记录"
        return "已让出" if (stop := self._night_stopped()) and stop["owner"] else "自动调控"

    def _night_owner(self, now):
        """Yield to a manual change for the configured duration and restore nothing."""
        self._night_session = None
        self._night_foreign(now)

    def _night_watch(self, before, after, now):
        """Check one ordered thermostat event against what night control wrote.

        Returns True when a night session was given up and must be saved.
        """
        if not after or after.state in ("unknown", "unavailable") or after.attributes.get("restored"):
            return False
        values = {"low": after.attributes.get("target_temp_low"), "fan": after.attributes.get("fan_mode"),
                  "high": after.attributes.get("target_temp_high")}
        session = self._night_session
        if session:
            if self._cold.run:
                return False  # A boost reports an owner change itself.
            if session["ending"]:
                # A restore checks each field before it writes. A change seen while it is under way
                # is the owner's unless a departure or arrival is writing: the restore ends there.
                if (not before or before.state in ("unknown", "unavailable") or before.attributes.get("restored")
                        or self._trip or self._setback or self._away_hold or self._deferred_departure):
                    return False
                old = {"low": before.attributes.get("target_temp_low"), "fan": before.attributes.get("fan_mode"),
                       "high": before.attributes.get("target_temp_high")}
                moved = [field for field in values if values[field] is not None and old[field] is not None
                         and values[field] != old[field]]
                own = all(field != "high" and values[field] in (
                    session["now"][field], *session["writes"].get(field, {}).get("from", ())) for field in moved)
                if before.state == after.state and own:
                    return False
                self._night_owner(now)
                return True
            foreign = (after.state != "heat" or values["high"] not in (None, session["high"]) or any(
                values[field] not in (None, session["now"][field],
                                      *session["writes"].get(field, {}).get("from", ()))
                for field in ("low", "fan")))
            if foreign:
                self._night_owner(now)
                return True
            for field, write in session["writes"].items():
                if values[field] == session["now"][field]:
                    # Read back once: from here the earlier value is somebody else's change.
                    write["from"] = []
            return False
        # Without a session, a change this controller did not make still means hands off tonight.
        if (before and before.state not in ("unknown", "unavailable") and not before.attributes.get("restored")
                and not (self._trip or self._setback or self._away_hold or self._deferred_departure
                         or self._cold.run or self._cold.cancelled_restore)):
            old = (before.attributes.get("target_temp_low"), before.attributes.get("fan_mode"),
                   before.attributes.get("target_temp_high"))
            if before.state != after.state or any(
                    a is not None and b is not None and a != b for a, b in zip(values.values(), old)):
                return self._night_foreign(now)
        return False

    def _night_foreign(self, now):
        """A thermostat change nobody here made: the half hour of hands off starts again.

        A stop for an unconfirmed command keeps its cause and lasts its night. Returns True when
        the stop was replaced and must be saved.
        """
        stop = self._night_stop
        if stop and not stop["owner"] and self._night_holds(stop):
            return False
        self._night_stop = self._manual_stop(now)
        return True

    def _raised(self, low, now):
        """True while the thermostat still shows the raised preheat from the last day."""
        mark = self._preheat_raised
        return bool(mark and mark["low"] == low and 0 <= now - mark["at"] <= 24 * 3600)

    async def _preheat_back(self, unit, now):
        """Restore the home setpoint after a raised return preheat when night control cannot do it.

        Night control does it at its wake-up when somebody is home in its hours. Otherwise, in the
        daytime or with nobody home, the raised setpoint ends once the bedroom has reached
        the comfort threshold, or two hours after it was requested. The write and its read-back run as the
        end of a night session, so the echo is not taken for the owner's change.
        """
        mark = self._preheat_raised
        if not 0 <= now - mark["at"] <= 24 * 3600:
            self._preheat_raised = None
            await self._save()
            return
        local = self._night_clock()
        if (not night.ACTUATE or self._night_session or self._setback or self._away_hold or self._cold.run
                or self._deferred_departure or self._control_events
                or ((stop := self._night_stopped(local)) and stop["owner"])
                or (night.in_window(local, self._prefs) and self._presence.state != "away")
                or not unit or unit.state != "heat" or unit.attributes.get("restored")
                or not complete_range(unit.attributes) or unit.attributes["target_temp_low"] != mark["low"]):
            return
        room, stamp = self._room_report()
        warm = room is not None and stamp is not None and 0 <= now - stamp <= night.FRESH and room >= self._prefs.comfort
        if not warm and now - mark["at"] < 2 * 3600:
            return
        fan = unit.attributes.get("fan_mode")
        self._night_session = {
            "key": night.window_start(local, self._prefs).timestamp(), "low": self._prefs.home, "high": unit.attributes["target_temp_high"],
            "fan": fan, "now": {"low": self._prefs.home, "fan": fan},
            "writes": {"low": {"from": [mark["low"]], "attempts": 0, "at": 0}}, "ending": PREHEAT_END}
        self._preheat_raised = None
        await self._save()
        await self._night_drive(unit, now)

    def _night_fan_back(self, changed, after):
        """True for the read-back of the fan that an ending night session is putting back."""
        session = self._night_session
        return bool(session and session["ending"] and changed == ["fan_mode"]
                    and after.attributes.get("fan_mode") == session["now"]["fan"])

    def _night_gate(self, now, local, unit):
        """Why night control may not write now, or None."""
        session = self._night_session
        if stop := self._night_stopped(local):
            return "已让出" if stop["owner"] else "指令未获确认 · 今晚停止"
        if not self.hass.states.is_state(self._mode, self._automatic):
            return "控制已暂停"
        if self._presence.state == "away":
            return "全家离家"
        if self._trip or self._setback or self._deferred_departure or self._away_hold:
            return "离家或到家流程进行中"
        if self._cold.run:
            return "低温加热进行中"
        if session and (session["ending"] or session["writes"]
                        or session["key"] != night.window_start(local, self._prefs).timestamp()):
            return "上一条指令待确认"
        if self._control_events or not unit or not 0 <= now - unit.last_reported.timestamp() <= 2 * 3600:
            return "恒温器状态变化中"
        return None

    def _same_phase(self, started):
        """Discard late advice when the owner or time window has changed priority."""
        current = self._night_clock()
        return (night.in_window(current, self._prefs)
                and night.window_start(started, self._prefs).timestamp() == night.window_start(current, self._prefs).timestamp()
                and night.living_first(started, self._prefs) == night.living_first(current, self._prefs))

    async def _take_over_boost(self, now, local, unit, inputs, grid):
        """Transfer a confirmed setpoint, without sending a second command during the handoff."""
        b, session = self._cold.run, self._night_session
        if (b.phase != "active" or self._presence.state != "home"
                or not night.ACTUATE or self._night_stopped(local)
                or self._setback or self._deferred_departure or self._control_events
                or (self._trip and self._presence.arrival_since(self._trip.left) is None)
                or (self._away_hold and not self._trip)
                or not unit or not climate.same_report(self._automatic_heat(), unit) or unit.context.user_id
                or not b.complete(unit) or b.conflicts(unit)
                or grid != climate.Grid.from_attrs(unit.attributes)
                or not climate.command(unit, self._thermostat_type, b.target, b.high)
                or not 0 <= now - unit.last_reported.timestamp() <= 2 * 3600
                or (inputs["heat_setpoint_c"], inputs["upper_bound_c"], inputs["fan"]) != (b.target, b.high, b.fan)):
            return
        arrived = self._presence.arrival_since(b.started) is not None
        obs = self._records.active.get("low_temp")
        confirmed = (obs and obs.readback_at) or b.started
        if not arrived and now - confirmed < night.INTERVAL:
            return
        room, stamp = self._room_report()
        if (room is None or not 0 <= now - stamp <= night.FRESH
                or self.hass.states.get(self._bedroom_sensor).attributes.get("restored")):
            return
        key = night.window_start(local, self._prefs).timestamp()
        if session:
            if (session["key"] != key or session["ending"] or session["writes"]
                    or session["high"] != b.high or session["now"]["fan"] != b.fan):
                return
            base = session["low"]
        else:
            # An arrival can follow ETA with no trip left. Never restore the setback
            # or a reserved preheat that was not the owner's original setpoint.
            base = self._prefs.home if arrived or self._raised(b.restore_to, now) else b.restore_to
        if (not night.writable("low", base, high=b.high, floor=base, restore=True, grid=grid)
                or not climate.command(unit, self._thermostat_type, base, b.high)):
            return
        if not session:
            session = self._night_session = {
                "key": key, "low": base, "high": b.high, "fan": b.fan,
                "now": {"fan": b.fan}, "writes": {}, "ending": None}
        session["now"]["low"] = b.target
        session["took_boost"] = True
        if self._trip:
            self._mark_mixed()
            self._records.finish("scheduled", now, "实际到家 · 夜间调控接手", eta=self._trip.due or None)
            self._trip = self._away_hold = None
        self._preheat_raised = None
        # Save trip closure, the release and the session together, without claiming recovery.
        await self._cold.finish(self, now, "低温加热转交夜间调控", interrupted=False)

    async def _night_apply(self, local, inputs, proposal, fans, grid, *, balance=False):
        """Write a proposal under the control lock. Returns (final proposal, applied, why not)."""
        async with self._lock:
            # This task may hold the lock ahead of the tick that would apply queued events.
            while self._control_events:
                await self._apply_control_event(*self._control_events.popleft())
            now = self._now()
            unit = self._unit()
            if not self._same_phase(local):
                return proposal, False, "夜间时段或优先房间已变化"
            if self._cold.run:
                await self._take_over_boost(now, local, unit, inputs, grid)
                now, fresh = self._now(), self._unit()
                if not climate.same_report(unit, fresh):
                    return proposal, False, "恒温器设定已变化"
                if not self._same_phase(local):
                    return proposal, False, "夜间时段或优先房间已变化"
                unit = fresh
            why = self._night_gate(now, local, unit)
            if why:
                return proposal, False, why
            low, high, fan = (unit.attributes.get(key) for key in ("target_temp_low", "target_temp_high", "fan_mode"))
            if (unit.state != "heat" or not complete_range(unit.attributes)
                    or grid != climate.Grid.from_attrs(unit.attributes)
                    or not climate.command(unit, self._thermostat_type, low, high)
                    or (low, high, fan) != (inputs["heat_setpoint_c"], inputs["upper_bound_c"], inputs["fan"])):
                return proposal, False, "恒温器设定已变化"
            session = self._night_session
            if session and (low, high, fan) != (session["now"]["low"], session["high"], session["now"]["fan"]):
                self._night_owner(now)
                await self._save()
                return proposal, False, "已让出"
            # After a raised preheat the normal home setpoint is the restoration target.
            base = self._prefs.home if not session and self._raised(low, now) else low
            # A provider may reply after a new reading. Neither sample can relax the other's veto.
            living = max((v for v in (inputs.get("living_c"), self._fresh_living(now))
                          if v is not None), default=None)
            offered = night.allowed_fans(unit.attributes.get("fan_modes")) if climate.can_set_fan(unit.attributes) else []
            fans = [mode for mode in fans if mode in offered]
            final = night.guard(proposal, low=low, high=high, fan=fan, wall=inputs["wall_c"], fans=fans,
                                living=living, room=inputs["bedroom_c"],
                                evening=night.living_first(local, self._prefs), prefs=self._tonight(local),
                                took_boost=bool(session and session.get("took_boost")), grid=grid)
            target = self._balance_target(unit, now, self._night_clock())
            if balance and target is None:
                return proposal, False, "收热条件已变化"
            if target is not None:
                final = {"setpoint": target, "fan": fan, "reason": "客厅持续偏热，卧室已达标，暂时收热"}
            changes = {field: value for field, value, old in (("low", final["setpoint"], low), ("fan", final["fan"], fan))
                       if value != old}
            if not changes and base == low:
                return final, False, "无需改动"
            if not session:
                # The first change of a night records what to restore at wake-up.
                session = self._night_session = {
                    "key": night.window_start(local, self._prefs).timestamp(), "low": base, "high": high, "fan": fan,
                    "now": {"low": low, "fan": fan}, "writes": {}, "ending": None}
                self._preheat_raised = None
            if not changes:
                await self._save()
                return final, False, "无需改动"
            for field, value in changes.items():
                session["writes"][field] = {"from": [session["now"][field]], "attempts": 0, "at": 0,
                                            "living_first": night.living_first(local, self._prefs)}
                session["now"][field] = value
            if target is not None:
                session["writes"]["low"]["balance_since"] = self._living_heat.since
            await self._save()
            await self._night_drive(self._unit(), self._now())
            if not self._same_phase(local) and all(session["now"][k] != v for k, v in changes.items()):
                return final, False, "夜间时段或优先房间已变化"
            if "low" in changes and session["now"]["low"] == low and not session["ending"]:
                prefs = self._tonight(local)
                reason = ("收热条件已变化" if target is not None else
                          f"卧室已到 {prefs.sleep_high:g}°C · 取消上调" if self._room_warm(self._now(), prefs) else
                          "客厅已达阻升线，取消上调")
                final = final | {"setpoint": low, "reason": reason}
                return final, "fan" in changes, None if "fan" in changes else "无需改动"
            return final, True, None

    def _night_end(self, reason):
        """Turn the session towards the values from before the night. _night_drive writes them."""
        session = self._night_session
        if session["ending"]:
            return
        session["ending"] = reason
        for field in ("low", "fan"):
            write = session["writes"].pop(field, None)
            if write or session["now"][field] != session[field]:
                held = [*(write["from"] if write else ()), session["now"][field]]
                session["now"][field] = session[field]
                session["writes"][field] = {"from": held, "attempts": 0, "at": 0}
                if write and write["attempts"]:
                    # A night write that was sent may still land. Its field is not restored yet.
                    session["writes"][field]["flight"] = write["at"]

    async def _night_drive(self, unit, now):
        """Advance the night session: end it when due, confirm writes by read-back, send what is outstanding.

        session["now"] holds the values night control wants on the thermostat; session["writes"]
        the fields not yet read back, with the values they may still show.
        """
        session = self._night_session
        if not night.ACTUATE:
            self._night_session = None
            await self._save()
            return
        if not session["ending"]:
            local = self._night_clock()
            reason = ("已暂停" if not self.hass.states.is_state(self._mode, self._automatic) else
                      "全家离家" if self._presence.state == "away" else
                      "夜间时段结束" if (not night.in_window(local, self._prefs)
                                         or night.window_start(local, self._prefs).timestamp() != session["key"]) else None)
            if reason:
                self._night_end(reason)
                await self._save()
        ending = session["ending"]
        boost, write = self._cold.run, session["writes"].get("low")
        if ending and boost and write and boost.restore_to in write["from"]:
            # The running boost puts the setpoint from before the night back itself.
            boost.restore_to = session["low"]
            del session["writes"]["low"]
            await self._save()
        if (not unit or unit.state in ("unknown", "unavailable") or unit.attributes.get("restored")
                or self._cold.run or self._deferred_departure):
            # A boost owns the fan it started with, so the fan is put back when it has finished.
            # A waiting departure reads the night values.
            return
        current = {"low": setpoint(unit.attributes.get("target_temp_low")), "fan": unit.attributes.get("fan_mode")}
        high = setpoint(unit.attributes.get("target_temp_high"))
        departure = bool(self._trip or self._setback or self._away_hold)
        foreign = unit.state != "heat" or (not ending and high not in (None, session["high"]))
        if ending == PREHEAT_END and (foreign or high not in (None, session["high"]) or current["fan"] not in (
                None, session["fan"]) or current["low"] not in (None, self._prefs.home, *session["writes"].get(
                    "low", {}).get("from", ()))):
            # An owner change before readback wins and starts the manual hold.
            self._night_owner(now)
            await self._save()
            self._show(*self._display)
            return
        settled, flying = False, set()
        for field, value in current.items():
            write = session["writes"].get(field)
            if value is None or foreign:
                continue
            if value == session["now"][field]:
                if (write and not write["attempts"] and now - write.get("flight", 0) < night.RETRY_SECONDS
                        and not (field == "low" and departure)):
                    flying.add(field)  # The original may be the reading from before that write lands.
                    continue
                settled |= session["writes"].pop(field, None) is not None
            elif ending:
                # Restore only a field that still shows a value night control wrote.
                if write and (value not in write["from"] or (field == "low" and departure)):
                    del session["writes"][field]
                    settled = True
            elif write is None or value not in write["from"]:
                foreign = True
        if foreign:
            self._night_owner(now)
            await self._save()
            self._show(*self._display)
            return
        if ending and not session["writes"]:
            self._night_session = None
            await self._save()
            self._show(*self._display)
            return
        if settled:
            await self._save()
        for field, write in list(session["writes"].items()):
            if field in flying or (write["attempts"] and now - write["at"] < night.RETRY_SECONDS):
                continue
            if write["attempts"] >= night.ATTEMPTS and ending == PREHEAT_END:
                # Not a night-control failure: tonight's control is not stopped for it.
                self._night_session = None
                await self._save()
                self._announce(f"回家预热后改回 {session['low']:g}°C 未获确认 · 本次停止")
                return
            if write["attempts"] >= night.ATTEMPTS:
                self._night_session = None
                self._night_stop = {"at": now, "owner": False}
                await self._save()
                # Nothing more is written, so the notification carries what to put back by hand.
                self._announce(("夜间恢复原设定未获确认 · 本次停止" if ending else "夜间调控未获确认 · 本次停止")
                               + f" · 调控前为 {session['low']}°C" + (f" {session['fan']}" if session["fan"] else ""))
                return
            if current[field] is None or not complete_range(unit.attributes):
                continue
            revision = self._setpoint_revision()
            previous = write["attempts"], write["at"]
            write["attempts"], write["at"] = previous[0] + 1, now
            await self._save()
            # Saving can yield to a manual change. Only the state that was just checked is written over.
            fresh = self._unit()
            if (revision is None or revision != self._setpoint_revision() or self._night_session is not session
                    or session["writes"].get(field) is not write or self._cold.run or not fresh
                    or fresh.state != "heat" or not complete_range(fresh.attributes)
                    or any(fresh.attributes.get(key) != unit.attributes.get(key)
                           for key in ("target_temp_low", "target_temp_high", "fan_mode"))):
                write["attempts"], write["at"] = previous
                await self._save()
                return
            # A save or retry may span a user-selected boundary. Keep restoration independent.
            if not ending:
                clock = self._night_clock()
                if (not night.in_window(clock, self._prefs)
                        or night.window_start(clock, self._prefs).timestamp() != session["key"]):
                    write["attempts"], write["at"] = previous
                    self._night_end("夜间时段结束")
                    await self._save()
                    return
                if "living_first" in write and write["living_first"] != night.living_first(clock, self._prefs):
                    session["now"][field] = current[field]
                    del session["writes"][field]
                    await self._save()
                    continue
            # A fresh high living-room or bedroom reading also vetoes a pending raise or a retry.
            # Restoration is a separate operation and must still give the owner's settings back.
            if not ending and field == "low":
                latest = self._now()
                living = self._fresh_living(latest)
                veto_raise = session["now"]["low"] > current["low"] and (
                    self._room_warm(latest, self._tonight(clock)) or living is not None
                    and living >= night.living_limit(night.living_first(clock, self._prefs), self._prefs))
                if session.get("took_boost") and session["now"]["low"] > current["low"]:
                    room, stamp = self._room_report()
                    wall = setpoint(fresh.attributes.get("current_temperature"))
                    if (room is None or not 0 <= latest - stamp <= night.FRESH
                            or self.hass.states.get(self._bedroom_sensor).attributes.get("restored")
                            or wall is None or not 5 <= wall <= night.WALL_LIMIT
                            or (self._living and (living is None
                                or self.hass.states.get(self._living).attributes.get("restored")))):
                        veto_raise = True
                veto_stop = ("balance_since" in write and (
                    write["balance_since"] != self._living_heat.since
                    or self._balance_target(fresh, latest, clock, retry=True) != session["now"]["low"]))
                if veto_raise or veto_stop:
                    session["now"]["low"] = current["low"]
                    del session["writes"]["low"]
                    await self._save()
                    continue
                if "balance_since" in write:
                    self._living_heat.served = True
            await self._night_write(field, session["now"][field], fresh, session)

    async def _night_write(self, field, value, unit, session):
        """The only thermostat writes of night control. A value outside the night limits is never sent."""
        high = unit.attributes["target_temp_high"]
        grid = climate.Grid.from_attrs(unit.attributes)
        if grid is None or not night.writable(field, value, high=high, floor=session["low"],
                                              restore=bool(session["ending"]), grid=grid):
            return  # Fan "high", or a stored setpoint that no decision of this build could have made.
        if field == "fan":
            if (not climate.can_set_fan(unit.attributes)
                    or value not in night.allowed_fans(unit.attributes.get("fan_modes"))):
                return
            try:
                await self.hass.services.async_call("climate", "set_fan_mode", {
                    "entity_id": self._thermostat, "fan_mode": value}, blocking=True)
            except Exception:
                _LOGGER.exception("Thermostat did not accept the fan mode")
        else:
            await self._write_range(value, high)

    async def _evaluate(self, early=None):
        if self._control_events:
            early = None
        while self._control_events:
            await self._apply_control_event(*self._control_events.popleft())
        await self._advance(early)
        room, stamp = self._room_report()
        now = self._now()
        unit = self._automatic_heat()
        self._forecast = {}
        if (unit and complete_range(unit.attributes) and unit.attributes.get("fan_mode") == "auto" and not self._cold.run
                and not (self._trip and self._trip.requested) and not self._records.active
                and room is not None and 0 <= now - stamp <= 600):
            control = (unit.state, unit.attributes.get("target_temp_low"), "auto")
            result = await self.hass.async_add_executor_job(partial(
                forecast_attributes, self._forecast_db, now=now, control=control,
                invalidated_at=self._forecast_floor))
            if climate.same_report(self._automatic_heat(), unit):
                self._forecast = result
        self._show(*self._display)

    def _lead(self, room, trend, now, due):
        base = lead_minutes(room, trend, self._bands, self._prefs)
        adjustment = self._weather_change(room, trend, now, due)
        return base, max(15, min(90, base + adjustment)) if adjustment else base

    def _profile(self, unit, target):
        if (not unit or not complete_range(unit.attributes)
                or not climate.command(unit, self._thermostat_type, target, unit.attributes["target_temp_high"])):
            return None
        return learning.profile_id(self._bindings, climate.Grid.from_attrs(unit.attributes), self._prefs,
                                   self._preheat_cap, target, unit.attributes.get("fan_mode"), self._generation)

    def _estimate(self, unit, room, stamp, now, baseline, can_shorten):
        target = self._preheat_target(unit, room, stamp, now, unit.attributes["target_temp_high"])
        profile = self._profile(unit, target)
        if not profile:
            return None
        bedroom = self.hass.states.get(self._bedroom_sensor)
        if (not bedroom or bedroom.attributes.get("restored")
                or not 0 <= now - unit.last_reported.timestamp() <= 2 * 3600
                or unit.attributes.get("target_temp_low") != self._prefs.away):
            return None
        return learning.assess(self._records.completed, profile=profile, now=now, prefs=self._prefs,
                               room=room, room_at=stamp, target=target, baseline=baseline,
                               mode=self._learning_mode, can_shorten=can_shorten)

    def _preheat_target(self, unit, room, stamp, now, high):
        fresh = room if stamp is not None and 0 <= now - stamp <= 600 else None
        attrs = unit.attributes
        wall = attrs.get("current_temperature")
        limit = min(high, self._preheat_cap)
        grid = climate.Grid.from_attrs(attrs)
        if grid is None or not grid.accepts(self._prefs.home):
            return None
        if attrs.get("target_temp_step") is None and not (grid.minimum or 0) % 0.5:
            return min(limit, preheat_target(fresh, wall, high, self._prefs))
        if fresh is None or fresh >= self._prefs.comfort or setpoint(wall) is None or not 5 <= wall <= 40:
            return self._prefs.home
        return grid.fit(wall + 1, self._prefs.home, limit, up=True)

    async def _overlap_schedule(self, now, unit, room, stamp, trend, boost):
        trip = self._trip
        if not trip:
            return
        if now - trip.left > MAX_TRIP_SECONDS:
            await self._end("离家记录已过期", keep_hold=True)
            return
        if self._presence.arrival_since(trip.left) is not None:
            return
        due = self._due(trip.left)
        if not trip.requested:
            if due is None or now > due + 600 or boost.restore_to != self._prefs.away or boost.high < self._prefs.home:
                return
            _, lead = self._lead(room, trend, now, due)
            if due - now > lead * 60:
                return
            target = self._preheat_target(unit, room, stamp, now, boost.high)
            if target is None:
                return
            trip.requested, trip.due, trip.band = now, due, learning_band(room, self._prefs)
            trip.target = target
            self._preheat_raised = {"low": trip.target, "at": now} if trip.target > self._prefs.home else None
            self._begin_observation("scheduled", now, trip.target, room, stamp, unit,
                                    eta=due, band=trip.band, lead=lead,
                                    conditions={"mixed": True, "handoff": True})
        elif due is not None and due != trip.due:
            trip.due = due
            if obs := self._records.active.get("scheduled"):
                obs.conditions["rescheduled"] = True
        elif boost.restore_to == trip.target and now < trip.due:
            return
        self._mark_mixed()
        boost.restore_to = trip.target
        if now >= trip.due:
            await self._end("已到预计到家时间 · 低温加热接续", at_eta=True)
        else:
            await self._save()

    async def _write_range(self, low, high):
        unit = self._unit()
        fields = climate.command(unit, self._thermostat_type, low, high)
        if not fields:
            return
        try:
            await self.hass.services.async_call("climate", "set_temperature", {
                "entity_id": self._thermostat, **fields,
            }, blocking=True)
        except Exception:
            _LOGGER.exception("Thermostat did not accept the heating setpoint")

    async def _advance(self, early):
        self._adaptation = None
        now = self._now()
        room, trend = self._room(now)
        _, stamp = self._room_report()
        unit = self._unit()
        if (self._trip and self._trip.requested and "scheduled" not in self._records.active
                and unit and unit.state == "heat"):
            # A pre-upgrade trip has no known ACK timestamp or starting temperature.
            self._begin_observation("scheduled", self._trip.requested, self._trip.target, None, None, unit,
                                    eta=self._trip.due, conditions={"legacy": True})
        living, living_at = self._temperature(self._living) if self._living and self._records.active else (None, None)
        sampled = self._records.sample(now, unit, room, stamp, living=living, living_at=living_at)
        if self._mark_control_gap(unit) or sampled:
            await self._save()
        if self._control_events:
            return
        if self._night_session:
            await self._night_drive(unit, now)
        if self._night_erv:
            await self._night_erv_drive(now)
        if self.hass.states.is_state(self._mode, self._paused):
            if self._cold.run:
                await self._cold.pause(self, now)
            if self._trip:
                await self._end("已暂停")
            else:
                if self._away_hold:
                    self._away_hold = None
                    await self._save()
                self._show("已暂停")
            return
        if not self.hass.states.is_state(self._mode, self._automatic):
            return
        if self._deferred_departure:
            await self._retry_departure(unit, now)
        if self._setback:
            await self._settle_setback(unit, now)
            if self._setback:
                self._show(f"离家保温 · 等待恒温器确认 {self._prefs.away:g}°C", self._due(self._trip.left))
                return
            if self._control_events:
                return
        if self._trip and now - self._trip.left > MAX_TRIP_SECONDS:
            await self._end("离家记录已过期", keep_hold=True)
        actual = self._presence.arrival_since(self._trip.left) if self._trip else None
        if (actual is not None and not self._cold.run
                and (not unit or not 0 <= now - unit.last_reported.timestamp() <= 2 * 3600)):
            self._show("实际到家 · 等待新的恒温器回读")
            return
        if unit and unit.state == "heat" and not unit.attributes.get("restored"):
            # A boost that started between a night write and its read-back would take the echo
            # for an owner change. It waits the few minutes until that write is settled.
            night_owns = (self._night_session and not self._cold.run
                          and (self._night_session["writes"] or self._night_session.get("took_boost")))
            # Do not re-arm during an occupied manual hold. A new departure has its own cold profile.
            manual_hold = (not self._cold.run and self._presence.state == "home"
                           and self._night_stop and self._night_stop["owner"] and self._night_stopped())
            if not night_owns and not manual_hold and await self._cold.step(
                    self, now, unit, room, stamp, trend, actual_arrival=actual is not None):
                return
        elif self._cold.run:
            if not unit or unit.state in ("unknown", "unavailable") or unit.attributes.get("restored"):
                self._show("低温加热 · 等待恒温器上线")
                return
            await self._cold.finish(self, now, "低温加热已让出控制", interrupted=True)
        trip = self._trip
        if self._control_events:
            return
        if not trip:
            if self._preheat_raised:
                await self._preheat_back(unit, now)
            if self._away_hold:
                await self._hold_step(unit, now)
            if self._attr_native_value in ("已暂停", "paused") or not self._attr_extra_state_attributes:
                self._show("等待离家")
            return
        if not unit or unit.state in ("unavailable", "unknown") or unit.attributes.get("restored"):
            self._show("等待恒温器上线", self._due(trip.left))
            return
        low = setpoint(unit.attributes.get("target_temp_low"))
        if unit.state != "heat" or low not in (None, self._prefs.away, trip.target) or (trip.acknowledged and low == self._prefs.away):
            await self._end("已让出控制")
            return
        if low == trip.target and not trip.requested:
            await self._end(f"实际到家 · 恒温器维持 {self._prefs.home:g}°C" if actual is not None else "已手动或提前回家")
            return
        if (trip.requested and not trip.acknowledged and unit.context.user_id and low is not None
                and (low == trip.target or unit.last_updated.timestamp() > trip.requested)):
            await self._end("手动确认设定 · 已让出控制")
            return
        if not complete_range(unit.attributes):
            self._show("等待恒温器回传温控范围", self._due(trip.left))
            return
        if trip.requested and low == trip.target:
            if actual is not None:
                await self._end(f"实际到家 · 恒温器维持 {low:g}°C")
                return
            revised_due = self._due(trip.left)
            if revised_due is not None and revised_due != trip.due:
                # Once heating has started, do not send a second setback into a
                # potentially occupied home. Exclude the rescheduled trip from learning.
                trip.due, trip.learn = revised_due, False
                if obs := self._records.active.get("scheduled"):
                    obs.conditions["rescheduled"] = True
                await self._save()
            if not trip.acknowledged:
                trip.acknowledged = True
                await self._save()
            if room is not None and room >= self._prefs.comfort and not trip.reached:
                trip.reached = now
                await self._save()
            elif room is not None and room < self._prefs.comfort and trip.reached:
                trip.reached = 0
                await self._save()
            if self._control_events:
                return
            if now >= trip.due:
                reading = self.hass.states.get(self._bedroom_sensor)
                fresh = reading and now - reading.last_reported.timestamp() <= 15 * 60
                if trip.learn and not trip.mixed and trip.band in self._bands and room is not None and fresh and now - trip.due < 10 * 60:
                    self._bands = learn_band_corrections(trip, room, self._bands, self._prefs)
                    self._correction = self._bands[trip.band]
                    self._samples += 1
                await self._end(f"本次预热结束 · 恒温器维持 {low:g}°C", at_eta=True)
            else:
                self._show(f"预热中 · 已确认设定 {low:g}°C", trip.due)
            return
        planned = self._presence.arrivals[-1]["expected"] if actual is not None else self._due(trip.left)
        due = actual if actual is not None else planned
        if due is None:
            if trip.requested and (obs := self._records.active.get("scheduled")) and not obs.conditions.get("rescheduled"):
                trip.learn = False
                obs.conditions["rescheduled"] = True
                await self._save()
            self._show("离家保温 · 等待指定到家时间")
            return
        if actual is None and trip.requested and (obs := self._records.active.get("scheduled")) and obs.eta != due and not obs.conditions.get("rescheduled"):
            trip.learn = False
            obs.conditions["rescheduled"] = True
            await self._save()
        if actual is None and now > due + 10 * 60:
            if trip.requested:
                await self._end("超过预计到家时间 · 恒温器未确认", unconfirmed=True, keep_hold=True)
                return
            # A late-return date/time entered later can still schedule this departure.
            self._show("已过预计到家时间")
            return
        base_lead, lead = self._lead(room, trend, now, due)
        weather_change = lead - base_lead
        note = None
        if (self._learning_mode != "standard" and actual is None and not trip.mixed
                and not trip.requested):
            can_shorten = (room is not None and room > self._cold.thresholds[0]
                           and weather_change <= 0 and (trend is None or trend > -0.4))
            note = self._estimate(unit, room, stamp, now, lead, can_shorten)
            if note:
                self._adaptation = note
                lead += note["adjustment"]
        elif trip.requested and (obs := self._records.active.get("scheduled")):
            # Keep a previously issued start through acknowledgement and retries.
            prior = obs.conditions.get("adaptation")
            if (isinstance(prior, dict) and prior.get("adjustment") and obs.eta == due
                    and actual is None and setpoint(obs.lead) is not None and 15 <= obs.lead <= 90):
                lead = obs.lead
        inputs = (room, round(trend, 1) if trend is not None else None, weather_change, lead)
        remaining = (due - now) / 60
        window = (room is not None and room < self._prefs.home and not trip.requested
                  and lead < remaining <= min(lead + 5, 90))
        if remaining > lead and not (window and early == inputs):
            self._show("离家保温 · 等待预热" if room is not None else "卧室读数缺失 · 固定提前一小时",
                       due, lead, weather_change)
            if window and not trip.ai_asked:
                controls = self._control_snapshot()
                preferred = self.hass.states.get(self._ai)
                entities = self._ai_entities(preferred.state if preferred else None)
                if entities:
                    trip.ai_asked = True
                    await self._save()
                    if self._advice_task:
                        self._advice_task.cancel()
                    self._advice_task = self.hass.async_create_task(
                        self._ask(trip, controls, entities, inputs), "bedroom preheat advice")
            return
        high = unit.attributes["target_temp_high"]
        if not climate.command(unit, self._thermostat_type, trip.target if trip.requested else self._prefs.home, high):
            self._show("恒温器温度范围异常 · 保留原设定", planned)
            return
        if trip.requested:
            if now - trip.requested < 120:
                self._show("等待恒温器确认", planned)
                return
            if trip.attempts >= 2:
                await self._end("恒温器未确认 · 本次停止", unconfirmed=True, keep_hold=True)
                return
        early_controls = self._control_snapshot() if remaining > lead else None
        revision = self._setpoint_revision()
        previous = trip.requested, trip.due, trip.attempts, trip.learn, trip.band, trip.target, self._preheat_raised
        if not trip.requested:
            # Quantize before saving, and never recompute an in-flight target on retry.
            target = self._preheat_target(unit, room, stamp, now, high)
            if target is None:
                self._show("恒温器温度范围异常 · 保留原设定", planned)
                return
            trip.band = learning_band(room, self._prefs)
            trip.target = target
            self._preheat_raised = {"low": trip.target, "at": now} if trip.target > self._prefs.home else None
            self._begin_observation("scheduled", now, trip.target, room, stamp, unit,
                                    eta=planned, band=trip.band, lead=lead,
                                    conditions={"ai_start": early_controls is not None, "mixed": trip.mixed,
                                                **({"adaptation": note} if note and not early_controls else {})})
            # An adjusted run must not train the old correction a second time.
            trip.learn = (not (note and note["adjustment"])
                          and room is not None and room < self._prefs.comfort and due - now >= 15 * 60
                          and not trip.mixed and early_controls is None and actual is None)
        trip.attempts += 1
        trip.requested = now
        trip.due = planned or 0
        await self._save()
        # Saving can yield to a manual change. Re-read the full range before writing.
        unit = self._unit()
        if (revision is None or revision != self._setpoint_revision() or
                (early_controls is not None and early_controls != self._control_snapshot())
                or not unit or unit.state != "heat" or not complete_range(unit.attributes)
                or unit.attributes.get("target_temp_low") != self._prefs.away
                or not climate.command(unit, self._thermostat_type, trip.target, high)
                or (note and note["adjustment"] and (
                    (room, stamp) != self._room_report() or self._now() - stamp > night.FRESH
                    or self._profile(unit, trip.target) != note["profile"]))
                or not self.hass.states.is_state(self._mode, self._automatic)
                or (self._presence.arrival_since(trip.left) or self._due(trip.left)) != due):
            (trip.requested, trip.due, trip.attempts, trip.learn, trip.band, trip.target,
             self._preheat_raised) = previous
            if not trip.requested:
                self._records.active.pop("scheduled", None)
            await self._save()
            return
        self._show("等待恒温器确认", planned)
        await self._write_range(trip.target, high)
