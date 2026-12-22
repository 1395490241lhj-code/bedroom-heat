"""Offline policy checks for the optional speed and return-time controls."""
from dataclasses import replace
from datetime import datetime, timezone
import unittest

from custom_components.bedroom_heat.home_humidity import HomeBoost, humidity_window
from custom_components.bedroom_heat.humidifier_core import Reading

START = datetime(2026, 1, 5, 10, tzinfo=timezone.utc).timestamp()
THREE, FOUR, FIVE = "manual_3", "manual_4", "manual_5"
UNIT = Reading(True, True, THREE, 55, 52, 1, 70, (THREE, FOUR, FIVE))


def plan(fan, minute, mode=THREE, room=39, limit=48, *, reading=None, reported=None, raise_ok=True):
    at = START + 60 * minute
    return fan.decide(reading or replace(UNIT, mode=mode), at, room, at if reported is None else reported,
                      limit, raise_ok)


class BoostTests(unittest.TestCase):
    def fourth(self):
        fan, first = plan(HomeBoost(), 0)
        self.assertEqual(first.reason, "boost_watch")
        fan, request = plan(fan, 10)
        self.assertEqual(request.mode, FOUR)
        return fan.request(UNIT, request.mode, START + 600)

    def test_wait_for_distinct_readings_and_confirmed_speed(self):
        fan, _ = plan(HomeBoost(), 0)
        for minute, reported in [(10, START), (11, START + 660), (20, START + 1200)]:
            fan, d = plan(fan, minute, reported=reported)
            self.assertIsNone(d.mode)
        fan, d = plan(fan, 21)
        self.assertEqual(d.mode, FOUR)
        fan = self.fourth()
        for minute in (11, 13, 17):
            fan, d = plan(fan, minute)
            self.assertIsNone(d.mode)
        for minute in (18, 25, 32):
            fan, d = plan(fan, minute, FOUR)
            self.assertIsNone(d.mode)
        self.assertEqual(plan(fan, 33, FOUR)[1].mode, FIVE)

    def test_warmup_restart_and_ordered_reduction(self):
        fan, _ = plan(self.fourth(), 10, FOUR)
        fan, _ = plan(fan, 20, FOUR)
        fan, up = plan(fan, 25, FOUR)
        self.assertEqual(up.mode, FIVE)
        fan = fan.request(replace(UNIT, mode=FOUR), FIVE, START + 1500)
        fan, down = plan(fan, 26, FIVE, 43)
        self.assertEqual(down.mode, FOUR)
        fan = fan.request(replace(UNIT, mode=FIVE), FOUR, START + 1560)
        fan, d = plan(fan, 27, FIVE, 48)
        self.assertIsNone(d.mode)
        loaded = HomeBoost.load(fan.saved(), START + 1680)
        self.assertEqual(plan(loaded, 28, FOUR, 48)[1].mode, THREE)

    def test_takeover_or_changed_owner_never_restores(self):
        for change in (dict(mode=FIVE), dict(mode="sleep"), dict(on=False), dict(target=54),
                       dict(user_at=START + 700), dict(mode="auto")):
            fan, _ = plan(self.fourth(), 10, FOUR)
            state = replace(replace(UNIT, mode=FOUR), **change)
            fan, d = plan(fan, 12, room=49, reading=state)
            self.assertFalse(fan.active)
            self.assertEqual(d.reason, "hold")
            self.assertIsNone(d.mode)

    def test_cold_cap_prevents_raise_and_ends_existing_boost(self):
        for cap in (None, 40, 43):
            fan, _ = plan(HomeBoost(), 0, room=42, limit=cap)
            fan, d = plan(fan, 10, room=42, limit=cap)
            self.assertIsNone(d.mode)
            self.assertEqual(plan(self.fourth(), 11, FOUR, 43, cap)[1].mode, THREE)

    def test_stale_data_and_bedtime(self):
        fan, _ = plan(HomeBoost(), 0)
        self.assertIsNone(plan(fan, 10, raise_ok=False)[1].mode)
        self.assertEqual(plan(self.fourth(), 11, FOUR, None)[1].mode, THREE)
        self.assertEqual(plan(self.fourth(), 11, FOUR, limit=None)[1].mode, THREE)
        for mode in ("sleep", "auto", "manual_1", "manual_2", FOUR, FIVE):
            self.assertIsNone(plan(HomeBoost(), 0, mode)[1])

    def test_invalid_store_or_restart_does_not_credit_old_timer(self):
        fan, _ = plan(HomeBoost(), 0)
        self.assertIsNone(plan(HomeBoost.load(fan.saved(), START + 600), 10)[1].mode)
        for data in ([], None, {"gear": FOUR}, {"pending": FIVE}, {"pending": 3}, {"target": 101},
                     {"gear": FIVE, "target": 55, "at": float("nan")}):
            self.assertEqual(HomeBoost.load(data, START), HomeBoost())

    def test_failed_restore_limited_retries(self):
        fan, _ = plan(self.fourth(), 11, FOUR, 49)
        reading = replace(UNIT, mode=FOUR, reported_at=START + 660)
        fan = fan.request(reading, THREE, START + 660)
        self.assertIsNone(plan(fan, 12, room=49, reading=reading)[1].mode)
        self.assertEqual(plan(fan, 13, room=49, reading=reading)[1].mode, THREE)
        fan = fan.request(reading, THREE, START + 780)
        for minute in (14, 16, 50):
            self.assertIsNone(plan(fan, minute, room=49, reading=reading)[1].mode)
        fresh = replace(reading, reported_at=START + 3010)
        self.assertEqual(plan(fan, 51, room=49, reading=fresh)[1].mode, THREE)


class ReturnWindowTests(unittest.TestCase):
    def window(self, minute, due, water=60, last=None, left=START):
        now = START + 60 * minute
        return humidity_window(datetime.fromtimestamp(now, timezone.utc), left, due, water, last)

    def test_amount_bands_and_advance(self):
        due = START + 120 * 60
        for level, lead in [(100, 60), (50.01, 60), (50, 30), (21, 30), (20, 0), (0, 0), (None, 0)]:
            before = self.window(119 - lead, due, level)
            self.assertTrue(before.saving)
            self.assertEqual(before.end, due - lead * 60)
            self.assertFalse(self.window(120 - lead, due, level).saving)

    def test_held_end_changes_only_with_new_trip_or_reschedule(self):
        due = START + 7200
        released = self.window(60, due)
        self.assertFalse(self.window(61, due, 20, list(released.release)).saving)
        self.assertTrue(self.window(61, due + 3600, 20, released.release).saving)
        self.assertTrue(self.window(61, due, 20, released.release, START + 3600).saving)

    def test_legacy_deadline_valid_late_eta_and_malformed_resume(self):
        for eta in (None, float("nan"), START, START + 37 * 3600):
            self.assertTrue(self.window(419, eta).saving)
            self.assertFalse(self.window(420, eta).saving)
        self.assertTrue(self.window(421, START + 9 * 3600).saving)
        self.assertFalse(self.window(720, START + 15 * 3600).saving)
        for bad in (False, [], [START, START + 7200, 1], [START, START + 7200, None]):
            self.assertTrue(self.window(80, START + 7200, 20, bad).saving)
