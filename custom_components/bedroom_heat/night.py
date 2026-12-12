"""Night and wake-up decisions: proposal limits, the local fallback and the decision log.

Pure logic. The sensor module does the thermostat I/O and never sends a value this module did not pass.
Temperatures are degrees Celsius. Times are epoch seconds unless a name says local.
"""
from datetime import datetime, timedelta
from math import ceil, floor, isfinite

ACTUATE = True  # False records the proposals only and writes nothing to the thermostat.
NIGHT_START_HOUR = 17  # From the late afternoon: the bedroom falls behind as soon as heating pauses.
ERV_START_HOUR = 20  # The fresh-air unit is left alone through cooking and dinner.
WAKE_HOUR = 8
ROOM_GOAL = 22.0  # Lower edge of the bedroom band for night control.
ROOM_HIGH = 23.0  # From here up heating is stopped until the bedroom has cooled.
DEADBAND = 1.0  # The thermostat starts heating about this far below its setpoint and stops at the setpoint.
ERV_BELOW = 21.5  # The fresh-air unit may only be switched off while the bedroom is colder than this.
LOW_MIN, LOW_MAX = 22.5, 25.5
STEP = 0.5  # The usual move per decision. Reaching heat_level or rest_level may take more.
WALL_LIMIT = 26.0  # Above this wall reading the setpoint is not raised.
LIVING_LIMIT = 25.2  # The wall thermostat stops at its setpoint, so the main floor is the real overheat check.
# Until 22:00 people sit in the living room and it comes first.
LIVING_UNTIL = (22, 0)
LIVING_HOLD = 25.0  # Until then the setpoint is not raised while the main floor is at or above this.
LIVING_MARGIN = 0.3  # Advisory only. Avoid anticipating a start close to a rising living-room limit.
LIVING_HOT_SECONDS = 10 * 60
EVENING_COLD = 21.0  # Until then the bedroom is only forced to heat below this. Above it the model judges.
FALLING = 0.15  # Bedroom fall over about an hour that counts as cooling. Half-hour steps flicker.
BAND = 0.2  # Hysteresis for the local fan rule.
FANS = ("auto", "low", "medium")  # Weakest first. High is excluded.
RETRY_SECONDS = 120
ATTEMPTS = 2
INTERVAL = 30 * 60
TIMEOUT = 20
MAX_DECISIONS = 600  # About twenty nights.
HISTORY = 4
FRESH = 10 * 60
HANDS_OFF = 30 * 60  # After a manual change night control waits this long, then takes over again.
ERV_OFF_MAX = 90 * 60  # Longest the fresh-air unit stays off in one stretch.
ERV_AIR = 30 * 60  # It then runs at least this long before it may be turned off again.


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def heat_level(wall):
    """Lowest setpoint at which the thermostat heats at this wall reading."""
    return ceil((wall + DEADBAND) * 2) / 2


def rest_level(wall):
    """Highest setpoint in the night range at which heating has stopped at this wall reading."""
    return max(LOW_MIN, floor(wall * 2) / 2)


def living_limit(evening):
    return LIVING_HOLD if evening else LIVING_LIMIT


class LivingHeat:
    """Evidence from independent living-room reports. No hold is restored after a restart."""

    def __init__(self):
        self.since = self.last = self.limit = None
        self.served = False

    def observe(self, value, stamp, now, evening):
        limit = living_limit(evening)
        if (not _number(value) or not _number(stamp) or not _number(now)
                or not 0 <= now - stamp <= FRESH or value < limit
                or (self.last is not None and stamp < self.last)):
            self.since = self.last = self.limit = None
            self.served = False
            return
        if self.last is None or stamp - self.last > FRESH or self.limit != limit:
            self.since, self.limit, self.served = stamp, limit, False
        self.last = stamp

    def target(self, now, *, evening, room, living, wall, low, high, retry=False):
        """One stop per hot spell, only while the bedroom has reached its comfort band."""
        if ((self.served and not retry) or self.last is None or self.limit != living_limit(evening)
                or not all(_number(v) for v in (now, room, living, wall, low, high))
                or not 0 <= now - self.last <= FRESH or self.last - self.since < LIVING_HOT_SECONDS
                or living < self.limit or not ROOM_GOAL <= room < ROOM_HIGH
                or low % STEP or not LOW_MIN <= wall < low <= min(LOW_MAX, high)):
            return None
        return rest_level(wall)


