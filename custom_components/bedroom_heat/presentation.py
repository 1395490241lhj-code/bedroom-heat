"""Project the original controller and Store values onto translatable HA states.

Only the display boundary consumes these tables. Timers, ownership, alert triggers
and older installations still use the original measurements and decision records.
"""
import re

HEATING_STATES = {
    "等待离家": "waiting_departure",
    "已暂停": "paused",
    "实际到家 · 恒温器已恢复 {temp}°C": "home_restored",
    "实际到家 · 等待新的恒温器回读": "home_waiting",
    "恒温器温度范围异常 · 保留原设定": "range_invalid",
    "到家恢复 {temp}°C 未获确认 · 本次停止": "home_unconfirmed",
    "实际到家 · 已请求 {temp}°C": "home_requested",
    "离家记录已过期": "trip_expired",
    "离家通知未执行 · 到家恢复 {temp}°C 尚未回读": "departure_waiting_home",
    "再次离家 · 上次行程结束": "trip_replaced",
    "再次离家 · 温控回读不足": "departure_incomplete",
    "离家通知未执行 · 请核对制热模式和温控范围": "departure_invalid",
    "已记录离家 · 等待温控回读": "departure_waiting",
    "离家通知未执行 · 温控回读超时": "departure_timeout",
    "离家通知未执行 · 温控上限低于 {temp}°C": "departure_limit",
    "离家保温未启动 · 控温状态已变化": "setback_cancelled",
    "离家保温已让出控制": "setback_yielded",
    "实际到家 · 恒温器维持 {temp}°C": "home_maintained",
    "离家保温未获确认 · 本次停止": "setback_unconfirmed",
    "已手动或提前回家": "early_return",
    "已让出控制": "yielded",
    "新风关闭未获确认 · 今晚不再控制新风": "ventilation_off_unconfirmed",
    "新风开回未获确认 · 继续重试，请查看新风开关": "ventilation_on_unconfirmed",
    "回家预热后改回 {temp}°C 未获确认 · 本次停止": "preheat_restore_failed",
    "夜间恢复原设定未获确认 · 本次停止": "night_restore_failed",
    "夜间调控未获确认 · 本次停止": "night_control_failed",
    "已到预计到家时间 · 低温加热接续": "cold_handoff",
    "离家保温 · 等待恒温器确认 {temp}°C": "away_pending",
    "低温加热 · 等待恒温器上线": "cold_offline",
    "等待恒温器上线": "thermostat_offline",
    "手动确认设定 · 已让出控制": "manual_setpoint",
    "等待恒温器回传温控范围": "range_pending",
    "本次预热结束 · 恒温器维持 {temp}°C": "preheat_finished",
    "预热中 · 已确认设定 {temp}°C": "preheating",
    "离家保温 · 等待指定到家时间": "away_no_eta",
    "超过预计到家时间 · 恒温器未确认": "eta_unconfirmed",
    "已过预计到家时间": "eta_passed",
    "离家保温 · 等待预热": "away_waiting",
    "卧室读数缺失 · 固定提前一小时": "room_missing",
    "等待恒温器确认": "thermostat_pending",
    "恒温器未确认 · 本次停止": "thermostat_unconfirmed",
    "手动暂停 · 保留当前设定": "cold_paused",
    "低温加热已让出控制": "cold_yielded",
    "低温加热 · 等待恒温器完整回读": "cold_range_pending",
    "到家时临时升温未获确认 · 接续回家设定": "cold_to_home",
    "低温加热未获确认 · 本次停止": "cold_stopped",
    "等待恒温器确认后交接回家预热": "preheat_handoff",
    "低温加热结束 · 已回温": "cold_recovered",
    "卧室读数中断 · 结束临时加热": "cold_sensor_lost",
    "低温临时加热中": "cold_heating",
    "低温升档 · 等待恒温器确认": "cold_raise_pending",
    "低温升档未获确认 · 本次停止": "cold_raise_stopped",
    "低温升档 · 等待新的恒温器回读": "cold_raise_waiting",
    "低温升档取消 · 保留已确认设定": "cold_raise_cancelled",
    "低温加热转交夜间调控": "cold_to_night",
    "实际到家 · 夜间调控接手": "home_to_night",
    "低温加热未获确认 · 条件已结束": "cold_no_longer_needed",
    "低温加热 · 等待恒温器确认": "cold_pending",
    "低温加热 · 等待确认恢复设定": "cold_restoring",
    "临时设定恢复未获确认 · 本次停止": "cold_restore_stopped",
    "临时设定恢复未获确认": "cold_restore_failed",
    "低温加热未获确认": "cold_failed"
}

