"""Night decision logic and the record-only mode. Run locally with python3 -B -m unittest -v test_night.

The thermostat writes of night control are covered by test_night_control.
"""
import asyncio
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from custom_components.bedroom_heat import night
from test_record_paths import ScheduledTrip, sensor

ENTITY = "ai_task.fixture"


def at(hour, minute=0):
    return datetime(2026, 12, 2, hour, minute)


def inputs(**changes):
    return {"local_time": "03:00", "minutes_to_wake": 300, "bedroom_c": 20.8, "wall_c": 24.0,
            "heat_setpoint_c": 24.5, "upper_bound_c": 30, "fan": "auto", "outside_c": 2.5,
            "occupancy": "home", **changes}


class WindowTests(unittest.TestCase):
    def test_window_runs_from_1700_to_the_0800_wake_up(self):
        for hour, minute, inside, left in ((16, 59, False, None), (17, 0, True, 900), (23, 30, True, 510),
                                           (0, 0, True, 480), (7, 59, True, 1), (8, 0, False, None)):
            with self.subTest(hour=hour, minute=minute):
                self.assertEqual(night.in_window(at(hour, minute)), inside)
                if inside:
                    self.assertEqual(night.minutes_to_wake(at(hour, minute)), left)

    def test_one_night_is_named_by_its_1700_start(self):
        evening = datetime(2026, 12, 2, 17, 0)
        for moment in (at(17), at(23, 59), datetime(2026, 12, 3, 7, 59), datetime(2026, 12, 3, 16, 59)):
            self.assertEqual(night.window_start(moment), evening)
        self.assertEqual(night.window_start(at(16, 59)), datetime(2026, 12, 1, 17, 0))

    def test_heating_starts_a_degree_below_the_setpoint_and_stops_at_it(self):
        for wall, heats, rests in ((23.5, 24.5, 23.5), (23.6, 25.0, 23.5), (24.0, 25.0, 24.0), (24.4, 25.5, 24.0),
                                   (22.0, 23.0, 22.5)):
            self.assertEqual((night.heat_level(wall), night.rest_level(wall)), (heats, rests), wall)


