"""Standalone synthetic tests for observation helpers. No HA or study services."""
import json
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from custom_components.bedroom_heat import observations
from custom_components.bedroom_heat.observations import HeatingObservation, forecast_attributes


T = 1_800_000_000


def stamp(value):
    parsed = datetime.fromisoformat(value)
    assert parsed.utcoffset() is not None
    return parsed.timestamp()


class ForecastTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="bedroom-heat-observations-")
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "synthetic #1.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("""CREATE TABLE forecasts (
            slot INTEGER PRIMARY KEY, origin INTEGER, due INTEGER, written REAL,
            status TEXT, data TEXT, scored_at REAL, result TEXT)""")
        self.control = ("heat", 24.5, "auto")
        self.payload = {"version": 1, "daylight": False, "control": self.control,
                        "forecasts": {"trend": 23.25, "ridge": 31, "persistence": 22}}
        self.db.execute("INSERT INTO forecasts VALUES (?,?,?,?,?,?,NULL,NULL)",
                        (T, T + 52, T + 1852, T + 53.5, "pending", json.dumps(self.payload)))
        self.db.commit()

    def read(self, **overrides):
        args = dict(now=T + 1802, control=self.control, daylight=False)
        return forecast_attributes(self.path, **(args | overrides))

    def test_actual_horizon_trend_only_and_no_writes(self):
        before = self.path.read_bytes()
        attrs = self.read()
        self.assertEqual(attrs["预计卧室温度_°C"], 23.25)
        self.assertEqual(stamp(attrs["预测到期"]), T + 1852)
        self.assertEqual(stamp(attrs["预测签发"]), T + 53.5)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(self.read(now=T + 53), {})
        self.assertEqual(self.read(now=T + 1852), {})

    def test_reject_changed_controls_and_restored_target(self):
        for args in (dict(control=("off", 24.5, "auto")), dict(control=("heat", 24, "auto")),
                     dict(control=("heat", 24.5, "low")), dict(invalidated_at=T + 53)):
            with self.subTest(args=args):
                self.assertEqual(self.read(**args), {})
        self.assertTrue(self.read(invalidated_at=T + 51))

    def test_sunrise_and_missing_sun_do_not_hide_the_issued_trend(self):
        for daylight in (True, None):
            self.assertEqual(self.read(daylight=daylight)["预计卧室温度_°C"], 23.25)

    def test_reader_does_not_create_sidecars_in_wal_mode(self):
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.close()
        before = sorted(self.path.parent.iterdir())
        self.read()
        self.assertEqual(sorted(self.path.parent.iterdir()), before)

    def test_skipped_latest_and_invalid_payload_never_expose_an_estimate(self):
        for patch in ({"forecasts": {"trend": float("inf")}}, {"forecasts": []},
                      {"control": ["heat", True, "auto"]}, {"forecasts": {"trend": True}}):
            self.db.execute("UPDATE forecasts SET data=?", (json.dumps(self.payload | patch),))
            self.db.commit()
            self.assertEqual(self.read(), {})
        self.db.execute("UPDATE forecasts SET data=?", (json.dumps(self.payload),))
        self.db.execute("INSERT INTO forecasts VALUES (?,?,?,?,?,?,NULL,NULL)",
                        (T + 1800, T + 1800, T + 3600, T + 1801, "skipped", "{}"))
        self.db.commit()
        self.assertEqual(self.read(), {})

    def test_invalid_issue_times_and_missing_database(self):
        for written, due in [(T + 51, T + 1852), (T + 142, T + 1852),
                             (T + 53, T + 1800), (float("inf"), T + 1852)]:
            self.db.execute("UPDATE forecasts SET written=?, due=?", (written, due))
            self.db.commit()
            self.assertEqual(self.read(now=T + 200), {})
        self.path = self.path.with_suffix(".missing")
        self.assertEqual(self.read(), {})
        self.assertFalse(self.path.exists())


class ObservationTests(unittest.TestCase):
    def start(self, **options):
        args = dict(source="scheduled", instance_id="test-trip", started_at=T,
                    target=24, eta=T + 2400, band="22–23", lead=40,
                    room=22.5, room_at=T - 30, conditions={"fan": "auto", "outside": -3})
        return HeatingObservation.start(**(args | options))

    def test_low_temp_first_21_uses_post_ack_bedroom_reports(self):
        active = self.start(source="low_temp")
        active.readback(24, T + 60, now=T + 60, room=24, room_at=T + 59)
        active.observe(20.99, T + 65, now=T + 65)
        active.observe(21, T + 75, now=T + 75)
        active = HeatingObservation.from_dict(active.to_dict())
        active.observe(23.5, T + 120, now=T + 120)
        end = active.finish(now=T + 120, reason="end")
        self.assertEqual(end.get("time_to_21_s"), 15)
        self.assertEqual(stamp(end["first_21_at"]), T + 75)
        self.assertEqual(end["time_to_23_5_s"], 60)

    def test_reading_after_delayed_ack_is_evidence_but_cannot_backfill_a_baseline(self):
        active = self.start(source="low_temp")
        active.readback(24, T, now=T + 45, room=21, room_at=T + 40, living=22, living_at=T + 35)
        active.observe(21.4, T + 1800, now=T + 1800)
        active.observe_living(22.5, T + 1800, now=T + 1800)
        self.assertIsNone(active.delta_30m)
        self.assertIsNone(active.living_delta_30m)
        self.assertEqual(active.first_21_at, T + 40)

    def test_21_at_ack_is_zero_only_for_low_temp(self):
        for source, expected in (("scheduled", None), ("low_temp", 0)):
            with self.subTest(source=source):
                active = self.start(source=source)
                active.readback(24, T, now=T, room=23.5, room_at=T)
                end = active.finish(now=T, reason="end")
                self.assertEqual(end["time_to_21_s"], expected)
                self.assertEqual(end["time_to_23_5_s"], 0)

    def test_old_active_run_only_tracks_first_21_if_no_prior_observations(self):
        legacy = dict(source="low_temp", instance_id="cold", started_at=T,
                      target=24, readback_at=T, start_room=20, start_room_at=T - 1)
        for prior, expected in (({}, 120), (dict(last_room=20, last_room_at=T + 60), None)):
            with self.subTest(prior=prior):
                active = HeatingObservation.from_dict(legacy | prior)
                active = HeatingObservation.from_dict(active.to_dict())
                active.observe(23.5, T + 120, now=T + 120)
                end = active.finish(now=T + 120, reason="end")
                self.assertEqual(end["time_to_21_s"], expected)
                self.assertEqual(end["time_to_23_5_s"], 120)
                self.assertIsNone(end["living_delta_30m"])

    def test_living_nearest_actual_report_and_independent_clocks_survive_restart(self):
        active = self.start(source="low_temp")
        ack = T + 900
        active.readback(24, ack, now=ack, room=20, room_at=ack, living=22, living_at=ack - 5)
        active.observe_living(24, ack + 1500, now=ack + 1500)
        self.assertEqual(active.living_delta_30m, 2)
        active.observe_living(21.75, ack + 1790, now=ack + 1790)
        active = HeatingObservation.from_dict(json.loads(json.dumps(active.to_dict())))
        self.assertFalse(active.observe_living(25, ack + 1789, now=ack + 1791))
        self.assertFalse(active.observe_living(25, ack + 1790, now=ack + 1791))
        active.observe_living(25, ack + 1810, now=ack + 1810)
        active.observe(20.5, ack + 1800, now=ack + 1810)
        self.assertEqual((active.delta_30m, active.living_delta_30m), (0.5, -0.25))
        with self.assertRaises(ValueError):
            active.finish(now=ack + 1801, reason="early")
        end = active.finish(now=ack + 1810, reason="end")
        self.assertEqual(end["living_delta_30m"], -0.25)
        self.assertEqual(stamp(end["start_living_at"]), ack - 5)
        self.assertEqual(stamp(end["living_30m_at"]), ack + 1790)
        self.assertEqual(stamp(end["last_living_at"]), ack + 1810)
        self.assertIsNone(end["first_21_at"])

    def test_active_encoding_is_legacy_readable_even_across_rollback_reports(self):
        legacy_fields = set("""source instance_id started_at target eta band lead conditions
            requested_room requested_room_at coverage_gap start_room start_room_at readback_at
            first_23_5_at gap_at_first_23_5 last_room last_room_at room_30m room_30m_at""".split())
        active = self.start(source="low_temp")
        active.readback(24, T, now=T, room=20, room_at=T)
        encoded = active.to_dict()
        self.assertEqual(set(encoded), legacy_fields)
        self.assertIn("_bedroom_heat_observations", encoded["conditions"])
        original = json.dumps(encoded)
        restored = HeatingObservation.from_dict(encoded)
        self.assertEqual(json.dumps(encoded), original)
        self.assertEqual(restored.conditions, {"fan": "auto", "outside": -3})
        self.assertEqual(restored.finish(now=T, reason="end")["conditions"], restored.conditions)
        # v1.1 preserves conditions but advances the last accepted bedroom report.
        encoded.update(last_room=21.2, last_room_at=T + 40)
        upgraded = HeatingObservation.from_dict(encoded)
        upgraded.observe(23.5, T + 90, now=T + 90)
        end = upgraded.finish(now=T + 90, reason="end")
        self.assertIsNone(end["time_to_21_s"])
        self.assertEqual(end["time_to_23_5_s"], 90)

    def test_living_rejects_invalid_evidence_and_never_interpolates(self):
        active = self.start()
        self.assertFalse(active.observe_living(22, T, now=T))
        active.readback(24, T, now=T, living=22, living_at=T)
        for value, report, now in ((23, -1, 0), (23, 1500, 1499), (23, 1500, 2101),
                                   (float("nan"), 1500, 1500), (float("inf"), 1500, 1500),
                                   (True, 1500, 1500), ("23", 1500, 1500)):
            with self.subTest(value=value, report=report, now=now):
                self.assertFalse(active.observe_living(value, T + report, now=T + now))
        active.observe_living(21, T + 1499, now=T + 1499)
        active.observe_living(23, T + 2101, now=T + 2101)
        self.assertIsNone(active.living_delta_30m)
        for value, when in ((float("nan"), T), (True, T), (22, T - 601), (22, T + 1)):
            with self.subTest(value=value, when=when):
                active = self.start()
                active.readback(24, T, now=T, living=value, living_at=when)
                active.observe_living(22, T + 2100, now=T + 2100)
                end = active.finish(now=T + 2100, reason="end")
                self.assertEqual(stamp(end["living_30m_at"]), T + 2100)
                self.assertIsNone(end["start_living_at"])
                self.assertIsNone(active.living_delta_30m)

    def test_restart_preserves_first_readback_first_crossing_and_nearest_delta(self):
        active = self.start()
        self.assertFalse(active.readback(24.5, T + 2, now=T + 2))
        self.assertTrue(active.readback(24, T + 5, now=T + 8, room=22.5, room_at=T - 30))
        self.assertTrue(active.observe(23.5, T + 1600, now=T + 1602))
        active = HeatingObservation.from_dict(json.loads(json.dumps(active.to_dict(), allow_nan=False)))
        self.assertFalse(active.readback(24, T + 15, now=T + 18))
        self.assertTrue(active.observe(23.6, T + 1810, now=T + 1820))
        active.observe(23.55, T + 1900, now=T + 1901)
        active.observe(23.4, T + 2390, now=T + 2405)
        summary = active.finish(now=T + 2405, reason="arrival", scheduled_evaluation=True)
        self.assertEqual(summary["instance_id"], "test-trip")
        self.assertEqual((summary["source"], summary["reason"]), ("scheduled", "arrival"))
        self.assertEqual((summary["lead"], summary["band"], summary["elapsed_s"]), (40, "22–23", 2400))
        self.assertEqual(stamp(summary["eta"]), T + 2400)
        self.assertEqual(stamp(summary["readback_at"]), T + 5)
        self.assertEqual(stamp(summary["first_23_5_at"]), T + 1600)
        self.assertEqual(summary["threshold_status"], "reached")
        self.assertEqual(summary["conditions"], {"fan": "auto", "outside": -3})
        self.assertEqual(stamp(summary["start_room_at"]), T - 30)
        self.assertEqual(stamp(summary["room_30m_at"]), T + 1810)
        self.assertAlmostEqual(summary["delta_30m"], 1.1)
        self.assertEqual(summary["scheduled_room"], 23.4)

    def test_no_pre_start_future_duplicate_stale_or_out_of_order_evidence(self):
        active = self.start(room_at=T - 601)
        for reading, reported, now in [(24, T - 1, T), (24, T + 100, T), (24, T + 10, T + 611),
                                      (float("nan"), T + 500, T + 501)]:
            self.assertFalse(active.observe(reading, reported, now=now))
        self.assertFalse(active.readback(24, T - 1, now=T))
        self.assertFalse(active.readback(24, T + 1, now=T + 602))
        self.assertTrue(active.readback(24, T + 5, now=T + 5))
        self.assertTrue(active.observe(22.5, T + 600, now=T + 601))
        self.assertFalse(active.observe(24, T + 600, now=T + 604))
        self.assertFalse(active.observe(24, T + 599, now=T + 604))
        active.observe(23, T + 2400, now=T + 2400)
        end = active.finish(now=T + 2400, reason="stop")
        self.assertIsNone(end["start_room"])
        self.assertIsNone(end["first_23_5_at"])
        self.assertEqual(stamp(end["readback_at"]), T + 5)
        self.assertIsNone(end["room_30m_at"])
        self.assertIsNone(end["delta_30m"])
        self.assertEqual(end["end_room"], 23)
        self.assertIsNone(end["scheduled_room"])

    def test_disjoint_half_hour_window_and_expired_arrival(self):
        active = self.start()
        active.readback(24, T, now=T, room=22.5, room_at=T)
        active.observe(23.3, T + 1499, now=T + 1499)
        active.observe(23.5, T + 2101, now=T + 2101)
        summary = active.finish(now=T + 3100, reason="late", scheduled_evaluation=True)
        self.assertIsNone(summary["delta_30m"])
        self.assertIsNone(summary["end_room"])
        self.assertIsNone(summary["scheduled_room"])

    def test_delayed_ack_restarts_clock_and_uses_its_own_baseline(self):
        active = self.start(room=24, room_at=T)
        self.assertFalse(active.observe(24, T + 700, now=T + 701))
        pending = active.finish(now=T + 720, reason="no acknowledgement")
        self.assertIsNone(pending["elapsed_s"])
        self.assertIsNone(pending["time_to_23_5_s"])
        self.assertIsNone(pending["delta_30m"])
        self.assertEqual(pending["threshold_status"], "missing")
        active.readback(24, T + 800, now=T + 801, room=22, room_at=T + 790)
        self.assertFalse(active.observe(24, T + 799, now=T + 801))
        active.observe(23.5, T + 850, now=T + 852)
        active.observe(24.5, T + 1800, now=T + 1800)
        active.observe(22.9, T + 2600, now=T + 2601)
        result = active.finish(now=T + 2605, reason="done")
        self.assertEqual((result["elapsed_s"], result["time_to_23_5_s"]), (1805, 50))
        self.assertEqual(result["start_room"], 22)
        self.assertEqual(stamp(result["room_30m_at"]), T + 2600)
        self.assertAlmostEqual(result["delta_30m"], .9)

    def test_gap_prevents_not_reached_even_after_restart_and_a_fresh_end(self):
        active = self.start()
        active.readback(24, T, now=T, room=22, room_at=T)
        active.observe(22.4, T + 605, now=T + 605)
        active = HeatingObservation.from_dict(json.loads(json.dumps(active.to_dict())))
        active.observe(23, T + 610, now=T + 611)
        result = active.finish(now=T + 615, reason="done")
        self.assertTrue(result["coverage_gap"])
        self.assertEqual(result["threshold_status"], "missing")
        self.assertIsNone(result["time_to_23_5_s"])
        self.assertEqual(result["end_room"], 23)

    def test_pre_ack_baseline_cannot_prove_threshold_and_stale_ack_room_is_missing(self):
        active = self.start()
        active.readback(24, T + 400, now=T + 405, room=24, room_at=T + 390)
        summary = active.finish(now=T + 420, reason="done")
        self.assertEqual(summary["start_room"], 24)
        self.assertIsNone(summary["first_23_5_at"])
        self.assertIsNone(summary["time_to_23_5_s"])
        active = self.start()
        active.readback(24, T + 700, now=T + 705, room=24, room_at=T)
        self.assertIsNone(active.finish(now=T + 706, reason="done")["start_room"])

    def test_missing_interrupted_not_reached_and_genuine_zero(self):
        active = self.start(source="low_temp", target=25, eta=None, lead=None, band=None)
        self.assertTrue(active.readback(25, T + 5, now=T + 10))
        summary = active.finish(now=T + 7, reason="no room")
        self.assertEqual(summary["threshold_status"], "missing")
        self.assertIsNone(summary["time_to_23_5_s"])
        active.observe(23, T + 30, now=T + 31)
        summary = active.finish(now=T + 32, reason="manual", interrupted=True)
        self.assertEqual(summary["threshold_status"], "interrupted")
        self.assertTrue(summary["interrupted"])
        self.assertEqual(summary["source"], "low_temp")
        self.assertIsNone(summary["scheduled_room"])
        summary = active.finish(now=T + 32, reason="ended")
        self.assertEqual(summary["threshold_status"], "not_reached")
        self.assertIsNone(summary["time_to_23_5_s"])
        active = self.start(room=23.5, room_at=T)
        active.readback(24, T, now=T, room=23.5, room_at=T)
        active.observe(23.5, T + 1800, now=T + 1800)
        summary = active.finish(now=T + 1800, reason="ended")
        self.assertEqual(summary["time_to_23_5_s"], 0)
        self.assertEqual(summary["delta_30m"], 0)


class RecoveryTests(unittest.TestCase):
    band = "22–23"

    def test_nondefault_recovery_uses_its_own_threshold_and_matching_household_settings(self):
        rows = []
        for day in range(3):
            t = T + day * 86400
            active = HeatingObservation.start(
                source="scheduled", instance_id=str(day), started_at=t, target=25, band=self.band,
                conditions={"home_c": 25.0, "away_c": 20.0, "room_goal_c": 24.5})
            active.readback(25, t, now=t, room=23.5, room_at=t)
            self.assertEqual(active.finish(now=t, reason="preliminary")["threshold_status"], "not_reached")
            active.observe(24.5, t + 300, now=t + 300)
            active = HeatingObservation.from_dict(json.loads(json.dumps(active.to_dict())))
            summary = active.finish(now=t + 360, reason="end")
            self.assertEqual(summary["time_to_goal_s"], 300)
            self.assertEqual(summary["time_to_23_5_s"], 0)
            rows.append(summary | {"recovery_clean": True})
        self.assertEqual(self.forecast(rows)["run_count"], 0)
        snapshot = observations.recovery_forecast(
            rows, instance_id="new", requested_at=T + 5 * 86400, band=self.band, home=25, away=20)
        self.assertEqual(snapshot["forecast_minutes"], 5)

    def run_summary(self, day, minutes, *, gap=False, tail_gap=False):
        start = T + day * 86400
        ack = start + 120
        active = HeatingObservation.start(source="scheduled", instance_id=str(day), band=self.band,
                                          started_at=start, target=24)
        if minutes == "unconfirmed":
            summary = active.finish(now=ack + 60, reason="no readback")
        else:
            active.readback(24, ack, now=ack, room=23.5 if minutes == 0 else 22.4, room_at=ack)
            duration = 40 if minutes is None else minutes
            end = ack + duration * 60
            if not gap:
                for t in range(ack + 300, end, 300):
                    active.observe(23.0, t, now=t)
            active.observe(23.2 if minutes is None else 23.5, end, now=end)
            summary = active.finish(now=end + (900 if tail_gap else 0), reason="end")
        return summary | {"recovery_clean": True}

    def forecast(self, history, day=20):
        return observations.recovery_forecast(history, instance_id=str(day), band=self.band,
                                              requested_at=T + day * 86400)

    def test_past_same_band_only_and_absolute_error_uses_frozen_forecast(self):
        runs = [self.run_summary(i, n) for i, n in enumerate((15, 20, 30))]
        other = self.run_summary(5, 90)
        history = runs[::-1] + [runs[0], other | {"band": "cold"},
                                other | {"source": "low_temp"}, self.run_summary(21, 5)]
        snapshot = self.forecast(history)
        self.assertEqual((snapshot["run_count"], snapshot["sample_size"]), (3, 3))
        self.assertEqual(snapshot["forecast_minutes"], 20)
        history.append(self.run_summary(19, 120))
        outcome = self.run_summary(20, 15)
        self.assertEqual(observations.recovery_error_minutes(snapshot, outcome), 5)
        for change in ({"instance_id": "other"}, {"band": "cold"}, {"source": "low_temp"},
                       {"recovery_clean": False}, {"interrupted": True}):
            self.assertIsNone(observations.recovery_error_minutes(snapshot, outcome | change))
        self.assertIsNone(observations.recovery_error_minutes(snapshot, self.run_summary(20, None)))
        self.assertIsNone(observations.recovery_error_minutes(self.forecast([]), outcome))

    def test_measurement_gap_spanning_ack_blocks_recovery_sample(self):
        active = HeatingObservation.start(source="scheduled", instance_id="gappy", band=self.band,
                                          started_at=T - 600, target=24)
        active.readback(24, T, now=T, room=22.5, room_at=T - 500)
        active.observe(23.5, T + 500, now=T + 500)
        run = active.finish(now=T + 510, reason="end") | {"recovery_clean": True}
        self.assertEqual(self.forecast([run])["missing_count"], 1)
        self.assertEqual(run["threshold_status"], "reached")

    def test_measured_zero_and_prospective_cutoff(self):
        runs = [self.run_summary(i, 0) for i in range(3)]
        future = self.run_summary(22, 10)
        runs.append(future | {"ended_at": self.run_summary(20, 20)["started_at"]})
        snapshot = self.forecast(runs)
        self.assertEqual((snapshot["sample_size"], snapshot["forecast_minutes"]), (3, 0))
        outcome = self.run_summary(20, 0)
        self.assertEqual(observations.recovery_error_minutes(snapshot, outcome), 0)
        late = snapshot | {"requested_at": outcome["ended_at"]}
        self.assertIsNone(observations.recovery_error_minutes(late, outcome))

    def test_legacy_scheduled_rows_keep_their_recovery_measurements(self):
        runs = []
        for day, minutes in enumerate((10, 20, 30)):
            ack = T + day * 86400
            crossing = ack + minutes * 60
            row = dict(source="scheduled", instance_id=str(day), target=24, band=self.band,
                       started_at=ack, readback_at=ack, start_room=22, start_room_at=ack,
                       last_room=23.5, last_room_at=crossing, first_23_5_at=crossing,
                       gap_at_first_23_5=False)
            active = HeatingObservation.from_dict(row)
            active = HeatingObservation.from_dict(active.to_dict())
            run = active.finish(now=crossing, reason="end")
            self.assertIsNone(run["first_21_at"])
            self.assertIsNone(run["living_delta_30m"])
            # Supply only the original summary fields the recovery reader consumes.
            fields = ("source", "target", "band", "instance_id", "interrupted", "started_at",
                      "ended_at", "readback_at", "start_room", "start_room_at", "first_23_5_at",
                      "threshold_status", "coverage_gap", "gap_at_first_23_5")
            runs.append({key: run[key] for key in fields} | {"recovery_clean": True})
        self.assertEqual(self.forecast(runs)["forecast_minutes"], 20)

    def test_censored_and_missing_remain_in_consecutive_window(self):
        history = [self.run_summary(i, n) for i, n in enumerate((10, 20, 40, None, "unconfirmed"))]
        snapshot = self.forecast(history)
        self.assertEqual((snapshot["sample_size"], snapshot["censored_count"],
                          snapshot["missing_count"], snapshot["run_count"]), (3, 1, 1, 5))
        self.assertEqual(snapshot["forecast_minutes"], 40)
        history.append(self.run_summary(5, 32, gap=True))
        self.assertIsNone(self.forecast(history)["forecast_minutes"])
        history.extend(self.run_summary(i, "unconfirmed") for i in range(6, 13))
        snapshot = self.forecast(history)
        self.assertEqual((snapshot["sample_size"], snapshot["run_count"]), (0, 10))
        self.assertIsNone(snapshot["forecast_minutes"])

    def test_only_explicitly_unassisted_observations_can_supply_a_duration(self):
        runs = [self.run_summary(i, 25) for i in range(5)]
        for run in runs[:2]:  # parent marked manual / AI or mixed provenance
            run["recovery_clean"] = False
        del runs[2]["recovery_clean"]
        snapshot = self.forecast(runs)
        self.assertEqual((snapshot["sample_size"], snapshot["missing_count"],
                          snapshot["run_count"]), (2, 1, 3))
        self.assertIsNone(snapshot["forecast_minutes"])

    def test_coverage_through_first_crossing_survives_later_sensor_outage(self):
        runs = [self.run_summary(i, n, tail_gap=True) for i, n in enumerate((10, 20, 30))]
        self.assertTrue(all(run["coverage_gap"] for run in runs))
        snapshot = self.forecast(runs)
        self.assertEqual(snapshot["forecast_minutes"], 20)
        self.assertIsNone(observations.recovery_error_minutes(snapshot, self.run_summary(20, 30, gap=True)))
        self.assertEqual(observations.recovery_error_minutes(snapshot, self.run_summary(20, 30, tail_gap=True)), 10)


if __name__ == "__main__":
    unittest.main()
