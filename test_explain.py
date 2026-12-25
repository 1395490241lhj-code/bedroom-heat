"""The page must agree with the rules it explains, in both languages, and never change the controller."""
from collections import deque
from datetime import datetime
from itertools import product
import json
import re
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo

from custom_components.bedroom_heat import explain, night, policy, presentation
from custom_components.bedroom_heat.preferences import DEFAULTS, Preferences
from custom_components.bedroom_heat.records import RunRecords
from test_boost_reconnect import BoostControllerFixture
from test_record_paths import sensor
import test_night_control

ZONE = ZoneInfo("America/New_York")
CUSTOM = Preferences.parse({"start": "21:05", "switch": "01:15", "wake": "09:15", "first_priority": "bedroom",
                            "second_priority": "living_room", "away": 20, "home": 23, "sleep_low": 21,
                            "sleep_high": 22.5, "living_limit": 23.5, "bedroom_limit": 24.3, "manual_minutes": 45})
CHINESE = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ZONE).timestamp()


def local(stamp):
    return datetime.fromtimestamp(stamp, ZONE)


def row(stamp, **changes):
    inputs = {"bedroom_c": 21.8, "wall_c": 23.6, "living_c": 24.1, "outside_c": -6.0, "heat_setpoint_c": 24.0,
              "upper_bound_c": 30.0, "fan": "auto", "priority": "bedroom", "occupancy": "home", "erv": "on"}
    proposal = {"setpoint": 24.5, "fan": "low", "reason": "卧室偏冷"}
    return {"at": stamp, "inputs": inputs, "proposal": proposal, "differs": True, "entity": "ai_task.example",
            "error": None, "source": "ai", "applied": True, "why": None, "raw": None} | changes


class LeadTests(unittest.TestCase):
    def test_parts_always_add_up_to_the_lead_the_controller_uses(self):
        rooms = (None, 18.0, 21.0, 21.6, 22.0, 22.4, 23.0, 23.6, 24.0, 25.0)
        for prefs, room, trend, learned, weather, rate in product(
                (DEFAULTS, CUSTOM), rooms, (None, -0.6, -0.4, 0.1), (-10, 0, 20), (-10, 0, 5), (-10, 0, 7)):
            bands = dict.fromkeys(policy.LEARNING_BANDS, learned)
            controller = SimpleNamespace(_bands=bands, _prefs=prefs, _weather_change=lambda *_: weather)
            _, used = sensor.HeatingStatus._lead(controller, room, trend, 0, 0)
            with self.subTest(room=room, trend=trend, learned=learned, weather=weather, rate=rate):
                lead = explain.lead_parts(room, trend, bands, weather, rate, prefs)
                self.assertEqual(lead["total"], used + rate)
                self.assertEqual(sum(part["minutes"] for part in lead["parts"]), used + rate)

    def test_names_each_reason(self):
        lead = explain.lead_parts(21.9, -0.5, {"30": 0, "60": 0, "75": 5}, 5, -4)
        self.assertEqual([(p["key"], p["minutes"]) for p in lead["parts"]],
                         [("base", 75), ("falling", 10), ("arrivals", 5), ("weather", 5), ("limit", -5), ("rate", -4)])
        self.assertEqual([p["key"] for p in explain.lead_parts(None, None, {})["parts"]], ["no_reading"])
        self.assertEqual(explain.lead_parts(24.5, None, {})["total"], 0)
        # The same bedroom is in another band when the return setpoint is lower.
        bands = dict.fromkeys(policy.LEARNING_BANDS, 0)
        self.assertEqual([explain.lead_parts(21.9, None, bands, prefs=p)["total"] for p in (DEFAULTS, CUSTOM)], [75, 60])

    def test_trend_reads_history_without_trimming_it(self):
        history = deque([(0, 23.0), (900, 22.4)])
        self.assertAlmostEqual(explain.trend(history, 22.4, 900), -0.6)
        self.assertIsNone(explain.trend(history, 22.4, 300))
        self.assertIsNone(explain.trend(deque(), 22.4, 900))
        self.assertEqual(len(history), 2)