class LimitTests(unittest.TestCase):
    def test_high_fan_is_never_offered_or_accepted(self):
        self.assertEqual(night.allowed_fans(["auto", "low", "medium", "high"]), ["auto", "low", "medium"])
        self.assertEqual(night.allowed_fans(["auto", "high"]), ["auto"])
        self.assertEqual(night.allowed_fans(None), ["auto", "low", "medium"])
        fans = night.allowed_fans(["auto", "low", "medium", "high"])
        self.assertNotIn("high", night.structure(fans)["fan"]["selector"]["select"]["options"])
        self.assertIsNone(night.validate({"setpoint": 24, "fan": "high", "reason": "冷"}, 30, fans))
        self.assertIn("high is not allowed", night.prompt(inputs(), []))

    def test_only_an_answer_inside_every_limit_is_kept(self):
        fans = ["auto", "low", "medium"]
        good = {"setpoint": 25, "fan": "medium", "reason": " 卧室偏冷 "}
        self.assertEqual(night.validate(good, 30, fans), {"setpoint": 25.0, "fan": "medium", "reason": "卧室偏冷"})
        self.assertEqual(night.validate(good | {"setpoint": 25.5}, 30, fans)["setpoint"], 25.5)
        for change in ({"setpoint": 26}, {"setpoint": 22}, {"setpoint": 24.2}, {"setpoint": "24"},
                       {"setpoint": float("nan")}, {"setpoint": True}, {"fan": "turbo"}, {"reason": " "},
                       {"reason": 5}, {"extra": 1}):
            with self.subTest(change=change):
                self.assertIsNone(night.validate(good | change, 30, fans))
        self.assertIsNone(night.validate(good, 24.5, fans))  # Above the preserved upper bound.
        self.assertIsNone(night.validate({"setpoint": 24, "fan": "auto"}, 30, fans))
        self.assertIsNone(night.validate(None, 30, fans))

    def test_snapshot_needs_a_fresh_bedroom_reading_and_a_complete_range(self):
        base = dict(room=20.8, room_at=1000, wall=24, low=24.5, high=30, fan="auto", living=23.5,
                    living_at=900, outside=2.5, presence="home")
        made = night.snapshot(1100, at(3), **base)
        self.assertEqual((made["bedroom_c"], made["living_c"], made["minutes_to_wake"]), (20.8, 23.5, 300))
        self.assertEqual([night.snapshot(1100, at(*clock), **base)["priority"] for clock in ((21, 59), (22, 0), (3, 0))],
                         ["living_room", "bedroom", "bedroom"])
        self.assertNotIn("living_c", night.snapshot(1100, at(3), **base | {"living_at": 100}))
        for change in ({"room": None}, {"room_at": 1100 - 601}, {"low": None}, {"high": None}, {"low": 31}):
            with self.subTest(change=change):
                self.assertIsNone(night.snapshot(1100, at(3), **base | change))

    def test_forecast_low_covers_only_the_hours_until_wake_up(self):
        def hour(offset, value):
            return {"datetime": datetime.fromtimestamp(offset * 3600, timezone.utc).isoformat(), "temperature": value}

        now, until = 10 * 3600, 15 * 3600
        forecast = [hour(8, -30), hour(10, 2), hour(13, -6.5), hour(15, -4), hour(16, -20),
                    {"datetime": "bad", "temperature": -40}, {"temperature": -40},
                    {"datetime": "2026-12-02T03:00:00", "temperature": -40}, hour(12, None)]
        self.assertEqual(night.forecast_low(forecast, now, until), -6.5)
        self.assertIsNone(night.forecast_low([hour(20, 1)], now, until))
        self.assertIsNone(night.forecast_low(None, now, until))
        made = night.snapshot(1100, at(3), room=20.8, room_at=1000, wall=24, low=24.5, high=30, fan="auto",
                              living=None, living_at=None, outside=2.5, presence="home", outside_low=-6.5)
        self.assertEqual(made["outside_low_until_wake_c"], -6.5)
        self.assertIn("outside_low_until_wake_c=-6.5", night.prompt(made, []))

    def test_guard_limits_what_may_be_written(self):
        def guard(setpoint, wanted="auto", **now):
            current = dict(low=24.5, high=30, fan="auto", wall=24, fans=["auto", "low", "medium"]) | now
            made = night.guard({"setpoint": setpoint, "fan": wanted, "reason": "r"}, **current)
            return made["setpoint"], made["fan"]

        self.assertEqual(guard(25, "medium"), (25.0, "medium"))
        self.assertEqual(guard(25.5), (25.0, "auto"))  # One step, or as far as starts heating.
        self.assertEqual(guard(22.5), (24.0, "auto"))  # Down one step, or as far as stops the heat.
        self.assertEqual(guard(22.5, low=25.5), (24.0, "auto"))
        self.assertEqual(guard(22.5, low=25.5, wall=26.0), (25.0, "auto"))  # Already stopped: one step.
        self.assertEqual(guard(22.5, low=25.5, wall=None), (25.0, "auto"))
        self.assertEqual(guard(25.5, low=25, wall=26.0), (25.5, "auto"))
        for wall in (26.1, None):  # No raise above 26.0 or without a wall reading.
            self.assertEqual(guard(25.5, low=25, wall=wall), (25.0, "auto"))
        self.assertEqual(guard(25.5, low=25.5, wall=27), (25.5, "auto"))
        self.assertEqual(guard(25.5, low=25, living=25.1), (25.5, "auto"))
        self.assertEqual(guard(25.5, low=25, living=25.2), (25.0, "auto"))  # The main floor is warm enough.
        self.assertEqual(guard(25.5, low=25, high=25.2), (25.0, "auto"))  # Never above the upper bound.
        self.assertEqual(guard(25.5, low=25.5), (25.5, "auto"))
        for low in (26, 22, 24.3):  # The owner's setpoint is outside the night range: only the fan moves.
            self.assertEqual(guard(25, "low", low=low), (float(low), "low"))
        self.assertEqual(guard(25, "high"), (25.0, "auto"))
        self.assertEqual(guard(25, "medium", fans=["auto", "low"]), (25.0, "auto"))
        self.assertEqual(guard(25, "low", fan="high"), (25.0, "high"))  # A fan it could not restore stays.

    def test_forced_heat_stays_above_the_low_temperature_protection_it_took_over(self):
        """No new boost starts after a takeover, so a low band must not leave the bedroom without a backstop."""
        self.assertEqual(night.BOOST_LINE, 21.0)
        prefs = night.DEFAULTS.parse({"sleep_low": 20, "sleep_high": 22})
        for evening, configured in ((True, 19), (False, 20)):
            for took_boost, line in ((False, configured), (True, 21)):
                for room, setpoint in ((line - 0.1, 25), (line, 24)):
                    with self.subTest(evening=evening, took_boost=took_boost, room=room):
                        final = night.guard({"setpoint": 24, "fan": "auto", "reason": "fixture"}, low=24, high=30,
                                            fan="auto", fans=["auto"], wall=24, living=22, room=room, evening=evening,
                                            prefs=prefs, took_boost=took_boost)
                        self.assertEqual(final["setpoint"], setpoint)
        # A line that is already higher stays where the owner put it.
        self.assertEqual(night.guard({"setpoint": 24, "fan": "auto", "reason": "fixture"}, low=24, high=30, fan="auto",
                                     fans=["auto"], wall=24, room=21.9, took_boost=True)["setpoint"], 25)

    def test_guard_starts_heating_below_the_band_and_stops_it_above(self):
        def guard(setpoint, **now):
            current = dict(low=24.5, high=30, fan="auto", wall=24.2, fans=["auto"], room=22.8) | now
            made = night.guard({"setpoint": setpoint, "fan": "auto", "reason": "模型理由"}, **current)
            return made["setpoint"], made["reason"]

        # Inside the band the answer stands: one step, or straight to the setpoint that heats now.
        self.assertEqual(guard(25.5), (25.5, "模型理由"))
        self.assertEqual(guard(25.0), (25.0, "模型理由"))
        self.assertEqual(guard(24.5), (24.5, "模型理由"))
        self.assertEqual(guard(25.5, wall=None), (24.5, "本地限制未采纳设定 · 模型理由"))
        # Below 22.0 the setpoint is lifted to the one that heats, in one move, within the same limits.
        cold, hot = "卧室低于 22°C · 设定提到能启动加热的温度", "卧室已到 23°C · 停止加热等降温"
        self.assertEqual(guard(24.5, room=21.9), (25.5, cold))
        self.assertEqual(guard(23.5, room=21.9, low=23.5, wall=23.5), (24.5, cold))
        self.assertEqual(guard(25.0, room=21.9, wall=23.0), (25.0, "模型理由"))  # Already heating.
        capped = "卧室低于 22°C · 设定已到上限，墙温降下来才会加热"
        self.assertEqual(guard(24.5, room=21.9, wall=24.8), (25.5, capped))  # Capped at 25.5.
        self.assertEqual(guard(24.5, room=21.9, high=25.2), (25.0, capped))  # Capped by the upper bound.
        blocked = "卧室低于 22°C · 墙温或客厅已偏高，不再上调"
        self.assertEqual(guard(24.5, room=21.9, living=25.2), (24.5, blocked))
        self.assertEqual(guard(24.5, room=21.9, wall=26.1), (24.5, blocked))
        self.assertEqual(guard(24.5, room=21.9, wall=None), (24.5, "模型理由"))
        self.assertEqual(guard(24.5, room=22.0), (24.5, "模型理由"))
        # From 23.0 heating stops: down to the wall reading, also below the night's starting setpoint.
        self.assertEqual(guard(25.5, room=23.0, low=25.5, wall=24.6), (24.5, hot))
        self.assertEqual(guard(25.5, room=22.9, low=25.5, wall=24.6), (25.5, "模型理由"))
        self.assertEqual(guard(25.5, room=24.0, low=24.0, wall=24.6), (24.0, hot))  # Never a raise.
        self.assertEqual(guard(25.5, room=24.0, low=25.5, wall=None), (25.0, hot))
        self.assertEqual(guard(25.5, room=24.0, low=25.0, wall=21.0), (22.5, hot))
        self.assertEqual(guard(25.0, room=24.0, low=26.0), (26.0, "本地限制未采纳设定 · 模型理由"))  # The owner's range.
        # The model may also go lower by itself, a step at a time once heating has stopped.
        self.assertEqual(guard(23.0, low=24.0, wall=24.5), (23.5, "本地限制未采纳设定 · 模型理由"))
        self.assertEqual(guard(24.0, low=24.0, wall=24.5), (24.0, "模型理由"))
        self.assertEqual(guard(24.5, low=24.0, wall=24.5), (24.5, "模型理由"))

    def test_living_room_comes_first_until_2200(self):
        self.assertEqual([night.living_first(at(*clock)) for clock in ((16, 59), (17, 0), (21, 59), (22, 0), (3, 0))],
                         [False, True, True, False, False])

        def guard(setpoint, wanted="auto", evening=True, **now):
            current = dict(low=25.0, high=30, fan="auto", wall=24.2, fans=["auto", "low", "medium"],
                           room=21.4, living=25.0) | now
            made = night.guard({"setpoint": setpoint, "fan": wanted, "reason": "模型理由"}, evening=evening, **current)
            return made["setpoint"], made["fan"], made["reason"]

        # The main floor at 25.0: no raise, also with a bedroom below its band. Nothing is forced down.
        held = "本地限制未采纳设定 · 模型理由"
        self.assertEqual(guard(25.5), (25.0, "auto", held))
        self.assertEqual(guard(25.5, "medium", living=26.0), (25.0, "medium", held))
        self.assertEqual(guard(25.0), (25.0, "auto", "模型理由"))  # Heating at 25.0 carries on.
        self.assertEqual(guard(25.0, low=25.5, wall=24.8), (25.0, "auto", "模型理由"))
        # The model may lower it: a step, or straight to where the heat stops.
        self.assertEqual(guard(24.5), (24.5, "auto", "模型理由"))
        self.assertEqual(guard(24.0), (24.0, "auto", "模型理由"))
        self.assertEqual(guard(22.5), (24.0, "auto", held))
        self.assertEqual(guard(25.5, room=23.0)[2], "卧室已到 23°C · 停止加热等降温")
        # Just below 25.0 the raise is allowed again; after 22:00 the line is 25.2.
        self.assertEqual(guard(25.5, living=24.9), (25.5, "auto", "模型理由"))
        self.assertEqual(guard(25.5, living=None), (25.5, "auto", "模型理由"))
        self.assertEqual(guard(25.5, evening=False), (25.5, "auto", "模型理由"))
        self.assertEqual(guard(25.5, living=25.2, evening=False)[0], 25.0)
        # Between 21.0 and 22.0 the model's answer stands in the evening; below 21.0 heating is forced.
        again = dict(low=24.5, wall=24.2)
        self.assertEqual(guard(24.5, living=24.0, **again), (24.5, "auto", "模型理由"))
        self.assertEqual(guard(24.5, living=24.0, evening=False, **again)[0], 25.5)
        self.assertEqual(guard(24.5, living=24.0, room=20.9, **again),
                         (25.5, "auto", "卧室低于 21°C · 设定提到能启动加热的温度"))
        # Not over a warm main floor: no raise, and the model may still hold or go down.
        self.assertEqual(guard(24.5, living=25.0, room=20.9, **again), (24.5, "auto", "模型理由"))
        self.assertEqual(guard(25.5, living=25.0, room=20.9, **again), (24.5, "auto", held))
        self.assertEqual(guard(24.0, living=25.3, room=20.8, **again), (24.0, "auto", "模型理由"))
        self.assertEqual(guard(24.5, living=25.3, room=20.8, low=25.0, wall=24.0), (24.5, "auto", "模型理由"))
        self.assertEqual(guard(24.5, living=24.0, room=20.9, low=24.5, wall=26.1),
                         (24.5, "auto", "卧室低于 21°C · 墙温或客厅已偏高，不再上调"))
        self.assertEqual(guard(25.5, living=25.1, evening=False), (25.5, "auto", "模型理由"))

    def test_local_fallback_heats_a_cold_bedroom_at_any_hour(self):
        fans = ["auto", "low", "medium"]
        made = night.fallback(inputs(bedroom_c=21.5, wall_c=24.2, heat_setpoint_c=24.5), None, fans)
        self.assertEqual((made["setpoint"], made["fan"]), (25.5, "medium"))
        self.assertEqual(night.fallback(inputs(bedroom_c=22.0, wall_c=24.2, heat_setpoint_c=24.5), None, fans)["setpoint"], 24.5)
        self.assertEqual(night.fallback(inputs(bedroom_c=21.5, wall_c=None, heat_setpoint_c=24.5), None, fans)["setpoint"], 24.5)
        self.assertEqual(night.fallback(inputs(bedroom_c=21.5, wall_c=25.4, heat_setpoint_c=24.5), None, fans)["setpoint"], 25.5)
        self.assertEqual(night.fallback(inputs(bedroom_c=21.5, wall_c=24.2, heat_setpoint_c=26.0), None, fans)["setpoint"], 26.0)
        capped = night.fallback(inputs(bedroom_c=21.5, wall_c=24.2, heat_setpoint_c=24.5, upper_bound_c=25.2), None, fans)
        self.assertEqual(capped["setpoint"], 25.0)
        # The living-room stop leaves an owner setpoint outside the night range alone.
        made = night.guard({"setpoint": 25.0, "fan": "auto", "reason": "r"}, low=26.0, high=30, fan="auto", wall=24.5,
                           fans=fans, living=25.3, room=21.5, evening=True)
        self.assertEqual((made["setpoint"], made["fan"]), (26.0, "auto"))

    def test_local_fallback_keeps_the_setpoint_and_chooses_the_fan(self):
        fans = ["auto", "low", "medium"]
        for now, room, drop, fan in (
                ("low", 21.9, None, "medium"), ("low", 22.0, None, "low"), ("low", 22.6, 0.0, "low"),
                ("low", 22.7, None, "auto"), ("low", 22.9, 0.15, "medium"), ("low", 22.9, 0.14, "auto"),
                ("medium", 22.1, None, "medium"), ("medium", 22.2, None, "low"), ("medium", 22.8, None, "auto"),
                ("auto", 22.5, None, "auto"), ("auto", 22.4, None, "low"), ("auto", 21.9, None, "medium"),
                ("high", 22.1, None, "medium")):  # Each step back needs 0.2 C of margin.
            with self.subTest(now=now, room=room, drop=drop):
                made = night.fallback(inputs(bedroom_c=room, heat_setpoint_c=25, fan=now), drop, fans)
                self.assertEqual((made["setpoint"], made["fan"]), (25.0, fan))
                self.assertTrue(made["reason"].startswith("本地规则"))
                self.assertEqual(night.validate(made, 30, fans), made)
        cold = inputs(bedroom_c=20)
        self.assertEqual(night.fallback(cold, None, ["auto", "low"])["fan"], "low")  # Nearest lower mode.
        self.assertEqual(night.fallback(cold, None, ["auto"])["fan"], "auto")
        self.assertEqual(night.fallback(inputs(bedroom_c=22.5), None, ["medium"])["fan"], "auto")  # Unchanged.
        # From 23.0 the bedroom is meant to cool: a falling reading no longer calls for more fan.
        self.assertEqual(night.fallback(inputs(bedroom_c=23.8, fan="auto"), 0.3, fans)["fan"], "auto")
        # The local rule leaves the setpoint to guard(), which stops heating from 23.0.
        self.assertEqual(night.fallback(inputs(bedroom_c=24.2, heat_setpoint_c=25), None, fans)["setpoint"], 25.0)

    def test_prompt_states_the_physics_and_whether_the_answer_is_applied(self):
        text = night.prompt(inputs(), [])
        self.assertNotIn("door is open at night", text)
        for phrase in ("between 22.0 and 23.0 C", "around 22.5 C", "Allow for thermal lag", "gap between wall_c and bedroom_c",
                       "keeps blowing between heating cycles", "about 1 C below the setpoint", "(now 25.0 C)",
                       "heating stops until the bedroom has cooled", "above 26.0 C", "applied to the thermostat"):
            self.assertIn(phrase, text)
        self.assertNotIn("record-only", text)
        self.assertNotIn("(now", night.prompt(inputs(wall_c=None), []))
        self.assertIn("(now 25.5 C)", night.prompt(inputs(wall_c=24.3), []))
        for change in ({"wall_c": 25.0}, {"wall_c": 24.3, "upper_bound_c": 25.0}):  # Not reachable now.
            self.assertIn("heating cannot be started until wall_c falls", night.prompt(inputs(**change), []))
        for phrase in ("go straight down to wall_c rounded down to 0.5", "until 22:00",
                       "living_c should stay below 25 C", "Judge the setpoint from all the readings together",
                       "not raised while living_c is at or above 25 C", "hold it or step it down", "only forced to heat below 21 C"):
            self.assertIn(phrase, text)
        with patch.object(night, "ACTUATE", False):
            self.assertIn("record-only", night.prompt(inputs(), []))

    def test_prompt_sends_numbers_only(self):
        text = night.prompt(inputs(), [{"minutes_ago": 30, "bedroom_c": 21.0, "wall_c": 24, "heat_setpoint_c": 24.5,
                                        "fan": "auto"}])
        self.assertIn("bedroom_c=20.8", text)
        self.assertIn("Earlier: minutes_ago=30", text)
        for private in ("sensor.", "climate.", "New_York", "@"):
            self.assertNotIn(private, text)

    def test_prompt_distinguishes_temperature_history_from_continuous_heat(self):
        now = inputs(priority="living_room", living_c=25.6, wall_c=24.5,
                     bedroom_c=22.3, heat_setpoint_c=25.5)
        past = [{"minutes_ago": 30, "living_c": 25.1, "bedroom_c": 21.9}]
        text = night.prompt(now, past)
        self.assertIn("separate local rule", text)
        self.assertIn("ten minutes", text)
        self.assertNotIn("living_rest_option_c", text)

    def test_rising_living_room_close_to_limit_does_not_suggest_an_early_start(self):
        history = [{"minutes_ago": 60, "living_c": 24.1, "bedroom_c": 22.6},
                   {"minutes_ago": 30, "living_c": 24.4, "bedroom_c": 22.4, "outside_c": -3}]
        now = inputs(priority="living_room", bedroom_c=22.2, living_c=24.8, wall_c=24.0,
                     heat_setpoint_c=24.5, outside_c=-5)
        prompt = night.prompt(now, history)
        self.assertNotIn("early_heat_option_c", prompt)
        self.assertIn("living room is rising", prompt)
        self.assertIn("early_heat_option_c=25", night.prompt(now | {"living_c": 24.4}, history))
        self.assertIn("early_heat_option_c=25", night.prompt(now | {"priority": "bedroom"}, history))

    def test_early_heat_option_requires_a_sustained_drop_and_a_reachable_start(self):
        earlier = [{"minutes_ago": 60, "bedroom_c": 22.56}, {"minutes_ago": 30, "bedroom_c": 22.39}]
        now = inputs(priority="bedroom", bedroom_c=22.18, wall_c=24.4, living_c=24.5,
                     heat_setpoint_c=24.5, outside_c=2.5, outside_low_until_wake_c=1.0)
        marker = "early_heat_option_c="
        self.assertIn(marker + "25.5", night.prompt(now, earlier))
        for change in ({"bedroom_c": 22.5}, {"bedroom_c": 21.99}, {"bedroom_c": 22.39},
                       {"wall_c": 25.0}, {"living_c": None}, {"living_c": 25.2},
                       {"priority": "living_room", "living_c": 25.0}, {"upper_bound_c": 25.0},
                       {"heat_setpoint_c": 25.5}, {"heat_setpoint_c": 21.5}, {"heat_setpoint_c": 24.7},
                       {"outside_c": None, "outside_low_until_wake_c": None}):
            with self.subTest(change=change):
                self.assertNotIn(marker, night.prompt(now | change, earlier))
        for previous in (earlier[:1], [earlier[0] | {"bedroom_c": 22.3}, earlier[1]],
                         [earlier[0] | {"bedroom_c": 22.30}, earlier[1] | {"bedroom_c": 22.24}],
                         [earlier[0] | {"minutes_ago": 102}, earlier[1]],
                         [earlier[0], earlier[1] | {"minutes_ago": 10}]):
            with self.subTest(previous=previous):
                self.assertNotIn(marker, night.prompt(now, previous))
        self.assertIn(marker + "25.5", night.prompt(now | {"priority": "living_room", "living_c": 24.9}, earlier))

    def test_early_option_uses_outdoor_cooling_or_a_cool_overnight_forecast(self):
        history = [{"minutes_ago": 60, "bedroom_c": 22.54, "outside_c": 5.0},
                   {"minutes_ago": 30, "bedroom_c": 22.40, "outside_c": 4.0}]
        now = inputs(priority="bedroom", bedroom_c=22.20, living_c=24.3, wall_c=24.4)
        for outside, forecast, expected in ((3.0, None, 25.5), (5.0, 2.0, 25.5), (-5, -5, 25.5),
                                           (None, 2.0, 25.5), (5.0, 6.0, None), (4.0, None, None),
                                           (24.0, 23.0, None), (None, None, None)):
            with self.subTest(outside=outside, forecast=forecast):
                self.assertEqual(night.early_heat_option(
                    now | {"outside_c": outside, "outside_low_until_wake_c": forecast}, history), expected)


