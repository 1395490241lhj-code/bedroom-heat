"""Ownership of a temporary lower-setpoint change, including device acknowledgement."""
from dataclasses import asdict, dataclass

from . import night, thermostat as climate
from .cold_policy import THRESHOLDS, ColdEvidence, temporary_target
from .policy import AWAY, complete_range, setpoint

RETRY_SECONDS = 120
ROOM_LOST = 45 * 60
REVIEW_INTERVAL = 30 * 60
MIN_PROGRESS = 0.2  # Celsius over one continuous observation window.
# A block always ends on its own. An owner's change holds longer than a device fault.
MANUAL_BLOCK_SECONDS = 6 * 3600
FAULT_BLOCK_SECONDS = 30 * 60


@dataclass
class Boost:
    original: float
    target: float
    high: float
    fan: str | None
    started: float
    restore_to: float
    phase: str = "starting"
    attempts: int = 0
    last_attempt: float = 0
    reason: str = ""
    restore_from: float | None = None
    sent_to: float | None = None

    def command(self):
        if self.phase == "starting":
            return self.original, self.target
        return self.restore_from, self.sent_to

    def conflicts(self, unit):
        """A reported control can disprove ownership even without its other bound."""
        if unit.attributes.get("restored"):
            return False
        low = setpoint(unit.attributes.get("target_temp_low"))
        high = setpoint(unit.attributes.get("target_temp_high"))
        fan = unit.attributes.get("fan_mode")
        if (high is not None and high != self.high) or (fan is not None and fan != self.fan):
            return True
        if low is None:
            return False
        if self.phase == "active":
            return low != self.target
        old, new = self.command()
        return low != old and not (self.attempts and low == new)

    def complete(self, unit):
        return complete_range(unit.attributes) and unit.attributes.get("fan_mode") == self.fan

    def confirms_command(self, unit):
        if self.phase == "active" or not self.attempts or unit.context.user_id or not self.complete(unit):
            return False
        _, destination = self.command()
        age = unit.last_updated.timestamp() - self.last_attempt
        return (unit.attributes["target_temp_low"] == destination
                and unit.attributes["target_temp_high"] == self.high
                and age >= 0 and (self.phase in ("raising", "restoring") or age <= RETRY_SECONDS))


