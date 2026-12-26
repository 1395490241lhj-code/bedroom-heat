# Bedroom Heat

[简体中文](README.md) · English

Bedroom Heat is a community integration for Home Assistant. It uses a separate bedroom sensor to control one heating thermostat when the bedroom and the main floor warm at different rates. A living room sensor, weather, ventilation, humidity control and AI advice are optional.

**[1.16.0b8](https://github.com/1395490241lhj-code/bedroom-heat/releases/tag/1.16.0b8) is the current prerelease.** It changes one cold-protection rule. A manual thermostat change during a temporary cold-protection setting pauses cold protection for up to six hours, and that pause now ends when everyone leaves. Your configuration stays the same. If you update from `1.16.0b6` or earlier, also read about the `1.16.0b7` changes in [Household preferences](#household-preferences).

## Before you install

- Use Celsius in Home Assistant and for all temperature readings. The thermostat must support `heat` and report `current_temperature`. It can use a single `temperature` setpoint or a range with both `target_temp_low` and `target_temp_high`.
- The setup flow detects the thermostat type. Range thermostats must report both bounds before the controller can write them together. A fan is optional. If the device requires whole degrees, review the suggested values during setup, for example 22 °C away and 24 °C on return. For YAML, add `thermostat_type: single` for a single setpoint. The default remains `range`.
- Setup checks the precision of native climate entities. For example, if the thermostat accepts 0.25 °C steps from 7 °C and Home Assistant reports tenths, use 21.5 °C or 22 °C. A setting of 21.25 °C would appear as 21.2 °C and could be mistaken for a manual change.
- Use a bedroom sensor that reports in °C at least every ten minutes. A separate living room sensor lets the controller block further increases when that room is already warm. It cannot check this limit without a valid living room reading.
- Back up Home Assistant, including the integration and its stored state. Use one controller per installation. Check for other automations that write to the same equipment.

## Installation

1. On Home Assistant 2026.11 or newer, [open Bedroom Heat in Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=1395490241lhj-code&repository=bedroom-heat&category=integration). On 2026.10.4 with HACS, [open the HACS repository](https://my.home-assistant.io/redirect/hacs_repository/?owner=1395490241lhj-code&repository=bedroom-heat&category=integration). If the redirect fails, add `https://github.com/1395490241lhj-code/bedroom-heat` as a custom integration repository.
2. Enable prereleases if needed and select `1.16.0b8`. For a manual install, download the [ZIP](https://github.com/1395490241lhj-code/bedroom-heat/releases/download/1.16.0b8/bedroom_heat.zip) and [SHA256SUMS](https://github.com/1395490241lhj-code/bedroom-heat/releases/download/1.16.0b8/SHA256SUMS). Verify the file with `shasum -a 256 -c SHA256SUMS` from the download directory. Unpack the ZIP into `/config/custom_components/bedroom_heat/` so that `manifest.json` is directly inside that directory.
3. Restart Home Assistant when prompted, at a suitable maintenance time, and refresh the page. [Add the integration](https://my.home-assistant.io/redirect/config_flow_start/?domain=bedroom_heat) or go to **Settings → Devices & services → Add integration → Bedroom Heat**.
4. Select the thermostat and bedroom sensor. Add the optional devices you use. A humidifier requires a weather entity. The return preheat ceiling can be set from 24 to 25.5 °C in 0.5 °C steps. Leave the legacy YAML option off on a new installation.

## First use

New installations start **Paused** and **Local only**. On the device page, check the version, sensor readings, thermostat range, time zone and current settings. **Automatic** can send commands to real equipment.

New UI installations enable translated entity states by default. For example, when the interface displays “暂停”, automations read `paused`. Upgrades preserve existing values. See the [bilingual automation reference](docs/automation.md) for the exact values in each mode.

Connect your existing presence detection to the two buttons using the `button.press` action. Send **Last person left** once when the home becomes empty and **First person arrived** once when the first person returns. Each press changes the recorded occupancy. Test with simulated devices in a separate instance.

| Situation | Default behavior |
| --- | --- |
| Departure | An explicit departure signal starts the trip. The away setpoint is 21.5 °C. A schedule alone cannot start a trip. |
| Return | The return setpoint is 24 °C. The default return time is 17:30 on the departure day, Monday through Friday. Use **Expected return** for a one-time local date and time within 36 hours of departure. Preheat can start up to 90 minutes early. |
| 17:00–22:00 | Living room priority. Further increases are blocked at a living room temperature of 25 °C. |
| 22:00–08:00 | Bedroom priority. The bedroom target is 22–23 °C. The living room limit is 25.2 °C. |
| Manual change | Night control yields for 30 minutes by default. On recovery it restores only settings it still owns. |
| Cold bedroom | Sustained cold readings can trigger temporary heat. The thresholds depend on occupancy. A readback confirms the setting. Compressor operation needs separate evidence. |

Night control normally reviews conditions every 30 minutes. It can stop heat earlier at the upper bedroom target. Automatic settings are limited to 22.5–25.5 °C. The controller uses the smallest step the thermostat accepts and Home Assistant can report exactly. Fan choices are limited to supported modes from `auto`, `low` and `medium`. The controller assumes roughly a 1 °C gap between the wall temperature and the setpoint needed to start heating. Check how your thermostat actually behaves.

## Household preferences

Wait for trips and pending recovery to finish, choose **Paused** and **Local only**, then open **Settings → Devices & services → Bedroom Heat → Configure**. The last step saves all three pages together and reloads the entry. Control stays paused. Use **Reconfigure** to change devices, the preheat ceiling or the display setting.

1. **Weekly return times** use Home Assistant local time. For example, enter 16:45 on Monday and 12:15 on Saturday and leave the other days blank. Clearing the whole week disables regular preheating. A valid one-time return still works. A missed regular time does not roll over to tomorrow.
2. **Room priorities** have a start, changeover and end. The three times must be distinct and in that order within one day. A window from 21:00 to 07:00 with a 01:00 changeover crosses midnight. Either period can favor either room. During a daylight saving gap the next valid minute is used. A repeated minute uses its first occurrence.
3. **Comfort and manual override** distinguishes thermostat settings from measured room temperatures. Check the current return preheat ceiling on this page before saving.

| Setting | Allowed values |
| --- | --- |
| Away and return thermostat settings | 19.5–24.5 °C and 22.5–25.5 °C, using the effective step (default 0.5 °C when the device omits its step). Away must be lower. Return cannot exceed the preheat ceiling. Device limits also apply. |
| Bedroom lower and upper targets | 20–24.5 °C and 20.5–25 °C, in 0.5 °C steps. Keep the lower target below the upper one. |
| Cold night line and increase | −20 to 10 °C outside and 0–1 °C, both in 0.5 °C steps. The default increase of 0 °C keeps the same bedroom targets every night. |
| Living room limits | 20–25 °C with living room priority, 20–25.2 °C with bedroom priority, in 0.1 °C steps. Both compare the living room sensor. |
| Manual hold for night control | 30–180 minutes in 5-minute steps. Humidity control has its own 30-minute hold. |

The cold night settings are available from `1.16.0b7`. When the lowest outside temperature of the night is at or below the line, both bedroom targets go up by the chosen increase until wake-up. For example, with targets of 22–23 °C, a line of −5 °C and an increase of 0.5 °C, a night that reaches −5 °C uses 22.5–23.5 °C. The controller looks at the temperature reported by the weather entity and its hourly forecast until wake-up. Once a night counts as cold, it stays cold until wake-up, also after a restart. Without weather data in °C the usual targets apply. The upper target never goes above 25 °C.

`1.16.0b7` also changes three details of night control. Ventilation may be paused only while the bedroom is more than 0.5 °C below the lower target. This was fixed at 21.5 °C, so it changes only if you use a different lower target. After night control takes over a temporary cold-protection setting, it starts heating below 21 °C at the latest, even with a low bedroom target. An increase that the thermostat has not confirmed is dropped once the bedroom reaches the upper target.

Cold protection still requires 15 minutes of cold readings and 10 minutes of recovery. The cold and recovery thresholds are 20.5/21.5 °C when home, 19.5/20.5 °C when away and 20/21 °C when occupancy is unknown. If someone changes the thermostat during a temporary cold-protection setting, no new cold-protection heating starts for up to six hours, or until the bedroom has stayed at 21 °C for 10 minutes. From `1.16.0b8`, this pause also ends when everyone leaves while control is Automatic. Do not rely on this integration as the only means of protecting your home from cold.

Cold protection checks progress every 30 minutes after the thermostat confirms the temporary setting. When occupancy is known, the controller may raise the setting if the bedroom warms by less than 0.2 °C in that time and stays at or below the cold threshold. Device limits still apply. Scheduled preheating can request a higher setting as soon as it is due, even before the 30 minutes are up. Once someone is home, night control can take over a confirmed setting. Manual adjustments, stale readings and a hot living room can block an increase.

## Learning your heating rate

Under **Configure**, use the last page to choose **Return heating model**. **Standard** is the default for new and existing homes. It keeps the existing temperature bands and adjustments. **Observe only** compares local predictions with later measurements while using standard timing. **Adaptive** can change a scheduled start by up to 10 minutes either way, within a total lead of 15–90 minutes. The target, manual override, night controls and cold protection keep their own rules.

The model uses up to ten comparable trips from the past 90 days. It needs at least three valid samples followed by three consecutive successful checks of earlier predictions. A trip that ends below the goal cannot justify a shorter lead. Missing data, a cooling bedroom or a device change can keep standard timing in effect. The status sensor shows the rate, sample count, suggested lead and applied adjustment for the current trip. Select **Collect new heating samples** after moving a sensor. Your previous trips and standard corrections stay in storage.

For YAML use `learning_mode: observe` or `learning_mode: adaptive` at the sensor platform level. Increase `learning_generation` to start a new sample group. Wait until all trips and recovery actions finish before changing these settings. Learning uses local run records and works without an AI provider.

## Optional equipment and services

- **Humidity control** starts off. Try **Record only** to see the proposed target without sending a command. Both heating and humidity control must be automatic for writes. The controller estimates a cold-weather cap from outdoor temperature and window type. Set conventional double glazing or Low-E and adjust the cap by −20 to +5 percentage points. When it warms up the controller restores at most the owner's target. A manual change pauses adjustments for 30 minutes. Inspect the windows in cold weather and adjust for your home.
- **Ventilation** requires a switch the controller may operate. Night control may pause ventilation within the overlap between your configured window and 20:00–08:00. If a restart is unconfirmed, check the switch. A service call alone does not establish that ventilation has resumed.
- **AI advice** is optional. Choose **Local only** to prevent AI Task requests. Pausing heat alone can still allow advice requests. Set up a structured-output AI Task entity separately for OpenAI, Claude or Gemini. If the preferred provider is unavailable, other configured providers may be tried. Review every available provider before enabling cloud advice. Requests can include local time, occupancy, readings, trends, weather, target ranges, fan and ventilation state. The integration does not add addresses, entity lists or credentials. The AI integration manages credentials and billing. Local rules handle invalid or missing answers.

## Water saving, humidity boosts and refill reminders

Available from `1.16.0b6`. During UI setup or **Reconfigure**, choose a humidifier and a weather entity. Try **Record only** to check the readings and suggested changes. Set both heating and humidity control to **Automatic** to let the controller adjust the device.

Select a separate **Bedroom humidity** sensor to save water while everyone is away. With the default 40% floor, a confirmed last departure that day and a reading of at least 46% allow a higher target to drop to 43% between 08:00 and 17:00 local time by default. At 43% the normal target resumes, subject to the owner's setting and the cold-weather cap. An early arrival ends water saving immediately.

The following options are independent and default to off on new installations and upgrades. The humidifier and tank sensor must be in Home Assistant’s entity registry. The first two options also require a registered bedroom humidity sensor.

| Option | What happens when enabled |
| --- | --- |
| End water saving based on return time and tank level | If the tank is over 50% full, saving ends 60 minutes early. Above 20% and up to 50%, it ends 30 minutes early. If the reading is missing or at most 20%, saving ends at the expected return time. Saving ends by 22:00, or at 17:00 if no return time is available. |
| Raise the speed when humidity is low at home | With someone home and the unit at manual speed 3, ten minutes below 45% can trigger speed 4. Another 15 minutes below 40% after speed 4 is confirmed can trigger speed 5. As humidity recovers, speed 5 drops to 4 at 43% and the unit returns to 3 at 48%. The cold-weather cap or the original target can end the boost sooner. No new increases before 08:00 or from 21:45 onward. Boosts end at 22:00. |
| Learn water use by mode | Check the humidity status sensor for tank percentage points used per hour and sample counts by mode. **Record only** keeps new samples in memory. **Automatic** saves up to 24 completed intervals per mode locally. These estimates do not control the device or predict when the tank will run dry. |

Return timing follows the heating schedule or a valid one-time return time. A change to the expected time updates the schedule. Only an actual arrival signal establishes that someone is home.

**Check speed support.** A home boost requires fresh weather and room readings, water in the tank, and a device that reports its manual speed through `manual_gear` and supports `auto`, `manual_3` and `manual_4`. Speed 5 is optional. To save water from a manual speed, separately enable **Allow a temporary switch to automatic mode while away**. As humidity approaches the floor, the unit returns to the normal target but stays in automatic mode. At the end of the saving period the controller confirms the normal target before restoring the original speed.

Turning the unit off, changing its mode or adjusting the target ends temporary control. The integration never powers it on or switches it out of sleep mode. Wait for the original speed and target to return before pausing or replacing a device. Turn off the affected options, save, then reconfigure and enable them for the replacement.

If a device or sensor was already replaced during a temporary speed change, check the old unit manually. Once heating recovery is complete, select **Paused** and **Local only**. Use **Reconfigure** to turn off the affected options and correct the device selection. After saving, humidity control defaults to **Off** when a control binding was lost. Check the new readings before enabling it again.

### Refill reminders

- **Humidifier water level** takes a tank percentage. At 20% or less the humidity status shows a refill reminder. For a notification in Home Assistant, enable **Show refill notifications in Home Assistant** and set both controls to **Automatic**. A reading above 20% clears it.
- **Phone for refill reminders** is optional and independent of the in-app reminder. After selecting the tank sensor, choose one Home Assistant Companion App notification entity. With both controls set to **Automatic**, the phone gets one alert at 20% or less and a second after 10 continuous minutes at 0%. A new cycle starts after two minutes above 20%. Delivery may use the cloud. Leave this field blank if you already use an automation to send refill alerts to your phone.

Water supply, device capacity and the cold-weather cap can limit actual room humidity. See [automation values](docs/automation.md).

## Heating explained page

From `1.16.0b6`, **Heating explained** in the sidebar shows why the controller acts as it does. It is read-only. It has no control buttons and opening it changes nothing.

- **Now** shows what is in control, what it is waiting for and when it decides next.
- **Decisions** lists each night decision with the readings at that moment, the suggestion from the local rule or the AI, what the local limits changed and the setting that was sent. The chart shows how the bedroom, living room and wall temperatures responded. You can go back through earlier days.
- **Return preheat** splits the lead time into its parts and lists the temperatures reached on recent returns.
- **Rules** lists the times, temperatures and limits in effect, including your own preferences.
- **Humidifier** appears when a humidifier is configured. It explains the current target, the cold-weather cap and water saving.

The text follows each user's Home Assistant language, in English or Simplified Chinese. The sidebar title follows the system language. Reasons written by an AI stay in their original language. Everyone who can sign in to Home Assistant can open the page. Hide it by editing the sidebar if you do not need it. The chart uses Home Assistant history, so how far back it goes depends on your Recorder settings.

## Updates, migration and recovery

Back up the whole instance and choose an idle period. Pausing may start a restore, so check the equipment and wait for outstanding operations. Update using the original installation method. Replace the complete component directory for manual updates. Keep existing device mappings and check restored control modes after a restart.

- **Existing UI installation** — Updates keep your current settings. Review triggers, templates and select actions before changing **Translate entity states**. See the [migration checklist and examples](docs/automation.md).
- **Existing YAML installation** — Keep the five helpers and one sensor platform. The [example package](bedroom_heat.example.yaml) shows the required IDs. Replace the example devices, remove unused optional fields and load the package once. Pure YAML has no humidity control. A supplied `preferences.returns` mapping replaces the entire week. Omit unsupported fields on earlier versions.
- **Keep existing Apple Home buttons** — When idle, paused and local only, remove just the `platform: bedroom_heat` sensor entry. Keep the package, both buttons, both selectors and the date/time helper. Check the configuration and restart. Add the integration with the original devices and choose **Keep the five legacy YAML helpers**. Leave translated states off to preserve existing sensor templates. Keep using `input_button.press` for these buttons. Re-enter any YAML preferences under **Configure**.
- **Recovery** — For a mapping conflict, restore the original devices and complete pending work. Avoid editing or clearing `.storage`. If a command is unconfirmed, check the actual thermostat, fan or ventilation switch and the original settings shown on **Heating status**. Before downgrading, wait for recovery, pause, select local only and remove fields unsupported by the older version. Before going back to `1.16.0b6`, set the cold night line and increase to 0 and save, or remove `cold_line` and `cold_add` from YAML. That version refuses to load with settings it does not know. Restore the matching full backup if in doubt.

For development, use a separate Home Assistant instance and simulated devices. Keep household configuration, activity history, recordings, logs and credentials out of this repository. The [test guide in Chinese](docs/testing.md) includes commands for running the package checks offline.
