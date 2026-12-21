"""Standalone offline checks: python3 -B -m unittest test_humidifier_core."""
import unittest

from custom_components.bedroom_heat.humidifier_core import Decision, HumidifierCore, Reading
from custom_components.bedroom_heat.humidity_policy import Cap

M = 60


def r(target, *, mode="auto", on=True, available=True):
    return Reading(available, on, mode, target, 50.0, 1, 70)


def running(owner=55):
    core = HumidifierCore("humidifier.a")
    core.start(r(owner), 0)
    return core


class OwnershipTests(unittest.TestCase):
    def test_missing_or_out_of_range_target_cannot_trigger_a_write_or_retry(self):
        core = running()
        core.sending(50, 0, retry=False)
        for reading in (r(None), r(90), r(-1), Reading(True, True, "auto", 55, 42, 60, 40)):
            with self.subTest(reading=reading):
                self.assertIsNone(core.observe(reading, 180))
                self.assertIsNone(core.decide(reading, 50, 180, writable=True).send)
                self.assertEqual(core.owner, 55)
        self.assertEqual(core.decide(r(55), 50, 181, writable=True).send, 50)

    def test_bad_stored_cap_cannot_break_loading_or_leak_a_previous_owner(self):
        saved = running().to_dict()
        saved["cap"] = []
        self.assertIsNone(HumidifierCore("humidifier.a", saved).owner)

    def test_cap_below_owner_is_written_once_and_confirmed(self):
        core = running()
        self.assertEqual(core.owner, 55)
        self.assertEqual(core.decide(r(55), 55, 0, writable=True), Decision("steady"))
        self.assertEqual(core.decide(r(55), 50, 0, writable=True), Decision("lower", send=50))
        core.sending(50, 0, retry=False)
        self.assertEqual(core.observe(r(50), 5), "confirmed")
        self.assertEqual(core.decide(r(50), 50, 10 * M, writable=True), Decision("steady"))
        self.assertEqual(core.owner, 55)

    def test_owner_above_the_cap_is_pushed_back_after_30_minutes(self):
        core = running()
        core.sending(50, 0, retry=False)
        core.observe(r(50), 5)
        self.assertEqual(core.observe(r(60), 100), "owner")
        self.assertEqual(core.owner, 60)
        self.assertEqual(core.decide(r(60), 50, 100 + 30 * M - 1, writable=True), Decision("hold"))
        self.assertEqual(core.decide(r(60), 50, 100 + 30 * M, writable=True), Decision("lower", send=50))

    def test_owner_below_the_cap_is_kept_and_a_cap_rise_restores_the_owner(self):
        core = running()
        self.assertEqual(core.observe(r(45), 100), "owner")
        self.assertEqual(core.decide(r(45), 45, 100 + 60 * M, writable=True), Decision("steady"))
        core = running()
        core.sending(45, 0, retry=False)
        core.observe(r(45), 5)
        self.assertEqual(core.decide(r(45), 55, 10 * M, writable=True), Decision("restore", send=55))

    def test_writes_are_spaced_and_a_new_target_replaces_a_pending_retry(self):
        core = running()
        core.sending(50, 0, retry=False)
        self.assertEqual(core.decide(r(55), 45, 10 * M - 1, writable=True), Decision("spacing"))
        self.assertEqual(core.decide(r(55), 45, 10 * M, writable=True), Decision("lower", send=45))

    def test_unconfirmed_command_is_tried_twice_then_left_until_the_target_changes(self):
        core = running()
        core.sending(50, 0, retry=False)
        self.assertEqual(core.decide(r(55), 50, 119, writable=True), Decision("waiting_echo"))
        self.assertEqual(core.decide(r(55), 50, 120, writable=True), Decision("retry", send=50, retry=True))
        core.sending(50, 120, retry=True)
        self.assertEqual(core.decide(r(55), 50, 240, writable=True), Decision("gave_up", gave_up=50))
        self.assertEqual(core.decide(r(55), 50, 3600, writable=True), Decision("gave_up"))
        self.assertEqual(core.decide(r(55), 45, 3600, writable=True), Decision("lower", send=45))

    def test_late_echoes(self):
        core = running()
        core.sending(50, 0, retry=False)
        self.assertEqual(core.observe(r(50), 90), "confirmed")          # a timeout is still a success
        self.assertEqual(core.decide(r(50), 50, 120, writable=True), Decision("steady"))
        core = running()
        core.sending(50, 0, retry=False)
        self.assertEqual(core.observe(r(60), 10), "owner")
        self.assertEqual(core.observe(r(50), 20), "late_echo")          # does not end the hold
        self.assertEqual((core.owner, core.holding(20)), (60, True))
        self.assertEqual(core.decide(r(50), 60, 10 + 30 * M, writable=True), Decision("restore", send=60))

    def test_only_the_latest_command_confirms_and_old_values_then_belong_to_the_owner(self):
        core = running()
        core.sending(50, 0, retry=False)
        core.sending(45, 10 * M, retry=False)
        self.assertEqual(core.observe(r(50), 10 * M + 10), "own_echo")
        self.assertEqual(core.observe(r(45), 10 * M + 20), "confirmed")
        self.assertEqual(core.observe(r(50), 10 * M + 30), "owner")
        self.assertEqual(core.owner, 50)

    def test_own_values_expire_15_minutes_after_the_last_send(self):
        core = running()
        core.sending(50, 0, retry=False)
        core.sending(50, 120, retry=True)
        core.decide(r(55), 50, 240, writable=True)                       # gives up
        self.assertEqual(core.observe(r(50), 120 + 15 * M + 1), "owner")

    def test_device_must_stay_in_auto_for_30_minutes_after_leaving_it(self):
        for leave in (r(55, mode="manual_3"), r(55, mode="sleep"), r(55, on=False)):
            with self.subTest(leave=leave):
                core = running()
                core.observe(leave, 0)
                self.assertEqual(core.decide(leave, 50, 0, writable=True), Decision("device_off_auto"))
                core.observe(r(55), 60)
                self.assertEqual(core.decide(r(55), 50, 60 + 30 * M - 1, writable=True), Decision("device_wait"))
                core.observe(r(55, mode=None), 120)                      # unknown mode: no new wait, no write
                self.assertEqual(core.decide(r(55, mode=None), 50, 600, writable=True),
                                 Decision("device_off_auto"))
                self.assertEqual(core.decide(r(55), 50, 60 + 30 * M, writable=True), Decision("lower", send=50))

    def test_unavailable_device_pauses_retries_without_spending_attempts(self):
        core = running()
        core.sending(50, 0, retry=False)
        gone = r(None, available=False)
        self.assertIsNone(core.observe(gone, 60))
        self.assertEqual(core.decide(gone, 50, 10 * M, writable=True), Decision("unavailable"))
        self.assertEqual(core.decide(r(55), 50, 12 * M, writable=True), Decision("retry", send=50, retry=True))

    def test_recording_never_sends_and_keeps_commands_in_flight(self):
        core = running()
        self.assertEqual(core.decide(r(55), 50, 0, writable=False), Decision("lower", would_send=50))
        self.assertEqual(core.observe(r(60), 10), "owner")
        self.assertEqual(core.decide(r(60), 50, 20, writable=False), Decision("hold"))
        core = running()
        core.sending(50, 0, retry=False)
        self.assertEqual(core.decide(r(55), 50, 5 * M, writable=False), Decision("retry", would_send=50))
        self.assertEqual(core.observe(r(50), 6 * M), "confirmed")

    def test_cancelled_send_leaves_no_trace(self):
        core = running()
        before = core.to_dict()
        core.sending(50, 0, retry=False)
        core.cancel_sending()
        self.assertEqual(core.to_dict(), before)

    def test_saved_state_survives_restart_but_not_a_device_swap(self):
        core = running()
        core.cap = Cap(50, 0)
        core.sending(50, 0, retry=False)
        saved = core.to_dict()
        again = HumidifierCore("humidifier.a", saved)
        self.assertEqual(again.cap, Cap(50, 0))
        self.assertEqual(again.observe(r(50), 30), "confirmed")         # echo after a restart is ours
        again = HumidifierCore("humidifier.a", running().to_dict())
        self.assertEqual(again.observe(r(60), 100), "owner")            # changed while HA was down
        self.assertTrue(again.holding(100))
        other = HumidifierCore("humidifier.b", saved)
        self.assertEqual((other.monitoring, other.owner, other.cap), (False, None, None))

    def test_monitoring_starts_from_the_current_device_value(self):
        core = running()
        core.sending(50, 0, retry=False)
        core.observe(r(50), 5)
        core.stop()
        core.start(r(50), 100)
        self.assertEqual((core.owner, core.holding(100)), (50, False))
        core = HumidifierCore("humidifier.a")
        core.start(r(None, available=False), 0)
        self.assertIsNone(core.owner)
        self.assertIsNone(core.observe(r(55), 60))
        self.assertEqual((core.owner, core.holding(60)), (55, False))


    def test_start_adopts_a_value_we_sent_only_after_it_expired(self):
        core = running()
        core.sending(50, 0, retry=False)
        core.stop()
        core.start(r(50), 60)
        self.assertEqual(core.owner, 55)
        core.stop()
        core.start(r(50), 15 * M + 1)
        self.assertEqual(core.owner, 50)

    def test_the_reading_and_settings_behind_the_cap_survive_a_restart(self):
        core = running()
        core.cap = Cap(45, 0, -5.0, "老式双层", -5)
        again = HumidifierCore("humidifier.a", core.to_dict()).cap
        self.assertEqual((again.outside, again.window, again.correction), (-5.0, "老式双层", -5))

    def test_corrupt_saved_state_starts_empty(self):
        saved = running().to_dict()
        saved["sent"] = {"value": "50", "at": 0, "attempts": 1}
        core = HumidifierCore("humidifier.a", saved)
        self.assertEqual((core.monitoring, core.owner, core.sent), (False, None, None))


    def test_confirmed_away_release_bypasses_spacing_only_on_its_own_target(self):
        for target in (55, 50, 40):
            core = running()
            core.sending(43, 10, retry=False, away=True)
            self.assertEqual(core.observe(r(43), 11), "confirmed")
            again = HumidifierCore("humidifier.a", core.to_dict())
            self.assertEqual(again.decide(r(43), target, 12, writable=True).send, target)
            self.assertIsNone(again.decide(r(43), target, 12, writable=False).send)
            again.sending(target, 12, retry=False)
            self.assertEqual(again.observe(r(target), 13), "confirmed")
            self.assertIsNone(again.away)
            self.assertEqual(again.decide(r(target), 45, 14, writable=True), Decision("spacing"))

    def test_same_value_from_weather_does_not_bypass_spacing(self):
        core = running()
        core.sending(43, 10, retry=False)
        core.observe(r(43), 11)
        self.assertEqual(core.decide(r(43), 55, 12, writable=True), Decision("spacing"))

    def test_inflight_setback_overtaken_by_arrival_can_still_be_undone(self):
        core = running()
        core.sending(43, 10, retry=False, away=True)
        self.assertEqual(core.decide(r(55), 55, 15, writable=True), Decision("steady"))
        core.observe(r(43), 20)
        self.assertEqual(core.decide(r(43), 55, 25, writable=True).send, 55)

    def test_away_release_never_wins_over_owner_or_mode(self):
        core = running()
        core.sending(43, 10, retry=False, away=True)
        core.observe(r(43), 11)
        self.assertIsNone(core.decide(r(43, mode="sleep"), 55, 12, writable=True).send)
        self.assertEqual(core.observe(r(49), 13), "owner")
        self.assertIsNone(core.away)
        self.assertIsNone(core.decide(r(49), 43, 14, writable=True).send)
        self.assertEqual(core.owner, 49)

    def test_saved_legacy_state_and_cancelled_setback(self):
        saved = running().to_dict()
        saved.pop("away", None)
        core = HumidifierCore("humidifier.a", saved)
        self.assertEqual(core.owner, 55)
        core.sending(43, 10, retry=False, away=True)
        core.cancel_sending()
        self.assertIsNone(core.away)
        self.assertIsNone(core.sent)
        self.assertEqual(core.owner, 55)

    def test_stopping_then_resuming_retains_only_our_confirmed_away_target(self):
        core = running()
        core.sending(43, 10, retry=False, away=True)
        core.observe(r(43), 11)
        core.stop()
        for actual in (43, 49):
            again = HumidifierCore("humidifier.a", core.to_dict())
            again.start(r(actual), 2000)
            again.observe(r(actual), 2000)
            self.assertEqual(again.owner, 55 if actual == 43 else actual)
            self.assertEqual(again.decide(r(actual), again.owner, 2001, writable=True).send,
                             55 if actual == 43 else None)

    def test_a_different_steady_target_resets_the_previous_restore_failure(self):
        core = running()
        core.sending(43, 10, retry=False, away=True)
        core.observe(r(43), 11)
        core.sending(55, 15, retry=False)
        core.sending(55, 135, retry=True)
        self.assertEqual(core.decide(r(43), 55, 255, writable=True).reason, "gave_up")
        self.assertEqual(core.decide(r(43), 43, 900, writable=True).reason, "steady")
        again = HumidifierCore("humidifier.a", core.to_dict())
        self.assertEqual(again.decide(r(43), 55, 901, writable=True).send, 55)

