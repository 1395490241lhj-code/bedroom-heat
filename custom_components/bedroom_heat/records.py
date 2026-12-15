"""Durable run measurements and compact attributes for the existing status sensor."""

from .cold_policy import WARM
from .observations import HeatingObservation, MAX_AGE, recovery_error_minutes, recovery_forecast
from .policy import AWAY, TARGET, complete_range

MAX_COMPLETED = 200  # per source, so cold runs never displace scheduled recoveries


def _goal_status(run):
    if run["source"] == "scheduled":
        return run["threshold_status"]
    if run.get("recovered_goal_at") is not None:
        return "held"
    legacy_goal = run.get("room_goal_c", WARM) == WARM
    if legacy_goal and "recovered_goal_at" not in run and run.get("recovered_21_at") is not None:
        return "held"
    # This was the only success exit in 1.1. It did not store the hold timestamp.
    if (legacy_goal and run["reason"] == "低温加热结束 · 已回温" and run["readback_at"] is not None
            and not run["interrupted"]):
        return "held"
    if run["interrupted"]:
        return "interrupted"
    if run.get("coverage_gap") or run.get("end_room") is None:
        return "missing"
    return "not_reached"


def _minutes(seconds):
    return None if seconds is None else round(seconds / 60, 1)


class RunRecords:
    def __init__(self, data):
        self.active = {key: HeatingObservation.from_dict(row)
                       for key, row in data.get("observations", {}).items()}
        self.completed = data.get("completed", [])
        self._reported = False

    def store_fields(self):
        return {"observations": {k: v.to_dict() for k, v in self.active.items()},
                "completed": self.completed}

    def start(self, source, now, target, room, room_at, conditions, *, eta=None, band=None, lead=None):
        obs = HeatingObservation.start(
            source=source, instance_id=f"{source}/{now:.6f}", started_at=now, target=target,
            room=room, room_at=room_at, conditions=conditions, eta=eta, band=band, lead=lead)
        if source == "scheduled":
            obs.conditions["recovery_forecast"] = recovery_forecast(
                self.completed, instance_id=obs.instance_id, band=band, requested_at=now,
                home=obs.conditions.get("home_c", TARGET), away=obs.conditions.get("away_c", AWAY))
        self.active[source] = obs

    def report(self, value, reported_at, now, *, living=False):
        """Capture each ordered event, including reports between controller ticks."""
        for obs in self.active.values():
            observe = obs.observe_living if living else obs.observe
            if observe(value, reported_at, now=now):
                self._reported = True

    def readback(self, now, unit, reported_at, room, room_at, *, living=None, living_at=None):
        if (not unit or unit.state != "heat" or not complete_range(unit.attributes)
                or unit.context.user_id):
            return False
        changed = False
        for obs in self.active.values():
            if (not obs.conditions.get("legacy")
                    and obs.readback(unit.attributes["target_temp_low"], reported_at, now=now, room=room, room_at=room_at,
                                     living=living, living_at=living_at)):
                changed = True
        return changed

    def sample(self, now, unit, room, room_at, *, living=None, living_at=None):
        changed = self._reported
        self._reported = False
        if unit and self.readback(now, unit, unit.last_reported.timestamp(), room, room_at,
                                  living=living, living_at=living_at):
            changed = True
        for obs in self.active.values():
            if obs.observe(room, room_at, now=now):
                changed = True
            if obs.observe_living(living, living_at, now=now):
                changed = True
        return changed

    def finish(self, source, now, reason, *, interrupted=True, at_eta=False, eta=None,
               room=None, room_at=None, unconfirmed=False):
        obs = self.active.pop(source, None)
        if obs is None:
            return
        summary = obs.finish(now=now, reason=reason, interrupted=interrupted,
                             scheduled_evaluation=at_eta)
        summary["room_goal_status"] = _goal_status(summary)
        if (at_eta and eta is not None and 0 <= now - eta < MAX_AGE
                and room is not None and room_at is not None and 0 <= now - room_at <= MAX_AGE):
            if eta == obs.eta:
                summary["scheduled_room"] = room
            else:
                summary["revised_eta_room"] = room
        if eta is not None:
            summary["effective_eta_ts"] = eta
        if source == "scheduled":
            flags = ("legacy", "mixed", "ai_start", "rescheduled", "controls_changed", "control_gap", "handoff")
            summary["recovery_clean"] = ((not interrupted or unconfirmed)
                                         and obs.conditions.get("original_target") == obs.conditions.get("away_c", AWAY)
                                         and not any(obs.conditions.get(key) for key in flags))
            summary["recovery_abs_error_minutes"] = recovery_error_minutes(
                obs.conditions.get("recovery_forecast", {}), summary)
        self.completed.append(summary)
        same = [run for run in self.completed if run.get("source") == summary["source"]]
        if len(same) > MAX_COMPLETED:
            self.completed.remove(same[0])

    def attributes(self, now, room, room_at):
        attrs = {}
        if self.completed:
            last = self.completed[-1]
            cold = last["source"] == "low_temp"
            results = {"来源": "低温临时加热" if cold else "回家预热",
                       "结束": last["ended_at"], "结果": last["reason"],
                       "温控器确认时间": last["readback_at"], "起始卧温_°C": last["start_room"],
                       "30分钟温升_°C": last["delta_30m"],
                       "卧室30分钟温升_°C": last["delta_30m"],
                       "客厅30分钟温升_°C": last.get("living_delta_30m"),
                       "本次卧室目标_°C": last.get("room_goal_c", WARM if cold else 23.5),
                       "达标记录": {"held": "已回温并保持10分钟", "reached": "已达标", "missing": "读数不足",
                                "not_reached": "未达标", "interrupted": "中断"}[_goal_status(last)]}
            if cold:
                results["首次达到21°C_分钟"] = _minutes(last.get("time_to_21_s"))
                results["确认持续回温_分钟"] = _minutes(last.get("time_to_confirmed_recovery_s"))
            else:
                results["到家卧温_°C"] = last.get("revised_eta_room", last["scheduled_room"])
                results["首次达到23.5°C_分钟"] = _minutes(last["time_to_23_5_s"])
                if last.get("room_goal_c", 23.5) != 23.5:
                    results["首次达到本次目标_分钟"] = _minutes(last.get("time_to_goal_s"))
            attrs["最近一次加热结果"] = results
        obs = self.active.get("low_temp") or self.active.get("scheduled")
        if obs is not None:
            cold = obs.source == "low_temp"
            goal = obs.room_goal_c
            attrs["本次卧室目标_°C"] = goal
            attrs["本次制热设定_°C"] = obs.conditions.get("confirmed_target", obs.target)
            if cold and "review_delta" in obs.conditions:
                attrs["最近半小时复评温升_°C"] = obs.conditions["review_delta"]
            if obs.readback_at is not None:
                attrs["已预热_分钟"] = _minutes(max(0, now - obs.readback_at))
                first = obs.first_21_at if cold else obs.first_23_5_at
                key = "首次达到21°C_分钟" if cold else "首次达到23.5°C_分钟"
                attrs[key] = _minutes(None if first is None else first - obs.readback_at)
                if not cold and goal != 23.5:
                    attrs["首次达到本次目标_分钟"] = _minutes(None if obs.goal_at is None else obs.goal_at - obs.readback_at)
                attrs["卧室30分钟温升_°C"] = obs.delta_30m
                attrs["客厅30分钟温升_°C"] = obs.living_delta_30m
                if room is not None and room_at is not None and 0 <= now - room_at <= MAX_AGE:
                    attrs[f"距{goal:g}°C_°C"] = round(goal - room, 2)
                    if obs.start_room is not None:
                        attrs["本次实测温升_°C"] = round(room - obs.start_room, 2)
        return attrs
