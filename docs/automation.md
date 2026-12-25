# 实体取值与自动化 · Entity values and automations

[简体中文指南](../README.md) · [English guide](../README.en.md)

新建图形配置默认开启「使用可翻译的实体状态」。升级旧条目或保留纯 YAML 配置时，原始值默认不变。以下离家节水、居家补湿和耗水学习字段从 `1.16.0b6` 起提供。

New UI entries enable **Translate entity states** by default. Existing entries and pure YAML installations keep legacy values on upgrade. The water saving, humidity boost and water use fields below are available from `1.16.0b6`.

## 先检查实际值 · Check the raw state first

在「开发者工具 → 状态」查看实体 ID、原始状态和属性。显示语言可以改变文字，自动化仍使用原始值。配置页的翻译开关会改变这套取值。修改前请先检查状态触发器、条件、模板和 `select.select_option` 动作。下面的 ID 都是示例。

Go to **Developer tools → States** and note each entity ID, raw state and attributes. A change of display language leaves the raw state unchanged. The integration's translation switch changes the raw values. Review triggers, conditions, templates and `select.select_option` actions before switching. Replace the example IDs with your own.

| 控件 · Control | 旧值 · Legacy | 开启翻译后的值 · Translated mode |
| --- | --- | --- |
| 温控模式 · Heating control | `暂停`, `自动` | `paused`, `automatic` |
| 预热和夜间建议 · Preheat and night advice | `仅本地`, `OpenAI`, `Claude`, `Gemini` | `local`, `openai`, `claude`, `gemini` |
| 加湿器调节 · Humidity control | `关闭`, `仅记录`, `自动` | `off`, `record_only`, `automatic` |
| 窗户类型 · Window type | `老式双层`, `Low-E` | `double_pane`, `low_e` |

**沿用 YAML 辅助实体时，两个 `input_select` 始终用旧值。** 使用 `input_select.select_option` 和 `input_button.press`。新建的集成原生控件使用 `select.select_option` 和 `button.press`。最后一人离家与第一人到家会改变居住记录。

**Reused YAML helpers always keep the original `input_select` values.** Use `input_select.select_option` and `input_button.press` for those helpers. Native controls use `select.select_option` and `button.press`. A departure or arrival press changes the recorded occupancy.

## 常用状态 · Common status values

| 含义 · Meaning | 旧值或属性 · Legacy | 开启翻译后的值或属性 · Translated mode |
| --- | --- | --- |
| 暂停 · Paused | `已暂停` | `paused` |
| 等待离家 · Waiting for departure | `等待离家` | `waiting_departure` |
| 等待预热 · Waiting to preheat | `离家保温 · 等待预热` | `away_waiting` |
| 正在预热 · Preheating | `预热中 · 已确认设定 24°C` | `preheating` plus `setpoint_c` |
| 居住状态 · Occupancy | `居住状态` → `有人在家`, `全家离家`, `未知` | `presence` → `home`, `away`, `undetermined` |
| 版本、学习记录 · Version and learning | `版本`, `已学习行程数` | `version`, `learned_trips` |
| 卧温、预计到家 · Bedroom and ETA | `卧室实测_°C`, `预计到家` | `bedroom_c`, `expected_return` |
| 最近加热结果 · Last heating outcome | `最近一次加热结果` 中的 `结果` | `last_result` |
| 夜间决策 · Night decision | `夜间调控`, `夜间调控理由` | `night_action`, `night_reason` or `advice` |
| 当晚卧室目标 · Bedroom targets tonight | `卧室目标下限_°C`, `卧室目标上限_°C` | `bedroom_target_low_c`, `bedroom_target_high_c` |
| 目标依据、最低气温 · Basis and lowest outside temperature | `卧室目标依据` → `平时`, `冷夜`，`今晚最低气温_°C` | `bedroom_target_basis` → `usual`, `cold_night`, `night_outside_low_c` |
| 未确认恢复 · Unconfirmed night recovery | `夜间恢复原设定未获确认` 及原设定 | `night_restore_failed`, `original_setpoint_c`, `original_fan` |
| 加湿器上限与目标 · Humidity limit and target | `冷天上限_%`, `计算目标_%` | `cap`, `target` |
| 卧室湿度和下限 · Room humidity and floor | `卧室湿度_%`, `实测下限_%` | `bedroom_humidity`, `away_humidity_floor` |
| 离家节水 · Water saving | `离家节水` → `离家节水` | `away_humidity` → `saving` |
| 临时切档 · Temporary mode change | `原手动档`, `建议模式` | `original_mode`, `proposed_mode` |
| 水位与提示 · Tank level and reminder | `水位_%`, `水位状态` → `正常`, `请补水`, `水位未知` | `water_level`, `water_status` → `normal`, `low`, `unknown` |
| 预计到家与节水截止 · Expected return and end of saving | `预计到家`, `节水截止` | `return_at`, `saving_until` |
| 居家补湿 · Humidity boost | `居家升档湿度上限_%`, `居家补湿档`, `居家待确认档` | `boost_limit`, `boost_speed`, `boost_pending` |
| 耗水学习 · Water use by mode | `耗水学习`, `耗水样本数`, `各模式耗水` | `learning_status`, `water_samples`, `water_rates` |