class ManualModeTests(unittest.TestCase):
    def setUp(self):
        self.binding = ["entry", "sensor.rh"]
        self.core = HumidifierCore("humidifier.a", mode_binding=self.binding)
        self.manual = self.read("manual_3")
        self.auto = self.read("auto")
        self.core.start(self.manual, 10)

    def read(self, mode, target=55, **kw):
        return Reading(True, True, mode, target, 50, 1, 70, ("manual_3", "manual_4"), **kw)

    def step(self, reading, now, target=43, reason="saving", trip=11, writable=True):
        event = self.core.observe(reading, now)
        return self.core.decide(reading, target, now, writable=writable, away_reason=reason,
                                departure=trip, owner_change=event == "owner")

    def borrow(self):
        self.assertEqual(self.step(self.manual, 11).mode, "auto")
        self.core.sending_mode(self.manual, "auto", 11)
        self.assertEqual(self.step(self.auto, 12).send, 43)
        self.core.sending(43, 12, retry=False, away=True)
        self.step(self.read("auto", 43), 13)

    def test_late_arrival_waits_for_both_echoes_and_survives_a_restart(self):
        self.borrow()
        self.core = HumidifierCore("humidifier.a", self.core.to_dict(), mode_binding=self.binding)
        self.assertIsNone(self.step(Reading(True, True, None, 43), 21, 45, "home", None).send)
        self.assertEqual(self.step(self.read("auto", 43), 22, 45, "home", None).send, 45)
        self.core.sending(45, 22, retry=False)
        self.assertIsNone(self.step(self.read("auto", 43), 23, 45, "home", None).mode)
        self.assertEqual(self.step(self.read("auto", 45), 24, 45, "home", None).mode, "manual_3")

    def test_only_our_mode_echo_bypasses_the_device_wait(self):
        self.assertIsNone(self.step(r(55, mode="manual_3"), 11).mode)
        self.assertEqual(self.step(self.auto, 13).reason, "device_wait")
        self.assertIsNone(self.step(self.manual, 14, 55, "waiting").mode)
        self.assertIsNone(self.step(self.manual, 15, 40, "limited").mode)

    def test_pending_auto_is_bounded_and_expires_even_across_restarts(self):
        self.core.sending_mode(self.manual, "auto", 11)
        self.assertIsNone(self.step(self.manual, 130).mode)
        self.assertEqual(self.step(self.manual, 131).mode, "auto")
        self.core.sending_mode(self.manual, "auto", 131)
        self.assertIsNone(self.step(self.manual, 251).mode)
        self.core = HumidifierCore("humidifier.a", self.core.to_dict(), mode_binding=self.binding)
        self.assertIsNone(self.step(self.auto, 2000, 55, "home", None).mode)

    def test_after_user_override_do_not_borrow_again_until_next_trip(self):
        self.borrow()
        for stamp in (20, 2021):
            self.assertIsNone(self.step(self.read("manual_4", 43), stamp).mode)
            self.core = HumidifierCore("humidifier.a", self.core.to_dict(), mode_binding=self.binding)
        self.assertIsNone(self.step(self.read("auto", 43), 2022, 55, "home", None).mode)

    def test_changed_target_or_explicit_mode_cancel_both_ownerships(self):
        for reading in (self.read("auto", 49), self.read("auto", 43, user_at=15)):
            self.setUp()
            self.borrow()
            self.step(reading, 15)
            self.assertIsNone(self.step(reading, 2015).send)
            self.assertIsNone(self.step(reading, 2020, reading.target, "home", None).mode)

    def test_pending_setback_cannot_restore_mode_before_delayed_humidity_echo(self):
        self.core.sending_mode(self.manual, "auto", 11)
        self.step(self.auto, 12)
        self.core.sending(43, 12, retry=False, away=True)
        self.assertIsNone(self.step(self.auto, 14, 55, "home", None).mode)
        self.assertEqual(self.step(self.read("auto", 43), 18, 55, "home", None).send, 55)

    def test_record_only_and_cancellation_do_not_claim_a_mode(self):
        before = self.core.to_dict()
        proposed = self.step(self.manual, 11, writable=False)
        self.assertEqual(proposed.mode, "auto")
        self.assertEqual(self.core.to_dict(), before)
        self.core.sending_mode(self.manual, "auto", 12)
        self.core.cancel_sending()
        self.assertEqual(self.core.to_dict(), before)

    def test_changed_binding_never_restores_mode(self):
        self.core.sending_mode(self.manual, "auto", 11)
        saved = self.core.to_dict()
        for binding in (None, ["new", "sensor.rh"], ["entry", "sensor.new"]):
            self.core = HumidifierCore("humidifier.a", saved, mode_binding=binding)
            self.assertIsNone(self.step(self.auto, 15, 55, "home", None).mode)

    def test_a_new_binding_cannot_inherit_previous_setback(self):
        self.borrow()
        self.core = HumidifierCore("humidifier.a", self.core.to_dict(), mode_binding=["entry", "new_sensor"])
        self.assertIsNone(self.core.owner)
        self.assertIsNone(self.core.away)
        self.assertIsNone(self.core.mode.original)

    def test_missing_mode_does_not_hide_an_owner_target_change(self):
        self.borrow()
        self.step(Reading(True, True, None, 49), 14, 49, "home", None)
        self.assertIsNone(self.step(self.read("auto", 49), 2000, 49, "home", None).mode)

    def test_failed_speed_restore_does_not_block_later_cold_cap(self):
        self.borrow()
        self.step(self.read("auto", 43), 20, 55, "home", None)
        self.core.sending(55, 20, retry=False)
        for t in (21, 141):
            self.assertEqual(self.step(self.auto, t, 55, "home", None).mode, "manual_3")
            self.core.sending_mode(self.auto, "manual_3", t)
        self.assertEqual(self.step(self.auto, 275, 55, "home", None).reason, "mode_failed")
        self.assertEqual(self.step(self.auto, 1900, 35, "home", None).send, 35)

    def test_unconfirmed_setback_cannot_block_the_next_departure(self):
        self.core.sending_mode(self.manual, "auto", 11)
        self.step(self.auto, 12)
        self.core.sending(43, 12, retry=False, away=True)
        self.assertIsNone(self.step(self.auto, 15, 55, "home", None).mode)
        self.assertEqual(self.step(self.auto, 913, 55, "home", None).mode, "manual_3")
        self.core.sending_mode(self.auto, "manual_3", 913)
        self.step(self.manual, 915, 55, "home", None)
        self.assertEqual(self.step(self.manual, 1916, trip=1916).mode, "auto")


if __name__ == "__main__":
    unittest.main()