class LogTests(unittest.TestCase):
    def test_coldest_outside_value_of_the_night_measured_or_forecast(self):
        log = night.NightLog()
        self.assertIsNone(log.coldest(0))
        log.add(1000, inputs(outside_c=-15), None)
        log.add(2000, inputs(outside_c=3, outside_low_until_wake_c=-4), None)
        log.add(3000, inputs(outside_c=None), None)
        log.add(4000, inputs(outside_c=-1, outside_low_until_wake_c=float("nan")), None)
        log.add(5000, None, None)
        log = night.NightLog(log.store_fields())
        self.assertEqual([log.coldest(since) for since in (1000, 1001, 2001, 3000, 4001)], [-15, -4, -1, -1, None])

    def test_model_history_uses_recorded_outside_and_living_values_when_available(self):
        log = night.NightLog()
        log.add(0, inputs(outside_c=-12, living_c=25.5), None)
        log.add(4 * 1800, inputs(outside_c=2.5, living_c=24.7, private_note="omit"), None)
        log.add(5 * 1800, inputs(outside_c=None, living_c=float("nan")), None)
        log.add(6 * 1800, {"bedroom_c": 22.3, "heat_setpoint_c": 24.5, "fan": "low"}, None)
        rows = night.NightLog(log.store_fields()).history(7 * 1800)
        self.assertEqual([row["minutes_ago"] for row in rows], [90, 60, 30])
        self.assertEqual((rows[0]["outside_c"], rows[0]["living_c"]), (2.5, 24.7))
        self.assertNotIn("private_note", rows[0])
        for row in rows[1:]:
            self.assertNotIn("outside_c", row)
            self.assertNotIn("living_c", row)

    def test_one_request_per_half_hour_slot_also_after_a_restart(self):
        log = night.NightLog()
        self.assertTrue(log.due(3600))
        log.add(3600, inputs(), None, error="TimeoutError")
        self.assertFalse(night.NightLog(log.store_fields()).due(3600 + 1799))
        self.assertTrue(night.NightLog(log.store_fields()).due(3600 + 1800))

    def test_late_decision_delays_the_next_one_by_half_an_hour(self):
        log = night.NightLog()
        log.add(3600 + 28 * 60, inputs(), None)  # The bedroom sensor reported late in its slot.
        self.assertFalse(log.due(3600 + 30 * 60))
        self.assertFalse(log.due(3600 + 56 * 60))
        self.assertTrue(log.due(3600 + 58 * 60))

    def test_write_site_check_keeps_the_night_range_and_the_grid(self):
        limits = dict(high=30, floor=24.5, restore=False)
        for value in (22.5, 24.0, 25.0, 25.5):  # A stop may go below the starting setpoint, a start may jump.
            self.assertTrue(night.writable("low", value, **limits), value)
        for value in (22.0, 24.8, 26.0, None, True):
            self.assertFalse(night.writable("low", value, **limits), value)
        self.assertFalse(night.writable("low", 25.0, **limits | {"high": 24.5}))
        restore = dict(high=30, floor=24.5, restore=True)
        self.assertTrue(night.writable("low", 24.5, **restore))  # A restore may cross more than one step.
        self.assertFalse(night.writable("low", 25.0, **restore))
        self.assertEqual([night.writable("fan", fan, **limits) for fan in ("auto", "low", "medium", "high")],
                         [True, True, True, False])

    def test_next_reading_settles_the_previous_decision(self):
        log = night.NightLog()
        log.add(0, inputs(), {"setpoint": 25.0, "fan": "medium", "reason": "偏冷"}, entity=ENTITY)
        self.assertTrue(log.decisions[0]["differs"])
        log.add(1800, inputs(bedroom_c=20.6, fan="low"), {"setpoint": 24.5, "fan": "low", "reason": "观察"})
        self.assertEqual(log.decisions[0]["after"],
                         {"minutes": 30, "bedroom_c": 20.6, "heat_setpoint_c": 24.5, "fan": "low"})
        self.assertFalse(log.decisions[1]["differs"])
        log.add(1800 + 3 * 1800, inputs(), None)
        self.assertNotIn("after", log.decisions[1])  # Too long ago to attribute.
        self.assertEqual(log.history(1800 + 3 * 1800 + 60)[-1]["minutes_ago"], 1)

    def test_drop_compares_with_the_decision_an_hour_ago(self):
        log = night.NightLog()
        self.assertIsNone(log.drop(3600, 20.8))
        log.add(0, inputs(bedroom_c=21.0), None)
        self.assertEqual(log.drop(3600, 20.9), 0.1)
        self.assertEqual(log.drop(3660, 21.2), -0.2)
        self.assertIsNone(log.drop(1800, 20.5))  # Too recent to be an hourly trend.
        self.assertIsNone(log.drop(3600 + night.FRESH + 1, 20.5))
        log.add(3600, None, None)
        self.assertEqual(log.drop(3600, 20.9), 0.1)  # A row without readings is skipped.

    def test_log_keeps_only_the_latest_decisions(self):
        log = night.NightLog()
        for step in range(night.MAX_DECISIONS + 5):
            log.add(step * 1800, inputs(), None)
        self.assertEqual(len(log.decisions), night.MAX_DECISIONS)
        self.assertEqual(log.decisions[0]["at"], 5 * 1800)

    def test_attributes_describe_only_a_current_decision(self):
        log = night.NightLog()
        self.assertEqual(log.attributes(0, str), {})
        log.add(0, inputs(), {"setpoint": 25.0, "fan": "medium", "reason": "偏冷"})
        self.assertEqual(log.attributes(60, str), {
            "夜间调控模式": "仅记录", "夜间调控时间": "0", "夜间调控理由": "偏冷",
            "夜间调控": "未调整（仅记录）· 建议 制热设定 25.0°C · 风档 medium"})
        log.add(1800, inputs(), {"setpoint": 24.5, "fan": "auto", "reason": "稳定"})
        self.assertEqual(log.attributes(1900, str)["夜间调控"], "维持现状")
        log.add(3600, inputs(), None, error="TimeoutError")
        self.assertEqual(log.attributes(3700, str)["夜间调控"], "未取得 · TimeoutError")
        log.add(5400, inputs(), {"setpoint": 24.5, "fan": "medium", "reason": "偏冷"}, source="local", applied=True)
        self.assertEqual(log.attributes(5500, str, "自动调控"), {
            "夜间调控模式": "自动调控", "夜间调控时间": "5400", "夜间调控理由": "偏冷",
            "夜间调控": "制热设定 24.5°C · 风档 medium"})
        log.add(7200, inputs(), {"setpoint": 24.5, "fan": "medium", "reason": "偏冷"}, why="已让出")
        self.assertEqual(log.attributes(7300, str, "已让出")["夜间调控"],
                         "未调整（已让出）· 建议 制热设定 24.5°C · 风档 medium")
        self.assertEqual(log.attributes(7200 + night.INTERVAL + night.FRESH + 1, str), {})
        # No row is added while heating is off, so a yield must outlive the last decision.
        self.assertEqual(log.attributes(7200 + 6 * 3600, str, "已让出"), {"夜间调控模式": "已让出"})
        self.assertEqual(log.attributes(7200 + 6 * 3600, str, "自动调控"), {})


