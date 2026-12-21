"""Apply the weather cap and optional away setback through one humidifier writer."""
import asyncio
from datetime import timedelta
import logging
from math import inf
import time

from homeassistant.components.humidifier import HumidifierEntityFeature
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import callback
from homeassistant.helpers import entity_registry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .humidifier_core import MANUAL_MODES, HumidifierCore, Reading
from .humidity_policy import (COMFORT_FLOOR, WINDOW_TYPES, away_target, capped_target,
                              correction, next_cap, percent_reading)
from .presentation import HUMIDITY_OPTIONS
from .refill import LOW_LEVEL, RefillPush, store_key
from .settings import CHOICES, DOMAIN, HUMIDIFIER_MODES, saved_choice

_LOGGER = logging.getLogger(__name__)
STORE_KEY = "bedroom_heat.humidifier"
MAX_LOG = 1000
CALL_TIMEOUT = 40  # seconds; the device wrapper itself waits up to 35 s for its echo
MODE_TIMEOUT = 85  # Some adapters confirm the mode and the speed separately.
SAVE_EVERY_S = 600  # While only the cap's timestamp moves, save at most this often.
CAP_REASONS = {"fresh": "室外实测", "kept": "沿用上次实测", "fallback": "天气过久未更新，按 45% 封顶",
               "missing": "没有可用的室外温度，按 45% 封顶"}
NOTES = {"below_floor": "冷天上限低于 45%，室内会偏干。",
         "blocked_above_cap": "加湿器目标高于冷天上限，但现在只记录、不调整。",
         "gave_up": "加湿器两次都没有接受新目标，目标变化前不再重试。"}
LABELS = {"unavailable": "加湿器离线", "no_owner": "等待加湿器读数", "device_off_auto": "加湿器未开机或不在自动模式",
          "device_wait": "加湿器回到自动模式未满 30 分钟", "hold": "主人刚改过目标，暂不调整",
          "waiting_echo": "等待加湿器确认", "retry": "重新发送", "gave_up": "加湿器没有接受新目标",
          "steady": "无需调整", "spacing": "距上次调整不满 10 分钟", "lower": "压低目标", "restore": "恢复主人的目标",
          "switch_auto": "离家切换自动加湿", "restore_mode": "恢复原手动档",
          "manual_override": "本次离家已让出控制", "mode_failed": "加湿模式未获确认"}
TRIGGERS = ("target", "cap", "owner", "reason", "notes", "would_send", "mode", "heating",
            "away_humidity", "water_status", "original_mode", "proposed_mode")
AWAY_LABELS = {"unknown": "没有当天有效的离家信号", "home": "有人在家", "outside_hours": "非白天时段",
               "stale": "卧室湿度无效或过期", "waiting": "等待湿度回升", "saving": "离家节水",
               "near_floor": "接近实测下限", "limited": "受冷天上限、原目标或设备范围限制"}
WATER_LABELS = {"low": "请补水", "normal": "正常", "unknown": "水位未知"}
REFILL_ID = "bedroom_heat_refill"


def _water_status(level):
    if level is None:
        return "unknown"
    return "low" if level <= LOW_LEVEL else "normal"


def _whole(value, default=None):
    if type(value) in (int, float) and -inf < value < inf:
        return round(value)
    return default


def _choice(value, choices):
    return value if value in choices else choices[0]


def _restorable_modes(attrs):
    """Require explicit, reversible speeds and an exact, unrounded humidity target."""
    features, options = attrs.get("supported_features"), attrs.get("available_modes")
    if (not isinstance(features, int) or isinstance(features, bool)
            or not features & HumidifierEntityFeature.MODES
            or not isinstance(options, (list, tuple)) or "auto" not in options):
        return ()
    for key in ("humidity", "min_humidity", "max_humidity"):
        value = attrs.get(key)
        if type(value) not in (int, float) or not 0 <= value <= 100 or value != int(value):
            return ()
    mode, gear = attrs.get("mode"), attrs.get("manual_gear")
    if mode != "auto" and (type(gear) is not int or mode != f"manual_{gear}"):
        return ()
    return tuple(item for item in MANUAL_MODES if item in options)


