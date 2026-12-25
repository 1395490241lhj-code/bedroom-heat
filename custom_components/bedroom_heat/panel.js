// Sidebar page that explains heating decisions. Read-only: it calls no Home Assistant service.
// Plain browser code with no build step. All text goes in through text nodes, never as HTML.

const COMMAND = "bedroom_heat/explain";
const LABELS = "component.bedroom_heat.entity.sensor.";

// Every text of the page as [English, Simplified Chinese]. {name} is filled in by _t(). One entry per line.
const TEXT = {
  title: ["Heating explained", "温控说明"],
  menu: ["Open the sidebar", "打开侧边栏"],
  loading: ["Loading…", "正在读取…"],
  failed: ["The heating data cannot be read right now.", "暂时读不到温控数据。"],
  retry: ["Trying again in a minute.", "一分钟后自动重试。"],
  updated: ["Updated {time}", "更新于 {time}"],
  stale: ["Connection lost. Data from {time}", "连接中断，数据停在 {time}"],
  comma: [", ", "，"],
  colon: [": ", "："],
  no_reading: ["no reading", "无读数"],
  bedroom: ["Bedroom", "卧室"],
  living: ["Living room", "客厅"],
  wall: ["Thermostat", "墙温"],
  setpoint: ["Heat setpoint", "制热设定"],
  outside: ["Outside", "室外"],
  first_living_room: ["Living room first", "客厅优先"],
  first_bedroom: ["Bedroom first", "卧室优先"],
  fan_auto: ["fan auto", "自动风"],
  fan_low: ["fan low", "低风"],
  fan_medium: ["fan medium", "中风"],
  fan_high: ["fan high", "高风"],
  presence_home: ["Someone home", "有人在家"],
  presence_away: ["Everyone away", "全家离家"],
  presence_unknown: ["Presence unknown", "在家状态未知"],

  now_paused: ["Paused", "已暂停"],
  now_paused_why: ["Automatic control is off. The thermostat keeps its present setpoint until you switch control back to Automatic.", "自动控制关着，恒温器保持现在的设定。切回「自动」后才会继续调。"],
  now_cold: ["Cold protection", "低温保护"],
  now_cold_why: ["The bedroom is too cold, so the heat setpoint is raised to {target} for now.", "卧室太冷，临时把制热设定提到 {target}。"],
  now_cold_end: ["It returns to {restore} once the bedroom has stayed at {stop} or above for {minutes} minutes.", "卧室连续 {minutes} 分钟达到 {stop} 后，改回 {restore}。"],
  now_preheat: ["Return preheat", "回家预热"],
  now_preheat_due: ["Expected home at {time}.", "预计 {time} 到家。"],
  now_preheat_why: ["The thermostat was asked for {target}.", "已要求恒温器提到 {target}。"],
  now_away: ["Away", "离家保温"],
  now_arriving: ["Departure or arrival in progress", "离家或到家交接"],
  now_away_why: ["While everyone is out the heat setpoint stays at {away}.", "家里没人时，制热设定保持 {away}。"],
  now_away_plan: ["Expected home at {due}. Preheat is planned for {start}.", "预计 {due} 到家，计划 {start} 开始预热。"],
  now_away_none: ["No usable return time yet, so preheat will not start on its own.", "还没有可用的预计到家时间，所以不会自动预热。"],
  now_away_free: ["Everyone is out, but no trip is being controlled now. The thermostat keeps its present setpoint, and preheat will not start on its own.", "家里没人，但现在没有由它控制的行程。恒温器保持现在的设定，也不会自动预热。"],
  now_owner: ["You changed it by hand", "你刚手动调过"],
  now_owner_why: ["Control is on hold. Around {time} it continues from your setpoint.", "已让出控制，约 {time} 从你设的温度接着调。"],
  now_unconfirmed: ["Stopped for tonight", "今晚已停止调整"],
  now_unconfirmed_why: ["The thermostat did not confirm the last command. To avoid sending it again and again, nothing more is adjusted tonight.", "上一条指令没得到恒温器确认，为避免反复下发，今晚不再调。"],
  now_night: ["Night control · {priority}", "夜间调控 · {priority}"],
  now_not_heating: ["The thermostat is not in heat mode, so nothing is adjusted.", "恒温器不在制热模式，所以不会调整。"],
  now_last: ["{time}: {action}. {cause}.", "{time} {action}：{cause}。"],
  now_last_plain: ["{time}: {action}.", "{time} {action}。"],
  now_no_decision: ["No decision yet tonight.", "今晚还没有判断记录。"],
  now_gate: ["It cannot adjust right now: {why}.", "现在不能调整：{why}。"],
  now_next: ["Next decision around {time}.", "下次判断约 {time}。"],
  now_idle: ["No active adjustment", "现在不主动调温"],
  now_idle_why: ["Your setpoint stays in place. Temporary heat only starts when the bedroom stays at {start} or below for {minutes} minutes.", "沿用你的设定。卧室连续 {minutes} 分钟不高于 {start} 才会临时加热。"],
  now_idle_next: ["Night control starts at {time}.", "{time} 开始夜间调控。"],
  now_raised: ["The preheat used a higher setpoint. It goes back to {home} once the bedroom is warm enough.", "这次预热用了更高的设定，卧室够暖后会改回 {home}。"],
  now_blocked: ["Cold protection is on hold until {time} at the latest, after a manual change or an unconfirmed command.", "因为手动调整或指令未确认，低温保护暂停，最迟 {time} 恢复待命。"],
  place_below: ["Bedroom, below the target of {range}", "卧室，低于目标 {range}"],
  place_above: ["Bedroom, at the upper target of {high}", "卧室，已到目标上限 {high}"],
  place_inside: ["Bedroom, within the target of {range}", "卧室，在目标 {range} 内"],
  cold_night: ["The lowest outside temperature tonight is {coldest}, so the bedroom target moved up from {usual} to {range}.", "今晚室外最低 {coldest}，卧室目标从 {usual} 上移到 {range}。"],
  place_none: ["No bedroom reading in the last 10 minutes", "卧室没有 10 分钟内的读数"],
  zone_target: ["Target {range}", "目标 {range}"],
  zone_cold: ["Cold protection from {c} down", "{c} 以下启动低温保护"],
  zone_living: ["No increases from {c}", "{c} 起不再上调"],
  zone_wall: ["Starts at {start}, stops at {stop}", "{start} 启动，{stop} 停"],
  wall_missing: ["The thermostat reports no temperature or heat setpoint.", "恒温器没有上报墙温或制热设定。"],
  wall_rule: ["The thermostat only looks at its own reading. Heating starts at about {start} and stops at {stop}.", "恒温器只看墙温：降到约 {start} 才启动制热，升到 {stop} 停。"],
  wall_heating: ["It is heating now, at {wall}.", "现在正在制热，墙温 {wall}。"],
  wall_waiting: ["It now reads {wall} and must drop another {gap} before heating starts.", "现在 {wall}，还要再降 {gap} 才会启动。"],
  wall_ready: ["It now reads {wall}, low enough to start.", "现在 {wall}，已经低到可以启动。"],

  story: ["How each adjustment came about", "每次调整的来龙去脉"],
  range: ["Time range", "时间范围"],
  view_night: ["Night", "夜间"],
  view_day: ["Full day", "整天"],
  day_before: ["Previous day", "前一天"],
  day_after: ["Next day", "后一天"],
  night_of: ["Night of {date}", "{date}夜"],
  count: ["Decisions: {all}, adjustments: {changed}", "判断 {all} 次，其中调整 {changed} 次"],
  marks: ["▲ up   ▼ down   ◆ fan or ventilation only   ○ no change   ✕ not applied", "▲ 上调　▼ 下调　◆ 只改风档或新风　○ 维持　✕ 没执行"],
  empty_before: ["Night control starts at {time}. It then records a decision about every {interval} minutes.", "夜间调控从 {time} 开始，之后大约每 {interval} 分钟记一次。"],
  empty: ["No decisions in this night. None are recorded while everyone is out, control is paused or the thermostat is not in heat mode.", "这一夜没有判断记录。家里没人、暂停或恒温器不在制热模式时不会记录。"],
  chart: ["Temperatures and {count} decisions, {date}. Use the left and right arrow keys to change the decision.", "{date}温度和 {count} 次判断。左右方向键切换判断。"],
  chart_target: ["Bedroom target", "卧室目标"],
  chart_day: ["Day", "白天"],
  chart_heating: ["Heat", "制热"],
  chart_heating_now: ["Heating", "正在制热"],
  chart_cold: ["Cold protection", "低温保护"],
  chart_preheat: ["Preheat", "预热"],
  chart_sparse: ["Home Assistant returned no continuous history for this time. The lines only connect the readings kept with each decision.", "HA 里读不到这段时间的连续历史，曲线只连接每次判断时的读数。"],

  pick_before: ["Previous decision", "上一次判断"],
  pick_after: ["Next decision", "下一次判断"],
  act_none: ["No advice received", "没有得到建议"],
  act_blocked: ["Not applied", "没有执行"],
  act_kept: ["Kept at {c}", "维持 {c}"],
  act_changed: ["Adjusted", "已调整"],
  act_setpoint: ["Setpoint {from} → {to}", "设定 {from} → {to}"],
  act_erv_on: ["ventilation on", "打开新风"],
  act_erv_off: ["ventilation paused", "暂停新风"],
  step_seen: ["Saw", "看到"],
  step_advice: ["Advice", "建议"],
  step_limits: ["Local limits", "本地限制"],
  step_action: ["Action", "执行"],
  step_after: ["Afterwards", "之后"],
  seen_warm: ["Bedroom {c}, at the upper target", "卧室 {c}，到了上限"],
  seen_cold: ["Bedroom {c}, below {line}", "卧室 {c}，低于 {line}"],
  seen_low: ["Bedroom {c}, slightly below target", "卧室 {c}，比目标略低"],
  seen_in: ["Bedroom {c}, within target", "卧室 {c}，在目标内"],
  seen_none: ["No bedroom reading", "卧室无读数"],
  seen_target: ["Target at the time {range}", "当时的目标 {range}"],
  seen_setpoint: ["Setpoint at the time {c}", "原设定 {c}"],
  adviser_local: ["Local rule", "本地规则"],
  adviser_cloud: ["AI service", "AI 服务"],
  advice_none: ["No advice", "没有建议"],
  advice_failed: ["The AI service gave no usable answer ({why}), so the local rule decided.", "AI 服务没给出可用回答（{why}），改用本地规则。"],
  advice_extra: ["An extra check because the living room stayed warm.", "客厅持续偏热时的额外检查。"],
  limits_none: ["Nothing to check", "没有可检查的建议"],
  limits_pass: ["Passed", "没有拦截"],
  limits_pass_why: ["The advice was within the allowed range.", "建议在允许范围内。"],
  limits_changed: ["Changed to {choice}", "改成 {choice}"],
  limits_changed_why: ["The advice went beyond what is allowed in one step, so it was narrowed.", "建议超出这次允许的范围，按本地限制收窄。"],
  effect_ready: ["The thermostat reads {wall}, low enough to start heating.", "墙温 {wall}，已低到能启动制热。"],
  effect_stop: ["The thermostat reads {wall}, at or above the setpoint, so heating stops.", "墙温 {wall}，已到设定，停止制热。"],
  effect_running: ["The thermostat reads {wall}, above its start point of {start}. It was already heating and continues.", "墙温 {wall}，还没降到启动线 {start}。当时已在制热，会继续。"],
  effect_waiting: ["The thermostat reads {wall}, above its start point of {start}, so heating does not start right away.", "墙温 {wall}，还没降到启动线 {start}，不会马上启动制热。"],
  after_room: ["Bedroom {c}", "卧室 {c}"],
  after_same: ["No change after {minutes} minutes.", "{minutes} 分钟后没有变化。"],
  after_up: ["Up {change} after {minutes} minutes.", "{minutes} 分钟后升了 {change}。"],
  after_down: ["Down {change} after {minutes} minutes.", "{minutes} 分钟后降了 {change}。"],
  after_history: ["{minutes} minutes later, from the Home Assistant history.", "{minutes} 分钟后，取自 HA 的历史记录。"],
  after_pending: ["No result yet", "还没有结果"],
  after_pending_why: ["The next decision fills this in.", "下一次判断时补上。"],
  after_loading: ["Loading", "正在读取"],
  after_loading_why: ["Waiting for the Home Assistant history.", "等 HA 返回历史读数。"],
  after_missing: ["No record", "没有记录"],
  after_missing_why: ["There is no later reading to compare.", "之后没有可对照的读数。"],
  after_unread: ["Not available", "读不到"],
  after_unread_why: ["Home Assistant returned no history for this time. It may have just started, or the history was already removed.", "HA 没有返回这段历史，可能刚启动，也可能已经清理。"],
  list: ["List all decisions ({count})", "列出全部 {count} 次判断"],
  col_time: ["Time", "时间"],
  col_result: ["Result", "结果"],
  col_reason: ["Reason", "理由"],

  why_record_only: ["it only records advice", "只做记录"],
  why_hold: ["you changed the thermostat by hand and control is on hold", "你刚手动调过，正在让出控制"],
  why_unconfirmed: ["the thermostat did not confirm a command, so adjustments stopped for tonight", "指令没得到恒温器确认，今晚停止调整"],
  why_paused: ["automatic control is paused", "自动控制已暂停"],
  why_away: ["everyone is out, so the away rules apply", "家里没人，交给离家流程"],
  why_trip: ["a departure or arrival is still in progress", "离家或到家流程还没结束"],
  why_cold: ["cold protection is heating", "低温保护正在加热"],
  why_pending: ["the thermostat has not confirmed the last command yet", "上一条指令还没得到恒温器确认"],
  why_transition: ["the thermostat state is still changing", "恒温器状态还在变化"],
  why_phase_changed: ["the time window or room priority changed while waiting for advice", "等建议的这段时间里，换了时段或优先房间"],
  why_thermostat_changed: ["the thermostat settings changed while waiting for advice", "等建议的这段时间里，恒温器设定变了"],
  why_stop_changed: ["the reason for stopping heat no longer applied", "提前收热的条件已经不成立"],
  why_unchanged: ["no change was needed", "无需改动"],
  error_no_reply: ["no reply", "没有回答"],
  error_limits: ["outside the local limits", "超出本地限制"],
  reason_local: ["Local rule", "按本地规则"],
  reason_cooling: ["The bedroom is below target or still cooling", "卧室低于目标或仍在降温"],
  reason_above: ["The bedroom is slightly above target", "卧室略高于目标"],
  reason_warm: ["The bedroom is above target", "卧室高于目标"],
  reason_living_hot: ["The living room stayed warm and the bedroom is comfortable, so heating stops for now", "客厅持续偏热，卧室已达标，暂时收热"],
  reason_stop_changed: ["The reason for stopping heat no longer applied", "提前收热的条件已经不成立"],
  reason_living_veto: ["The living room is at its limit, so the increase was cancelled", "客厅已达阻升线，取消上调"],
  reason_room_veto: ["The bedroom reached {c}, so the increase was cancelled", "卧室已到 {c}，取消上调"],
  reason_room_warm: ["The bedroom reached {c}, so heating stops until it cools", "卧室已到 {c}，停止加热等降温"],
  reason_room_cold: ["The bedroom is below {c}, so the setpoint goes to a level that starts heating", "卧室低于 {c}，设定提到能启动加热的温度"],
  reason_heating_limit: ["The bedroom is below {c} and the setpoint is at its limit. Heating starts once the thermostat reading drops", "卧室低于 {c}，设定已到上限，墙温降下来才会加热"],
  reason_raise_blocked: ["The bedroom is below {c}, but the thermostat reading or the living room is already too warm for an increase", "卧室低于 {c}，但墙温或客厅已偏高，不再上调"],

  rules: ["The rules it follows", "它按什么规则调"],
  rules_note: ["Only one set of rules is in charge at a time. The numbers come from your settings and the running program.", "同一时刻只有一套规则在管。数字取自你的设置和正在运行的程序。"],
  rule_active: ["In charge now", "现在由它管"],
  rule_paused: ["Paused", "暂停"],
  rule_paused_when: ["When control is set to Paused", "切到「暂停」时"],
  rule_paused_what: ["Nothing is adjusted. Settings changed for the night are put back first.", "什么都不调。夜间改过的设定会先归还。"],
  rule_manual: ["Manual change", "你手动调温"],
  rule_manual_when: ["After a change on the thermostat at night", "夜间改动恒温器后"],
  rule_manual_what: ["Night control holds for {minutes} minutes, then continues from your setpoint.", "夜间让出 {minutes} 分钟，再从你设的温度接着调。"],
  rule_cold: ["Cold protection", "低温保护"],
  rule_cold_when: ["When the bedroom stays too cold", "卧室持续过冷时"],
  rule_cold_what: ["Starts after {cold} minutes of cold readings and ends after {warm} minutes of recovery.", "连续 {cold} 分钟过冷才启动，连续 {warm} 分钟回温才结束。"],
  rule_cold_line: ["{who}: starts at {start}, ends at {stop}", "{who}：{start} 启动，{stop} 结束"],
  rule_cold_review: ["Every {minutes} minutes it checks the progress. If the bedroom barely warms, the setpoint can go higher, up to {max}.", "每 {minutes} 分钟复查一次，几乎没升温时可以再提高设定，最高 {max}。"],
  rule_away: ["Away and return", "离家和回家"],
  rule_away_when: ["After a departure signal", "收到离家信号后"],
  rule_away_what: ["The setpoint drops to {away}. The start of the preheat follows from the bedroom temperature, how fast it cools, the weather and earlier results. It then goes to {home}, or up to {max} while the thermostat reading is high.", "离家后降到 {away}。按卧室温度、降温速度、天气和以往结果算出提前量，到点提到 {home}。墙温偏高时可更高，最高 {max}。"],
  rule_night: ["Night control", "夜间调控"],
  rule_night_what: ["It decides about every {interval} minutes. An AI service or the local rule gives advice, and local limits check it before anything is sent.", "大约每 {interval} 分钟判断一次。先由 AI 服务或本地规则给建议，再过一遍本地限制。"],
  rule_night_cold: ["The bedroom target is normally {usual}. Once the lowest outside temperature of the night, measured or forecast until {wake}, is {line} or lower, it is {cold} until {wake}.", "卧室目标平时是 {usual}。{wake} 前，实测或预报的室外最低气温只要不高于 {line}，当晚就改用 {cold}。"],
  rule_night_warm: ["Heating stops once the bedroom reaches {high}.", "卧室到 {high} 就停止加热。"],
  rule_night_living_room: ["{from}–{to}, living room first: heating is only forced when the bedroom is below {cold}.", "{from}–{to} 客厅优先：卧室低于 {cold} 才强制加热。"],
  rule_night_bedroom: ["{from}–{to}, bedroom first: when the bedroom is below {cold}, the setpoint goes to a level that starts heating.", "{from}–{to} 卧室优先：卧室低于 {cold} 就提到能启动制热的温度。"],
  rule_night_limit: ["No increases while the living room is at {limit} or above.", "客厅到 {limit} 不再上调。"],
  rule_night_hot: ["Heating also stops early when the living room stays at that limit for {minutes} minutes and the bedroom is within target.", "客厅连续 {minutes} 分钟到线，卧室也在目标内时，会提前停止加热。"],
  rule_night_range: ["The heat setpoint stays between {min} and {max}. It is not raised while the thermostat reads above {wall}.", "制热设定只在 {min}–{max} 之间。墙温高于 {wall} 不上调。"],
  rule_night_fan: ["The fan can run on auto, low or medium, never on high.", "风档只用自动、低和中，不用高风。"],
  rule_night_end: ["At {wake} the settings from before the night are restored.", "{wake} 归还夜间开始前的设定。"],
  rule_night_erv: ["Between {from} and {until}, ventilation may only be paused while the bedroom is below {below}, for up to {off} minutes. After that it runs for at least {air} minutes.", "{from}–{until} 之间，卧室低于 {below} 才能暂停新风，一次最多 {off} 分钟，重新打开后至少开 {air} 分钟。"],
  rule_idle: ["Any other time", "其余时间"],
  rule_idle_when: ["At home outside the night window", "在家，且不在夜间时段"],
  rule_idle_what: ["No active adjustment. Only cold protection stays on.", "不主动调温，只留着低温保护。"],

  preheat: ["How early preheat starts", "提前多久开始预热"],
  preheat_plan: ["Expected home at {due}. Preheat starts {lead} minutes earlier, at {start}.", "预计 {due} 到家，提前 {lead} 分钟，也就是 {start} 开始。"],
  preheat_note: ["This is recalculated as the bedroom and the weather change, until the preheat starts.", "卧室温度和天气变化时会重新计算，直到开始预热。"],
  preheat_started: ["This preheat started {lead} minutes before the expected return.", "这次提前了 {lead} 分钟，已经开始预热。"],
  preheat_waiting: ["The present plan is to start {lead} minutes before the expected return.", "目前计划提前 {lead} 分钟开始。"],
  preheat_none: ["No trip in progress. After the next departure it starts from the bedroom temperature and then applies corrections.", "现在没有进行中的行程。下次离家时，先按卧室温度取一档，再加减修正。"],
  preheat_fresh: ["No returns recorded yet, so these are the starting values. The cooling rate and the weather can still change the lead on the way.", "还没有到家记录，这些是起始值。出发后还会按降温速度和天气再调。"],
  preheat_samples: ["Corrections from {count} returns are included: {list} minutes. The cooling rate and the weather can still change the lead on the way.", "已经算上 {count} 次到家结果的修正：{list} 分钟。出发后还会按降温速度和天气再调。"],
  band_75: ["Bedroom {to} or below", "卧室 {to} 及以下"],
  band_60: ["{from} to {to}", "{from} 到 {to}"],
  band_30: ["{from} to {to}", "{from} 到 {to}"],
  lead_base: ["Bedroom temperature", "按卧室温度分档"],
  lead_falling: ["Bedroom is cooling", "卧室正在降温"],
  lead_arrivals: ["Earlier returns", "以往到家结果的修正"],
  lead_weather: ["Weather and sun", "天气和日照"],
  lead_limit: ["Limit of 15 to 90 minutes", "15–90 分钟上下限"],
  lead_rate: ["Learned heating rate", "学到的升温速度"],
  lead_no_reading: ["No bedroom reading, fixed value", "没有卧室读数，用固定值"],
  lead_warm: ["Bedroom is warm enough", "卧室已经够暖"],
  total: ["Total", "合计"],
  minutes: ["{n} min", "{n} 分"],
  learning: ["Learning the heating rate: {mode}. {state}.", "按升温速度学习：{mode}。{state}。"],
  learning_rate: ["The bedroom warms by about {rate} per hour, from {count} usable preheats.", "卧室每小时约升 {rate}，来自 {count} 次有效预热。"],
  learning_advice: ["It suggests starting {proposed} minutes ahead instead of {baseline}.", "它建议提前 {proposed} 分钟，标准值是 {baseline} 分钟。"],
  run_moved: ["Bedroom {from} → {to}", "卧室 {from} → {to}"],
  run_unknown: ["Bedroom readings incomplete", "卧室读数不全"],
  run_lead: ["started {lead} minutes ahead", "提前 {lead} 分钟"],
  status_held: ["recovered and stable", "已回温并稳住"],
  status_reached: ["target reached", "达到目标"],
  status_not_reached: ["target not reached", "没到目标"],
  status_missing: ["too few readings", "读数不足"],
  status_interrupted: ["interrupted", "中途停止"],

  humidifier: ["What the humidifier is doing", "加湿器在做什么"],
  humidity_room: ["Bedroom humidity", "卧室湿度"],
  humidity_floor: ["Lowest level while away {n}%", "离家时不低于 {n}%"],
  humidity_water: ["Water level", "水位"],
  humidity_refill: ["Refill reminder at {n}%", "{n}% 起提醒补水"],
  humidity_target: ["Device target", "设备目标"],
  humidity_owner: ["Your target", "你设的目标"],
  humidity_cap: ["Cold-weather limit", "冷天上限"],
  humidity_boost_limit: ["Boost allowed up to", "补湿不超过"],
  humidity_original: ["Speed before the change", "调整前的档位"],
  humidity_boost_speed: ["Boost speed", "正在补湿"],
  humidity_saving: ["Water saving until", "节水到"],
  humidity_speed: ["Speed {n}", "{n} 档"],
  note_below_floor: ["The cold-weather limit is below 45%. Indoor air may feel dry.", "冷天上限低于 45%，室内会偏干。"],
  note_blocked_above_cap: ["The humidifier target is above the cold-weather limit, but it is only recording for now.", "加湿器目标高于冷天上限，但现在只记录、不调整。"],
  note_gave_up: ["The humidifier did not accept the new target twice. It waits until the target changes.", "加湿器两次都没有接受新目标，目标变化前不再重试。"],
};