class DecisionTests(unittest.TestCase):
    def test_keeps_the_advice_apart_from_what_the_limits_left(self):
        shown = explain.decision(row(1000, proposal={"setpoint": 24.5, "fan": "low", "reason": "本地限制未采纳设定 · 偏冷"},
                                     raw={"setpoint": 25.5, "fan": "low", "reason": "偏冷"},
                                     after={"minutes": 30, "bedroom_c": 22.1, "heat_setpoint_c": 24.5, "fan": "low"}))
        self.assertEqual((shown["advice"]["setpoint"], shown["result"]["setpoint"]), (25.5, 24.5))
        # A provider's own words stay as given, without the prefix that the limits add.
        self.assertEqual(shown["result"]["reason"], {"text": "偏冷", "limited": True})
        self.assertTrue(shown["limited"])
        self.assertEqual(shown["outcome"], "changed")
        self.assertEqual(shown["after"], {"minutes": 30, "room": 22.1})

    def test_outcomes_and_codes(self):
        same = {"setpoint": 24.0, "fan": "auto", "reason": "稳定"}
        self.assertEqual(explain.decision(row(1, proposal=same, differs=False, applied=False, why="无需改动"))["outcome"], "kept")
        blocked = explain.decision(row(1, applied=False, why="已让出"))
        self.assertEqual((blocked["outcome"], blocked["why"]), ("blocked", "hold"))
        failed = explain.decision(row(1, proposal=None, differs=False, applied=False, error="TimeoutError"))
        self.assertEqual((failed["outcome"], failed["error"]), ("none", "TimeoutError"))
        self.assertEqual(explain.decision(row(1, error="回答超出本地限制"))["error"], "limits")

    def test_local_reasons_become_codes_with_their_temperature(self):
        inputs = {"bedroom_c": 21.4, "wall_c": 23.5, "heat_setpoint_c": 23.5, "upper_bound_c": 30.0, "fan": "auto"}
        asked = night.fallback(inputs, None, ["auto", "low", "medium"])
        final = night.guard(asked | {"setpoint": 23.5}, low=23.5, high=30.0, fan="auto", wall=23.5,
                            fans=["auto", "low", "medium"], room=21.4)
        shown = explain.decision(row(1, source="local", raw=asked, proposal=final))
        self.assertEqual(shown["advice"]["reason"], {"code": "cooling", "limited": False})
        self.assertEqual(shown["result"]["reason"], {"code": "room_cold", "limited": False, "c": 22.0})
        self.assertNotRegex(json.dumps(shown, ensure_ascii=False), CHINESE)

    def test_an_old_decision_is_judged_by_the_targets_of_its_time(self):
        inputs = row(1)["inputs"]
        self.assertEqual([explain.decision(row(1))["seen"][key] for key in ("low", "high", "cold")], [22, 23, 22])
        custom = explain.decision(row(1, inputs=inputs | {"sleep_low_c": 21.0, "sleep_high_c": 22.5, "priority": "living_room"}))
        self.assertEqual([custom["seen"][key] for key in ("low", "high", "cold")], [21, 22.5, 20])

    def test_old_and_damaged_rows_do_not_break_the_page(self):
        for item in ({"at": 5}, {"at": 5, "inputs": None, "proposal": None}, {"at": 5, "inputs": {}, "proposal": {}},
                     {"at": 5, "proposal": {"setpoint": 24}}):
            with self.subTest(item=item):
                self.assertEqual(explain.decision(item)["at"], 5)

    def test_does_not_alias_the_stored_log(self):
        source = row(1)
        explain.decision(source)["seen"]["room"] = 99
        self.assertEqual(source["inputs"]["bedroom_c"], 21.8)


