"""Show how heating decisions were made: one read-only websocket command and a sidebar page.

Nothing here calls a device service, writes a Store or runs a controller step. The controller works
the same when this module fails to load. Text leaves as codes, so the page can follow the reader's language.
"""
from datetime import timedelta
import hashlib
from pathlib import Path

from . import boost, cold_policy, night, policy, thermostat
from .observations import summary_time
from .preferences import DEFAULTS, local_time
from .presentation import VALUES, heating_state, night_reason

COMMAND = "bedroom_heat/explain"
DATA = "bedroom_heat_explain"
PANEL = "bedroom-heat-explain"  # Sidebar address.
ELEMENT = "bedroom-heat-panel"
SCRIPT = Path(__file__).parent / "panel.js"
TITLES = {"zh-Hans": "温控说明"}  # Home Assistant takes one title for all users: its own language decides.
TITLE = "Heating explained"
PERIODS = 20  # The decision log covers about twenty nights.
RUNS = 40
FALLING = -0.4  # policy.lead_minutes() adds time from this bedroom trend down.
LEARNED = ("state", "baseline", "proposed", "adjustment", "samples", "verified", "rate")


def rules(prefs=DEFAULTS, preheat_cap=policy.PREHEAT_CAP):
    """The numbers the page quotes, taken from the settings and modules that enforce them."""
    return {
        "room_low": prefs.sleep_low, "room_high": prefs.sleep_high, "evening_cold": prefs.evening_cold,
        "living_limit": prefs.living_limit, "bedroom_limit": prefs.bedroom_limit,
        "living_hot": night.LIVING_HOT_SECONDS // 60,
        "start": prefs.start, "switch": prefs.switch, "wake": prefs.wake,
        "first": prefs.first_priority, "second": prefs.second_priority,
        "deadband": night.DEADBAND, "set_min": night.LOW_MIN, "set_max": night.LOW_MAX, "wall_limit": night.WALL_LIMIT,
        "interval": night.INTERVAL // 60, "manual": prefs.manual_minutes,
        "erv_below": prefs.erv_below, "erv_from": f"{night.ERV_START_HOUR:02}:00", "erv_until": f"{night.ERV_END_HOUR:02}:00",
        "erv_off": night.ERV_OFF_MAX // 60, "erv_air": night.ERV_AIR // 60,
        "away": prefs.away, "home": prefs.home, "comfort": prefs.comfort, "preheat_max": preheat_cap,
        "cold": {key: list(pair) for key, pair in cold_policy.THRESHOLDS.items()}, "cold_max": cold_policy.CAP,
        "cold_minutes": cold_policy.COLD_MINUTES, "warm_minutes": cold_policy.WARM_MINUTES,
        "cold_review": boost.REVIEW_INTERVAL // 60,
    }


def lead_parts(room, trend, bands, weather=0, learned=0, prefs=DEFAULTS):
    """Split the preheat lead into its reasons. The total is the controller's own calculation."""
    base = policy.lead_minutes(room, trend, bands, prefs)
    total = max(15, min(90, base + weather)) if weather else base  # Same bounds as HeatingStatus._lead.
    band = policy.learning_band(room, prefs)
    if band is None:
        parts = [("no_reading" if room is None else "warm", base)]
    else:
        parts = [("base", int(band)), ("falling", 10 if trend is not None and trend <= FALLING else 0),
                 ("arrivals", bands[band])]
    parts.append(("weather", weather))
    parts.append(("limit", total - sum(minutes for _, minutes in parts)))
    parts.append(("rate", learned))
    shown = [{"key": key, "minutes": minutes} for key, minutes in parts if minutes]
    return {"total": total + learned, "parts": shown or [{"key": parts[0][0], "minutes": 0}]}


def trend(history, room, stamp):
    """The bedroom change HeatingStatus._room() uses, without trimming its history."""
    if room is None or stamp is None or not history or stamp - history[0][0] < 600:
        return None
    return room - history[0][1]


def _choice(row, value):
    if not value:
        return None
    return {**{key: value.get(key) for key in ("setpoint", "fan", "erv")},
            "reason": night_reason(row, value.get("reason") or "")}


def _code(kind, text):
    """A known message as its code. Anything else, such as an exception name, stays as written."""
    return VALUES[kind].get(text, text)