class RecordOnlyCycleTests(unittest.IsolatedAsyncioTestCase):
    """night.ACTUATE = False keeps the earlier behaviour: ask, record, write nothing."""

    def setUp(self):
        switch = patch.object(sensor.night, "ACTUATE", False)
        switch.start()
        self.addCleanup(switch.stop)
        self.f = ScheduledTrip()
        self.c = self.f.controller
        self.c._trip = None
        self.f.state(sensor.CLIMATE, "heat", target_temp_low=24.5, target_temp_high=30, fan_mode="auto",
                     current_temperature=24, fan_modes=["auto", "low", "medium", "high"])
        self.f.state(sensor.ROOM, "20.8", unit_of_measurement="°C")
        self.f.state(sensor.AI, "Claude")
        self.c._ai_entities = lambda preferred: [ENTITY]
        self.c._display = ("等待离家", None, None, 0)
        self.saved = []
        self.c._night_store = SimpleNamespace(async_save=AsyncMock(side_effect=self.saved.append))
        self.answer = {"data": {"setpoint": 25, "fan": "medium", "reason": "卧室偏冷"}}
        self.f.calls.side_effect = lambda *args, **kw: self.answer

    async def cycle(self):
        await self.c._night_cycle(self.f.now, at(3))

    async def test_valid_answer_is_recorded_and_nothing_is_sent_to_the_thermostat(self):
        await self.cycle()
        (domain, service, data), kwargs = self.f.calls.await_args
        self.assertEqual((domain, service, data["entity_id"]), ("ai_task", "generate_data", ENTITY))
        self.assertNotIn("high", data["structure"]["fan"]["selector"]["select"]["options"])
        self.assertEqual(self.f.calls.await_count, 1)  # The only service call is the question itself.
        last = self.saved[-1]["decisions"][-1]
        self.assertEqual(last["proposal"], {"setpoint": 25.0, "fan": "medium", "reason": "卧室偏冷"})
        self.assertTrue(last["differs"])
        self.assertEqual((last["applied"], last["why"], last["source"]), (False, "仅记录", "ai"))
        self.assertEqual(self.c._night_mode(), "仅记录")
        self.assertIsNone(self.c._night_session)
        self.assertEqual(self.f.states[sensor.CLIMATE].attributes["target_temp_low"], 24.5)

    async def test_weather_adds_current_and_forecast_low_and_tolerates_a_failed_forecast(self):
        for forecast_fails in (False, True):
            with self.subTest(forecast_fails=forecast_fails):
                self.setUp()
                self.f.state(sensor.WEATHER, "cloudy", temperature=2.5, temperature_unit="°C")
                coldest = datetime.fromtimestamp(self.f.now + 7200, timezone.utc).isoformat()

                def reply(domain, service, data, **kw):
                    if domain == "weather":
                        if forecast_fails:
                            raise RuntimeError("no forecast")
                        return {sensor.WEATHER: {"forecast": [{"datetime": coldest, "temperature": -8}]}}
                    return self.answer

                self.f.calls.side_effect = reply
                await self.cycle()
                recorded = self.saved[-1]["decisions"][-1]["inputs"]
                self.assertEqual(recorded["outside_c"], 2.5)
                self.assertEqual(recorded.get("outside_low_until_wake_c"), None if forecast_fails else -8)
                self.assertEqual([c.args[:2] for c in self.f.calls.await_args_list],
                                 [("weather", "get_forecasts"), ("ai_task", "generate_data")])

    async def test_fahrenheit_weather_is_left_out(self):
        self.f.state(sensor.WEATHER, "cloudy", temperature=36, temperature_unit="°F")
        await self.cycle()
        self.assertIsNone(self.saved[-1]["decisions"][-1]["inputs"]["outside_c"])
        self.assertEqual(self.f.calls.await_count, 1)

    async def test_stale_outdoor_reading_is_omitted_even_when_the_forecast_is_available(self):
        self.f.state(sensor.WEATHER, "cloudy", temperature=6.0, temperature_unit="°C")
        now = self.f.now + 7201
        stamp = datetime.fromtimestamp(now + 3600, timezone.utc).isoformat()
        self.f.calls.return_value = {sensor.WEATHER: {"forecast": [{"datetime": stamp, "temperature": 1.0}]}}
        self.f.calls.side_effect = None
        self.assertEqual(await self.c._night_weather(now, now + 7200), (None, 1.0))

    async def test_answer_outside_the_limits_is_recorded_as_unusable(self):
        self.answer = {"data": {"setpoint": 26, "fan": "high", "reason": "更暖"}}
        await self.cycle()
        last = self.saved[-1]["decisions"][-1]
        self.assertIsNone(last["proposal"])
        self.assertEqual(last["error"], "回答超出本地限制")

    async def test_cloud_failure_only_costs_this_record(self):
        self.f.calls.side_effect = asyncio.TimeoutError()
        await self.cycle()
        self.assertEqual(self.saved[-1]["decisions"][-1]["error"], "TimeoutError")

    async def test_no_question_when_away_not_heating_stale_or_local_only(self):
        for name in ("away", "off", "stale", "partial", "local"):
            with self.subTest(name=name):
                self.setUp()
                if name == "away":
                    self.c._presence.state = "away"
                elif name == "off":
                    self.f.state(sensor.CLIMATE, "off")
                elif name == "stale":
                    self.f.now += night.FRESH + 1
                elif name == "partial":
                    self.f.state(sensor.CLIMATE, "heat", target_temp_low=24.5, fan_mode="auto")
                else:
                    self.c._ai_entities = lambda preferred: []
                await self.cycle()
                self.f.calls.assert_not_awaited()
                self.assertEqual(self.saved, [])