def in_window(local):
    """True from 17:00 until the 08:00 wake-up, in local time."""
    return local.hour >= NIGHT_START_HOUR or local.hour < WAKE_HOUR


def window_start(local):
    """The latest 17:00 at or before this local time. Its timestamp names one night."""
    start = local.replace(hour=NIGHT_START_HOUR, minute=0, second=0, microsecond=0)
    return start if local >= start else start - timedelta(days=1)


def living_first(local):
    """True from 17:00 until 22:00: the main floor comes first, the bedroom after that."""
    return local.hour >= NIGHT_START_HOUR and (local.hour, local.minute) < LIVING_UNTIL


def minutes_to_wake(local):
    return ((WAKE_HOUR - local.hour) % 24) * 60 - local.minute


def allowed_fans(unit_fans):
    """Fan modes the model may choose: the allowed set that this thermostat also offers."""
    offered = unit_fans if isinstance(unit_fans, (list, tuple)) else FANS
    return [fan for fan in FANS if fan in offered]


def forecast_low(forecast, now, until):
    """Lowest hourly forecast temperature from now until the wake-up, or None if none applies."""
    lows = []
    for hour in forecast if isinstance(forecast, list) else []:
        try:
            stamp = datetime.fromisoformat(hour["datetime"])
            value = hour["temperature"]
        except (KeyError, TypeError, ValueError):
            continue
        if stamp.tzinfo and _number(value) and now - 3600 < stamp.timestamp() <= until:
            lows.append(value)
    return min(lows) if lows else None


def structure(fans, erv=False):
    """ai_task structured-output fields. Returning the current values means no change.

    erv adds the fresh-air field. It is asked for only while night control may switch that unit.
    """
    fields = {
        "setpoint": {"required": True, "selector": {"number": {"min": LOW_MIN, "max": LOW_MAX, "step": 0.5}}},
        "fan": {"required": True, "selector": {"select": {"options": list(fans)}}},
        "reason": {"required": True, "selector": {"text": {}}},
    }
    if erv:
        fields["erv"] = {"required": True, "selector": {"select": {"options": ["on", "off"]}}}
    return fields


def validate(data, high, fans, erv=False):
    """Return {setpoint, fan, reason[, erv]} if the answer is inside every local limit, else None."""
    if not isinstance(data, dict) or set(data) != {"setpoint", "fan", "reason"} | ({"erv"} if erv else set()):
        return None
    if erv and data["erv"] not in ("on", "off"):
        return None
    setpoint, fan, reason = data["setpoint"], data["fan"], data["reason"]
    if not _number(setpoint) or not LOW_MIN <= setpoint <= LOW_MAX or setpoint * 2 != int(setpoint * 2):
        return None
    if _number(high) and setpoint > high:
        return None
    if fan not in fans or not isinstance(reason, str) or not reason.strip():
        return None
    answer = {"setpoint": float(setpoint), "fan": fan, "reason": reason.strip()[:200]}
    return answer | {"erv": data["erv"]} if erv else answer


def erv_guard(asked, *, state, record, room, now):
    """The fresh-air state for the next half hour: "on" or "off".

    state is what the unit reports. record is None until night control has turned it off this
    night, then {"want", "since"}: the state it last chose and when. Night control turns the
    unit off only while the bedroom is below the goal, for at most ERV_OFF_MAX in one stretch,
    and only turns back on what it turned off itself.
    """
    if record is None:
        return "off" if asked == "off" and state == "on" and room < ERV_BELOW else state
    held = now - record["since"]
    if record["want"] == "off":
        stay = asked == "off" and held < ERV_OFF_MAX - 60 and room < ERV_BELOW + BAND
    else:
        stay = not (asked == "off" and held >= ERV_AIR - 60 and room < ERV_BELOW)
    return record["want"] if stay else "on" if record["want"] == "off" else "off"


