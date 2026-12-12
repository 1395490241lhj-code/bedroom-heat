"""Lower the humidifier target in cold weather. Never touches the heating controller."""
import asyncio
from datetime import timedelta
import logging
from math import inf
import time

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .humidifier_core import HumidifierCore, Reading
from .humidity_policy import COMFORT_FLOOR, WINDOW_TYPES, capped_target, correction, next_cap
from .presentation import HUMIDITY_OPTIONS
from .settings import CHOICES, DOMAIN, HUMIDIFIER_MODES, saved_choice

_LOGGER = logging.getLogger(__name__)
STORE_KEY = "bedroom_heat.humidifier"
MAX_LOG = 1000
CALL_TIMEOUT = 40  # seconds; the device wrapper itself waits up to 35 s for its echo
SAVE_EVERY_S = 600  # While only the cap's timestamp moves, save at most this often.
CAP_REASONS = {"fresh": "室外实测", "kept": "沿用上次实测", "fallback": "天气过久未更新，按 45% 封顶",
               "missing": "没有可用的室外温度，按 45% 封顶"}
NOTES = {"below_floor": "冷天上限低于 45%，室内会偏干。",
         "blocked_above_cap": "加湿器目标高于冷天上限，但现在只记录、不调整。",
         "gave_up": "加湿器两次都没有接受新目标，目标变化前不再重试。"}
LABELS = {"unavailable": "加湿器离线", "no_owner": "等待加湿器读数", "device_off_auto": "加湿器未开机或不在自动模式",
          "device_wait": "加湿器回到自动模式未满 30 分钟", "hold": "主人刚改过目标，暂不调整",
          "waiting_echo": "等待加湿器确认", "retry": "重新发送", "gave_up": "加湿器没有接受新目标",
          "steady": "无需调整", "spacing": "距上次调整不满 10 分钟", "lower": "压低目标", "restore": "恢复主人的目标"}
TRIGGERS = ("target", "cap", "owner", "reason", "notes", "would_send", "mode", "heating")


def _whole(value, default=None):
    if type(value) in (int, float) and -inf < value < inf:
        return round(value)
    return default