class PeriodTests(unittest.TestCase):
    def periods(self, now, decisions=(), prefs=DEFAULTS):
        return explain.periods(local(now), list(decisions), prefs, count=4)

    def test_a_period_holds_one_day_and_the_night_after_it(self):
        first = self.periods(at(22, 23))[0]
        self.assertEqual([first[key] for key in ("start", "night", "switch", "end")],
                         [at(22, 8), at(22, 17), at(22, 22), at(23, 8)])
        # After midnight it is still the same period.
        self.assertEqual(self.periods(at(23, 3))[0]["start"], at(22, 8))
        self.assertEqual(self.periods(at(23, 8))[0]["start"], at(23, 8))

    def test_periods_follow_the_configured_window(self):
        first = self.periods(at(23, 3), prefs=CUSTOM)[0]
        self.assertEqual([first[key] for key in ("start", "night", "switch", "end")],
                         [at(22, 9, 15), at(22, 21, 5), at(23, 1, 15), at(23, 9, 15)])
        daytime = Preferences.parse({"start": "10:00", "switch": "13:00", "wake": "16:00"})
        for now in (at(22, 9), at(22, 15, 59)):
            first = self.periods(now, prefs=daytime)[0]
            self.assertEqual([first[key] for key in ("start", "night", "switch", "end")],
                             [at(21, 16), at(22, 10), at(22, 13), at(22, 16)])
        for prefs in (DEFAULTS, CUSTOM, daytime):
            for hour in range(24):
                items = self.periods(at(22, hour), prefs=prefs)
                inside = night.in_window(local(at(22, hour)), prefs)
                self.assertEqual(items[0]["night"] <= at(22, hour) < items[0]["end"], inside)
                self.assertTrue(all(a["start"] == b["end"] and a["start"] < a["night"] < a["switch"] < a["end"]
                                    for a, b in zip(items, items[1:])))

    def test_counts_only_decisions_of_that_period(self):
        rows = [row(at(21, 23)), row(at(22, 7, 59)), row(at(22, 17)), row(at(23, 1), differs=False, applied=False)]
        self.assertEqual([(p["decisions"], p["changes"]) for p in self.periods(at(23, 3), rows)[:3]], [(2, 1), (2, 2), (0, 0)])

    def test_daytime_opens_last_night(self):
        for now, start in ((at(22, 12), at(21, 8)), (at(22, 17), at(22, 8)), (at(23, 2), at(22, 8))):
            self.assertEqual(explain.chosen(self.periods(now), None, local(now))["start"], start)
        noon = at(22, 12)
        self.assertEqual(explain.chosen(self.periods(noon), at(22, 8), local(noon))["start"], at(22, 8))
        self.assertEqual(explain.chosen(self.periods(noon), 12345.0, local(noon))["start"], at(21, 8))

    def test_clock_change_keeps_local_hours(self):
        current, previous = explain.periods(datetime(2026, 11, 1, 12, tzinfo=ZONE), [], count=2)  # Back at 02:00.
        self.assertEqual(current["start"], datetime(2026, 11, 1, 8, tzinfo=ZONE).timestamp())
        self.assertEqual(previous["end"] - previous["start"], 25 * 3600)
        self.assertEqual(previous["end"], current["start"])


class HolderTests(unittest.TestCase):
    base = {"automatic": True, "cold": False, "trip": False, "requested": False, "away": False,
            "window": True, "stop": None}

    def test_order_of_control(self):
        cases = [({}, "night"), ({"window": False}, "idle"), ({"automatic": False, "cold": True}, "paused"),
                 ({"cold": True, "away": True}, "cold"), ({"trip": True, "away": True}, "away"),
                 ({"trip": True, "requested": True, "away": True}, "preheat"), ({"away": True}, "away"),
                 ({"stop": {"owner": True}}, "owner"), ({"stop": {"owner": False}}, "unconfirmed")]
        for changes, expected in cases:
            with self.subTest(expected=expected, changes=changes):
                self.assertEqual(explain.holder(**(self.base | changes)), expected)


class NextTests(unittest.TestCase):
    def test_matches_the_schedule_of_the_controller(self):
        for prefs, first in ((DEFAULTS, at(22, 17)), (CUSTOM, at(22, 21, 5))):
            for minute in range(0, 14 * 60, 7):
                last = first + minute * 60
                if not night.in_window(local(last), prefs):
                    continue
                item = row(last)
                item["inputs"]["priority"] = "living_room" if night.living_first(local(last), prefs) else "bedroom"
                log = night.NightLog({"decisions": [item]})
                controller = SimpleNamespace(_night=log, _prefs=prefs)

                def asks(now):
                    return night.in_window(local(now), prefs) and bool(
                        log.due(now) or sensor.HeatingStatus._night_handover(controller, now, local(now)))

                due = explain.next_decision(log.decisions, local(last), prefs)
                with self.subTest(last=local(last).isoformat()):
                    if due is None:
                        self.assertFalse(any(asks(last + 60 * n) for n in range(1, 40)))
                    else:
                        self.assertFalse(asks(due - 1))
                        self.assertTrue(asks(due))

    def test_an_extra_stop_does_not_move_it(self):
        rows = [row(at(22, 23)), row(at(22, 23, 12), extra_balance=True)]
        now = local(at(22, 23, 13))
        self.assertEqual(explain.next_decision(rows, now), explain.next_decision(rows[:1], now))
        self.assertIsNone(explain.next_decision([], now))