class HumidifierStatus(SensorEntity):
    _attr_unique_id = "bedroom_heat_humidifier_status"
    _attr_icon = "mdi:air-humidifier"
    _attr_should_poll = False

    def __init__(self, entry, mode_entity):
        self._entry = entry
        self._localized = entry.data.get("localized_entities", False)
        if self._localized:
            self._attr_has_entity_name = True
            self._attr_translation_key = "humidifier_status"
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = HUMIDITY_OPTIONS
        else:
            self._attr_name = "加湿器调节状态"
        self._humidifier = entry.data["humidifier"]
        self._weather = entry.data.get("weather")
        self._room = entry.data.get("bedroom_humidity_sensor")
        self._water = entry.data.get("water_level_sensor")
        self._floor = entry.data.get("away_humidity_floor", 40)
        self._mode_entity = mode_entity  # The 温控模式 entity ID.
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="Bedroom Heat")
        self._attr_native_value = "off" if self._localized else "关闭"
        self._attr_extra_state_attributes = {} if self._localized else {"提示": []}
        self._lock = asyncio.Lock()
        self._ready = False
        self._task = None
        self._push = None
        self._store = None
        self._saved_at = -inf
        self.core = None
        self.log = []

    @staticmethod
    def _now():
        return dt_util.utcnow().timestamp()

    @staticmethod
    def _local(stamp):
        return dt_util.as_local(dt_util.utc_from_timestamp(stamp))

    async def async_added_to_hass(self):
        self._store = Store(self.hass, 1, STORE_KEY)
        saved = await self._store.async_load()
        saved = saved if isinstance(saved, dict) else {}
        self.core = HumidifierCore(self._humidifier, saved.get("state"), mode_binding=self._mode_binding())
        self.log = saved["log"][-MAX_LOG:] if isinstance(saved.get("log"), list) else []
        if self._water and self._entry.data.get("refill_notify") and self._entry.data.get("refill_notify_id"):
            push = RefillPush(self.hass, self._entry, entity_registry.async_get(self.hass),
                              Store(self.hass, 1, store_key(self._entry)), self._push_sample)
            try:
                await push.async_load()
            except Exception:
                _LOGGER.warning("Mobile refill history unavailable, disabling pushes until reload")
            else:
                self._push = push
        watched = [self._humidifier, self._mode_entity]
        watched.extend(k for k in (self._weather, self._room, self._water) if k)
        if self._room or self._water:
            watched.extend(e.entity_id for e in self._entry.runtime_data.humidifier.values() if e.entity_id)
        self.async_on_remove(async_track_state_change_event(self.hass, watched, self.schedule))
        self.async_on_remove(async_track_time_interval(self.hass, self.schedule, timedelta(minutes=1)))
        self.async_on_remove(async_at_started(self.hass, self._start))

    @callback
    def _start(self, _hass):
        if self.core is not None:
            self._ready = True
            self.schedule()

    @callback
    def schedule(self, *_):
        if self._ready:
            self.hass.async_create_task(self.evaluate(), eager_start=False)
            if self._push:
                self._push.schedule()

    def _push_sample(self):
        now = self._now()
        unit = self.hass.states.get(self._humidifier)
        if (not self._ready or self._settings()[0] != "自动" or self._heating() != "自动"
                or not unit or unit.state not in ("on", "off") or unit.attributes.get("restored")):
            return now, None
        return now, self._percent(self._water, now, water=True)

    async def async_will_remove_from_hass(self):
        # Never wait for the lock: a command can take CALL_TIMEOUT. It was saved before it was sent.
        self._ready = False
        task = self._task
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._push:
            await self._push.async_stop()
        if self.core is not None:
            if self._notified and (self._entry.data.get("humidifier") != self._humidifier
                                   or self._entry.data.get("water_level_sensor") != self._water
                                   or not self._entry.data.get("refill_notification")):
                await self._notification("dismiss", None)
            await self._save()
        await super().async_will_remove_from_hass()

    def _data(self):
        return {"state": self.core.to_dict(), "log": self.log[-MAX_LOG:]}

    async def _save(self):
        self._saved_at = self._now()
        await self._store.async_save(self._data())

    def _settings(self):
        options = self._entry.options
        return (_choice(options.get("humidifier_control"), HUMIDIFIER_MODES),
                _choice(options.get("window_type"), WINDOW_TYPES), correction(options.get("cap_correction")))

    def _mode_binding(self):
        data = self._entry.data
        if not self._room or data.get("away_manual_mode") is not True:
            return None
        return [self._entry.entry_id, data["humidifier"], data["bedroom_humidity_sensor"],
                data.get("away_manual_ids")]

    def _reading(self):
        state = self.hass.states.get(self._humidifier)
        if (state is None or state.state in ("unknown", "unavailable") or state.attributes.get("restored")
                or self._room and not 0 <= self._now() - state.last_reported.timestamp() <= 1800):
            return Reading(False)
        attrs = state.attributes
        mode = attrs.get("mode")
        restorable = ()
        if self.core.mode_binding:
            registry = entity_registry.async_get(self.hass)
            ids = [getattr(registry.async_get(key), "id", None) for key in (self._humidifier, self._room)]
            if self.core.mode_binding != self._mode_binding() or ids != self._entry.data.get("away_manual_ids"):
                return Reading(False)
            if self.hass.services.has_service("humidifier", "set_mode"):
                restorable = _restorable_modes(attrs)
        if self.core.mode.original and mode in (None, "", "unknown", "unavailable"):
            mode = None  # A partial report must not confirm or relinquish our switch.
        elif not attrs.get("available_modes") and not mode:
            mode = "auto"  # A device without modes behaves as if always automatic.
        else:
            mode = mode.lower() if isinstance(mode, str) and mode else None
        return Reading(True, state.state == "on", mode, _whole(attrs.get("humidity")),
                       attrs.get("current_humidity"), _whole(attrs.get("min_humidity"), 0),
                       _whole(attrs.get("max_humidity"), 100), restorable,
                       state.last_updated.timestamp() if state.context.user_id else None)

    def _percent(self, entity_id, now, *, water=False):
        state = self.hass.states.get(entity_id) if entity_id else None
        if (not state or state.attributes.get("restored")
                or not 0 <= now - state.last_reported.timestamp() <= (10800 if water else 600)):
            return None
        return percent_reading(state.state, state.attributes.get("unit_of_measurement"),
                               state.attributes.get("device_class"), water=water)

    def _target(self, reading, cap, now, presence):
        owner = self.core.owner
        normal = None if owner is None else capped_target(owner, cap, reading.low, reading.high)
        if not self._room:
            return normal, None, None
        state, stamp, _ = presence
        local = self._local(now)
        today = (0 <= now - stamp < 86400 and self._local(stamp).date() == local.date())
        room = self._percent(self._room, now)
        active = self.core.away is not None and self.core.away == reading.target
        target, reason = away_target(normal, reading.low, self._floor, room, state, today, local.hour, active)
        return target, reason, room

    @property
    def _notified(self):
        # HA's notification list survives a config reload, but not a full restart.
        return self.hass.data.get(REFILL_ID)

    async def _refill(self, status, writable):
        """One local notification per low-water episode, including across reloads."""
        binding = [self._entry.entry_id, self._humidifier, self._water]
        enabled = self._water and self._entry.data.get("refill_notification") is True
        if self._notified and (not enabled or self._notified != binding or status == "normal"):
            await self._notification("dismiss", None)
        if enabled and writable and status == "low" and not self._notified:
            await self._notification("create", binding)

    async def _notification(self, action, binding):
        if not self.hass.services.has_service("persistent_notification", action):
            return
        data = {"notification_id": REFILL_ID}
        if action == "create":
            if self.hass.config.language.startswith("zh"):
                data.update(title="请给加湿器补水", message="加湿器水位已降至 20% 或以下。请检查水箱并补水。")
            else:
                data.update(title="Refill the humidifier", message="The tank is at 20% or less. Check and refill it.")
        try:
            await self.hass.services.async_call("persistent_notification", action, data, blocking=True)
        except Exception:
            _LOGGER.warning("Could not %s the humidifier refill notification", action)
            return
        if binding is None:
            self.hass.data.pop(REFILL_ID, None)
        else:
            self.hass.data[REFILL_ID] = binding

    def _outside(self):
        state = self.hass.states.get(self._weather) if self._weather else None
        if (state is None or state.state in ("unknown", "unavailable") or state.attributes.get("restored")
                or state.attributes.get("temperature_unit") != "°C"):
            return None, None
        value = state.attributes.get("temperature")
        if type(value) not in (int, float):
            return None, None
        return value, state.last_reported.timestamp()

    def _heating(self):
        state = self.hass.states.get(self._mode_entity)
        native = self._localized and not self._entry.data.get("reuse_helpers")
        return saved_choice("control", state.state, native) if state else None

    async def evaluate(self):
        async with self._lock:
            if not self._ready:
                return
            self._task = asyncio.current_task()
            try:
                await self._evaluate()
            finally:
                self._task = None

    async def _evaluate(self):
        now = self._now()
        setting, window, offset = self._settings()
        if setting == "关闭":
            if self.core.monitoring:
                self.core.stop()
                await self._save()
            if self._notified:
                await self._notification("dismiss", None)
            self._attr_native_value = "off" if self._localized else "关闭"
            self._attr_extra_state_attributes = (
                {"window_type": CHOICES["window_type"][window], "correction": offset} if self._localized
                else {"窗户类型": window, "修正_%": offset, "提示": []})
            self.async_write_ha_state()
            return
        presence = self._entry.runtime_data.status.humidity_presence() if self._room else None
        if self._room and presence is None:
            return  # Heating will reschedule us after draining the occupancy signals.
        before = self.core.to_dict()
        reading = self._reading()
        started = not self.core.monitoring
        if started:
            self.core.start(reading, now)
        event = self.core.observe(reading, now)
        outside, reported = self._outside()
        self.core.cap, cap, cap_reason = next_cap(self.core.cap, outside, reported, now, window, offset)
        owner = self.core.owner
        target, away, room = self._target(reading, cap, now, presence)
        water = self._percent(self._water, now, water=True)
        heating = self._heating()
        writable = setting == "自动" and heating == "自动"
        decision = self.core.decide(reading, target, now, writable=writable, away_reason=away,
                                    departure=presence[2] if presence else None, owner_change=event == "owner")
        notes = [name for name, active in (
            ("below_floor", cap < COMFORT_FLOOR),
            ("blocked_above_cap", not writable and reading.target is not None and reading.target > cap),
            ("gave_up", decision.reason == "gave_up"),
        ) if active]
        row = {
            "at": dt_util.utc_from_timestamp(now).isoformat(timespec="seconds"),
            "outside_c": outside, "outside_fresh": cap_reason == "fresh",
            "cap": cap, "cap_reason": cap_reason, "window": window, "correction": offset,
            "mode": setting, "heating": heating,
            "device_on": reading.on, "device_mode": reading.mode, "device_target": reading.target,
            "current": reading.current,
            "bedroom_humidity": room, "away_humidity": away,
            "water_level": water, "water_status": _water_status(water) if self._water else None,
            "owner": owner, "target": target, "reason": decision.reason, "holding": self.core.holding(now),
            "would_send": decision.would_send, "notes": notes,
            "original_mode": self.core.mode.original, "proposed_mode": decision.mode,
            "sent": None, "call_s": None, "result": None,
        }
        if writable and (decision.send is not None or decision.mode is not None):
            await self._send(decision, reading, row, now, presence)
        last = self.log[-1] if self.log else {}
        if (started or event in ("owner", "late_echo") or row["sent"] is not None
                or before.get("mode_control") != self.core.to_dict().get("mode_control")
                or any(row[key] != last.get(key) for key in TRIGGERS)):
            self.log.append(row)
            del self.log[:-MAX_LOG]
            await self._save()
        elif self.core.to_dict() != before and now - self._saved_at >= SAVE_EVERY_S:
            await self._save()  # Only the cap's timestamp moved: a save every 10 minutes is enough.
        self._show(decision, row, cap, cap_reason, outside, window, offset, notes, writable)
        if self._water or self._notified:
            # Service calls and disk writes may have taken long enough for a refill or pause.
            current = self._percent(self._water, self._now(), water=True)
            await self._refill(_water_status(current), self._settings()[0] == "自动" and self._heating() == "自动")

    async def _send(self, decision, reading, row, now, prior_presence):
        if decision.mode:
            key, value = "mode", decision.mode
            self.core.sending_mode(reading, value, now)
        else:
            key, value = "humidity", decision.send
            self.core.sending(value, now, retry=decision.retry, away=row["away_humidity"] == "saving")
        try:
            await self._save()  # An echo after a restart must still look like ours.
        except BaseException:
            # Unload writes another snapshot. Never claim a command that did not leave HA.
            self.core.cancel_sending()
            raise
        row["sent"] = value
        setting, window, offset = self._settings()
        fresh = self._reading()
        after = self._now()
        _, cap, _ = next_cap(self.core.cap, *self._outside(), after, window, offset)
        presence = self._entry.runtime_data.status.humidity_presence() if self._room else None
        if (not self._ready or setting != "自动" or self._heating() != "自动" or not fresh.valid_target
                or not fresh.on or fresh.mode != reading.mode or fresh.target != reading.target
                or fresh.restorable != reading.restorable or fresh.user_at != reading.user_at
                or presence != prior_presence or not fresh.low <= row["target"] <= fresh.high
                or self._target(fresh, cap, after, presence)[:2] != (row["target"], row["away_humidity"])):
            self.core.cancel_sending()
            if decision.mode == "auto" and fresh.available and (
                    not fresh.on or fresh.mode != reading.mode or fresh.user_at != reading.user_at):
                self.core.relinquish(fresh, prior_presence[2])
            await self._save()
            row["result"] = "cancelled"
            return
        started = time.monotonic()
        try:
            async with asyncio.timeout(MODE_TIMEOUT if decision.mode else CALL_TIMEOUT):
                await self.hass.services.async_call(
                    "humidifier", "set_" + key, {"entity_id": self._humidifier, key: value}, blocking=True)
            row["result"] = "ok"
        except TimeoutError:
            row["result"] = "timeout"
            _LOGGER.warning("Humidifier timed out setting %s to %s", key, value)
        except Exception as err:  # noqa: BLE001 - success is judged only by the device read back.
            row["result"] = "error"
            _LOGGER.warning("Humidifier rejected %s %s: %s", key, value, err)
        row["call_s"] = round(time.monotonic() - started, 1)

    def _show(self, decision, row, cap, cap_reason, outside, window, offset, notes, writable):
        value = decision.send if decision.send is not None else decision.would_send
        hold = self.core.hold_until
        until = None if hold is None else dt_util.as_local(dt_util.utc_from_timestamp(hold)).isoformat(
            timespec="minutes")
        if self._localized:
            state = "offline" if decision.reason == "unavailable" else decision.reason
            self._attr_native_value = "record_only" if not writable and (value is not None or decision.mode) else state
            warnings = {"below_floor": "low_cap", "blocked_above_cap": "above_cap", "gave_up": "retry_limit"}
            self._attr_extra_state_attributes = {
                "cap": cap, "cap_reason": cap_reason, "owner_target": row["owner"], "target": row["target"],
                "device_target": row["device_target"], "outside_c": outside if cap_reason == "fresh" else None,
                "window_type": CHOICES["window_type"][window], "correction": offset,
                "hold_until": until, "writable": writable, "proposed_target": value,
                **{warnings[name]: "active" for name in notes},
            }
            if self._room:
                self._attr_extra_state_attributes.update(
                    bedroom_humidity=row["bedroom_humidity"], away_humidity_floor=self._floor,
                    away_humidity=row["away_humidity"])
            if self.core.mode_binding:
                self._attr_extra_state_attributes.update(
                    original_mode=row["original_mode"], proposed_mode=decision.mode)
            if self._water:
                self._attr_extra_state_attributes.update(
                    water_level=row["water_level"], water_status=row["water_status"])
                if row["water_status"] == "low":
                    self._attr_native_value = "refill"
            self.async_write_ha_state()
            return
        label = LABELS.get(decision.reason, decision.reason)
        if decision.mode and not writable:
            label = f"仅记录：{label}"
        elif decision.would_send is not None:
            label = f"仅记录：会设为 {value}%"
        elif decision.send is not None:
            label = f"{label}：{value}%"
        self._attr_native_value = label
        self._attr_extra_state_attributes = {
            "冷天上限_%": cap,
            "上限依据": CAP_REASONS[cap_reason],
            "主人的值_%": row["owner"],
            "计算目标_%": row["target"],
            "设备目标_%": row["device_target"],
            "室外温度_°C": outside if cap_reason == "fresh" else None,
            "窗户类型": window,
            "修正_%": offset,
            "让开结束": until,
            "可以调整": writable,
            "提示": [NOTES[name] for name in notes],
        }
        if self._room:
            self._attr_extra_state_attributes.update({
                "卧室湿度_%": row["bedroom_humidity"], "实测下限_%": self._floor,
                "离家节水": AWAY_LABELS[row["away_humidity"]]})
        if self.core.mode_binding:
            self._attr_extra_state_attributes.update({"原手动档": row["original_mode"], "建议模式": decision.mode})
        if self._water:
            self._attr_extra_state_attributes.update({
                "水位_%": row["water_level"], "水位状态": WATER_LABELS[row["water_status"]]})
            if row["water_status"] == "low":
                self._attr_native_value = "请补水 · " + label
                self._attr_extra_state_attributes["提示"].append("水位低，请补水")
        self.async_write_ha_state()