def guard(proposal, *, low, high, fan, wall, fans, living=None, room=None, evening=False):
    """Clamp a validated proposal to what may be written now. Unchanged values mean no write.

    low, high and fan are the thermostat's current values; room is the bedroom reading; evening
    is living_first(). Cases:
    - room at ROOM_HIGH or above: heating stops. The setpoint goes to rest_level.
    - room below ROOM_GOAL (EVENING_COLD in the evening): the setpoint goes at least to heat_level.
      Not in the evening while the main floor is at LIVING_HOLD: then the proposal stands.
    - otherwise the proposal: up within STEP of low or to heat_level; down within STEP of low or
      straight to rest_level. The setpoint from before the night is only what 08:00 puts back.
    A raise is dropped when the wall or the main floor is already too warm: the main floor at
    LIVING_HOLD in the evening, at LIVING_LIMIT after it. Lowering is never blocked by that.
    """
    setpoint, wanted, reason = proposal["setpoint"], proposal["fan"], proposal["reason"]
    known = _number(wall)
    if not LOW_MIN <= low <= LOW_MAX or low * 2 != int(low * 2):
        setpoint = low  # A setpoint outside the night range was chosen by the owner. Leave it.
    elif _number(room) and room >= ROOM_HIGH:
        setpoint = min(low, rest_level(wall) if known else max(LOW_MIN, low - STEP))
        reason = f"卧室已到 {ROOM_HIGH:g}°C · 停止加热等降温"
    else:
        cap = int(min(LOW_MAX, high) * 2) / 2
        top = min(max(low + STEP, heat_level(wall) if known else low), cap)
        bottom = min(low - STEP, rest_level(wall)) if known else low - STEP  # Stopping the heat may take one move.
        setpoint = min(max(setpoint, bottom), max(top, low))
        line = EVENING_COLD if evening else ROOM_GOAL
        warm = _number(living) and living >= living_limit(evening)
        # In the evening a warm main floor leaves the choice to the model: it may also go down.
        lifted = (_number(room) and room < line and known and setpoint < min(heat_level(wall), top)
                  and not (evening and warm))
        if lifted:
            setpoint = min(heat_level(wall), top)
            reason = (f"卧室低于 {line:g}°C · 设定提到能启动加热的温度" if setpoint >= heat_level(wall) else
                      f"卧室低于 {line:g}°C · 设定已到上限，墙温降下来才会加热")
        if setpoint > low and (not (known and wall <= WALL_LIMIT) or warm):
            setpoint = low
            if lifted:
                reason = f"卧室低于 {line:g}°C · 墙温或客厅已偏高，不再上调"
    if fan not in FANS or wanted not in FANS or wanted not in fans:
        wanted = fan  # A fan mode outside the allowed set could not be restored. Leave it.
    if reason == proposal["reason"] and setpoint != proposal["setpoint"]:
        reason = ("本地限制未采纳设定 · " + reason)[:200]
    return {"setpoint": float(setpoint), "fan": wanted, "reason": reason}


def writable(field, value, *, high, floor, restore):
    """Last check where the thermostat is written, also for a session loaded from the store.

    high is the thermostat's current upper bound and floor the setpoint from before the night.
    A restore may only write that setpoint; a decision stays inside the night range.
    """
    if field == "fan":
        return value in FANS  # "high" is not in FANS.
    if not (_number(value) and LOW_MIN <= value <= min(LOW_MAX, high) and value * 2 == int(value * 2)):
        return False
    return value == floor if restore else True