class RunTests(unittest.TestCase):
    def finished(self, source, start, minutes, target, room, end_room, reason, **more):
        """A run written by the controller's own recorder, not a hand-made row."""
        records = RunRecords({})
        records.start(source, start, target, room, start, {"original_target": 21.5}, **more)
        records.active[source].readback(target, start + 5, now=start + 5, room=room, room_at=start)
        for minute in range(1, minutes + 1):
            now = start + minute * 60
            records.report(round(room + (end_room - room) * minute / minutes, 2), now, now)
        records.finish(source, start + minutes * 60, reason, interrupted=False, at_eta=source == "scheduled",
                       eta=more.get("eta"), room=end_room, room_at=start + minutes * 60)
        return json.loads(json.dumps(records.completed[-1]))

    def test_compact_run(self):
        start, end = at(22, 16, 20), at(22, 17, 30)
        shown = explain.run(self.finished("scheduled", start, 70, 24.5, 22.4, 23.4, "本次预热结束 · 恒温器维持 24.5°C",
                                          eta=end, band="60", lead=70))
        self.assertEqual([shown[key] for key in ("source", "start", "end", "lead", "target", "from", "to", "status")],
                         ["scheduled", start, end, 70, 24.5, 22.4, 23.4, "not_reached"])
        self.assertEqual((shown["reason"]["code"], shown["reason"]["c"]), ("preheat_finished", 24.5))
        cold = explain.run(self.finished("low_temp", at(21, 3), 60, 24.5, 19.8, 20.6, "低温加热结束 · 已回温"))
        self.assertEqual([cold[key] for key in ("source", "start", "end", "from", "to", "status", "lead")],
                         ["low_temp", at(21, 3), at(21, 4), 19.8, 20.6, "held", None])
        self.assertEqual(cold["reason"]["code"], "cold_recovered")
        self.assertIsNone(explain.run({"source": "low_temp"})["start"])