LEARNING_MODES = {"standard": "标准", "observe": "仅观察", "adaptive": "自适应"}
LEARNING_STATES = {
    "idle": "等待预计到家时间",
    "unavailable": "本次不适用",
    "collecting": "收集升温样本",
    "unstable": "升温速度波动较大",
    "checking": "核对事前建议",
    "similar": "与标准方案接近",
    "protected": "保留标准启动时间",
    "ready": "建议已通过核对",
    "applied": "已采用调整",
}


def learning_attributes(mode, note):
    """Publish only the current estimate, without a profile key, times or raw history."""
    attrs = {"预热学习模式": LEARNING_MODES[mode]}
    if mode == "standard":
        return attrs
    if not note:
        return {**attrs, "预热学习状态": LEARNING_STATES["idle"]}
    attrs["预热学习状态"] = LEARNING_STATES.get(note.get("state"), LEARNING_STATES["unavailable"])
    for key, label in (("baseline", "标准提前_分钟"), ("proposed", "建议提前_分钟"),
                       ("adjustment", "学习修正_分钟"), ("samples", "有效升温样本"),
                       ("verified", "连续验证次数"), ("rate", "卧室升温速度_°C每小时")):
        if note.get(key) is not None:
            attrs[label] = note[key]
    return attrs


ATTRIBUTES = {
    "预热学习模式": "learning_mode",
    "预热学习状态": "learning_status",
    "标准提前_分钟": "standard_lead_minutes",
    "建议提前_分钟": "suggested_lead_minutes",
    "学习修正_分钟": "adaptive_adjustment_minutes",
    "有效升温样本": "heating_rate_samples",
    "连续验证次数": "verified_predictions",
    "卧室升温速度_°C每小时": "heating_rate_c_per_hour",
    "版本": "version",
    "恒温器设定方式": "thermostat_type",
    "温度步长_°C": "target_step_c",
    "状态更新时间": "updated_at",
    "已学习行程数": "learned_trips",
    "分档提前量修正_分钟": "lead_corrections",
    "夜间调控模式": "night_mode",
    "夜间调控时间": "night_at",
    "夜间调控恢复时间": "resume_at",
    "卧室目标下限_°C": "bedroom_target_low_c",
    "卧室目标上限_°C": "bedroom_target_high_c",
    "卧室目标依据": "bedroom_target_basis",
    "今晚最低气温_°C": "night_outside_low_c",
    "居住状态": "presence",
    "卧室低温启动线_°C": "cold_threshold_c",
    "卧室回温结束线_°C": "recovery_threshold_c",
    "最近实际到家时间": "last_arrival_at",
    "实际到家卧温_°C": "arrival_room_c",
    "温控范围回读": "range_status",
    "回温确认进度": "warming_progress",
    "低温启动进度": "cold_progress",
    "卧室实测_°C": "bedroom_c",
    "墙温比卧室高_°C": "wall_minus_bedroom_c",
    "墙温减制热设定_°C": "wall_minus_target_c",
    "客厅比卧室高_°C": "living_minus_bedroom_c",
    "临时加热恢复设定_°C": "restore_target_c",
    "低温加热重新待命条件": "rearm_condition",
    "低温加热最迟重新待命": "rearm_at",
    "低温加热未启动原因": "cold_skip",
    "预计到家": "expected_return",
    "预计提前_分钟": "lead_minutes",
    "天气修正_分钟": "weather_adjustment",
    "预计卧室温度_°C": "forecast_c",
    "预测签发": "forecast_issued",
    "预测到期": "forecast_due",
    "本次卧室目标_°C": "goal_c",
    "本次制热设定_°C": "heat_target_c",
    "最近半小时复评温升_°C": "cold_review_delta_c",
    "已预热_分钟": "elapsed_minutes",
    "首次达到21°C_分钟": "first_21_minutes",
    "首次达到23.5°C_分钟": "first_23_5_minutes",
    "首次达到本次目标_分钟": "first_goal_minutes",
    "卧室30分钟温升_°C": "bedroom_delta_c",
    "客厅30分钟温升_°C": "living_delta_c",
    "本次实测温升_°C": "change_c"
}

