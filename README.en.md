# Bedroom Heat

[简体中文](README.md) · English

Bedroom Heat is a community integration for Home Assistant. It uses a separate bedroom sensor to control one heating thermostat when the bedroom and the main floor warm at different rates. A living room sensor, weather, ventilation, humidity control and AI advice are optional.

**Install [1.15.0b2, the published prerelease](https://github.com/1395490241lhj-code/bedroom-heat/releases/tag/1.15.0b2).** The source on `main` is the unpublished `1.16.0b5` candidate. The links below point to the published build. Custom schedules, translated entity states and the extra configuration fields described below are candidate features.

## Before you install

- Use Celsius in Home Assistant and for all temperature readings. The thermostat must support `heat` and report `current_temperature`. The published `1.15.0b2` also requires `target_temp_low` and `target_temp_high` and writes both bounds together.
- **From candidate 1.16.0b3**, a thermostat with a single `temperature` setpoint also works. The setup flow detects the type. A missing upper bound on a range thermostat will pause writes. A fan is optional. If the device requires whole degrees, review the suggested values during setup, for example 22 °C away and 24 °C on return. For YAML, add `thermostat_type: single` for a single setpoint. The default remains `range`.
- **From candidate 1.16.0b4**, setup checks the precision of native climate entities. For example, if the thermostat accepts 0.25 °C steps from 7 °C and Home Assistant reports tenths, use 21.5 °C or 22 °C. A setting of 21.25 °C would appear as 21.2 °C and could be mistaken for a manual change.
- Use a bedroom sensor that reports in °C at least every ten minutes. A separate living room sensor lets the controller block further increases when that room is already warm. It cannot check this limit without a valid living room reading.
- Back up Home Assistant, including the integration and its stored state. Use one controller per installation. Check for other automations that write to the same equipment.

## Installation

1. On Home Assistant 2026.11 or newer, [open Bedroom Heat in Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=1395490241lhj-code&repository=bedroom-heat&category=integration). On 2026.10.4 with HACS, [open the HACS repository](https://my.home-assistant.io/redirect/hacs_repository/?owner=1395490241lhj-code&repository=bedroom-heat&category=integration). If the redirect fails, add `https://github.com/1395490241lhj-code/bedroom-heat` as a custom integration repository.
2. Enable prereleases if needed and select `1.15.0b2`. For a manual install, download the [ZIP](https://github.com/1395490241lhj-code/bedroom-heat/releases/download/1.15.0b2/bedroom_heat.zip) and [SHA256SUMS](https://github.com/1395490241lhj-code/bedroom-heat/releases/download/1.15.0b2/SHA256SUMS). Verify the file with `shasum -a 256 -c SHA256SUMS` from the download directory. Unpack the ZIP into `/config/custom_components/bedroom_heat/` so that `manifest.json` is directly inside that directory.
3. Restart Home Assistant when prompted, at a suitable maintenance time, and refresh the page. [Add the integration](https://my.home-assistant.io/redirect/config_flow_start/?domain=bedroom_heat) or go to **Settings → Devices & services → Add integration → Bedroom Heat**.
4. Select the thermostat and bedroom sensor. Add the optional devices you use. A humidifier requires a weather entity. The return preheat ceiling can be set from 24 to 25.5 °C in 0.5 °C steps. Leave the legacy YAML option off on a new installation.

## First use

New native controls start **Paused** (`暂停`) and **Local only** (`仅本地`). On the device page, check the version, sensor readings, thermostat range, time zone and current settings. **Automatic** (`自动`) can send commands to real equipment. The published build uses the original Chinese control values. See the [bilingual automation reference](docs/automation.md) for the exact values in each mode.

Connect your existing presence detection to the two buttons using the `button.press` action. Send **Last person left** once when the home becomes empty and **First person arrived** once when the first person returns. Each press changes the recorded occupancy. Test with simulated devices in a separate instance.

| Situation | Default behavior |
| --- | --- |
| Departure | An explicit departure signal starts the trip. The away setpoint is 21.5 °C. A schedule alone cannot start a trip. |
| Return | The return setpoint is 24 °C. The default return time is 17:30 on the departure day, Monday through Friday. Use **Expected return** for a one-time local date and time within 36 hours of departure. Preheat can start up to 90 minutes early. |
| 17:00–22:00 | Living room priority. Further increases are blocked at a living room temperature of 25 °C. |
| 22:00–08:00 | Bedroom priority. The bedroom target is 22–23 °C. The living room limit is 25.2 °C. |
| Manual change | Night control yields for 30 minutes by default. On recovery it restores only settings it still owns. |
| Cold bedroom | Sustained cold readings can trigger temporary heat. The thresholds depend on occupancy. A readback confirms the setting. Compressor operation needs separate evidence. |

Night control normally reviews conditions every 30 minutes. It can stop heat earlier at the upper bedroom target. Automatic settings are limited to 22.5–25.5 °C. The published release uses 0.5 °C steps. The candidate uses the smallest step that the thermostat accepts and Home Assistant can report exactly. Fan choices are limited to supported modes from `auto`, `low` and `medium`. The controller assumes roughly a 1 °C gap between the wall temperature and the setpoint needed to start heating. Check how your thermostat actually behaves.

## Household preferences in the 1.16 candidate

Wait for trips and pending recovery to finish, choose **Paused** and **Local only**, then open **Settings → Devices & services → Bedroom Heat → Configure**. The last step saves all three pages together and reloads the entry. Control stays paused. Use **Reconfigure** to change devices, the preheat ceiling or the display setting.

1. **Weekly return times** use Home Assistant local time. For example, enter 16:45 on Monday and 12:15 on Saturday and leave the other days blank. Clearing the whole week disables regular preheating. A valid one-time return still works. A missed regular time does not roll over to tomorrow.
2. **Room priorities** have a start, changeover and end. The three times must be distinct and in that order within one day. A window from 21:00 to 07:00 with a 01:00 changeover crosses midnight. Either period can favor either room. During a daylight saving gap the next valid minute is used. A repeated minute uses its first occurrence.
3. **Comfort and manual override** distinguishes thermostat settings from measured room temperatures. Check the current return preheat ceiling on this page before saving.

| Setting | Allowed values |
| --- | --- |
| Away and return thermostat settings | 19.5–24.5 °C and 22.5–25.5 °C, using the effective step (default 0.5 °C when the device omits its step). Away must be lower. Return cannot exceed the preheat ceiling. Device limits also apply. |
| Bedroom lower and upper targets | 20–24.5 °C and 20.5–25 °C, in 0.5 °C steps. Keep the lower target below the upper one. |
| Living room limits | 20–25 °C with living room priority, 20–25.2 °C with bedroom priority, in 0.1 °C steps. Both compare the living room sensor. |
| Manual hold for night control | 30–180 minutes in 5-minute steps. Humidity control has its own 30-minute hold. |

Cold protection still requires 15 minutes of cold readings and 10 minutes of recovery. The cold and recovery thresholds are 20.5/21.5 °C when home, 19.5/20.5 °C when away and 20/21 °C when occupancy is unknown. Do not rely on this integration as the only means of protecting your home from cold.

In **1.16.0b5**, cold protection checks progress every 30 minutes after the thermostat confirms the temporary setting. If the bedroom warms by less than 0.2 °C and remains at or below the cold threshold, the controller may raise the setting within the device limits. A higher scheduled return target can take effect sooner. Once someone is home, night control can take over a confirmed setting. Manual adjustments, stale readings and a hot living room can block an increase.

## Learning your heating rate in candidate 1.16.0b5

Under **Configure**, use the last page to choose **Return heating model**. **Standard** is the default for new and existing homes. It keeps the existing temperature bands and adjustments. **Observe only** compares local predictions with later measurements while using standard timing. **Adaptive** can change a scheduled start by up to 10 minutes either way, within a total lead of 15–90 minutes. The target, manual override, night controls and cold protection keep their own rules.

The model uses up to ten comparable trips from the past 90 days. It needs at least three valid samples followed by three consecutive successful checks of earlier predictions. A trip that ends below the goal cannot justify a shorter lead. Missing data, a cooling bedroom or a device change can keep standard timing in effect. The status sensor shows the rate, sample count, suggested lead and applied adjustment for the current trip. Select **Collect new heating samples** after moving a sensor. Your previous trips and standard corrections stay in storage.

For YAML use `learning_mode: observe` or `learning_mode: adaptive` at the sensor platform level. Increase `learning_generation` to start a new sample group. Wait until all trips and recovery actions finish before changing these settings. Learning uses local run records and works without an AI provider.

## Optional equipment and services

- **Humidity control** starts off. Try **Record only** to see the proposed target without sending a command. Both heating and humidity control must be automatic for writes. The controller estimates a cold-weather cap from outdoor temperature and window type. Set conventional double glazing or Low-E and adjust the cap by −20 to +5 percentage points. When it warms up the controller restores at most the owner's target. A manual change pauses adjustments for 30 minutes. Inspect the windows in cold weather and adjust for your home.
- **Ventilation** requires a switch the controller may operate. Night control may pause ventilation within the overlap between your configured window and 20:00–08:00. If a restart is unconfirmed, check the switch. A service call alone does not establish that ventilation has resumed.
- **AI advice** is optional. Choose **Local only** to prevent AI Task requests. Pausing heat alone can still allow advice requests. Set up a structured-output AI Task entity separately for OpenAI, Claude or Gemini. If the preferred provider is unavailable, other configured providers may be tried. Review every available provider before enabling cloud advice. Requests can include local time, occupancy, readings, trends, weather, target ranges, fan and ventilation state. The integration does not add addresses, entity lists or credentials. The AI integration manages credentials and billing. Local rules handle invalid or missing answers.

## Updates, migration and recovery

Back up the whole instance and choose an idle period. Pausing may start a restore, so check the equipment and wait for outstanding operations. Update using the original installation method. Replace the complete component directory for manual updates. Keep existing device mappings and check restored control modes after a restart.

- **Existing UI installation** — Updating to `1.16.0b5` keeps legacy values by default. New UI installations enable **Translate entity states**. Review triggers, templates and select actions before changing this option. See the [migration checklist and examples](docs/automation.md).
- **Existing YAML installation** — Keep the five helpers and one sensor platform. The [example package](bedroom_heat.example.yaml) shows the required IDs. Replace the example devices, remove unused optional fields and load the package once. Pure YAML has no humidity control. A supplied `preferences.returns` mapping replaces the entire week. Omit unsupported fields on earlier versions.
- **Keep existing Apple Home buttons** — When idle, paused and local only, remove just the `platform: bedroom_heat` sensor entry. Keep the package, both buttons, both selectors and the date/time helper. Check the configuration and restart. Add the integration with the original devices and choose **Keep the five legacy YAML helpers**. Leave translated states off to preserve existing sensor templates. Keep using `input_button.press` for these buttons. Re-enter any YAML preferences under **Configure**.
- **Recovery** — For a mapping conflict, restore the original devices and complete pending work. Avoid editing or clearing `.storage`. If a command is unconfirmed, check the actual thermostat, fan or ventilation switch and the original settings shown on **Heating status**. Before downgrading, wait for recovery, pause, select local only and remove fields unsupported by the older version. Restore the matching full backup if in doubt.

For development, use a separate Home Assistant instance and simulated devices. Keep household configuration, activity history, recordings, logs and credentials out of this repository. The [test guide in Chinese](docs/testing.md) includes commands for running the package checks offline.