class SnapshotTests(BoostControllerFixture):
    """The feed of a real controller in the middle of a night."""

    setUp, reply, unit, report, decide = (getattr(test_night_control.NightControlTests, name) for name in
                                          ("setUp", "reply", "unit", "report", "decide"))

    def ask(self, **extra):
        c = self.c
        before = repr((c._trip, c._away_hold, c._cold.store_fields(), c._cold.evidence, c._night.decisions, c._night_session,
                       c._night_stop, list(c._history), c._records.store_fields(), c._display, self.f.calls.await_args_list))
        shown = explain.snapshot(c, self.f.now, c._night_clock(), version="test", **extra)
        after = repr((c._trip, c._away_hold, c._cold.store_fields(), c._cold.evidence, c._night.decisions, c._night_session,
                      c._night_stop, list(c._history), c._records.store_fields(), c._display, self.f.calls.await_args_list))
        self.assertEqual(before, after)
        return json.loads(json.dumps(shown, allow_nan=False))

    def prepare(self):
        self.c._display, self.c._shown_at, self.c.entity_id = ("等待离家", None, None, 0), None, "sensor.status"
        self.c._trip = None
        self.c._presence.state = "home"

    async def test_the_page_shows_what_was_sent_and_why(self):
        self.prepare()
        self.c._ai_entities = lambda preferred: []
        sent = await self.decide()
        shown = self.ask()
        self.assertEqual((shown["live"]["holder"], shown["live"]["room"], shown["live"]["fan"]), ("night", 20.8, True))
        self.assertEqual(shown["setpoint"], "target_temp_low")
        self.assertEqual((shown["period"]["decisions"], shown["period"]["changes"]), (1, 1))
        result = shown["decisions"][-1]
        self.assertEqual((result["source"], result["outcome"], result["result"]["setpoint"]),
                         ("local", "changed", sent["proposal"]["setpoint"]))
        shown["live"]["message"].pop("text")
        self.assertNotRegex(json.dumps(shown, ensure_ascii=False), CHINESE)
        self.assertIsNone(shown["humidity"])

    async def test_the_page_uses_the_range_in_force_and_says_why_it_moved(self):
        self.prepare()
        c = self.c
        self.assertIsNone(self.ask()["range"])
        c._prefs = Preferences.parse({"sleep_low": 21, "sleep_high": 22.5, "cold_line": -5, "cold_add": 1})
        weather = [(2.0, 0.0), (2.0, -6.0)]

        async def read(now, until):
            return weather.pop(0)
        c._night_weather = read
        numbers = lambda page: [page["rules"][key] for key in ("room_low", "room_high", "evening_cold", "erv_below")]
        expected = {"usual": [21, 22.5], "cold": [22, 23.5], "line": -5, "coldest": 0, "active": False}
        await self.decide()
        page = self.ask()
        self.assertEqual((numbers(page), page["range"]), ([21, 22.5, 20, 20.5], expected))
        self.f.now += 1800
        self.unit(25)
        self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")
        await self.decide()
        page = self.ask()
        self.assertEqual((numbers(page), page["range"]), ([22, 23.5, 21, 21.5], expected | {"coldest": -6, "active": True}))
        # Each decision keeps the range it was made with.
        self.assertEqual([(d["seen"]["low"], d["seen"]["high"]) for d in page["decisions"]], [(21, 22.5), (22, 23.5)])

    async def test_a_manual_change_shows_when_control_returns(self):
        self.prepare()
        await self.report(target_temp_low=23.0)
        live = self.ask()["live"]
        self.assertEqual((live["holder"], live["night"]["gate"]), ("owner", "hold"))
        self.assertEqual(live["night"]["resumes"], self.f.now + 1800)

    async def test_localized_controls_and_single_setpoints(self):
        self.prepare()
        c = self.c
        c._mode, c._automatic, c._paused, c._thermostat_type = "select.control", "automatic", "paused", "single"
        self.f.state(sensor.CLIMATE, "heat", temperature=24.0, current_temperature=23.5, min_temp=7, max_temp=30,
                     target_temp_step=0.5)
        self.f.state("select.control", "automatic")
        shown = self.ask()
        self.assertEqual((shown["live"]["holder"], shown["live"]["fan"], shown["setpoint"]), ("night", False, "temperature"))
        self.f.state("select.control", "paused")
        self.assertEqual(self.ask()["live"]["holder"], "paused")

    async def test_the_plan_is_split_only_while_it_reproduces_the_number_in_use(self):
        self.prepare()
        c = self.c
        c._trip, c._presence.state = sensor.Trip(left=self.f.now - 600), "away"
        c._bands = {"30": 0, "60": 5, "75": 10}
        c._adaptation = {"adjustment": -5, "state": "applied", "rate": 2.0, "samples": 6, "profile": "private", "issued_at": 1}
        c._display = ("离家保温 · 等待预热", self.f.now + 7200, 80, 0)
        live = self.ask()["live"]
        self.assertEqual((live["holder"], live["trip"]["lead"]), ("away", 80))
        self.assertEqual([(p["key"], p["minutes"]) for p in live["trip"]["parts"]], [("base", 75), ("arrivals", 10), ("rate", -5)])
        self.assertEqual((live["learning"]["state"], live["learning"]["rate"]), ("applied", 2.0))
        self.assertNotIn("private", json.dumps(live))
        c._display = ("离家保温 · 等待预热", self.f.now + 7200, 79, 0)
        self.assertIsNone(self.ask()["live"]["trip"]["parts"])

    async def test_humidifier_evaluation_is_passed_on_without_a_language(self):
        self.prepare()
        latest = {"code": "refill", "bedroom_humidity": 43.8, "floor": 40, "water_level": 15, "low_water": 20, "device_target": 45,
                  "owner": 50, "cap": 45, "boost_limit": None, "boost_speed": None, "original_mode": "manual_3",
                  "saving_until": "2026-12-02T17:00:00-05:00", "away_humidity": "home", "notes": ["below_floor"]}
        status = SimpleNamespace(entity_id="sensor.humidity", latest=latest)
        shown = self.ask(humidifier=status)
        self.assertEqual((shown["entities"]["humidity"], shown["humidity"]["code"]), ("sensor.humidity", "refill"))
        self.assertIsNone(shown["humidity"]["saving_until"])  # Shown only while it saves water.
        latest["away_humidity"] = "saving"
        self.assertEqual(self.ask(humidifier=status)["humidity"]["saving_until"], latest["saving_until"])
        status.latest = None
        self.assertIsNone(self.ask(humidifier=status)["humidity"])