def _choice(value, choices):
    return value if value in choices else choices[0]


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
        self._mode_entity = mode_entity  # The 温控模式 entity ID.
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="Bedroom Heat")
        self._attr_native_value = "off" if self._localized else "关闭"
        self._attr_extra_state_attributes = {} if self._localized else {"提示": []}
        self._lock = asyncio.Lock()
        self._ready = False
        self._task = None
        self._store = None
        self._saved_at = -inf
        self.core = None
        self.log = []

    @staticmethod
    def _now():
        return dt_util.utcnow().timestamp()

    async def async_added_to_hass(self):
        self._store = Store(self.hass, 1, STORE_KEY)
        saved = await self._store.async_load()
        saved = saved if isinstance(saved, dict) else {}
        self.core = HumidifierCore(self._humidifier, saved.get("state"))
        self.log = saved["log"][-MAX_LOG:] if isinstance(saved.get("log"), list) else []
        watched = [self._humidifier, self._mode_entity, *([self._weather] if self._weather else [])]
        self.async_on_remove(async_track_state_change_event(self.hass, watched, self._schedule))
        self.async_on_remove(async_track_time_interval(self.hass, self._schedule, timedelta(minutes=1)))
        self.async_on_remove(async_at_started(self.hass, self._start))

    @callback
    def _start(self, _hass):
        if self.core is not None:
            self._ready = True
            self._schedule()

    @callback
    def _schedule(self, *_):
        if self._ready:
            self.hass.async_create_task(self.evaluate(), eager_start=False)

    async def async_will_remove_from_hass(self):
        # Never wait for the lock: a command can take CALL_TIMEOUT. It was saved before it was sent.
        self._ready = False
        task = self._task
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self.core is not None:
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

    def _reading(self):
        state = self.hass.states.get(self._humidifier)
        if state is None or state.state in ("unknown", "unavailable") or state.attributes.get("restored"):
            return Reading(False)
        attrs = state.attributes
        mode = attrs.get("mode")
        if not attrs.get("available_modes"):
            mode = "auto"  # A device without modes behaves as if always automatic.
        else:
            mode = mode.lower() if isinstance(mode, str) and mode else None
        return Reading(True, state.state == "on", mode, _whole(attrs.get("humidity")),
                       attrs.get("current_humidity"), _whole(attrs.get("min_humidity"), 0),
                       _whole(attrs.get("max_humidity"), 100))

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
            self._attr_native_value = "off" if self._localized else "关闭"
            self._attr_extra_state_attributes = (
                {"window_type": CHOICES["window_type"][window], "correction": offset} if self._localized
                else {"窗户类型": window, "修正_%": offset, "提示": []})
            self.async_write_ha_state()
            return
        before = self.core.to_dict()
        reading = self._reading()
        started = not self.core.monitoring
        if started:
            self.core.start(reading, now)
        event = self.core.observe(reading, now)
        outside, reported = self._outside()
        self.core.cap, cap, cap_reason = next_cap(self.core.cap, outside, reported, now, window, offset)
        owner = self.core.owner
        target = None if owner is None else capped_target(owner, cap, reading.low, reading.high)
        heating = self._heating()
        writable = setting == "自动" and heating == "自动"
        decision = self.core.decide(reading, target, now, writable=writable)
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
            "owner": owner, "target": target, "reason": decision.reason, "holding": self.core.holding(now),
            "would_send": decision.would_send, "notes": notes,
            "sent": None, "call_s": None, "result": None,
        }
        if decision.send is not None:
            await self._send(decision, reading, row, now)
        last = self.log[-1] if self.log else {}
        if (started or event in ("owner", "late_echo") or row["sent"] is not None
                or any(row[key] != last.get(key) for key in TRIGGERS)):
            self.log.append(row)
            del self.log[:-MAX_LOG]
            await self._save()
        elif self.core.to_dict() != before and now - self._saved_at >= SAVE_EVERY_S:
            await self._save()  # Only the cap's timestamp moved: a save every 10 minutes is enough.
        self._show(decision, row, cap, cap_reason, outside, window, offset, notes, writable)

    async def _send(self, decision, reading, row, now):
        value = decision.send
        self.core.sending(value, now, retry=decision.retry)
        await self._save()  # An echo after a restart must still look like ours.
        row["sent"] = value
        setting, _, _ = self._settings()
        fresh = self._reading()
        if (setting != "自动" or self._heating() != "自动" or not fresh.valid_target or not fresh.on
                or fresh.mode != "auto" or fresh.target != reading.target or not fresh.low <= value <= fresh.high):
            self.core.cancel_sending()
            await self._save()
            row["result"] = "cancelled"
            return
        started = time.monotonic()
        try:
            async with asyncio.timeout(CALL_TIMEOUT):
                await self.hass.services.async_call(
                    "humidifier", "set_humidity", {"entity_id": self._humidifier, "humidity": value}, blocking=True)
            row["result"] = "ok"
        except TimeoutError:
            row["result"] = "timeout"
            _LOGGER.warning("Humidifier did not answer within %s s setting %s%%", CALL_TIMEOUT, value)
        except Exception as err:  # noqa: BLE001 - success is judged only by the device read back.
            row["result"] = "error"
            _LOGGER.warning("Humidifier rejected %s%%: %s", value, err)
        row["call_s"] = round(time.monotonic() - started, 1)

    def _show(self, decision, row, cap, cap_reason, outside, window, offset, notes, writable):
        value = decision.send if decision.send is not None else decision.would_send
        hold = self.core.hold_until
        until = None if hold is None else dt_util.as_local(dt_util.utc_from_timestamp(hold)).isoformat(
            timespec="minutes")
        if self._localized:
            state = "offline" if decision.reason == "unavailable" else decision.reason
            self._attr_native_value = "record_only" if decision.would_send is not None else state
            warnings = {"below_floor": "low_cap", "blocked_above_cap": "above_cap", "gave_up": "retry_limit"}
            self._attr_extra_state_attributes = {
                "cap": cap, "cap_reason": cap_reason, "owner_target": row["owner"], "target": row["target"],
                "device_target": row["device_target"], "outside_c": outside if cap_reason == "fresh" else None,
                "window_type": CHOICES["window_type"][window], "correction": offset,
                "hold_until": until, "writable": writable, "proposed_target": value,
                **{warnings[name]: "active" for name in notes},
            }
            self.async_write_ha_state()
            return
        label = LABELS.get(decision.reason, decision.reason)
        if decision.would_send is not None:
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
        self.async_write_ha_state()
