"""Language must not be part of the thermostat, persistence or automation contract."""
import json
from pathlib import Path
import unittest

from custom_components.bedroom_heat import settings
from custom_components.bedroom_heat.humidity_policy import WINDOW_TYPES

ROOT = Path(__file__).resolve().parent / "custom_components/bedroom_heat"


def bundle(language):
    return json.loads((ROOT / "translations" / (language + ".json")).read_bytes())


class EntityStringsTests(unittest.TestCase):
    def test_humidity_boost_return_and_learning_are_independent_options(self):
        self.assertEqual(json.loads((ROOT / "strings.json").read_bytes()), bundle("en"))
        options = ("home_humidity_boost", "humidity_return", "water_learning")
        for language in ("en", "zh-Hans"):
            data = bundle(language)
            for step in ("user", "reconfigure"):
                form = data["config"]["step"][step]
                self.assertEqual(len({form["data"][key] for key in options}), len(options))
                for key in options:
                    self.assertTrue(form["data_description"][key].strip())
                for threshold in ("45%", "40%"):
                    self.assertIn(threshold, form["data_description"]["home_humidity_boost"])
                for threshold in ("50%", "20%", "17:00"):
                    self.assertIn(threshold, form["data_description"]["humidity_return"])
            for key in ("humidity_binding_changed", "humidity_registration_required"):
                self.assertTrue(data["config"]["error"][key].strip())
            humidity = data["entity"]["sensor"]["humidifier_status"]
            for key in ("boost_watch", "boost_up", "boost_active", "boost_down", "boost_end", "boost_blocked"):
                self.assertTrue(humidity["state"][key].strip())
            attrs = humidity["state_attributes"]
            for key in ("return_at", "saving_until", "boost_limit", "boost_speed", "boost_pending",
                        "learning_status", "water_samples", "water_rates"):
                self.assertTrue(attrs[key]["name"].strip())
            self.assertCountEqual(attrs["learning_status"]["state"],
                                  ("waiting", "recording", "memory_only", "unavailable"))

    def test_optional_away_humidity_controls_and_status_labels(self):
        for language in ("en", "zh-Hans"):
            data = bundle(language)
            for step in ("user", "reconfigure"):
                form = data["config"]["step"][step]
                for key in ("bedroom_humidity_sensor", "away_humidity_floor", "away_manual_mode", "water_level_sensor",
                            "refill_notification", "refill_notify"):
                    self.assertTrue(form["data"][key])
                    self.assertTrue(form["data_description"][key])
                self.assertNotEqual(form["data"]["refill_notification"], form["data"]["refill_notify"])
                for threshold in ("20%", "0%", "10"):
                    self.assertIn(threshold, form["data_description"]["refill_notify"])
            self.assertTrue(data["config"]["error"]["invalid_refill_phone"])
            self.assertTrue(data["config"]["error"]["refill_phone_changed"])
            humidity = data["entity"]["sensor"]["humidifier_status"]
            self.assertTrue(humidity["state"]["refill"])
            attrs = humidity["state_attributes"]
            for key in ("bedroom_humidity", "away_humidity_floor", "water_level", "original_mode", "proposed_mode"):
                self.assertTrue(attrs[key]["name"])
            self.assertCountEqual(attrs["away_humidity"]["state"],
                                  ("home", "outside_hours", "unknown", "stale", "waiting", "saving",
                                   "near_floor", "limited"))
            self.assertCountEqual(attrs["water_status"]["state"], ("normal", "low", "unknown"))

    def test_every_status_and_attribute_has_a_label_in_both_languages(self):
        from custom_components.bedroom_heat import presentation as ui

        for language in ("en", "zh-Hans"):
            sensors = bundle(language)["entity"]["sensor"]
            for key, states in (("heating_status", ui.HEATING_OPTIONS),
                                ("humidifier_status", ui.HUMIDITY_OPTIONS)):
                self.assertCountEqual(sensors[key]["state"], states)
                for state in states:
                    self.assertRegex(state, "^[a-z][a-z0-9_]*$")
                    self.assertTrue(sensors[key]["state"][state].strip())
                for field in sensors[key]["state_attributes"].values():
                    self.assertTrue(field["name"].strip())
            attrs = sensors["heating_status"]["state_attributes"]
            for key in (*ui.ATTRIBUTES.values(), *ui.LAST_RUN.values()):
                self.assertIn(key, attrs)
            for field, values in ui.VALUES.items():
                self.assertCountEqual(attrs[field]["state"], values.values())
            self.assertEqual(attrs["last_result"]["state"], sensors["heating_status"]["state"])

    def test_prompt_chooses_a_language_without_passing_arbitrary_text_to_providers(self):
        from custom_components.bedroom_heat import night

        old = night.prompt({}, [])
        self.assertIn("Simplified Chinese", old)
        self.assertEqual(night.prompt({}, [], language="zh-Hans"), old)
        for language in ("en", "fr", "untrusted text"):
            self.assertEqual(night.prompt({}, [], language=language), old.replace("Simplified Chinese", "English"))

    def test_native_controls_have_stable_machine_values_and_two_labels(self):
        source = {"control": settings.CONTROL_OPTIONS, "ai": settings.AI_OPTIONS,
                  "humidifier_control": settings.HUMIDIFIER_MODES, "window_type": WINDOW_TYPES}
        for language in ("en", "zh-Hans"):
            entities = bundle(language).get("entity", {})
            self.assertEqual(set(entities.get("select", {})), set(source))
            for key, original in source.items():
                choices = settings.choice_values(key, original, True)
                self.assertEqual(len(set(choices)), len(original))
                self.assertEqual(list(original), settings.choice_values(key, original, False))
                self.assertEqual(set(entities["select"][key]["state"]), set(choices))
                for old, code in zip(original, choices, strict=True):
                    self.assertRegex(code, "^[a-z][a-z0-9_]*$")
                    self.assertEqual(settings.saved_choice(key, code, True), old)
                    self.assertEqual(settings.saved_choice(key, old, False), old)
                    self.assertIsNone(settings.saved_choice(key, old, True))
                    self.assertIsNone(settings.saved_choice(key, code, False))
                    label = entities["select"][key]["state"][code]
                    self.assertTrue(label)
                    if language == "en":
                        self.assertNotRegex(label, r"[\u4e00-\u9fff]")
                self.assertIsNone(settings.saved_choice(key, "invalid", True))

    def test_every_household_number_has_a_field_and_the_cold_night_ones_are_explained(self):
        from custom_components.bedroom_heat.preferences import RANGES

        for language in ("en", "zh-Hans"):
            form = bundle(language)["options"]["step"]["comfort"]
            for key in RANGES:
                self.assertTrue(form["data"][key].strip(), key)
            self.assertIn("°C", form["data_description"]["cold_line"])
            for number in ("0", "25°C"):
                self.assertIn(number, form["data_description"]["cold_add"])

    def test_every_form_and_device_name_has_an_english_and_chinese_label(self):
        for language in ("en", "zh-Hans"):
            data = bundle(language)
            self.assertIn("entity", data)
            for domain, keys in {"sensor": ["heating_status", "humidifier_status"],
                                 "button": ["arrival", "departure"], "datetime": ["return"],
                                 "number": ["cap_correction"]}.items():
                for key in keys:
                    self.assertTrue(data["entity"][domain][key]["name"])
            for form in ("user", "reconfigure"):
                self.assertTrue(data["config"]["step"][form]["data_description"]["localized_entities"])
            if language == "en":
                self.assertNotRegex(json.dumps(data, ensure_ascii=False), r"[\u4e00-\u9fff]")

    def test_dynamic_message_codes_keep_values_for_recovery_and_alerts(self):
        texts = bundle("en")["entity"]["sensor"]["heating_status"]
        self.assertIn("state_attributes", texts)
        from custom_components.bedroom_heat import presentation as ui

        for raw, code, details in (
                ("已暂停", "paused", {}),
                ("离家保温 · 等待恒温器确认 20.5°C", "away_pending", {"setpoint_c": 20.5}),
                ("回家预热后改回 23°C 未获确认 · 本次停止", "preheat_restore_failed", {"setpoint_c": 23.0}),
                ("夜间恢复原设定未获确认 · 本次停止 · 调控前为 24.5°C low", "night_restore_failed",
                 {"original_setpoint_c": 24.5, "original_fan": "low"})):
            self.assertEqual(ui.heating_state(raw), (code, details))
            self.assertIn(code, texts["state"])
        self.assertEqual(ui.heating_state("custom text"), ("other", {"detail": "custom text"}))

    def test_cold_review_and_handoffs_keep_distinct_states_and_temperature_changes(self):
        from custom_components.bedroom_heat import presentation as ui

        for message, code in (
                ("低温升档 · 等待恒温器确认", "cold_raise_pending"),
                ("低温升档未获确认 · 本次停止", "cold_raise_stopped"),
                ("低温升档 · 等待新的恒温器回读", "cold_raise_waiting"),
                ("低温升档取消 · 保留已确认设定", "cold_raise_cancelled"),
                ("低温加热转交夜间调控", "cold_to_night"),
                ("实际到家 · 夜间调控接手", "home_to_night")):
            self.assertEqual(ui.heating_state(message), (code, {}))
            self.assertEqual(ui.heating_attributes({"最近一次加热结果": {"结果": message}}), {"last_result": code})
        self.assertEqual(ui.heating_attributes({"最近半小时复评温升_°C": -0.1, "卧室30分钟温升_°C": 0.3}),
                         {"cold_review_delta_c": -0.1, "bedroom_delta_c": 0.3})

    def test_recent_results_and_night_decisions_are_localized_without_mutating_history(self):
        labels = bundle("en")["entity"]["sensor"]["heating_status"].get("state_attributes", {})
        self.assertIn("night_action", labels)
        from custom_components.bedroom_heat import presentation as ui

        attrs = {"居住状态": "有人在家", "夜间调控模式": "自动调控", "夜间调控": "旧版摘要",
                 "距22.5°C_°C": 0.2, "最近一次加热结果": {"结果": "本次预热结束 · 恒温器维持 23°C",
                 "来源": "回家预热", "达标记录": "已达标", "卧室30分钟温升_°C": 0.5}}
        decision = {"applied": False, "differs": True, "why": "恒温器设定已变化",
                    "proposal": {"reason": "卧室已到 22.5°C · 停止加热等降温", "fan": "low",
                                 "setpoint": 23, "erv": "on"}}
        before = json.dumps((attrs, decision))
        result = ui.heating_attributes(attrs, decision)
        self.assertEqual(before, json.dumps((attrs, decision)))
        self.assertEqual(result["presence"], "home")
        self.assertEqual(result["night_action"], "suggested")
        self.assertEqual(result["night_reason"], "room_warm")
        self.assertEqual(result["night_threshold_c"], 22.5)
        self.assertEqual(result["night_why"], "thermostat_changed")
        self.assertEqual(result["last_result"], "preheat_finished")
        self.assertEqual(result["last_setpoint_c"], 23.0)
        self.assertEqual(result["remaining_c"], 0.2)
        self.assertNotRegex(json.dumps(result, ensure_ascii=False), r"[\u4e00-\u9fff]")
        for key in result:
            self.assertIn(key, labels)
        decision["proposal"]["reason"] = "Externally supplied reason"
        self.assertEqual(ui.heating_attributes(attrs, decision)["advice"], "Externally supplied reason")
        decision.update(source="ai", raw=None)
        decision["proposal"]["reason"] = "本地规则"
        self.assertEqual(ui.heating_attributes(attrs, decision)["advice"], "本地规则")
        decision["raw"] = dict(decision["proposal"])
        decision["proposal"]["reason"] = "客厅已达阻升线，取消上调"
        self.assertEqual(ui.heating_attributes(attrs, decision)["night_reason"], "living_veto")
        decision["proposal"]["reason"] = "卧室已到 23.5°C · 取消上调"
        result = ui.heating_attributes(attrs, decision)
        self.assertEqual((result["night_reason"], result["night_threshold_c"]), ("room_veto", 23.5))

    def test_alert_preserves_essential_details_even_if_translations_are_unavailable(self):
        from custom_components.bedroom_heat import presentation as ui

        raw = "到家恢复 23.5°C 未获确认 · 本次停止"
        prefix = "component.bedroom_heat.entity.sensor.heating_status."
        labels = {prefix + "state.home_unconfirmed": "Home setpoint unconfirmed"}
        self.assertEqual(ui.alert_message(raw, {}), raw)
        self.assertEqual(ui.alert_message(raw, labels), raw)
        labels[prefix + "state_attributes.setpoint_c.name"] = "Requested (°C)"
        self.assertEqual(ui.alert_message(raw, labels), "Home setpoint unconfirmed · Requested (°C) 23.5")
        self.assertEqual(ui.alert_message("unrecognized", labels), "unrecognized")