if __name__ == "__main__":
    unittest.main()


class FreshAirGuardTests(unittest.TestCase):
    def test_limits(self):
        def rec(want, minutes):
            return {"want": want, "since": 0}, minutes * 60
        for asked, state, record, room, expected in [
            ("off", "on", None, 21.49, "off"), ("off", "on", None, 21.5, "on"), ("on", "on", None, 20, "on"),
            (None, "on", None, 20, "on"), ("on", "off", None, 20, "off"), ("off", "off", None, 20, "off"),
            ("off", "off", rec("off", 88), 21.69, "off"), ("off", "off", rec("off", 88), 21.7, "on"),
            ("off", "off", rec("off", 89), 20, "on"), ("on", "off", rec("off", 30), 20, "on"),
            (None, "off", rec("off", 30), 20, "on"),
            ("off", "on", rec("on", 28), 20, "on"), ("off", "on", rec("on", 29), 21.49, "off"),
            ("off", "on", rec("on", 29), 21.5, "on"), ("on", "on", rec("on", 60), 20, "on"),
        ]:
            with self.subTest(asked=asked, state=state, record=record, room=room):
                record, now = record if record else (None, 0)
                self.assertEqual(night.erv_guard(asked, state=state, record=record, room=room, now=now), expected)

    def test_the_line_stays_half_a_degree_below_the_lower_edge(self):
        prefs = night.DEFAULTS.parse({"sleep_low": 23, "sleep_high": 24})
        off, on = {"want": "off", "since": 0}, {"want": "on", "since": 0}
        for record, state, minutes, room, expected in (
                (None, "on", 0, 22.49, "off"), (None, "on", 0, 22.5, "on"),
                (off, "off", 30, 22.69, "off"), (off, "off", 30, 22.7, "on"),
                (on, "on", 30, 22.49, "off"), (on, "on", 30, 22.5, "on")):
            with self.subTest(record=record, room=room):
                self.assertEqual(night.erv_guard("off", state=state, record=record, room=room, now=minutes * 60,
                                                 prefs=prefs), expected)
