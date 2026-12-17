"""Two optional mobile reminders per tank, independent of humidifier writes."""
import asyncio
import logging

_LOGGER = logging.getLogger(__name__)
LOW_LEVEL = 20
ZERO_SECONDS = 10 * 60
REFILL_SECONDS = 2 * 60


def store_key(entry):
    return f"bedroom_heat.refill.{entry.entry_id}"


def _binding(data):
    return [data.get(key) for key in ("humidifier", "water_level_sensor", "refill_notify", "refill_notify_id")]


def _message(stage, level, language):
    if language.startswith("zh"):
        if stage == "zero":
            return "加湿器水位持续显示 0%", "水位已连续 10 分钟显示 0%，请检查水箱并补水。"
        return "加湿器水位偏低", f"当前水位显示 {level:g}%，请及时补水。"
    if stage == "zero":
        return "Humidifier still reads 0%", "The tank has read 0% for 10 minutes. Check and refill it."
    return "Humidifier water level is low", f"The tank reads {level:g}%. Please refill it soon."


class RefillPush:
    """Persist only the delivered or attempted stage. A restart breaks both timers."""

    def __init__(self, hass, entry, registry, store, sample):
        self.hass = hass
        self.entry = entry
        self.binding = _binding(entry.data)
        self.registry = registry
        self.store = store
        self.sample = sample
        self.stage = "ready"
        self.zero_since = self.full_since = None
        self._refilled = False
        self._lock = asyncio.Lock()
        self._sending = None
        self._stopped = False

    async def async_load(self):
        saved = await self.store.async_load()
        if saved is None:
            return
        if not isinstance(saved, dict) or saved.get("stage") not in ("ready", "low", "zero"):
            raise ValueError("Invalid refill reminder history")
        if saved.get("binding") == self.binding:
            self.stage = saved["stage"]
        else:
            await self.store.async_remove()

    def _recipient(self):
        if self._stopped or _binding(self.entry.data) != self.binding:
            return None
        phone, registration = self.binding[-2:]
        item = self.registry.async_get(phone)
        if (not item or item.platform != "mobile_app" or item.disabled_by or item.id != registration
                or item.entity_id != phone or not phone.startswith("notify.")):
            return None
        # A mobile_app entity can have an unknown last-send timestamp before its first push.
        state = self.hass.states.get(phone)
        if (state and state.state != "unavailable" and not state.attributes.get("restored")
                and self.hass.services.has_service("notify", "send_message")):
            return phone
        return None

    def _observe(self):
        now, level = self.sample()
        if level != 0:
            self.zero_since = None
        elif self.zero_since is None or now < self.zero_since:
            self.zero_since = now
        # A fall back to low can be the first event after two full minutes above 20%.
        if (level is not None and self.stage != "ready" and self.full_since is not None
                and now - self.full_since >= REFILL_SECONDS):
            self._refilled = True
        if level is None or level <= LOW_LEVEL:
            self.full_since = None
        elif self.full_since is None or now < self.full_since:
            self.full_since = now
        return now, level

    def schedule(self):
        # A short disconnect or rebound must break continuity even during a service call.
        self._observe()
        self.hass.async_create_task(self.async_check(), eager_start=False)

    async def async_stop(self):
        self._stopped = True
        if self._sending:
            self._sending.cancel()
        # Finish any write before another instance can load our history.
        async with self._lock:
            if _binding(self.entry.data) != self.binding:
                try:
                    await self.store.async_remove()
                except Exception:
                    _LOGGER.warning("Could not remove previous mobile refill history")

    async def _save(self, stage):
        data = {"binding": self.binding, "stage": stage}
        await self.store.async_save(data)
        # HA Store can log a failed write without raising.
        if await self.store.async_load() != data:
            raise OSError("Unconfirmed reminder history")
        self.stage = stage

    async def async_check(self):
        async with self._lock:
            if self._stopped:
                return
            try:
                await self._check()
            except Exception:
                _LOGGER.warning("Could not verify the mobile refill reminder, skipping this check")

    async def _check(self):
        now, level = self._observe()
        if self._refilled:
            await self._save("ready")
            self._refilled = False
            now, level = self._observe()
        if self.stage == "ready" and level is not None and level <= LOW_LEVEL:
            stage = "low"
        elif self.stage == "low" and self.zero_since is not None and now - self.zero_since >= ZERO_SECONDS:
            stage = "zero"
        else:
            return
        phone = self._recipient()
        if not phone:
            return
        # Reserve before delivery. A timeout, cancellation or restart cannot prove non-delivery.
        previous = self.stage
        await self._save(stage)
        now, level = self._observe()
        if (self._recipient() != phone or level is None or level > LOW_LEVEL
                or (stage == "zero" and (self.zero_since is None or now - self.zero_since < ZERO_SECONDS))):
            await self._save(previous)
            return
        title, message = _message(stage, level, self.hass.config.language)
        self._sending = asyncio.current_task()
        try:
            async with asyncio.timeout(20):
                await self.hass.services.async_call("notify", "send_message", {
                    "entity_id": phone, "title": title, "message": message,
                }, blocking=True)
        except Exception:
            _LOGGER.warning("Mobile refill delivery unconfirmed, skipping automatic retry")
        finally:
            self._sending = None