def fallback(inputs, drop, fans):
    """Local rule when no model answer is usable: choose the fan, and heat a cold bedroom.

    drop is how far the bedroom fell over about the last hour, or None when unknown. A colder
    bedroom gets more fan. Each step back down needs BAND of margin, so a reading that sits on
    a line does not switch the fan every half hour. Below ROOM_GOAL the setpoint that heats is
    asked for, at any hour; otherwise the setpoint is returned unchanged. guard() stops heating
    at ROOM_HIGH and drops a raise on a warm main floor.
    """
    room, current = inputs["bedroom_c"], inputs["fan"]
    level = FANS.index(current) if current in FANS else len(FANS) - 1
    if room < ROOM_GOAL or (room < ROOM_HIGH and drop is not None and drop >= FALLING):
        level, why = 2, "卧室低于目标或仍在降温"
    else:
        if level == 2 and room >= ROOM_GOAL + BAND:
            level = 1
        if level == 1 and room >= ROOM_GOAL + 0.5 + BAND:
            level = 0
        elif level == 0 and room < ROOM_GOAL + 0.5:
            level = 1
        why = "卧室略高于目标" if level else "卧室高于目标"
    usable = [name for name in FANS[:level + 1] if name in fans]
    setpoint, wall, bound = inputs["heat_setpoint_c"], inputs.get("wall_c"), inputs.get("upper_bound_c")
    if room < ROOM_GOAL and _number(wall) and LOW_MIN <= setpoint <= LOW_MAX:
        cap = int(min(LOW_MAX, bound if _number(bound) else LOW_MAX) * 2) / 2
        setpoint = max(setpoint, min(heat_level(wall), cap))
    return {"setpoint": float(setpoint), "fan": usable[-1] if usable else current,
            "reason": "本地规则：" + why}


def _previous_rooms(history):
    """Use the most recent regular observation only. Never skip a gap or a missing sensor."""
    if history:
        last = history[-1]
        age, living, room = (last.get(k) for k in ("minutes_ago", "living_c", "bedroom_c"))
        if (all(_number(v) for v in (age, living, room))
                and INTERVAL - FRESH <= age * 60 <= INTERVAL + FRESH):
            return living, room
    return None


def living_rising(inputs, history):
    """Is the living room already approaching its evening limit while the bedroom is in band?"""
    previous = _previous_rooms(history)
    living, room = inputs.get("living_c"), inputs.get("bedroom_c")
    return bool(previous and inputs.get("priority") == "living_room"
                and _number(room) and ROOM_GOAL <= room < ROOM_HIGH
                and _number(living) and LIVING_HOLD - LIVING_MARGIN <= living < LIVING_HOLD
                and round(living - previous[0], 2) >= LIVING_MARGIN)


def early_heat_option(inputs, history):
    """A reachable start for the model to consider while the bedroom is still in band."""
    room, wall, living = (inputs.get(key) for key in ("bedroom_c", "wall_c", "living_c"))
    low, high = inputs.get("heat_setpoint_c"), inputs.get("upper_bound_c")
    limit = {"living_room": LIVING_HOLD, "bedroom": LIVING_LIMIT}.get(inputs.get("priority"))
    if (len(history) < 2 or living_rising(inputs, history)
            or not all(_number(v) for v in (room, wall, living, low, high))
            or not ROOM_GOAL <= room < (ROOM_GOAL + ROOM_HIGH) / 2 or limit is None or living >= limit):
        return None
    target = heat_level(wall)
    if low % STEP or not LOW_MIN <= low < target <= min(LOW_MAX, high):
        return None
    older, recent = history[-2:]
    first, last = older.get("bedroom_c"), recent.get("bedroom_c")
    if not (_number(first) and _number(last) and first > last > room and round(first - room, 2) >= FALLING):
        return None
    # A quick stop, duplicate reading, or reporting gap is not two regular decisions.
    gaps = (older["minutes_ago"] - recent["minutes_ago"], recent["minutes_ago"])
    if not all(INTERVAL - FRESH <= gap * 60 <= INTERVAL + FRESH for gap in gaps):
        return None
    outside, previous = inputs.get("outside_c"), recent.get("outside_c")
    forecast = inputs.get("outside_low_until_wake_c")
    falling_outside = _number(outside) and _number(previous) and outside < min(room, previous)
    cool_forecast = _number(forecast) and forecast < room and (not _number(outside) or forecast <= outside)
    return target if falling_outside or cool_forecast else None