const SERIES = [
  { key: "bedroom", seen: "room", color: "--room" },
  { key: "living", seen: "living", color: "--living" },
  { key: "wall", seen: "wall", color: "--wall" },
  { key: "setpoint", seen: "setpoint", color: "--ink" },
];

const SVG = "http://www.w3.org/2000/svg";
const number = (value) => typeof value === "number" && Number.isFinite(value);
const signed = (value) => `${value > 0 ? "+" : value < 0 ? "−" : "±"}${Math.abs(value)}`;
// Rough width of a chart label at 12px, to leave out labels that would collide.
const wide = (text) => [...text].reduce((sum, letter) => sum + (letter > "\u2e7f" ? 12 : 6.4), 0);
const clamp = (value, low, high) => Math.min(Math.max(value, low), high);

function build(node, attributes, children) {
  for (const [key, value] of Object.entries(attributes || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(3)) {
    if (child !== null && child !== undefined && child !== false) node.append(child);
  }
  return node;
}
const h = (tag, attributes, ...children) => build(document.createElement(tag), attributes, children);
const s = (tag, attributes, ...children) => build(document.createElementNS(SVG, tag), attributes, children);

const STYLE = `
:host { display: block; min-height: 100%; background: var(--primary-background-color, #f6f6f6);
  color: var(--ink); font-family: var(--ha-font-family-body, Roboto, "PingFang SC", "Noto Sans SC", sans-serif);
  --ink: var(--primary-text-color, #191919); --soft: var(--secondary-text-color, #666);
  --line: var(--divider-color, rgba(0,0,0,.12)); --card: var(--ha-card-background, var(--card-background-color, #fff));
  --room: #257de0; --living: #f47230; --wall: #00b894; --warn: #b26a00; --wash: rgba(37,125,224,.12); --hot: rgba(244,114,48,.55); }
:host([dark]) { --room: #338ced; --living: #e76624; --wall: #00a888; --warn: #fbb315; --wash: rgba(51,140,237,.2); --hot: rgba(231,102,36,.7); }
* { box-sizing: border-box; }
header { position: sticky; top: 0; z-index: 2; display: flex; align-items: center; gap: 4px; height: var(--header-height, 56px);
  padding: 0 16px 0 4px; background: var(--app-header-background-color, var(--primary-color, #03a9f4)); color: var(--app-header-text-color, #fff); }
header h1 { flex: 1; margin: 0; font-size: 20px; font-weight: 400; }
header span { font-size: 12px; opacity: .85; }
button { font: inherit; color: inherit; background: none; border: 0; padding: 0; cursor: pointer; }
button:focus-visible, summary:focus-visible, svg:focus-visible { outline: 2px solid var(--room); outline-offset: 2px; }
.icon { width: 48px; height: 48px; display: grid; place-items: center; border-radius: 50%; }
.icon svg { width: 24px; height: 24px; fill: currentColor; }
main { max-width: 1080px; margin: 0 auto; padding: 16px; display: grid; gap: 16px; grid-template-columns: repeat(2, minmax(0, 1fr)); }
section { background: var(--card); border: 1px solid var(--ha-card-border-color, var(--line)); border-radius: var(--ha-card-border-radius, 12px);
  padding: 20px; min-width: 0; }
.wide { grid-column: 1 / -1; }
h2 { margin: 0 0 4px; font-size: 18px; font-weight: 500; }
p { margin: 0; line-height: 1.6; }
.soft { color: var(--soft); font-size: 14px; }
.note { color: var(--soft); font-size: 13px; line-height: 1.6; margin-top: 12px; }
.now { display: grid; grid-template-columns: minmax(0, 5fr) minmax(0, 7fr); gap: 32px; align-items: center; }
.who { display: inline-block; font-size: 14px; font-weight: 500; padding: 4px 10px; border-radius: 6px; background: var(--wash); }
.hero { font-size: 52px; line-height: 1.1; font-weight: 500; margin: 16px 0 2px; letter-spacing: -.01em; }
.hero small { font-size: 24px; font-weight: 400; margin-left: 2px; }
.reason { margin-top: 14px; font-size: 16px; }
.gauge { display: grid; gap: 18px; }
.gauge svg { display: block; width: 100%; height: 34px; overflow: visible; }
.gauge .top { display: flex; justify-content: space-between; align-items: baseline; font-size: 14px; }
.gauge .top b { font-size: 17px; font-weight: 500; font-variant-numeric: tabular-nums; }
.bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; margin-bottom: 12px; }
.bar h2 { margin: 0; flex: 1 1 200px; }
.days { display: flex; align-items: center; }
.days b { min-width: 128px; text-align: center; font-weight: 500; font-size: 15px; }
.days button { width: 40px; height: 40px; border-radius: 50%; font-size: 20px; }
.days button[disabled] { opacity: .3; cursor: default; }
.tabs { display: flex; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; font-size: 14px; }
.tabs button { padding: 8px 14px; min-height: 40px; }
.tabs button[aria-pressed=true] { background: var(--wash); font-weight: 500; }
.readout { display: flex; flex-wrap: wrap; gap: 4px 18px; font-size: 14px; min-height: 24px; align-items: baseline; }
.readout b { font-weight: 500; font-variant-numeric: tabular-nums; }
.readout i { display: inline-block; width: 14px; height: 3px; border-radius: 2px; vertical-align: middle; margin-right: 6px; }
.chart { margin: 8px 0 4px; min-height: 320px; touch-action: pan-y; }
.chart svg { display: block; width: 100%; cursor: pointer; }
.chart text { font-size: 12px; fill: var(--soft); font-variant-numeric: tabular-nums; }
.key { display: flex; flex-wrap: wrap; gap: 4px 16px; color: var(--soft); font-size: 13px; }
.steps { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); margin: 12px 0 0; padding: 0; list-style: none; border-top: 1px solid var(--line); }
.steps li { padding: 14px 14px 4px 0; font-size: 14px; line-height: 1.55; min-width: 0; overflow-wrap: anywhere; }
.steps li + li { padding-left: 14px; border-left: 1px solid var(--line); }
.steps h3 { margin: 0 0 6px; font-size: 13px; font-weight: 500; color: var(--soft); }
.steps strong { font-weight: 500; font-size: 16px; display: block; }
.picked { display: flex; align-items: center; gap: 4px; margin-top: 16px; }
.picked b { font-weight: 500; font-size: 16px; }
.picked button { width: 40px; height: 40px; border-radius: 50%; font-size: 20px; }
.picked button[disabled] { opacity: .3; cursor: default; }
details { margin-top: 16px; border-top: 1px solid var(--line); }
summary { padding: 14px 0 6px; cursor: pointer; font-size: 15px; }
.rows { width: 100%; border-collapse: collapse; font-size: 14px; }
.rows th { text-align: left; font-weight: 500; font-size: 13px; color: var(--soft); padding: 8px 12px 8px 0; }
.rows td { padding: 9px 12px 9px 0; border-top: 1px solid var(--line); vertical-align: top; font-variant-numeric: tabular-nums; }
.rows tr.on td { background: var(--wash); }
.rows td:first-child, .rows th:first-child { padding-left: 8px; white-space: nowrap; }
.rows td button { text-decoration: underline; text-underline-offset: 3px; text-decoration-color: var(--line); min-height: 24px; }
.rules { list-style: none; margin: 12px 0 0; padding: 0; }
.rules > li { display: grid; grid-template-columns: 148px minmax(0, 1fr); gap: 4px 20px; padding: 14px 12px; border-top: 1px solid var(--line); line-height: 1.6; font-size: 15px; }
.rules > li.on { background: var(--wash); border-radius: 8px; border-top-color: transparent; }
.rules b { font-weight: 500; }
.rules em { font-style: normal; font-size: 13px; display: block; color: var(--soft); }
.rules ul { margin: 6px 0 0; padding-left: 18px; }
.sum { margin: 14px 0 0; font-size: 14px; display: grid; gap: 8px; }
.sum div { display: grid; grid-template-columns: minmax(0, 10.5em) minmax(0, 1fr) 4.5em; gap: 10px; align-items: center; }
.sum svg { width: 100%; height: 14px; display: block; }
.sum span:last-child { text-align: right; font-variant-numeric: tabular-nums; }
.runs { list-style: none; margin: 14px 0 0; padding: 0; font-size: 14px; }
.runs li { padding: 10px 0; border-top: 1px solid var(--line); line-height: 1.55; }
.warn { color: var(--warn); }
.plain { padding: 48px 20px; text-align: center; }
@media (max-width: 800px) {
  main { grid-template-columns: minmax(0, 1fr); padding: 8px; gap: 8px; }
  section { padding: 16px; }
  .now { grid-template-columns: minmax(0, 1fr); gap: 20px; }
  .chart { min-height: 250px; }
  .steps { grid-template-columns: minmax(0, 1fr); }
  .steps li, .steps li + li { display: grid; grid-template-columns: 76px minmax(0, 1fr); gap: 0 8px; padding: 12px 0; border-left: 0; }
  .steps li + li { border-top: 1px solid var(--line); }
  .steps h3 { margin: 2px 0 0; }
  .rules > li { grid-template-columns: minmax(0, 1fr); }
  .rows .optional { display: none; }
}
`;

class BedroomHeatPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._day = null; // Start of the period on screen. Null follows the server's choice.
    this._view = "night";
    this._picked = null; // Time of the decision explained below the chart.
    this._history = new Map();
    this._open = false;
    this._request = 0;
  }

  set hass(hass) {
    const before = this._hass;
    this._hass = hass;
    this.toggleAttribute("dark", Boolean(hass.themes && hass.themes.darkMode));
    if (!before || before.language !== hass.language) this._loadLabels();
    if (!before) {
      this._load();
      return;
    }
    if ((before.language !== hass.language || before.localize !== hass.localize) && this._data) this._render();
    const watched = this._data && Object.values(this._data.entities).filter(Boolean);
    if (watched && watched.some((id) => before.states[id] !== hass.states[id]) && !this._soon) {
      this._soon = setTimeout(() => { this._soon = null; this._load(); }, 3000);
    }
  }

  connectedCallback() {
    this._timer = setInterval(() => this._load(), 60000);
    this._resize = new ResizeObserver(() => {
      if (this._chart && Math.abs(this._chart.clientWidth - this._drawn) > 1) this._drawChart();
    });
    this._resize.observe(this);
    if (this._hass) this._load();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    clearTimeout(this._soon);
    this._soon = null;
    this._resize.disconnect();
  }

  // Text

  get _chinese() {
    return this._hass.language === "zh-Hans"; // The one Chinese translation this integration ships.
  }

  _t(key, values = {}) {
    return TEXT[key][this._chinese ? 1 : 0].replace(/\{(\w+)\}/g, (_, name) => values[name]);
  }

  // Text for a code of the controller. An unknown code, such as an exception name, is shown as it is.
  _code(kind, code) {
    return TEXT[`${kind}_${code}`] ? this._t(`${kind}_${code}`) : code || "";
  }

  // Home Assistant loads the labels below by itself only for a configuration entry, not for a YAML sensor.
  // They arrive with a new hass.localize.
  _loadLabels() {
    const { loadBackendTranslation } = this._hass;
    if (loadBackendTranslation) Promise.resolve(loadBackendTranslation("entity", "bedroom_heat")).catch(() => {});
  }

  // Labels that the integration already ships for its status entities.
  _label(path, fallback) {
    return (this._hass.localize && this._hass.localize(LABELS + path)) || fallback || "";
  }

  _message(message) {
    const label = message.code === "other" ? "" : this._label(`heating_status.state.${message.code}`);
    return label ? `${label}${number(message.c) ? ` · ${this._c(message.c)}` : ""}` : message.text;
  }

  _list(items) {
    return items.filter(Boolean).join(this._t("comma"));
  }

  _sentences(items) {
    return items.filter(Boolean).join(this._chinese ? "" : " ");
  }

  _unit(text) {
    return this._chinese ? `${text}°C` : `${text}\u00a0°C`;
  }

  _deg(value) { // A measurement.
    return number(value) ? this._unit(value.toFixed(1)) : this._t("no_reading");
  }

  _c(value) { // A setting, without needless zeros.
    return this._unit(String(Number(value.toFixed(2))));
  }

  _range(from, to) {
    return this._unit(`${from}–${to}`);
  }

  _time(stamp) {
    return new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23",
      timeZone: this._hass.config.time_zone }).format(new Date(stamp * 1000));
  }

  _date(stamp) {
    return new Intl.DateTimeFormat(this._chinese ? "zh-CN" : "en", { month: this._chinese ? "long" : "short", day: "numeric",
      timeZone: this._hass.config.time_zone }).format(new Date(stamp * 1000));
  }

  // Data

  async _load() {
    if (!this.isConnected || !this._hass) return;
    const request = ++this._request;
    if (!this._data) this._shell(h("section", { class: "wide plain" }, this._t("loading")));
    try {
      const data = await this._hass.callWS({ type: COMMAND, ...(this._day === null ? {} : { day: this._day }) });
      if (request !== this._request) return;
      this._data = data;
      this._stale = false;
      if (data.now < data.period.night) this._view = "day";
      this._keepPick();
      this._render();
      await this._loadHistory(request);
    } catch (error) {
      if (request !== this._request) return;
      if (this._data) {
        this._stale = true;
        this._render();
      } else {
        this._shell(h("section", { class: "wide plain" }, h("p", {}, this._t("failed")), h("p", { class: "soft" }, this._t("retry"))));
      }
    }
  }

  async _loadHistory(request) {
    const { entities, period, now } = this._data;
    const kept = this._history.get(period.start);
    // An empty answer may only mean that the recorder is still catching up, so it is asked again.
    if (kept && kept.found && (kept.until >= period.end || now - kept.until < 50)) return;
    const ids = [entities.bedroom, entities.living, entities.thermostat].filter(Boolean);
    let raw = {};
    try {
      raw = await this._hass.callWS({
        type: "history/history_during_period", start_time: new Date(period.start * 1000).toISOString(),
        end_time: new Date(Math.min(period.end, now) * 1000).toISOString(), entity_ids: ids,
        significant_changes_only: false, minimal_response: false, no_attributes: false,
      });
    } catch (error) {
      raw = {}; // The readings kept with each decision still draw a chart.
    }
    const until = Math.min(period.end, now);
    const reading = (id, pick) => this._line(raw[id] || [], pick, period.start, until);
    const attribute = (key) => (row) => (row.s === "unavailable" || row.s === "unknown" ? null : (row.a || {})[key]);
    const curves = {
      bedroom: reading(entities.bedroom, (row) => parseFloat(row.s)),
      living: entities.living ? reading(entities.living, (row) => parseFloat(row.s)) : [],
      wall: reading(entities.thermostat, attribute("current_temperature")),
      setpoint: reading(entities.thermostat, attribute(this._data.setpoint)),
      heating: this._heating(raw[entities.thermostat] || [], period.start, until),
      until,
    };
    curves.found = curves.bedroom.some((point) => number(point[1]));
    this._history.set(period.start, curves);
    if (request === this._request) this._render();
  }

  // Points as [time, value]. Null marks a break. The recorder stores changes only, so a value holds until the next one.
  _line(rows, pick, from, until) {
    const points = [];
    for (const row of rows) {
      const time = Math.max(row.lu, from);
      const value = pick(row);
      const last = points[points.length - 1];
      if (last && number(last[1]) && time - last[0] > 600) points.push([time - 60, last[1]]);
      points.push([time, number(value) ? value : null]);
    }
    const last = points[points.length - 1];
    if (last && number(last[1]) && until > last[0]) points.push([until, last[1]]);
    return points;
  }

  _heating(rows, from, until) {
    const spans = [];
    let known = false;
    let since = null;
    for (const row of rows) {
      const action = (row.a || {}).hvac_action;
      known = known || Boolean(action);
      if (action === "heating" && since === null) since = Math.max(row.lu, from);
      if (action !== "heating" && since !== null) { spans.push([since, row.lu]); since = null; }
    }
    if (since !== null) spans.push([since, until]);
    return known ? spans : null;
  }

  _curves() {
    const { period, decisions } = this._data;
    const curves = this._history.get(period.start) || {};
    const use = ({ key, seen }) => (curves[key] && curves[key].some((point) => number(point[1])) ? curves[key]
      : decisions.filter((d) => number(d.seen[seen])).map((d) => [d.at, d.seen[seen]]));
    return { ...Object.fromEntries(SERIES.map((line) => [line.key, use(line)])),
      heating: curves.heating || null, sparse: curves.found === false };
  }

  _keepPick() {
    const rows = this._data.decisions;
    if (rows.some((d) => d.at === this._picked)) return;
    const changed = rows.filter((d) => d.outcome === "changed");
    const latest = this._data.live.holder === "night" ? rows : changed.length ? changed : rows;
    this._picked = latest.length ? latest[latest.length - 1].at : null;
  }

  _adviser(d) {
    if (d.source === "local") return this._t("adviser_local");
    const state = d.entity && this._hass.states[d.entity];
    return (state && state.attributes.friendly_name) || d.entity || this._t("adviser_cloud");
  }

  _choice(c) {
    return this._list([this._deg(c.setpoint), c.fan && this._code("fan", c.fan), c.erv === "off" && this._t("act_erv_off")]);
  }

  _change(d) {
    const { seen, result } = d;
    return this._list([
      result.setpoint !== seen.setpoint && this._t("act_setpoint", { from: this._deg(seen.setpoint), to: this._deg(result.setpoint) }),
      result.fan && result.fan !== seen.fan && `${this._code("fan", seen.fan)} → ${this._code("fan", result.fan)}`,
      result.erv && seen.erv && result.erv !== seen.erv && this._t(result.erv === "on" ? "act_erv_on" : "act_erv_off"),
    ]);
  }

  _mark(d) {
    if (d.outcome === "blocked" || d.outcome === "none") return "stop";
    if (d.outcome === "kept") return "kept";
    if (d.result.setpoint > d.seen.setpoint) return "up";
    if (d.result.setpoint < d.seen.setpoint) return "down";
    return "other";
  }

  _action(d) {
    if (d.outcome === "kept") return this._t("act_kept", { c: this._deg(d.seen.setpoint) });
    if (d.outcome !== "changed") return this._t(`act_${d.outcome}`);
    return this._change(d) || this._t("act_changed");
  }

  _reason(reason) {
    if (!reason) return "";
    if (reason.code) return this._t(`reason_${reason.code}`, { c: number(reason.c) ? this._c(reason.c) : "" });
    return reason.text.replace(/[。.]+$/, "");
  }

  // Page

  _shell(...sections) {
    const menu = h("button", { class: "icon", "aria-label": this._t("menu"), onclick: () =>
      this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true })) },
      s("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }, s("path", { d: "M3 6h18v2H3zm0 5h18v2H3zm0 5h18v2H3z" })));
    const when = this._data ? this._t(this._stale ? "stale" : "updated", { time: this._time(this._data.now) }) : "";
    this.lang = this._chinese ? "zh-Hans" : "en";
    this.shadowRoot.replaceChildren(h("style", {}, STYLE), h("header", {}, menu, h("h1", {}, this._t("title")), h("span", {}, when)),
      h("main", {}, ...sections.filter(Boolean)));
  }

  _render() {
    const active = this.shadowRoot.activeElement;
    const key = active && active.getAttribute("data-key");
    this._shell(this._nowCard(), this._periodCard(), this._rulesCard(), this._preheatCard(), this._humidityCard());
    this._drawChart();
    // Every render replaces the page. Hand keyboard focus back to the same control.
    const same = key && this.shadowRoot.querySelector(`[data-key="${key}"]`);
    if (same) same.focus({ preventScroll: true });
  }

  _state(key) {
    const id = this._data.entities[key];
    return (id && this._hass.states[id]) || null;
  }

  _nowText() {
    const { live, rules, decisions, now } = this._data;
    const { trip, cold, night } = live;
    if (live.holder === "paused") return ["now_paused", [this._t("now_paused_why")]];
    if (live.holder === "cold") {
      return ["now_cold", [this._t("now_cold_why", { target: this._c(cold.run.target) }),
        this._t("now_cold_end", { minutes: rules.warm_minutes, stop: this._c(cold.stop), restore: this._c(cold.run.restore) })]];
    }
    if (live.holder === "preheat") {
      return ["now_preheat", [trip.due && this._t("now_preheat_due", { time: this._time(trip.due) }),
        this._t("now_preheat_why", { target: this._c(trip.target) })]];
    }
    if (live.holder === "away") {
      if (live.presence !== "away") return ["now_arriving", [this._message(live.message)]];
      // The trip can end while everyone is still out, for example after a manual change.
      if (!trip) return ["now_away", [this._t("now_away_free"), live.message.code !== "waiting_departure" && this._message(live.message)]];
      return ["now_away", [this._t("now_away_why", { away: this._c(rules.away) }), trip && trip.due && number(trip.lead)
        ? this._t("now_away_plan", { due: this._time(trip.due), start: this._time(trip.due - trip.lead * 60) })
        : this._t("now_away_none")]];
    }
    if (live.holder === "owner") return ["now_owner", [this._t("now_owner_why", { time: this._time(night.resumes) })]];
    if (live.holder === "unconfirmed") return ["now_unconfirmed", [this._t("now_unconfirmed_why")]];
    if (live.holder === "idle") {
      return ["now_idle", [this._t("now_idle_why", { start: this._c(cold.start), minutes: rules.cold_minutes }),
        cold.blocked_until > now && this._t("now_blocked", { time: this._time(cold.blocked_until) }),
        live.raised !== null && this._t("now_raised", { home: this._c(rules.home) }),
        this._t("now_idle_next", { time: rules.start })]];
    }
    const lines = [];
    const unit = this._state("thermostat");
    const last = [...decisions].reverse().find((d) => now - d.at <= (rules.interval + 10) * 60);
    if (unit && unit.state !== "heat") lines.push(this._t("now_not_heating"));
    else if (last) {
      const cause = last.outcome === "blocked" ? this._code("why", last.why) : last.result && this._reason(last.result.reason);
      lines.push(this._t(cause ? "now_last" : "now_last_plain", { time: this._time(last.at), action: this._action(last), cause }));
    } else lines.push(this._t("now_no_decision"));
    if (night.gate) lines.push(this._t("now_gate", { why: this._code("why", night.gate) }));
    else if (night.next) lines.push(this._t("now_next", { time: this._time(Math.max(night.next, now)) }));
    return ["now_night", lines];
  }

  _nowCard() {
    const { live, rules, range: nights } = this._data;
    const [title, why] = this._nowText();
    const range = this._range(rules.room_low, rules.room_high);
    let place = this._t("bedroom");
    if (!number(live.room)) place = this._t("place_none");
    else if (live.night.window && live.presence !== "away") {
      place = live.room < rules.room_low ? this._t("place_below", { range })
        : live.room >= rules.room_high ? this._t("place_above", { high: this._c(rules.room_high) }) : this._t("place_inside", { range });
    }
    if (nights && nights.active && live.presence !== "away") {
      why.push(this._t("cold_night", { coldest: this._deg(nights.coldest), usual: this._range(...nights.usual), range }));
    }
    return h("section", { class: "wide now" },
      h("div", {}, h("span", { class: "who" }, this._t(title, { priority: this._t(live.night.living_first ? "first_living_room" : "first_bedroom") })),
        h("div", { class: "hero" }, number(live.room) ? live.room.toFixed(1) : "—", h("small", {}, "°C")),
        h("p", { class: "soft" }, place),
        h("div", { class: "reason" }, why.filter(Boolean).map((line) => h("p", {}, line)))),
      this._gauges(live, rules));
  }

  _gauges(live, rules) {
    const unit = this._state("thermostat");
    const values = unit ? unit.attributes : {};
    const low = values[this._data.setpoint];
    const wall = values.current_temperature;
    const livingState = this._state("living");
    const living = livingState ? parseFloat(livingState.state) : null;
    const limit = live.night.living_first ? rules.living_limit : rules.bedroom_limit;
    const start = number(low) ? low - rules.deadband : null;
    const inNight = live.night.window && live.presence !== "away" && live.holder !== "paused";
    const all = [live.room, wall, living, low, start, rules.room_low, rules.room_high, inNight && number(living) ? limit : null].filter(number);
    const domain = [Math.floor(Math.min(...all) - 0.5), Math.ceil(Math.max(...all) + 0.5)];
    let text = this._t("wall_missing");
    if (number(wall) && number(start)) {
      text = this._sentences([this._t("wall_rule", { start: this._deg(start), stop: this._deg(low) }),
        this._t(values.hvac_action === "heating" ? "wall_heating" : wall > start ? "wall_waiting" : "wall_ready",
          { wall: this._deg(wall), gap: this._deg(wall - start) })]);
    }
    const from = Math.min(live.cold.start, domain[1]);
    return h("div", { class: "gauge" },
      this._gauge(this._t("bedroom"), live.room, "--room", domain, inNight
        ? { from: rules.room_low, to: rules.room_high, label: this._t("zone_target", { range: `${rules.room_low}–${rules.room_high}` }) }
        : live.holder === "paused" ? null : { from: domain[0], to: from, label: this._t("zone_cold", { c: live.cold.start }) }),
      number(living) && this._gauge(this._t("living"), living, "--living", domain, inNight
        ? { from: limit, to: domain[1], label: this._t("zone_living", { c: limit }) } : null),
      this._gauge(this._t("wall"), wall, "--wall", domain, number(start)
        ? { from: start, to: low, label: this._t("zone_wall", { start: start.toFixed(1), stop: low.toFixed(1) }) } : null),
      h("p", { class: "soft" }, text));
  }

  _gauge(name, value, color, [from, to], zone, percent = false) {
    const x = (v) => clamp(((v - from) / (to - from)) * 100, 0, 100);
    const middle = zone ? (x(zone.from) + x(zone.to)) / 2 : 0;
    const anchor = middle > 75 ? "end" : middle < 25 ? "start" : "middle";
    const shown = percent && number(value) ? `${Math.round(value)}%` : this._deg(value);
    return h("div", {},
      h("div", { class: "top" }, h("span", {}, name), h("b", {}, shown)),
      s("svg", { role: "img", "aria-label": this._list([`${name} ${shown}`, zone && zone.label]) },
        s("rect", { x: 0, y: 7, width: "100%", height: 4, rx: 2, style: "fill:var(--line)" }),
        zone && s("rect", { x: `${x(zone.from)}%`, y: 4, width: `${x(zone.to) - x(zone.from)}%`, height: 10, rx: 3,
          style: `fill:var(${color});opacity:.28` }),
        zone && s("text", { x: `${anchor === "end" ? x(zone.to) : anchor === "start" ? x(zone.from) : middle}%`, y: 30,
          "text-anchor": anchor, style: "fill:var(--soft);font-size:12px" }, zone.label),
        number(value) && s("circle", { cx: `${x(value)}%`, cy: 9, r: 7, style: `fill:var(${color});stroke:var(--card);stroke-width:2` })));
  }

  _periodCard() {
    const { periods, period, decisions, rules, now } = this._data;
    const index = periods.findIndex((p) => p.start === period.start);
    const move = (step) => () => { this._day = periods[index + step].start; this._picked = null; this._view = "night"; this._load(); };
    const view = (name) => h("button", { "data-key": `view-${name}`, "aria-pressed": String(this._view === name),
      onclick: () => { this._view = name; this._render(); } }, this._t(`view_${name}`));
    this._chart = h("div", { class: "chart" });
    this._readout = h("div", { class: "readout" });
    const date = this._date(period.night);
    return h("section", { class: "wide" },
      h("div", { class: "bar" }, h("h2", {}, this._t("story")),
        h("div", { class: "tabs", role: "group", "aria-label": this._t("range") }, view("night"), view("day")),
        h("div", { class: "days" },
          h("button", { "data-key": "day-before", "aria-label": this._t("day_before"), disabled: index >= periods.length - 1, onclick: move(1) }, "‹"),
          h("b", {}, this._view === "night" ? this._t("night_of", { date }) : date),
          h("button", { "data-key": "day-after", "aria-label": this._t("day_after"), disabled: index <= 0, onclick: move(-1) }, "›"))),
      this._readout, this._chart,
      decisions.length > 0 && h("div", { class: "key" },
        h("span", {}, this._t("count", { all: period.decisions, changed: period.changes })), h("span", {}, this._t("marks"))),
      decisions.length ? this._story() : h("p", { class: "note" }, now < period.night
        ? this._t("empty_before", { time: rules.start, interval: rules.interval }) : this._t("empty")),
      decisions.length > 0 && this._table());
  }

  _story() {
    const { decisions } = this._data;
    const index = decisions.findIndex((d) => d.at === this._picked);
    const d = decisions[index];
    if (!d) return null;
    const go = (step) => () => { this._pick(decisions[index + step].at); };
    const step = (name, [title, ...lines]) => h("li", {}, h("h3", {}, this._t(`step_${name}`)),
      h("div", {}, h("strong", {}, title), lines.filter(Boolean).map((line) => h("div", {}, line))));
    return h("div", {},
      h("div", { class: "picked" },
        h("button", { "data-key": "pick-before", "aria-label": this._t("pick_before"), disabled: index <= 0, onclick: go(-1) }, "‹"),
        h("b", {}, `${this._time(d.at)}\u2003${this._action(d)}`),
        h("button", { "data-key": "pick-after", "aria-label": this._t("pick_after"), disabled: index >= decisions.length - 1, onclick: go(1) }, "›")),
      h("ol", { class: "steps" }, step("seen", this._seen(d)), step("advice", this._advice(d)), step("limits", this._limits(d)),
        step("action", this._effect(d)), step("after", this._after(d))));
  }

  // Each step returns its headline followed by the lines below it.

  _seen({ seen }) {
    const state = !number(seen.room) ? "none" : seen.room >= seen.high ? "warm" : seen.room < seen.cold ? "cold" : seen.room < seen.low ? "low" : "in";
    return [this._t(`seen_${state}`, { c: this._deg(seen.room), line: this._c(seen.cold) }),
      this._data.range && this._t("seen_target", { range: this._range(seen.low, seen.high) }),
      this._list(["wall", "living", "outside"].filter((key) => number(seen[key])).map((key) => `${this._t(key)} ${this._deg(seen[key])}`)),
      this._list([this._t("seen_setpoint", { c: this._deg(seen.setpoint) }), seen.fan && this._code("fan", seen.fan)]),
      seen.priority && this._code("first", seen.priority)];
  }

  _advice(d) {
    const reason = d.advice && this._reason(d.advice.reason);
    return [d.advice ? this._choice(d.advice) : this._t("advice_none"),
      `${this._adviser(d)}${reason ? this._t("colon") + reason : ""}`,
      d.error && this._t("advice_failed", { why: this._code("error", d.error) }), d.extra && this._t("advice_extra")];
  }

  _limits({ advice, result, limited }) {
    if (!result) return [this._t("limits_none")];
    if (!limited || ["setpoint", "fan", "erv"].every((key) => (advice[key] || null) === (result[key] || null))) {
      return [this._t("limits_pass"), this._t("limits_pass_why")];
    }
    return [this._t("limits_changed", { choice: this._choice(result) }),
      result.reason.code && result.reason.code !== advice.reason.code ? this._reason(result.reason) : this._t("limits_changed_why")];
  }

  _effect(d) {
    const { seen, result } = d;
    const lines = [this._action(d), d.outcome === "blocked" && this._code("why", d.why)];
    if (result && d.outcome !== "blocked" && number(seen.wall) && number(result.setpoint)) {
      const start = result.setpoint - this._data.rules.deadband;
      const { heating } = this._curves();
      const running = heating && heating.some(([a, b]) => a <= d.at && d.at < b);
      const state = seen.wall <= start ? "ready" : seen.wall >= result.setpoint ? "stop" : running ? "running" : "waiting";
      lines.push(this._t(`effect_${state}`, { wall: this._deg(seen.wall), start: this._deg(start) }));
    }
    return lines;
  }

  _after({ at, seen, after }) {
    const { rules, period, now } = this._data;
    if (after && number(after.room)) {
      const moved = number(seen.room) ? Math.round((after.room - seen.room) * 100) / 100 : 0;
      return [this._t("after_room", { c: this._deg(after.room) }),
        this._t(moved > 0 ? "after_up" : moved < 0 ? "after_down" : "after_same", { minutes: after.minutes, change: this._c(Math.abs(moved)) })];
    }
    if (now - at <= rules.interval * 60) return [this._t("after_pending"), this._t("after_pending_why")];
    const curves = this._history.get(period.start);
    const then = this._valueAt((curves && curves.bedroom) || [], at + rules.interval * 60);
    if (number(then)) return [this._t("after_room", { c: this._deg(then) }), this._t("after_history", { minutes: rules.interval })];
    const state = !curves ? "loading" : curves.found ? "missing" : "unread";
    return [this._t(`after_${state}`), this._t(`after_${state}_why`)];
  }

  _table() {
    const { decisions, entities } = this._data;
    const value = (v) => (number(v) ? v.toFixed(1) : "—");
    const row = (cell, items) => h("tr", {}, items.filter(Boolean).map(([content, optional]) => h(cell, { class: optional && "optional" }, content)));
    const box = h("details", { open: this._open }, h("summary", { "data-key": "list" }, this._t("list", { count: decisions.length })),
      h("table", { class: "rows" },
        h("thead", {}, row("th", [[this._t("col_time")], [this._t("bedroom")], [this._t("wall"), true], entities.living && [this._t("living"), true],
          [this._t("col_result")], [this._t("col_reason"), true]])),
        h("tbody", {}, [...decisions].reverse().map((d) => {
          const line = row("td", [[h("button", { "data-key": `row-${d.at}`, onclick: () => this._pick(d.at, true) }, this._time(d.at))],
            [value(d.seen.room)], [value(d.seen.wall), true], entities.living && [value(d.seen.living), true], [this._action(d)],
            [this._adviser(d) + this._t("colon") + ((d.result && this._reason(d.result.reason)) || "—"), true]]);
          if (d.at === this._picked) line.className = "on";
          return line;
        }))));
    box.addEventListener("toggle", () => { this._open = box.open; });
    return box;
  }

  _pick(stamp, scroll = false) {
    this._picked = stamp;
    if (stamp < this._data.period.night) this._view = "day";
    this._render();
    if (scroll) this._readout.scrollIntoView({ block: "center" });
  }

  _drawChart() {
    const box = this._chart;
    if (!box || !box.isConnected) return;
    const { period, decisions, runs, rules, now } = this._data;
    const curves = this._curves();
    const width = Math.max(box.clientWidth, 280);
    this._drawn = box.clientWidth;
    const height = width < 560 ? 250 : 320;
    const heat = this._t("chart_heating");
    const pad = { left: Math.max(30, curves.heating ? wide(heat) + 6 : 0), right: 8, top: 22, bottom: 74 };
    const from = this._view === "day" ? period.start : period.night;
    const to = period.end;
    const inside = (points) => points.filter((p) => p[0] >= from && p[0] <= to && number(p[1])).map((p) => p[1]);
    // The targets of that night. Settings may have changed since.
    const target = decisions.length ? decisions[decisions.length - 1].seen : { low: rules.room_low, high: rules.room_high };
    const values = SERIES.flatMap((line) => inside(curves[line.key]));
    const low = Math.floor(Math.min(...values, target.low) - 0.3);
    const high = Math.ceil(Math.max(...values, target.high) + 0.3);
    const x = (t) => pad.left + ((t - from) / (to - from)) * (width - pad.left - pad.right);
    const bottom = height - pad.bottom;
    const y = (v) => bottom - ((v - low) / (high - low)) * (bottom - pad.top);
    const svg = s("svg", { viewBox: `0 0 ${width} ${height}`, height, tabindex: "0", role: "img", "data-key": "chart",
      "aria-label": this._t("chart", { date: this._date(period.night), count: decisions.length }) });

    svg.append(s("rect", { x: pad.left, y: y(target.high), width: width - pad.left - pad.right,
      height: y(target.low) - y(target.high), style: "fill:var(--wash)" }),
    s("text", { x: pad.left + 6, y: y(target.high) + 14 }, this._t("chart_target")));
    for (let v = low; v <= high; v += high - low > 8 ? 2 : 1) {
      svg.append(s("line", { x1: pad.left, x2: width - pad.right, y1: y(v), y2: y(v), style: "stroke:var(--line)" }),
        s("text", { x: pad.left - 6, y: y(v) + 4, "text-anchor": "end" }, String(v)));
    }
    // Clock labels on whole local hours, as many as fit.
    const hour = (width - pad.left - pad.right) / ((to - from) / 3600);
    const every = [1, 2, 3, 4, 6, 8, 12].find((hours) => hours * hour >= (width < 560 ? 56 : 120)) || 12;
    const minutes = Number(this._time(from).slice(3));
    for (let t = from + ((60 - minutes) % 60) * 60; t <= to; t += every * 3600) {
      const px = x(t);
      svg.append(s("text", { x: px, y: height - 6, "text-anchor": px > width - 30 ? "end" : px < pad.left + 14 ? "start" : "middle" }, this._time(t)));
    }
    // Phases across the top: daytime, then one or two room priorities.
    const phases = [[period.start, period.night, "chart_day"], [period.night, period.switch, `first_${rules.first}`], [period.switch, period.end, `first_${rules.second}`]];
    if (rules.first === rules.second) phases.splice(1, 2, [period.night, period.end, `first_${rules.first}`]);
    for (const [start, end, name] of phases.filter((phase) => phase[0] >= from)) {
      const text = this._t(name);
      if (start > from) svg.append(s("line", { x1: x(start), x2: x(start), y1: pad.top - 12, y2: bottom, style: "stroke:var(--line)" }));
      if (x(end) - x(start) > wide(text) + 6) svg.append(s("text", { x: (x(start) + x(end)) / 2, y: 12, "text-anchor": "middle" }, text));
    }

    const strip = (spans, label, top, style) => {
      for (const [a, b] of spans) {
        const left = clamp(x(a), pad.left, width - pad.right);
        const right = clamp(x(b), pad.left, width - pad.right);
        if (b > from && a < to) svg.append(s("rect", { x: left, y: top, width: Math.max(right - left, 2), height: 6, rx: 2, style }, s("title", {}, label)));
      }
    };
    if (curves.heating) {
      strip(curves.heating, this._t("chart_heating_now"), bottom + 13, "fill:var(--hot)");
      svg.append(s("text", { x: 0, y: bottom + 20 }, heat));
    }

    for (const line of [...SERIES].reverse()) {
      let path = "";
      let open = false;
      let previous = null;
      for (const [t, v] of curves[line.key]) {
        if (!number(v)) { open = false; continue; }
        if (t < from || t > to) { previous = [t, v]; continue; }
        if (!open && previous && previous[0] < from) path += `M${x(from).toFixed(1)} ${y(previous[1]).toFixed(1)}`;
        else if (!open) path += `M${x(t).toFixed(1)} ${y(v).toFixed(1)}`;
        path += line.key === "setpoint" ? `H${x(t).toFixed(1)}V${y(v).toFixed(1)}` : `L${x(t).toFixed(1)} ${y(v).toFixed(1)}`;
        open = true;
        previous = [t, v];
      }
      svg.append(s("path", { d: path || "M0 0", style: `fill:none;stroke:var(${line.color});stroke-width:${line.key === "bedroom" ? 2.5 : line.key === "setpoint" ? 1.5 : 2};stroke-linejoin:round;stroke-linecap:round` }));
    }

    const lane = bottom + 38;
    const shown = decisions.filter((d) => d.at >= from && d.at <= to);
    const size = width < 420 ? 4 : 5;
    for (const d of shown) {
      const px = x(d.at);
      const solid = "fill:var(--ink);stroke:var(--card);stroke-width:1";
      const shape = {
        up: () => s("path", { d: `M${px} ${lane - size - 1}l${size + 1} ${2 * size}h${-2 * size - 2}z`, style: solid }),
        down: () => s("path", { d: `M${px} ${lane + size + 1}l${size + 1} ${-2 * size}h${-2 * size - 2}z`, style: solid }),
        other: () => s("path", { d: `M${px} ${lane - size}l${size} ${size}l${-size} ${size}l${-size} ${-size}z`, style: solid }),
        kept: () => s("circle", { cx: px, cy: lane, r: size - 1.5, style: "fill:none;stroke:var(--soft);stroke-width:1.5" }),
        stop: () => s("path", { d: `M${px - 4} ${lane - 4}l8 8m0 -8l-8 8`, style: "stroke:var(--warn);stroke-width:2;fill:none" }),
      }[this._mark(d)]();
      if (d.at === this._picked) {
        svg.append(s("line", { x1: px, x2: px, y1: pad.top, y2: lane - 9, style: "stroke:var(--ink);stroke-width:1" }),
          s("circle", { cx: px, cy: lane, r: 10, style: "fill:var(--wash);stroke:var(--room);stroke-width:1.5" }));
      }
      svg.append(shape);
    }
    if (this._view === "day") {
      for (const run of runs.filter((item) => item.start && item.end && item.end > from && item.start < to)) {
        const label = this._t(run.source === "low_temp" ? "chart_cold" : "chart_preheat");
        strip([[run.start, run.end]], label, bottom + 23, "fill:var(--living)");
        const room = x(run.start) - 4 - pad.left > wide(label);
        svg.append(s("text", { x: room ? x(run.start) - 4 : Math.max(x(run.end), pad.left) + 4, y: bottom + 30, "text-anchor": room ? "end" : "start" }, label));
      }
    }
    if (now > from && now < to) svg.append(s("line", { x1: x(now), x2: x(now), y1: pad.top, y2: bottom, style: "stroke:var(--soft);stroke-width:1" }));
    const cross = s("line", { y1: pad.top, y2: bottom, style: "stroke:var(--soft);stroke-width:1;visibility:hidden" });
    svg.append(cross);

    const at = (event) => {
      const place = svg.getBoundingClientRect();
      return clamp(from + (((event.clientX - place.left) * (width / place.width) - pad.left) / (width - pad.left - pad.right)) * (to - from), from, Math.min(to, now));
    };
    const rest = () => { cross.style.visibility = "hidden"; this._read(this._picked, curves, from, to); };
    svg.addEventListener("pointermove", (event) => {
      const t = at(event);
      cross.setAttribute("x1", x(t));
      cross.setAttribute("x2", x(t));
      cross.style.visibility = "visible";
      this._read(t, curves, from, to);
    });
    svg.addEventListener("pointerleave", rest);
    svg.addEventListener("click", (event) => {
      if (!shown.length) return;
      const t = at(event);
      this._pick(shown.reduce((best, d) => (Math.abs(d.at - t) < Math.abs(best.at - t) ? d : best)).at);
    });
    svg.addEventListener("keydown", (event) => {
      const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      const next = step && decisions[decisions.findIndex((d) => d.at === this._picked) + step];
      if (!next) return;
      event.preventDefault();
      this._pick(next.at);
    });
    box.replaceChildren(svg, curves.sparse && decisions.length ? h("p", { class: "note" }, this._t("chart_sparse")) : "");
    rest();
  }

  _valueAt(points, stamp) {
    let found = null;
    for (const point of points) { if (point[0] > stamp + 1) break; found = point[1]; }
    return found;
  }

  _read(stamp, curves, from, to) {
    const { now } = this._data;
    const t = stamp && stamp >= from && stamp <= to ? stamp : Math.min(now, to);
    this._readout.replaceChildren(h("span", {}, this._time(t)), ...SERIES.filter((line) => curves[line.key].length)
      .map((line) => h("span", {}, h("i", { style: `background:var(${line.color})` }), `${this._t(line.key)} `, h("b", {}, this._deg(this._valueAt(curves[line.key], t))))));
  }

  _rulesCard() {
    const { live, rules, entities, range } = this._data;
    const who = live.holder === "away" && live.presence === "away" && !live.trip ? null : live.holder;
    const rule = (keys, name, when, what, items = []) => h("li", { class: keys.includes(who) && "on" },
      h("div", {}, h("b", {}, this._t(name)), h("em", {}, keys.includes(who) ? this._t("rule_active") : when)),
      h("div", {}, what, items.length > 0 && h("ul", {}, items.filter(Boolean).map((item) => h("li", {}, item)))));
    const cold = (key) => this._t("rule_cold_line", { who: this._t(`presence_${key}`), start: this._c(rules.cold[key][0]), stop: this._c(rules.cold[key][1]) });
    const phases = rules.first === rules.second ? [[rules.start, rules.wake, rules.first]]
      : [[rules.start, rules.switch, rules.first], [rules.switch, rules.wake, rules.second]];
    const phase = ([from, to, room]) => this._sentences([
      this._t(`rule_night_${room}`, { from, to, cold: this._c(room === "living_room" ? rules.evening_cold : rules.room_low) }),
      entities.living && this._t("rule_night_limit", { limit: this._c(room === "living_room" ? rules.living_limit : rules.bedroom_limit) })]);
    return h("section", { class: "wide" }, h("h2", {}, this._t("rules")), h("p", { class: "soft" }, this._t("rules_note")),
      h("ul", { class: "rules" },
        rule(["paused"], "rule_paused", this._t("rule_paused_when"), this._t("rule_paused_what")),
        rule(["owner", "unconfirmed"], "rule_manual", this._t("rule_manual_when"), this._t("rule_manual_what", { minutes: rules.manual })),
        rule(["cold"], "rule_cold", this._t("rule_cold_when"), this._t("rule_cold_what", { cold: rules.cold_minutes, warm: rules.warm_minutes }),
          [cold("home"), cold("away"), live.presence === "unknown" && cold("unknown"),
            this._t("rule_cold_review", { minutes: rules.cold_review, max: this._c(rules.cold_max) })]),
        rule(["away", "preheat"], "rule_away", this._t("rule_away_when"),
          this._t("rule_away_what", { away: this._c(rules.away), home: this._c(rules.home), max: this._c(rules.preheat_max) })),
        rule(["night"], "rule_night", `${rules.start}–${rules.wake}`, this._t("rule_night_what", { interval: rules.interval }),
          [range && this._t("rule_night_cold", { usual: this._range(...range.usual), line: this._c(range.line), cold: this._range(...range.cold), wake: rules.wake }),
            this._t("rule_night_warm", { high: this._c(rules.room_high) }), ...phases.map(phase),
            entities.living && this._t("rule_night_hot", { minutes: rules.living_hot }),
            this._t("rule_night_range", { min: rules.set_min, max: this._c(rules.set_max), wall: this._c(rules.wall_limit) }),
            live.fan && this._t("rule_night_fan"), this._t("rule_night_end", { wake: rules.wake }),
            entities.erv && this._t("rule_night_erv", { from: rules.erv_from, until: rules.erv_until, below: this._c(rules.erv_below), off: rules.erv_off, air: rules.erv_air })]),
        rule(["idle"], "rule_idle", this._t("rule_idle_when"), this._t("rule_idle_what"))));
  }

  _preheatCard() {
    const { live, runs, rules } = this._data;
    const { trip, learning } = live;
    const minutes = (n) => this._t("minutes", { n });
    const row = (label, value, offset, scale, total = false) => h("div", {}, h("span", {}, label),
      s("svg", { "aria-hidden": "true" }, s("rect", { x: `${(Math.min(offset, offset + value) / scale) * 100}%`, y: 2,
        width: `${Math.max((Math.abs(value) / scale) * 100, 0.6)}%`, height: 10, rx: 2,
        style: `fill:var(${total ? "--ink" : value < 0 ? "--wall" : "--living"})` })),
      h("span", {}, minutes(total ? value : signed(value))));
    let body;
    if (trip && trip.parts) {
      const sums = trip.parts.map((_, i) => trip.parts.slice(0, i + 1).reduce((sum, part) => sum + part.minutes, 0));
      const scale = Math.max(95, ...sums);
      body = [h("p", {}, this._t("preheat_plan", { due: this._time(trip.due), lead: trip.lead, start: this._time(trip.due - trip.lead * 60) })),
        h("div", { class: "sum" }, trip.parts.map((part, i) => row(this._t(`lead_${part.key}`), part.minutes, i ? sums[i - 1] : 0, scale)),
          row(this._t("total"), trip.lead, 0, scale, true)),
        h("p", { class: "note" }, this._t("preheat_note"))];
    } else if (trip && number(trip.lead)) {
      body = [h("p", {}, this._t(trip.requested ? "preheat_started" : "preheat_waiting", { lead: trip.lead }))];
    } else {
      const edges = { 75: [null, rules.home - 2], 60: [rules.home - 2, rules.comfort], 30: [rules.comfort, rules.home] };
      const bands = ["75", "60", "30"];
      body = [h("p", {}, this._t("preheat_none")),
        h("div", { class: "sum" }, bands.map((band) => row(this._t(`band_${band}`, { from: number(edges[band][0]) ? this._c(edges[band][0]) : "", to: this._c(edges[band][1]) }),
          clamp(Number(band) + live.bands[band], 15, 90), 0, 95, true))),
        h("p", { class: "note" }, !live.samples ? this._t("preheat_fresh") : this._t("preheat_samples", { count: live.samples, list: bands.map((band) => signed(live.bands[band])).join(this._chinese ? "、" : ", ") }))];
    }
    if (learning.mode !== "standard") {
      const label = (key, value) => this._label(`heating_status.state_attributes.${key}.state.${value}`, value);
      body.push(h("p", { class: "note" }, this._sentences([
        this._t("learning", { mode: label("learning_mode", learning.mode), state: label("learning_status", learning.state || "idle") }),
        number(learning.rate) && this._t("learning_rate", { rate: this._c(learning.rate), count: learning.samples }),
        number(learning.proposed) && learning.proposed !== learning.baseline
          && this._t("learning_advice", { proposed: learning.proposed, baseline: learning.baseline })])));
    }
    const past = runs.filter((run) => run.start && run.end).slice(-5).reverse();
    return h("section", {}, h("h2", {}, this._t("preheat")), ...body,
      past.length > 0 && h("ul", { class: "runs" }, past.map((run) => h("li", {},
        h("b", {}, `${this._date(run.start)} ${this._time(run.start)} ${this._t(run.source === "low_temp" ? "now_cold" : "now_preheat")}`),
        h("div", { class: "soft" }, this._list([
          number(run.from) && number(run.to) ? this._t("run_moved", { from: this._deg(run.from), to: this._deg(run.to) }) : this._t("run_unknown"),
          run.status && this._code("status", run.status), run.source !== "low_temp" && number(run.lead) && this._t("run_lead", { lead: run.lead })])),
        run.reason.text && h("div", { class: "soft" }, this._message(run.reason))))));
  }

  _humidityCard() {
    const a = this._data.humidity;
    if (!a) return null;
    const percent = (value) => number(value) && `${value}%`;
    const speed = (value) => {
      const gear = /^(?:manual_)?(\d)$/.exec(value || "");
      return gear ? this._t("humidity_speed", { n: gear[1] }) : value;
    };
    const pairs = [["target", percent(a.target)], ["owner", percent(a.owner)], ["cap", percent(a.cap)], ["boost_limit", percent(a.boost_limit)],
      ["original", speed(a.original)], ["boost_speed", speed(a.boost_speed)],
      ["saving", a.saving_until && this._time(Date.parse(a.saving_until) / 1000)]].filter(([, value]) => value);
    return h("section", {}, h("h2", {}, this._t("humidifier")), h("p", {}, this._label(`humidifier_status.state.${a.code}`, a.code)),
      h("div", { class: "gauge", style: "margin-top:18px" },
        number(a.room) && this._gauge(this._t("humidity_room"), a.room, "--room", [Math.min(25, a.room - 5), Math.max(65, a.room + 5)],
          number(a.floor) ? { from: Math.min(25, a.room - 5), to: a.floor, label: this._t("humidity_floor", { n: a.floor }) } : null, true),
        number(a.water) && this._gauge(this._t("humidity_water"), a.water, "--wall", [0, 100],
          { from: 0, to: a.low_water, label: this._t("humidity_refill", { n: a.low_water }) }, true)),
      pairs.length > 0 && h("table", { class: "rows", style: "margin-top:12px" }, h("tbody", {}, pairs.map(([key, value]) =>
        h("tr", {}, h("td", {}, this._t(`humidity_${key}`)), h("td", {}, value))))),
      a.notes.map((note) => h("p", { class: "note warn" }, this._code("note", note))));
  }
}

if (!customElements.get("bedroom-heat-panel")) customElements.define("bedroom-heat-panel", BedroomHeatPanel);