class ColdControl:
    def __init__(self, data, now, *, records=None, away=AWAY):
        self.away = away
        self.run = Boost(**data["boost"]) if data.get("boost") else None
        self.blocked = data.get("cold_blocked", False)
        block = data.get("cold_block") or {}
        # A block stored by an earlier release has no start time. Count it from this load.
        self.blocked_at = block.get("at", now) if self.blocked else None
        self.block_fault = bool(block.get("fault")) if self.blocked else False
        self.skip_reason = None
        self.evidence = ColdEvidence.reset(now)
        self._observation = records.active.get("low_temp") if records is not None else None
        self.settled_echo = None
        self.cancelled_restore = data.get("cancelled_setback_restore")

    def store_fields(self):
        fields = {"boost": asdict(self.run) if self.run else None, "cold_blocked": self.blocked}
        if self.blocked:
            fields["cold_block"] = {"at": self.blocked_at, "fault": self.block_fault}
        if self.cancelled_restore:
            fields["cancelled_setback_restore"] = self.cancelled_restore
        return fields

    def reset_reports(self, now):
        self.evidence = ColdEvidence.reset(now, self.thresholds)

    @property
    def thresholds(self):
        """UI thresholds in °C as (start at or below, recover at or above)."""
        return self.evidence.thresholds

    def set_presence(self, presence, now):
        """Reset report time on a profile transition. A block is released only by step, unblock or leave_home."""
        thresholds = THRESHOLDS[presence]
        if thresholds != self.thresholds:
            self.evidence = ColdEvidence.reset(now, thresholds)
        if self.run and self.run.phase in ("starting", "raising", "active") and self._observation is not None:
            self._observation.conditions["room_goal_c"] = thresholds[1]

    def own_echo(self, before, after):
        """Match a complete command readback, including its queued HA event."""
        if not before or not after or after.context.user_id or after.state != "heat":
            return False
        if before.state not in ("heat", "unavailable", "unknown") or not complete_range(after.attributes):
            return False
        low, high = after.attributes["target_temp_low"], after.attributes["target_temp_high"]
        fan = after.attributes.get("fan_mode")
        stamp = after.last_updated.timestamp()
        # A later wall reading can update the State timestamp before the timer sees the ACK.
        echo = self.settled_echo
        settled = echo and (low, high, fan) == echo[1:4] and echo[4] <= stamp <= echo[5]
        if settled:
            old = echo[0]
        elif self.run and self.run.confirms_command(after):
            old, _ = self.run.command()
        else:
            return False
        # Either bound may have vanished between the write and its complete echo.
        if before.state == "heat" and not before.attributes.get("restored"):
            previous = setpoint(before.attributes.get("target_temp_low"))
            prior_complete = complete_range(before.attributes) and before.attributes.get("fan_mode") == fan
            if previous not in (old, None) and (previous != low or prior_complete):
                return False
            if (setpoint(before.attributes.get("target_temp_high")) not in (None, high)
                    or before.attributes.get("fan_mode") not in (None, fan)):
                return False
        if settled:
            self.settled_echo = None
        return True

    def handles_event(self, before, after):
        """Skip manual-change handling for a command echo or a compatible readback gap."""
        if self.cancelled_restore and before and after and self._cancelled_setback_echo(before, after):
            return True
        if self.own_echo(before, after):
            return True
        b = self.run
        if (not b or not before or not after or after.context.user_id or after.state != "heat"
                or before.state not in ("heat", "unknown", "unavailable") or b.conflicts(after)):
            return False
        if after.attributes.get("restored"):
            return True
        current = setpoint(after.attributes.get("target_temp_low"))
        if b.complete(after):
            if b.phase != "active" and current == b.command()[1]:
                return False  # A complete destination must have matched own_echo above.
            if before.state == "heat" and b.complete(before):
                return False
        if before.state != "heat" or before.attributes.get("restored"):
            return True
        previous = setpoint(before.attributes.get("target_temp_low"))
        if previous is not None and current is not None and previous != current:
            # A partial report may show a sent destination, never an unsent rollback.
            return bool(b.attempts and (previous, current) == b.command())
        return True

    def _cancelled_setback_echo(self, before, after):
        """A restore already sent before pause may still report once after resume."""
        if after.state in ("unknown", "unavailable") or after.attributes.get("restored"):
            return False
        command = self.cancelled_restore
        previous = setpoint(before.attributes.get("target_temp_low"))
        low = setpoint(after.attributes.get("target_temp_low"))
        high = setpoint(after.attributes.get("target_temp_high"))
        fan = after.attributes.get("fan_mode")
        if (after.context.user_id or after.state != "heat" or high not in (None, command["high"])
                or fan not in (None, command["fan"]) or low not in (None, self.away, command["from"])
                or (before.state == "heat" and not before.attributes.get("restored")
                    and (previous not in (None, self.away, command["from"])
                         or (previous == self.away and low == command["from"])))):
            self.cancelled_restore = None
            return False
        if low != self.away:
            return False
        if complete_range(after.attributes):
            self.cancelled_restore = None
        return True

    def reconcile_startup(self, unit):
        if self.cancelled_restore and unit:
            self._cancelled_setback_echo(unit, unit)
            return self.cancelled_restore is None
        return False

    async def pause(self, sensor, now):
        b = self.run
        if b.phase == "restoring" and b.attempts and b.sent_to == self.away:
            self.cancelled_restore = {"from": b.restore_from, "high": b.high, "fan": b.fan}
        await self.finish(sensor, now, "手动暂停 · 保留当前设定", interrupted=True)

    def unblock(self):
        self.blocked, self.blocked_at, self.block_fault = False, None, False

    def leave_home(self, now):
        """A change made at home does not outlast its owner's stay. A device fault keeps its short delay."""
        if self.blocked and not self.block_fault:
            self.unblock()
            self.reset_reports(now)  # Reports from the blocked period do not count.

    def block_ends(self):
        """Epoch seconds at which the current block lapses without a warm room."""
        if not self.blocked:
            return None
        return self.blocked_at + (FAULT_BLOCK_SECONDS if self.block_fault else MANUAL_BLOCK_SECONDS)

    async def finish(self, sensor, now, message, *, interrupted, fault=False):
        """An owner's change blocks for hours; fault=True is a short retry delay."""
        self.run = None
        self._observation = None
        self.blocked = interrupted
        self.blocked_at = now if interrupted else None
        self.block_fault = interrupted and fault
        self.reset_reports(now)
        sensor._invalidate(now)
        sensor._records.finish("low_temp", now, message, interrupted=interrupted)
        await sensor._save()
        sensor._show(message)

    async def yield_to_owner(self, sensor, now):
        sensor._away_hold = None
        sensor._night_owner(now)  # Night control stands down with the boost; the finish below saves it.
        await self.finish(sensor, now, "低温加热已让出控制", interrupted=True)
        if sensor._trip:
            await sensor._end("已让出控制")

    async def confirm(self, sensor, now, unit):
        """Persist the acknowledged command even if the next event is a disconnect."""
        b = self.run
        self.settled_echo = (*b.command(), b.high, b.fan, b.last_attempt, unit.last_updated.timestamp())
        if b.phase == "starting":
            b.phase = "active"
        elif b.phase == "raising":
            # The previous target stays authoritative until a complete device echo.
            b.target = b.sent_to
            b.phase, b.restore_from, b.sent_to = "active", None, None
            obs = sensor._records.active["low_temp"]
            obs.conditions["confirmed_target"] = b.target
            obs.conditions["review"] = [now, obs.last_room]
        elif b.sent_to == b.restore_to:
            lost = b.reason.startswith("卧室读数")
            await self.finish(sensor, now, b.reason, interrupted=lost, fault=lost)
            return
        else:
            # Confirm the old restore before transferring to an updated return target.
            b.restore_from, b.sent_to, b.attempts, b.last_attempt = b.sent_to, None, 0, 0
        await sensor._save()

    def _raise_target(self, sensor, unit, now, *, planned):
        """Return a reachable, currently safe target. Re-evaluate after saving and before retries."""
        b = self.run
        current = b.restore_from if b.phase == "restoring" else b.target
        room, stamp = sensor._room_report()
        if (not self.evidence.matches(room, stamp, now) or room is None
                or sensor._control_events or sensor._deferred_departure or sensor._setback
                or not climate.same_report(sensor._automatic_heat(), unit) or unit.context.user_id
                or not 0 <= now - unit.last_reported.timestamp() <= night.FRESH
                or not b.complete(unit) or unit.attributes["target_temp_low"] != current
                or sensor.hass.states.get(sensor._bedroom_sensor).attributes.get("restored")):
            return None
        trip = sensor._trip
        if planned:
            if not trip or not trip.requested or trip.target <= current:
                return None
        elif room > self.thresholds[0] or sensor._presence.state == "unknown":
            return None
        local, prefs = sensor._night_clock(), sensor._prefs
        window = night.in_window(local, prefs)
        if sensor._night_stopped(local) or (window and sensor._presence.state == "home"):
            return None  # The ordinary occupied-night decision can take over instead.
        wall = setpoint(unit.attributes.get("current_temperature"))
        if wall is None or not 5 <= wall <= night.WALL_LIMIT:
            return None
        if sensor._living:
            living = sensor._fresh_living(now)
            evening = not window or night.living_first(local, prefs)
            if (living is None or sensor.hass.states.get(sensor._living).attributes.get("restored")
                    or living >= night.living_limit(evening, prefs)):
                return None
        grid = climate.Grid.from_attrs(unit.attributes)
        if grid is None or not climate.command(unit, sensor._thermostat_type, b.restore_to, b.high):
            return None
        if planned:
            # A new reading may veto the scheduled target, never change it.
            limit = sensor._preheat_target(unit, room, stamp, now, b.high)
            wanted = trip.target if limit is not None and trip.target <= limit else None
        else:
            wanted = temporary_target(b.target, wall, b.high, unit.attributes.get("max_temp"), grid=grid)
        if wanted is not None and climate.command(unit, sensor._thermostat_type, wanted, b.high):
            return wanted
        return None

    async def _review(self, sensor, now, unit, room, stamp, obs):
        """A scheduled preheat need not wait for a full window of slow warming."""
        b = self.run
        if obs.readback_at is None:
            return
        planned = bool(sensor._trip and sensor._trip.requested and sensor._trip.target > b.target)
        at, previous = obs.conditions.get("review", (obs.readback_at, obs.start_room))
        due = stamp >= at + REVIEW_INTERVAL
        if not planned and not due:
            return
        if due:
            obs.conditions["review"] = [stamp, room]
            change = None
            if previous is not None and stamp - at <= REVIEW_INTERVAL + night.FRESH:
                change = round(room - previous, 2)
            obs.conditions["review_delta"] = change
            if not planned and (change is None or change >= MIN_PROGRESS):
                await sensor._save()
                return
        wanted = self._raise_target(sensor, unit, now, planned=planned)
        if wanted is None or now < obs.conditions.get("retry_after", 0):
            if due:
                await sensor._save()
            return
        b.phase, b.restore_from, b.sent_to = "raising", b.target, wanted
        b.attempts, b.last_attempt = 0, 0
        obs.conditions["planned_raise"] = planned

    async def _raise_step(self, sensor, now, unit):
        """Keep at most one outstanding increase, preserving the original restore target."""
        b = self.run
        obs = sensor._records.active["low_temp"]
        if b.attempts and now - b.last_attempt < RETRY_SECONDS:
            sensor._show("低温升档 · 等待恒温器确认")
            return
        if b.attempts and now - b.last_attempt >= FAULT_BLOCK_SECONDS:
            await self.finish(sensor, now, "低温升档未获确认 · 本次停止", interrupted=True, fault=True)
            return

        def allowed(current):
            return self._raise_target(sensor, current, sensor._now(),
                                      planned=obs.conditions["planned_raise"]) == b.sent_to

        if b.attempts >= 2 or not allowed(unit):
            if b.attempts and unit.last_reported.timestamp() < b.last_attempt + RETRY_SECONDS:
                sensor._show("低温升档 · 等待新的恒温器回读")
                return
            if b.attempts:
                obs.conditions["retry_after"] = now + REVIEW_INTERVAL
            b.phase, b.restore_from, b.sent_to = "active", None, None
            await sensor._save()
            sensor._show("低温升档取消 · 保留已确认设定")
            return
        revision = sensor._setpoint_revision()
        previous = b.attempts, b.last_attempt
        b.attempts += 1
        b.last_attempt = now
        await sensor._save()
        current = sensor._automatic_heat()
        if (not current or revision is None or revision != sensor._setpoint_revision()
                or not allowed(current)):
            b.attempts, b.last_attempt = previous
            if not b.attempts:
                b.phase, b.restore_from, b.sent_to = "active", None, None
            await sensor._save()
            return
        sensor._show("低温升档 · 等待恒温器确认")
        await sensor._write_range(b.sent_to, b.high)

    async def step(self, sensor, now, unit, room, stamp, trend, *, actual_arrival=False):
        """Called under the shared controller lock, only in automatic heating mode."""
        observed = self.evidence.matches(room, stamp, now)
        self.skip_reason = None
        if self.blocked:
            if self.blocked_at is None:
                self.blocked_at = now
            if (observed and self.evidence.rearmed) or now >= self.block_ends():
                self.unblock()
                await sensor._save()
            return False
        low = unit.attributes.get("target_temp_low")
        high = unit.attributes.get("target_temp_high")
        fan = unit.attributes.get("fan_mode")
        b = self.run
        if b is None:
            if not observed or not self.evidence.cold or not complete_range(unit.attributes):
                return False
            # A normal preheat command awaiting its device ACK already owns a write.
            if sensor._trip and sensor._trip.requested and not sensor._trip.acknowledged:
                return False
            wall = unit.attributes.get("current_temperature")
            grid = climate.Grid.from_attrs(unit.attributes)
            if grid is None:
                return False
            target = temporary_target(low, wall, high, unit.attributes.get("max_temp"), grid=grid)
            if now - unit.last_reported.timestamp() > 2 * 3600:
                return False
            if target is None or target < 24:
                if setpoint(wall) is None or not 5 <= wall <= 40:
                    self.skip_reason = "恒温器墙温读数缺失"
                elif setpoint(unit.attributes.get("max_temp")) is not None and high > unit.attributes["max_temp"]:
                    self.skip_reason = "温控上限超出设备范围"
                else:
                    self.skip_reason = "制热设定已达临时加热上限"
                return False
            self.run = b = Boost(low, target, high, fan, now, low)
            sensor._begin_observation("low_temp", now, target, room, stamp, unit,
                                      conditions={"room_goal_c": self.thresholds[1]})
            self._observation = sensor._records.active["low_temp"]
            sensor._mark_mixed()
        elif b.conflicts(unit) or (unit.context.user_id and unit.last_updated.timestamp() >= b.started):
            await self.yield_to_owner(sensor, now)
            return False
        if not b.complete(unit):
            sensor._show("低温加热 · 等待恒温器完整回读")
            return True
        if b.phase == "starting" and low == b.target:
            if not b.confirms_command(unit):
                await self.yield_to_owner(sensor, now)
                return False
            await self.confirm(sensor, now, unit)
        elif (actual_arrival and b.phase == "starting" and b.attempts and low == b.original
              and not unit.context.user_id and unit.last_reported.timestamp() >= b.last_attempt + RETRY_SECONDS):
            # A new complete readback still shows the old range. Release the failed
            # boost so the occupied home's return plan can request comfort once.
            await self.finish(sensor, now, "到家时临时升温未获确认 · 接续回家设定", interrupted=True, fault=True)
            return False
        elif b.phase == "starting" and b.attempts >= 2 and now - b.last_attempt >= RETRY_SECONDS:
            await self.finish(sensor, now, "低温加热未获确认 · 本次停止", interrupted=True, fault=True)
            return False
        # Only an acknowledged boost can carry a return plan.
        if b.phase != "starting":
            await sensor._overlap_schedule(now, unit, room, stamp, trend, b)
        if b.phase == "raising":
            if low != b.sent_to:
                await self._raise_step(sensor, now, unit)
                return True
            if not b.confirms_command(unit):
                await self.yield_to_owner(sensor, now)
                return False
            await self.confirm(sensor, now, unit)
        if b.phase == "restoring" and b.sent_to is not None:
            if low == b.sent_to:
                if not b.confirms_command(unit):
                    await self.yield_to_owner(sensor, now)
                    return False
                await self.confirm(sensor, now, unit)
                if self.run is None:
                    return False
            elif b.sent_to != b.restore_to:
                sensor._show("等待恒温器确认后交接回家预热")
                return True
        if b.phase == "active":
            obs = sensor._records.active["low_temp"]
            last_room = max(b.started, obs.last_room_at or b.started, stamp or 0)
            new_fixed_hold = observed and self.evidence.rearmed and "recovered_21_at" not in obs.conditions
            if new_fixed_hold:
                obs.conditions["recovered_21_at"] = stamp
            if observed:
                # The return plan may become due on the very same report as recovery.
                await self._review(sensor, now, unit, room, stamp, obs)
                if b.phase == "raising":
                    await self._raise_step(sensor, now, unit)
                    return True
            if observed and self.evidence.recovered:
                obs.conditions["room_goal_c"] = self.thresholds[1]
                obs.conditions["recovered_goal_at"] = stamp
                b.reason = "低温加热结束 · 已回温"
            elif now - last_room >= ROOM_LOST:
                b.reason = "卧室读数中断 · 结束临时加热"
            else:
                if new_fixed_hold:
                    await sensor._save()
                sensor._show("低温临时加热中", sensor._trip.due if sensor._trip else None)
                return True
            # A reserved, higher preheat must not bypass the raise guards as a restoration.
            if b.restore_to > b.target and b.restore_to > sensor._prefs.home:
                b.restore_to = max(b.target, sensor._prefs.home)
                sensor._preheat_raised = None
            if b.restore_to == b.target:
                lost = b.reason.startswith("卧室读数")
                await self.finish(sensor, now, b.reason, interrupted=lost, fault=lost)
                return False
            b.phase, b.restore_from, b.attempts, b.last_attempt = "restoring", b.target, 0, 0
        elif b.phase == "starting" and ((observed and self.evidence.recovered) or now - (stamp or b.started) >= ROOM_LOST):
            await self.finish(sensor, now, "低温加热未获确认 · 条件已结束", interrupted=True, fault=True)
            return False
        # A setback already sent before preheat became due may have just landed.
        # A subsequent increase above the normal home setting is still preheating.
        extra = (b.phase == "restoring" and b.restore_to > b.restore_from
                 and b.restore_to > sensor._prefs.home)
        if extra and not b.attempts and (not sensor._trip or actual_arrival):
            b.restore_to = sensor._prefs.home
            sensor._preheat_raised = None
            extra = False
        if b.phase == "starting":
            old, wanted = b.original, b.target
            message = "低温加热 · 等待恒温器确认"
            eligible = observed and self.evidence.cold
        else:
            old, wanted = b.restore_from, b.restore_to
            message = "低温加热 · 等待确认恢复设定"
            eligible = not extra or self._raise_target(sensor, unit, now, planned=True) == wanted
            if extra and not eligible and b.attempts and now - b.last_attempt >= FAULT_BLOCK_SECONDS:
                await self.finish(sensor, now, "临时设定恢复未获确认 · 本次停止", interrupted=True, fault=True)
                return False
        if b.attempts >= 2 and now - b.last_attempt >= RETRY_SECONDS:
            if b.phase == "restoring" and now - b.last_attempt >= FAULT_BLOCK_SECONDS:
                # Stop owning a setpoint the device never took back, and watch the room again.
                await self.finish(sensor, now, "临时设定恢复未获确认 · 本次停止", interrupted=True, fault=True)
                return False
            message = "临时设定恢复未获确认" if b.phase == "restoring" else "低温加热未获确认"
        sensor._show(message)
        if not eligible or b.attempts >= 2 or (b.attempts and now - b.last_attempt < RETRY_SECONDS):
            return True
        revision = sensor._setpoint_revision()
        previous_attempt = b.attempts, b.last_attempt, b.sent_to
        b.attempts += 1
        b.last_attempt = now
        if b.phase == "restoring":
            b.sent_to = wanted
        await sensor._save()
        # The store yields. A manual edit or loss of eligibility during that wait wins.
        unit = sensor._automatic_heat()
        if (not unit or revision is None or sensor._setpoint_revision() != revision or not complete_range(unit.attributes)
                or unit.attributes.get("target_temp_low") != old or
                unit.attributes.get("target_temp_high") != high or unit.attributes.get("fan_mode") != fan
                or (extra and self._raise_target(sensor, unit, sensor._now(), planned=True) != wanted)):
            b.attempts, b.last_attempt, b.sent_to = previous_attempt
            await sensor._save()
            return True
        if b.phase == "starting":
            current, reported = sensor._room_report()
            if not self.evidence.matches(current, reported, sensor._now()) or not self.evidence.cold:
                b.attempts, b.last_attempt, b.sent_to = previous_attempt
                await sensor._save()
                return True
        await sensor._write_range(wanted, high)
        return True