def prompt(inputs, history, erv=False):
    """Numbers only: no address, people, device list or account data."""
    wall, bound = inputs.get("wall_c"), inputs.get("upper_bound_c")
    cap = int(min(LOW_MAX, bound if _number(bound) else LOW_MAX) * 2) / 2
    if not _number(wall):
        level = ""
    elif heat_level(wall) <= cap:
        level = f" (now {heat_level(wall)} C)"
    else:
        level = (f" (now {heat_level(wall)} C, above the {cap} C you may set: heating cannot be started "
                 "until wall_c falls)")
    lines = [
        "You control a home heating thermostat from late afternoon until wake-up. Answer with the heat "
        "setpoint and fan mode for the next 30 minutes, and a reason in Simplified Chinese of at most "
        "40 characters.",
        "The thermostat controls heating using its own wall reading. "
        "The bedroom may warm and cool at a different rate. "
        f"The goal is a bedroom between {ROOM_GOAL} and {ROOM_HIGH} C, ideally around "
        f"{(ROOM_GOAL + ROOM_HIGH) / 2:g} C, without overheating the main floor.",
        f"Two phases, named by priority below. living_room (until {LIVING_UNTIL[0]}:{LIVING_UNTIL[1]:02d}): "
        f"people sit in the living room, so living_c should stay below {LIVING_HOLD:g} C; the bedroom is "
        f"empty and only has to be inside its band by {LIVING_UNTIL[0]}:{LIVING_UNTIL[1]:02d}, so heat it "
        "in cycles while the living room has room to spare. When living_c is at or above "
        f"{LIVING_HOLD:g} C the setpoint cannot be raised. If the bedroom is below its band, decide whether to "
        "hold it or step it down from the bedroom trend, the wall, the weather and the time left. bedroom (after "
        "that until wake-up): people sleep, the bedroom band comes first and a warmer living room is "
        "acceptable. In either phase a separate local rule can end a heating cycle when the bedroom is "
        "in band and the living room has remained at its phase limit or higher for ten minutes.",
        "Judge the setpoint from all the readings together, every half hour: bedroom_c and how it moved "
        "over the earlier rows, wall_c and living_c, the present gap between wall and bedroom, outside_c "
        "and the forecast low, and the time left. Compare outside_c and living_c across recent rows, "
        "using minutes_ago for their timing. The highest setpoint is not a place to stay: a mild "
        "outside temperature, a bedroom that is steady inside its band or a warm main floor are reasons "
        "to step down or stop a cycle; a cold night, a bedroom below its band or one that is falling "
        "are reasons to heat. Say in the reason which readings decided it.",
        f"How the thermostat heats: it starts only when wall_c is about {DEADBAND:g} C below the setpoint "
        "and then runs until wall_c reaches the setpoint. A setpoint less than that above wall_c starts "
        "nothing, and the bedroom only gets warm air while heating runs: between cycles it cools "
        "steadily. So to heat now the setpoint must be at least wall_c plus "
        f"{DEADBAND:g} C, rounded up to 0.5"
        + level + "; to stop heating it must be at or below wall_c. Allow for thermal lag.",
        "The gap between wall_c and bedroom_c varies. Use the recent measurements to estimate it.",
        "Levers: the setpoint is the main lever. At low or medium the fan keeps blowing between heating "
        "cycles, while at auto it stops with the heat. Auto is fine while the bedroom holds. Change "
        "one thing at a time and judge a fan change from the subsequent bedroom readings. "
        "A steady bedroom within its band, a cold forecast alone "
        "or a single dip is insufficient reason to raise the setpoint early.",
        f"Local rules applied after your answer: when the bedroom is at or above {ROOM_HIGH} C the "
        "setpoint is lowered to wall_c so that heating stops until the bedroom has cooled. In the "
        f"living_room phase the setpoint is not raised while living_c is at or above {LIVING_HOLD:g} C, "
        f"and the bedroom is only forced to heat below {EVENING_COLD:g} C. In the bedroom phase the setpoint is raised to "
        f"the heating value above whenever the bedroom is below {ROOM_GOAL} C, unless living_c is at or "
        f"above {LIVING_LIMIT} C. The setpoint is never raised when wall_c is above {WALL_LIMIT} C.",
        f"Limits: setpoint {LOW_MIN}-{LOW_MAX} C in 0.5 steps, never above the upper bound given below. "
        "You may move 0.5 C from the current setpoint, go straight up to the heating value above, or "
        "go straight down to wall_c rounded down to 0.5, which stops the heat. "
        "Fan options are listed in the answer schema; high is not allowed. Returning the current "
        "setpoint and fan means no change.",
        *([
            "Fresh air: erv is the energy-recovery ventilator. It brings in outdoor air through a heat "
            "exchanger, so it costs some heat and it keeps the air from getting stale. Its effect on the "
            "bedroom temperature is not measured here. You may answer erv=off only while the bedroom is "
            f"below {ERV_BELOW} C; locally it is turned back on after 90 minutes off and then runs at "
            "least 30 minutes, and it is restored at wake-up. Prefer changing one lever at a time so the "
            "earlier rows show what helped. Answer erv=on when in doubt.",
        ] if erv else []),
        "outside_low_until_wake_c, when present, is the coldest hourly forecast before wake-up: a colder "
        "night ahead loses more heat, so the bedroom may need earlier support.",
        "Your answer is applied to the thermostat after local limit checks. Earlier rows show the "
        "settings in force then and the bedroom reading." if ACTUATE else
        "This is record-only: your answer is logged, not applied. Earlier rows show what the owner actually set.",
        "Now: " + ", ".join(f"{key}={value}" for key, value in inputs.items()),
    ]
    for row in history:
        lines.append("Earlier: " + ", ".join(f"{key}={value}" for key, value in row.items()))
    if living_rising(inputs, history):
        lines.append("The living room is rising toward its limit and the bedroom is in band. "
                     "Avoid starting another heating cycle early. Allow for residual warmth.")
    option = early_heat_option(inputs, history)
    if option is not None:
        lines.append(f"early_heat_option_c={option:g}. The bedroom has fallen twice. If it is likely to fall "
                     f"below {ROOM_GOAL:g} C by the next decision, weigh the outdoor trend, overnight low and "
                     "current living-room headroom. You may choose this reachable setpoint in one move. "
                     "Hold if the living room is already warming toward its limit.")
    return "\n".join(lines)