def decision(row):
    """One logged night decision as: what it saw, the advice, what the limits left, and the result."""
    seen, final, after = row.get("inputs") or {}, row.get("proposal") or None, row.get("after")
    if final is None:
        outcome = "none"
    elif row.get("applied"):
        outcome = "changed"
    elif row.get("differs"):
        outcome = "blocked"
    else:
        outcome = "kept"
    # A row names its own targets where they were not the defaults. Later edits must not rewrite it.
    low, high = (seen.get(key + "_c", getattr(DEFAULTS, key)) for key in ("sleep_low", "sleep_high"))
    return {
        "at": row["at"], "source": row.get("source"), "entity": row.get("entity"),
        "error": _code("night_error", row.get("error")),
        "seen": {"room": seen.get("bedroom_c"), "wall": seen.get("wall_c"), "living": seen.get("living_c"),
                 "outside": seen.get("outside_c"), "setpoint": seen.get("heat_setpoint_c"), "fan": seen.get("fan"),
                 "erv": seen.get("erv"), "priority": seen.get("priority"), "low": low, "high": high,
                 "cold": low - (DEFAULTS.sleep_low - DEFAULTS.evening_cold) * (seen.get("priority") == "living_room")},
        "advice": _choice(row, row.get("raw") or final), "result": _choice(row, final), "limited": bool(row.get("raw")),
        "outcome": outcome, "why": _code("night_why", row.get("why")), "extra": bool(row.get("extra_balance")),
        "after": {"minutes": after.get("minutes"), "room": after.get("bedroom_c")} if after else None,
    }


def periods(local, decisions, prefs=DEFAULTS, count=PERIODS):
    """Days that start at the wake-up time, newest first, each with the night window that follows it."""
    day, zone = local.date(), local.tzinfo
    if local.timestamp() < local_time(day, prefs.wake, zone).timestamp():
        day -= timedelta(days=1)
    result = []
    for back in range(count):
        first, last = (local_time(day - timedelta(days=back - ahead), prefs.wake, zone) for ahead in (0, 1))
        start, end = first.timestamp(), last.timestamp()
        opens, switch, _ = prefs.window(last)
        rows = [row for row in decisions if start <= row["at"] < end]
        result.append({"start": start, "night": opens.timestamp(), "switch": switch.timestamp(), "end": end,
                       "decisions": len(rows), "changes": sum(bool(row.get("applied")) for row in rows)})
    return result


def chosen(items, day, local, prefs=DEFAULTS):
    """The requested period, else tonight, else the night that has just ended."""
    for item in items:
        if day == item["start"]:
            return item
    return items[0] if night.in_window(local, prefs) or len(items) == 1 else items[1]


def holder(*, automatic, cold, trip, requested, away, window, stop):
    """Which rule set decides now. The order follows HeatingStatus._advance() and _night_gate()."""
    if not automatic:
        return "paused"
    if cold:
        return "cold"
    if trip and requested:
        return "preheat"
    if trip or away:
        return "away"
    if not window:
        return "idle"
    if stop:
        return "owner" if stop["owner"] else "unconfirmed"
    return "night"