LAST_RUN = {
    "来源": "last_source",
    "结束": "last_ended_at",
    "结果": "last_result",
    "温控器确认时间": "last_ack_at",
    "起始卧温_°C": "last_start_room_c",
    "30分钟温升_°C": "last_delta_c",
    "卧室30分钟温升_°C": "last_bedroom_delta_c",
    "客厅30分钟温升_°C": "last_living_delta_c",
    "本次卧室目标_°C": "last_goal_c",
    "达标记录": "last_goal_status",
    "首次达到21°C_分钟": "last_first_21_minutes",
    "确认持续回温_分钟": "last_confirmed_minutes",
    "到家卧温_°C": "last_arrival_room_c",
    "首次达到23.5°C_分钟": "last_first_23_5_minutes",
    "首次达到本次目标_分钟": "last_first_goal_minutes"
}

VALUES = {
    "learning_mode": {name: code for code, name in LEARNING_MODES.items()},
    "learning_status": {name: code for code, name in LEARNING_STATES.items()},
    "thermostat_type": {"上下限": "range", "单设定": "single"},
    "bedroom_target_basis": {
        "平时": "usual",
        "冷夜": "cold_night"
    },
    "presence": {
        "有人在家": "home",
        "全家离家": "away",
        "未知": "undetermined"
    },
    "night_mode": {
        "自动调控": "automatic",
        "已让出": "hold",
        "仅记录": "record_only"
    },
    "cold_skip": {
        "恒温器墙温读数缺失": "missing_wall",
        "温控上限超出设备范围": "outside_range",
        "制热设定已达临时加热上限": "at_limit"
    },
    "last_source": {
        "低温临时加热": "cold",
        "回家预热": "scheduled"
    },
    "last_goal_status": {
        "已回温并保持10分钟": "held",
        "已达标": "reached",
        "读数不足": "missing",
        "未达标": "not_reached",
        "中断": "interrupted"
    },
    "range_status": {
        "等待恒温器回传温控范围": "pending"
    },
    "rearm_condition": {
        "卧温至少 21°C 持续 10 分钟": "warm"
    },
    "night_why": {
        "仅记录": "record_only",
        "已让出": "hold",
        "指令未获确认 · 今晚停止": "unconfirmed",
        "控制已暂停": "paused",
        "全家离家": "away",
        "离家或到家流程进行中": "trip",
        "低温加热进行中": "cold",
        "上一条指令待确认": "pending",
        "恒温器状态变化中": "transition",
        "夜间时段或优先房间已变化": "phase_changed",
        "恒温器设定已变化": "thermostat_changed",
        "收热条件已变化": "stop_changed",
        "无需改动": "unchanged"
    },
    "night_reason": {
        "本地规则": "local",
        "本地规则：卧室低于目标或仍在降温": "cooling",
        "本地规则：卧室略高于目标": "above",
        "本地规则：卧室高于目标": "warm",
        "客厅持续偏热，卧室已达标，暂时收热": "living_hot",
        "收热条件已变化": "stop_changed",
        "客厅已达阻升线，取消上调": "living_veto",
        "卧室已到 {temp}°C · 取消上调": "room_veto",
        "卧室已到 {temp}°C · 停止加热等降温": "room_warm",
        "卧室低于 {temp}°C · 设定提到能启动加热的温度": "room_cold",
        "卧室低于 {temp}°C · 设定已到上限，墙温降下来才会加热": "heating_limit",
        "卧室低于 {temp}°C · 墙温或客厅已偏高，不再上调": "raise_blocked"
    },
    "night_error": {
        "无可用回答": "no_reply",
        "回答超出本地限制": "limits"
    }
}

HEATING_OPTIONS = [*HEATING_STATES.values(), "other"]
HUMIDITY_OPTIONS = [
    "off", "offline", "no_owner", "device_off_auto", "device_wait", "hold",
    "waiting_echo", "retry", "gave_up", "steady", "spacing", "lower",
    "restore", "record_only", "refill", "switch_auto", "restore_mode", "manual_override", "mode_failed",
    "boost_watch", "boost_up", "boost_active", "boost_down", "boost_end", "boost_blocked",
]

LIMITED = "本地限制未采纳设定 · "  # night.guard() puts this before the reason of a proposal it changed.
_TEMPERATURE = re.compile(r"(?P<degrees>-?[0-9]{1,3}(?:[.][0-9]+)?)°C")