class RuleTests(unittest.TestCase):
    def test_numbers_come_from_the_settings_and_the_code(self):
        rules = explain.rules(CUSTOM, 24.5)
        self.assertEqual([rules[key] for key in ("room_low", "room_high", "evening_cold", "living_limit", "bedroom_limit")],
                         [21, 22.5, 20, 23.5, 24.3])
        self.assertEqual([explain.rules(prefs)["erv_below"] for prefs in (DEFAULTS, CUSTOM)], [21.5, 20.5])
        self.assertEqual([rules[key] for key in ("start", "switch", "wake", "first", "second", "manual")],
                         ["21:05", "01:15", "09:15", "bedroom", "living_room", 45])
        self.assertEqual([rules[key] for key in ("away", "home", "comfort", "preheat_max")], [20, 23, 22, 24.5])
        self.assertEqual(explain.rules()["cold"]["away"], [19.5, 20.5])


class PageTextTests(unittest.TestCase):
    """The page keeps both languages side by side, one entry per line."""

    @classmethod
    def setUpClass(cls):
        page = explain.SCRIPT.read_text()
        table = page[page.index("const TEXT = {"):page.index("\n};\n")]
        cls.code = page.replace(table, "")
        lines = [line for line in table.splitlines()[1:] if line.strip()]
        cls.text = {}
        for line in lines:
            key, pair = re.fullmatch(r"  (\w+): (\[.*\]),", line).groups()
            assert key not in cls.text, key
            cls.text[key] = json.loads(pair)

    def test_every_text_exists_in_both_languages_with_the_same_values(self):
        for key, pair in self.text.items():
            with self.subTest(key=key):
                english, chinese = pair
                self.assertTrue(english.strip() and chinese.strip())
                self.assertNotRegex(english, CHINESE)
                self.assertEqual(set(re.findall(r"{(\w+)}", english)), set(re.findall(r"{(\w+)}", chinese)))
        self.assertNotRegex(self.code, "[\u4e00-\u9fff]")

    def test_every_code_of_the_controller_has_a_text(self):
        labels = presentation.VALUES
        expected = {
            "why": labels["night_why"].values(), "reason": labels["night_reason"].values(), "error": labels["night_error"].values(),
            "status": labels["last_goal_status"].values(), "fan": (*night.FANS, "high"), "presence": ("home", "away", "unknown"),
            "first": ("living_room", "bedroom"), "rule_night": ("living_room", "bedroom"), "band": policy.LEARNING_BANDS,
            "lead": ("base", "falling", "arrivals", "weather", "limit", "rate", "no_reading", "warm"),
            "note": ("below_floor", "blocked_above_cap", "gave_up"),
        }
        for kind, codes in expected.items():
            for code in codes:
                self.assertIn(f"{kind}_{code}", self.text)
        for key in re.findall(r'_t\("(\w+)"', self.code):
            self.assertIn(key, self.text)

    def test_labels_borrowed_from_the_status_entities_exist(self):
        strings = json.loads((explain.SCRIPT.parent / "strings.json").read_bytes())["entity"]["sensor"]
        self.assertIn("humidifier_status", self.code)
        for code in presentation.HUMIDITY_OPTIONS:
            self.assertIn(code, strings["humidifier_status"]["state"])
        for key in ("learning_mode", "learning_status"):
            self.assertIn(f'"{key}"', self.code)
            self.assertCountEqual(strings["heating_status"]["state_attributes"][key]["state"], presentation.VALUES[key].values())

    def test_the_page_only_reads(self):
        for banned in ("callService", "callApi", "fetch(", "innerHTML", "insertAdjacentHTML", "eval(", "localStorage"):
            self.assertNotIn(banned, self.code)
        self.assertEqual(set(re.findall(r'type: ("?[\w/]+"?)', self.code)), {"COMMAND", '"history/history_during_period"'})
        self.assertEqual(re.findall(r"https?://[^\"]+", self.code), ["http://www.w3.org/2000/svg"])


class RegisterTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_installation_without_the_frontend_gets_no_page(self):
        for components, http in (({"sensor"}, object()), ({"frontend"}, None)):
            hass = SimpleNamespace(config=SimpleNamespace(components=components), http=http, data={})
            self.assertFalse(await explain.async_register(hass, None, version="1"))
            explain.async_unregister(hass)
            self.assertEqual(hass.data, {})


if __name__ == "__main__":
    unittest.main()