def next_decision(decisions, local, prefs=DEFAULTS):
    """Earliest time NightLog.due() or a change of priority asks for a decision. The controller checks once a minute."""
    last = next((row["at"] for row in reversed(decisions) if not row.get("extra_balance")), None)
    if last is None:
        return None
    due = max(last + night.INTERVAL - 60, (last // night.INTERVAL + 1) * night.INTERVAL)
    _, switch, wake = (moment.timestamp() for moment in prefs.window(local))
    if prefs.first_priority != prefs.second_priority and decisions[-1]["at"] < switch:
        due = min(due, max(switch, decisions[-1]["at"] + night.RETRY_SECONDS))
    return due if due < wake else None


def _message(text):
    code, details = heating_state(text)
    return {"code": code, "text": text, "c": details.get("setpoint_c")}


def run(done):
    """One finished preheat or cold-protection run."""
    arrived = done.get("revised_eta_room")
    if arrived is None:
        arrived = done.get("scheduled_room")
    return {"source": done.get("source"), "start": summary_time(done, "started_at"), "end": summary_time(done, "ended_at"),
            "lead": done.get("lead"), "target": done.get("target"), "from": done.get("start_room"),
            "to": arrived if arrived is not None else done.get("end_room"),
            "status": done.get("room_goal_status"), "reason": _message(done.get("reason") or "")}


def _trip(c, room, stamp):
    trip = c._trip
    if not trip:
        return None
    _, due, lead, weather = c._display
    parts = None
    if trip.requested:
        active = c._records.active.get("scheduled")
        due, lead = trip.due or None, active.lead if active else None
    elif lead is not None:
        again = lead_parts(room, trend(c._history, room, stamp), c._bands, weather,
                           (c._adaptation or {}).get("adjustment", 0), c._prefs)
        # The page shows a breakdown only while it reproduces the number in use.
        parts = again["parts"] if again["total"] == lead else None
    return {"due": due, "lead": lead, "parts": parts, "requested": bool(trip.requested), "target": trip.target}


def _live(c, now, local):
    """The controller's present state. Every read here leaves it unchanged."""
    hass, prefs, unit = c.hass, c._prefs, c._unit()
    room, stamp = c._room_report()
    fresh = stamp is not None and 0 <= now - stamp <= night.FRESH
    heating, decisions = c._cold.run, c._night.decisions
    window, stop = night.in_window(local, prefs), c._night_stopped(local)
    who = holder(automatic=hass.states.is_state(c._mode, c._automatic), cold=bool(heating),
                 trip=bool(c._trip or c._setback or c._deferred_departure or c._away_hold),
                 requested=bool(c._trip and c._trip.requested), away=c._presence.state == "away",
                 window=window, stop=stop)
    gate = c._night_gate(now, local, unit) if window else None
    return {
        "holder": who, "message": _message(c._display[0]), "presence": c._presence.state,
        "room": room if fresh else None,
        "fan": bool(unit and thermostat.can_set_fan(unit.attributes)),
        "night": {"window": window, "living_first": night.living_first(local, prefs), "gate": _code("night_why", gate),
                  "resumes": c._hold_until(stop) if stop and stop["owner"] else None,
                  "next": next_decision(decisions, local, prefs) if who == "night" else None},
        "trip": _trip(c, room, stamp), "bands": dict(c._bands), "samples": c._samples,
        "learning": {"mode": c._learning_mode, **{key: (c._adaptation or {}).get(key) for key in LEARNED}},
        "raised": c._preheat_raised["low"] if c._preheat_raised else None,
        "cold": {"start": c._cold.thresholds[0], "stop": c._cold.thresholds[1],
                 "blocked_until": c._cold.block_ends(),
                 "run": {"target": heating.target, "restore": heating.restore_to} if heating else None},
    }


def _humidity(status):
    """The humidifier's own latest evaluation, or None while its control is off."""
    row = getattr(status, "latest", None)
    if not row:
        return None
    return {"code": row["code"], "room": row["bedroom_humidity"], "floor": row["floor"], "water": row["water_level"], "low_water": row["low_water"],
            "target": row["device_target"], "owner": row["owner"], "cap": row["cap"], "boost_limit": row["boost_limit"],
            "boost_speed": row["boost_speed"], "original": row["original_mode"],
            "saving_until": row["saving_until"] if row["away_humidity"] == "saving" else None, "notes": row["notes"]}


def snapshot(c, now, local, day=None, *, version, humidifier=None):
    """Everything the page needs for one period."""
    decisions = c._night.decisions
    items = periods(local, decisions, c._prefs)
    shown = chosen(items, day, local, c._prefs)
    done = sorted((run(item) for item in c._records.completed), key=lambda item: item["end"] or 0)
    return {
        "version": version, "now": now, "rules": rules(c._tonight(local), c._preheat_cap), "range": c._cold_range(),
        "live": _live(c, now, local),
        "entities": {"thermostat": c._thermostat, "bedroom": c._bedroom_sensor, "living": c._living_sensor,
                     "erv": c._erv_switch, "status": c.entity_id, "mode": c._mode,
                     "humidity": humidifier.entity_id if humidifier else None},
        "setpoint": "temperature" if c._thermostat_type == "single" else "target_temp_low",
        "periods": items, "period": shown,
        "decisions": [decision(row) for row in decisions if shown["start"] <= row["at"] < shown["end"]],
        "runs": done[-RUNS:], "humidity": _humidity(humidifier),
    }


async def async_register(hass, controller, *, version, humidifier=None):
    """Add the command and the sidebar page for this controller."""
    if "frontend" not in hass.config.components or getattr(hass, "http", None) is None:
        return False
    from homeassistant.components import panel_custom, websocket_api
    from homeassistant.components.http import StaticPathConfig
    from homeassistant.core import callback

    try:
        import probatio as vol
    except ImportError:
        import voluptuous as vol

    data = hass.data.setdefault(DATA, {})
    if "url" not in data:
        # Neither can be withdrawn, so a reload keeps both. The command answers for the current controller.
        @websocket_api.websocket_command({vol.Required("type"): COMMAND, vol.Optional("day"): vol.Coerce(float)})
        @callback
        def explain_command(_hass, connection, msg):
            shown = data.get("shown")
            if not shown or not getattr(shown[0], "_ready", False):
                connection.send_error(msg["id"], "not_ready", "Bedroom Heat is starting")
                return
            c, extra = shown
            connection.send_result(msg["id"], snapshot(c, c._now(), c._night_clock(), msg.get("day"), **extra))

        # The address carries the content hash, so a browser never keeps the page of another version.
        digest = await hass.async_add_executor_job(lambda: hashlib.sha256(SCRIPT.read_bytes()).hexdigest()[:12])
        url = f"/bedroom_heat_panel/{digest}/panel.js"
        await hass.http.async_register_static_paths([StaticPathConfig(url, str(SCRIPT), True)])
        websocket_api.async_register_command(hass, explain_command)
        data["url"] = url
    await panel_custom.async_register_panel(
        hass, frontend_url_path=PANEL, webcomponent_name=ELEMENT,
        sidebar_title=TITLES.get(hass.config.language, TITLE), sidebar_icon="mdi:home-thermometer-outline",
        module_url=data["url"], require_admin=False)
    data["shown"] = controller, {"version": version, "humidifier": humidifier}
    return True


def async_unregister(hass):
    """Take the page away with its controller. Only a page added here is removed."""
    if hass.data.get(DATA, {}).pop("shown", None):
        from homeassistant.components import frontend

        frontend.async_remove_panel(hass, PANEL)