当晚卧室目标、依据和最低气温只在启用[冷夜范围](control.md#冷夜范围开发中)后出现，已发布的 `1.16.0b6` 不含这些属性。

The bedroom targets, their basis and the lowest outside temperature appear only when an increase for cold nights is set. They are not in the published `1.16.0b6` build.

在「加湿器调节状态」上读取后三组属性。启用翻译后，`water_rates` 按模式列出 `points_per_hour`（每小时下降的水位百分点）、`samples`（样本数）和 `hours`（累计小时）。尚无有效样本时，该模式可能缺失。预计到家时间只用于安排恢复，判断是否到家仍请读取温控的 `presence`。

Read the last three groups on the humidity status sensor. In translated mode, `water_rates` maps each mode to `points_per_hour`, `samples` and `hours`. A missing mode means no estimate is available. Use the heating sensor’s `presence` to confirm arrival. The humidifier’s `return_at` is only a scheduled time.

向一部手机发送两档提醒时，可直接配置「补水提醒接收手机」，无需自动化。若使用下列自定义自动化，请将该选项留空，避免重复推送。

自定义提醒可在 HA 自动化中选「加湿器调节状态」，监听属性 `water_status` 从 `normal` 变为 `low`，动作选择自己的手机通知服务。旧式实体用「水位状态」从「正常」变为「请补水」。只监听这个变化可避免每次水位更新都发送提醒，也会跳过从未知直接变为低水位的情况。

For two alerts on one phone, select **Phone for refill reminders** in the integration. To avoid duplicates, leave that field blank when using a custom automation.

For a custom alert, use a state trigger on the humidity status sensor's `water_status` attribute, from `normal` to `low`. Select your phone's notification action. This avoids repeated alerts on every level update and skips transitions directly from unknown to low.

温度和风档等细节随场景出现。缺失的温度不代表 0°C。HA 自身的 `unknown` 和 `unavailable` 也不表示全家离家。一个只读模板可以同时兼容两种居住状态格式。

Measurements and recovery details appear when available. Treat a missing temperature as absent. Neither `unknown` nor `unavailable` indicates an empty home. This read-only template checks for explicit absence in either format.

```jinja
{% set status = 'sensor.example_heating_status' %}
{{ has_value(status) and
   (state_attr(status, 'presence') == 'away' or
    state_attr(status, '居住状态') == '全家离家') }}
```

查看[英文状态与属性全表](../custom_components/bedroom_heat/translations/en.json)和[中文全表](../custom_components/bedroom_heat/translations/zh-Hans.json)中的 `entity.sensor`。系统通知使用 HA 系统语言。旧记录和外部模型的原始解释保留原文。

See `entity.sensor` in the [English](../custom_components/bedroom_heat/translations/en.json) and [Chinese](../custom_components/bedroom_heat/translations/zh-Hans.json) catalogs for all codes and labels. Notifications use the Home Assistant system language. Historical data and external explanations retain their original text.

## 设备与预热属性 · Equipment and preheat attributes

下表对应设备页的状态传感器。建议提前量是预计启动前的评估结果。「仅观察」模式的学习修正恒为零。触发自动化前先检查属性是否存在。

The status sensor reports these values when applicable. A positive adjustment starts earlier. Observe only always applies zero adjustment. Check for missing attributes before using a value in an automation.

| 旧式属性名 · Legacy attribute | 翻译模式 · Translated mode | 含义 · Meaning |
| --- | --- | --- |
| 恒温器设定方式 | `thermostat_type` | `single` 或 `range` |
| 温度步长_°C | `target_step_c` | °C |
| 预热学习模式 | `learning_mode` | `standard`, `observe`, `adaptive` |
| 预热学习状态 | `learning_status` | `collecting`, `checking`, `ready`, `applied` 等 |
| 标准提前_分钟 | `standard_lead_minutes` | Standard lead |
| 建议提前_分钟 | `suggested_lead_minutes` | Suggested lead |
| 学习修正_分钟 | `adaptive_adjustment_minutes` | Applied adjustment |
| 有效升温样本 | `heating_rate_samples` | Valid samples |
| 连续验证次数 | `verified_predictions` | Consecutive checks passed |
| 卧室升温速度_°C每小时 | `heating_rate_c_per_hour` | °C/h |

## 切换与回退 · Switching and reverting

1. 先备份，选择空闲时段。等行程和恢复结束，选「暂停」和「仅本地」。暂时停用依赖这些取值的自动化。

   Back up the instance. Finish any trip or recovery, choose **Paused** and **Local only**, and disable dependent automations while changing their values.
2. 在「重新配置」中切换「使用可翻译的实体状态」。核对实际 ID 和取值，更新模板并验证条件，再启用自动化。

   Under **Reconfigure**, switch **Translate entity states**. Verify the IDs and values, update templates and test conditions before enabling automations.
3. 如需原格式，再次关闭此项并还原旧动作和模板。仅切换格式不会转换历史记录。纯 YAML 通过 `localized_entities: true` 选择新状态格式，降级前请移除此字段。

   To switch back, turn the option off and restore the old actions and templates. Past history is unchanged. Pure YAML users can opt into the new status format with `localized_entities: true`. Remove this field before downgrading.