def snapshot(now, local, *, room, room_at, wall, low, high, fan, living, living_at, outside, presence,
             outside_low=None, erv=None):
    """Model inputs, or None when the bedroom reading or thermostat range is unusable."""
    if not (_number(room) and _number(room_at) and 0 <= now - room_at <= FRESH):
        return None
    if not (_number(low) and _number(high) and low <= high):
        return None
    inputs = {
        "local_time": local.strftime("%H:%M"), "minutes_to_wake": minutes_to_wake(local),
        "bedroom_c": room, "wall_c": wall if _number(wall) else None,
        "heat_setpoint_c": low, "upper_bound_c": high, "fan": fan,
        "outside_c": outside if _number(outside) else None, "occupancy": presence,
        "priority": "living_room" if living_first(local) else "bedroom",
    }
    if _number(outside_low):
        inputs["outside_low_until_wake_c"] = outside_low
    if _number(living) and _number(living_at) and 0 <= now - living_at <= FRESH:
        inputs["living_c"] = living
    if erv in ("on", "off"):
        inputs["erv"] = erv
    return inputs


class NightLog:
    """Durable list of night decisions and what the bedroom did afterwards."""

    def __init__(self, stored=None):
        self.decisions = list((stored or {}).get("decisions", []))[-MAX_DECISIONS:]

    def store_fields(self):
        return {"decisions": self.decisions}

    def due(self, now):
        """One request per half-hour slot, also across a restart.

        Regular decisions are spaced about half an hour apart. An extra local
        living-room stop leaves the regular schedule in place.
        """
        # An extra living-room stop must not postpone the next bedroom evaluation.
        last = next((row["at"] for row in reversed(self.decisions) if not row.get("extra_balance")), None)
        if last is None:
            return True
        return now // INTERVAL > last // INTERVAL and now - last >= INTERVAL - 60

    def history(self, now):
        """Recent measured temperatures and settings in force at each decision."""
        rows = []
        for item in self.decisions[-HISTORY:]:
            inputs = item.get("inputs")
            if not inputs or not 0 <= now - item["at"] <= HISTORY * INTERVAL + FRESH:
                continue
            rows.append({"minutes_ago": round((now - item["at"]) / 60),
                         **{key: inputs.get(key) for key in ("bedroom_c", "wall_c", "heat_setpoint_c", "fan")},
                         **{key: inputs[key] for key in ("outside_c", "living_c") if _number(inputs.get(key))},
                         **({"erv": inputs["erv"]} if "erv" in inputs else {})})
        return rows

    def drop(self, now, room):
        """How far the bedroom fell since the decision about an hour ago, or None."""
        for item in reversed(self.decisions):
            age = now - item["at"]
            if age > 2 * INTERVAL + FRESH:
                break
            if item.get("inputs") and age >= 2 * INTERVAL - FRESH:
                return round(item["inputs"]["bedroom_c"] - room, 2)
        return None

    def add(self, now, inputs, proposal, *, entity=None, error=None, source=None, applied=False, why=None,
            raw=None, extra_balance=False):
        """Settle the previous row against this reading, then append the new decision.

        source is "ai" or "local"; why says why a proposal was not applied; raw is the
        model's answer when the local limits changed it.
        """
        if self.decisions and inputs:
            last = self.decisions[-1]
            if "after" not in last and 0 < now - last["at"] <= 2 * INTERVAL:
                last["after"] = {"minutes": round((now - last["at"]) / 60), "bedroom_c": inputs["bedroom_c"],
                                 "heat_setpoint_c": inputs["heat_setpoint_c"], "fan": inputs["fan"],
                                 **({"erv": inputs["erv"]} if "erv" in inputs else {})}
        differs = bool(proposal and inputs and (proposal["setpoint"] != inputs["heat_setpoint_c"]
                                                or proposal["fan"] != inputs["fan"]
                                                or proposal.get("erv", inputs.get("erv")) != inputs.get("erv")))
        self.decisions.append({"at": now, "inputs": inputs, "proposal": proposal, "differs": differs,
                               "entity": entity, "error": error, "source": source, "applied": applied,
                               "why": why, "raw": raw, **({"extra_balance": True} if extra_balance else {})})
        del self.decisions[:-MAX_DECISIONS]

    def attributes(self, now, local_text, mode="仅记录"):
        """Status attributes for the latest decision, while it is still current."""
        if not self.decisions or now - self.decisions[-1]["at"] > INTERVAL + FRESH:
            # No decision is recorded while heating is off or the home is away. A yield still shows.
            return {"夜间调控模式": mode} if mode == "已让出" else {}
        last = self.decisions[-1]
        attrs = {"夜间调控模式": mode, "夜间调控时间": local_text(last["at"])}
        proposal = last["proposal"]
        if proposal is None:
            attrs["夜间调控"] = "未取得 · " + (last["error"] or "无可用回答")
        elif last["differs"]:
            text = f"制热设定 {proposal['setpoint']}°C · 风档 {proposal['fan']}"
            if "erv" in proposal:
                text += " · 新风 " + ("开" if proposal["erv"] == "on" else "关")
            attrs["夜间调控"] = text if last.get("applied") else f"未调整（{last.get('why') or '仅记录'}）· 建议 {text}"
        else:
            attrs["夜间调控"] = "维持现状"
        if proposal:
            attrs["夜间调控理由"] = proposal["reason"]
        return attrs