def _temperature(text):
    """Separate a numerical detail without parsing the rest of an external explanation."""
    if match := _TEMPERATURE.search(text):
        return _TEMPERATURE.sub("{temp}°C", text, count=1), float(match["degrees"])
    return text, None


def heating_state(message):
    """Keep the actual temperature and previous fan available for manual recovery."""
    base, _, previous = message.partition(" · 调控前为 ")
    template, value = _temperature(base)
    code = HEATING_STATES.get(template)
    if not code:
        return "other", {"detail": message}
    details = {}
    if value is not None:
        details["setpoint_c"] = value
    if previous:
        _, original = _temperature(previous)
        fan = previous.partition("°C ")[2]
        if original is not None:
            details["original_setpoint_c"] = original
        if fan and fan != "None":
            details["original_fan"] = fan
    return code, details


def alert_message(message, translations):
    """Render a system-wide notification, retaining the original if labels are missing."""
    prefix = "component.bedroom_heat.entity.sensor.heating_status."
    code, details = heating_state(message)
    label = translations.get(prefix + "state." + code)
    if not label or code == "other":
        return message
    lines = [label]
    for key, value in details.items():
        field = prefix + "state_attributes." + key
        if not (name := translations.get(field + ".name")):
            return message
        if isinstance(value, float):
            value = f"{value:g}"
        else:
            value = translations.get(field + ".state." + value, value)
        lines.append(f"{name} {value}")
    return " · ".join(lines)


def night_reason(row, reason):
    """Split a decision's reason into a local rule's code or a provider's own words."""
    # A provider can use the same words as a local rule. Only interpret a
    # replacement reason when the controller actually changed that text.
    if row.get("source") == "ai" and (not row.get("raw") or row["raw"].get("reason") == reason):
        return {"text": reason, "limited": False}
    limited = reason.startswith(LIMITED)
    reason = reason.removeprefix(LIMITED)
    if limited and row.get("source") == "ai":
        return {"text": reason, "limited": True}
    template, threshold = _temperature(reason)
    if not (code := VALUES["night_reason"].get(template)):
        return {"text": reason, "limited": limited}
    return {"code": code, "limited": limited, **({} if threshold is None else {"c": threshold})}


def _night(row, out):
    proposal = row.get("proposal")
    if not proposal:
        out["night_action"] = "unavailable_advice"
        error = row.get("error") or "无可用回答"
        out["night_error"] = VALUES["night_error"].get(error, error)
        return
    if row.get("differs"):
        out["night_action"] = "applied" if row.get("applied") else "suggested"
        out["night_setpoint_c"] = proposal["setpoint"]
        if proposal["fan"] is not None:
            out["night_fan"] = proposal["fan"]
        if "erv" in proposal:
            out["night_erv"] = proposal["erv"]
        if not row.get("applied"):
            why = row.get("why") or "仅记录"
            out["night_why"] = VALUES["night_why"].get(why, why)
    else:
        out["night_action"] = "unchanged"
    reason = night_reason(row, proposal["reason"])
    if reason["limited"]:
        out["night_limited"] = True
    if "code" in reason:
        out["night_reason"] = reason["code"]
        if "c" in reason:
            out["night_threshold_c"] = reason["c"]
    else:
        out["advice"] = reason["text"]


def heating_attributes(attributes, decision=None):
    """Build a flat set of stable attribute names. Leave the legacy state untouched."""
    out = {}
    for name, value in attributes.items():
        if name == "最近一次加热结果":
            for label, result in value.items():
                if label not in LAST_RUN:
                    continue
                key = LAST_RUN[label]
                if key == "last_result":
                    out[key], details = heating_state(result)
                    out.update({"last_" + k: v for k, v in details.items()})
                else:
                    out[key] = VALUES[key].get(result, result) if key in VALUES else result
        elif name.startswith("距") and name.endswith("°C_°C"):
            out["remaining_c"] = value
        elif name == "夜间调控" and decision is not None:
            _night(decision, out)
        elif name in ATTRIBUTES:
            key = ATTRIBUTES[name]
            if key in VALUES:
                value = VALUES[key].get(value, value)
            elif key in ("cold_progress", "warming_progress"):
                value = value.removesuffix(" 分钟")
            out[key] = value
    return out
