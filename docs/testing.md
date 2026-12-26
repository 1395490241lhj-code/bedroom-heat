# 测试与回放

## 本地快速回归

从仓库根目录运行。该组测试使用 Python 自带的测试框架，替代 Home Assistant 的设备和服务接口。验证过的本地解释器是 Python 3.15。

```sh
python3 -B -m unittest test_boost_review test_boost_thermostat test_learning test_thermostat test_preferences test_night test_night_control test_living_balance test_replay_balance test_entity_config test_config_entry test_preheat_target test_humidity_policy test_humidifier_core test_humidity_comfort test_water_learning test_refill test_explain test_release
```

这一步检查温度边界、持续偏热的证据、重新上报与过期、设备映射、手动接管、异步执行后的复核和回放。单独运行它无法确认 Home Assistant 是否能加载平台。

启用离家临时切档时，`test_humidifier_core` 验证控制权、重启、迟到回读和超时。隔离 HA 的 `humidifier` 组用合成手动档设备验证离家、接近湿度下限、回家和 17:00 的调用顺序、冷天封顶、主动换档、关机和同名设备替换。`config` 组覆盖默认关闭、重配和授权绑定。

`test_boost_reconnect` 和 `test_presence_control` 检查手动调温后的低温保护停用：全家离家时结束、恒温器离线时同样结束、离家后的手动改动仍然保留、4 小时内重复的离家信号不解除、漏掉到家信号后的再次离家要重新观察 15 分钟、设备故障的 30 分钟等待不变，以及暂停时只记录。隔离 HA 的 `cold` 组用 `manual_then_departure` 走一遍完整过程。

冷夜范围由 `test_preferences` 检查取值、封顶和存储，`test_night_control` 检查当晚何时算冷夜、重启后恢复、次日清零，以及模型建议、本地限制、提前收热和新风使用同一范围。`config` 组核对表单默认值、保存后重启，以及未启用时不写入新字段。

用 `test_water_learning` 检查分档采样、补水回升、模式切换、异常下降、重启和样本保留上限。`test_humidity_comfort` 验证湿度阈值、档位回读、改期及水位分档。在隔离 HA 中使用合成的独立卧室湿度和水位读数，核对从三档到四档再到五档的连续计时、湿度回升时归还三档和夜间限制。改动预计到家时间时，分别检查水位跨过 20% 和 50% 的边界、实际提前到家和无预计时间时的 17:00 恢复。确认「仅记录」不发送指令，耗水样本不会直接触发调节或推送。另测升档期间更换传感器后可以撤销授权、同名新机不会沿用旧目标、移除集成后清理耗水样本。

## 可复现安装包

从仓库根目录执行以下命令。脚本只读取指定的集成文件，检查 Python、JSON、翻译、图标、页面脚本、清单和 ZIP 内容。ZIP 根目录直接包含 `manifest.json`。Marketplace 和 HACS 从所选版本的组件目录安装，ZIP 用于手动下载。两条路径应交付相同的文件。

```sh
mkdir -p dist
git archive --format=zip --prefix=bedroom-heat/ -o dist/source.zip HEAD
python3 -B build_release.py --version 1.16.0b8 --source-archive dist/source.zip
(cd dist/1.16.0b8 && shasum -a 256 -c SHA256SUMS)
```

同一目录只允许重复生成完全相同的 ZIP 和校验值。构建已提交版本时传入 Git 源码归档，脚本会核对集成目录的全部文件，防止商店多装或少装。开发期间可省略源码归档并通过 `--output` 指定单独的目录。

推送主分支与提交拉取请求只触发检查。维护者如需发布，在 GitHub Actions 中从主分支手动运行 **Check and release Bedroom Heat**，输入与组件清单完全一致的新版本号。只有检查通过且二次构建的 SHA-256 一致才会创建 Release。形如 `1.15.0b2` 的版本会标为预发布版。发布前会重新核对远端主分支，拒绝复用已有标签。仓库目前通过自定义链接分发，未申请默认商店收录，也未指定开源许可证。HACS Action 只略过默认收录涉及的许可证检查。

## 隔离运行 Home Assistant

先在本机准备好与目标系统对应的 Home Assistant Docker 镜像。从 `docker image ls` 中选取本地名称、标签或镜像 ID。以下命令使用 shell 变量 `HA_IMAGE` 指定该镜像。

```sh
python3 -B verify_ha.py --image "${HA_IMAGE}" --package dist/1.16.0b8/bedroom_heat.zip --source-archive dist/source.zip
python3 -B verify_ha.py --image "${HA_IMAGE}" --only unit startup
```

第一条运行完整套件。第二条用于只检查单元测试和启动恢复。可以按需组合以下组名。

| 组名 | 检查内容 |
| --- | --- |
| `unit` | 单元测试、控制权冲突、离线回放与预测 |
| `startup` | 加载集成、注册辅助实体、模拟 AI 路由、重启后恢复原行程 |
| `config` | 单设定和上下限、设备步长、全新配置、英文和简体中文、通知原设定与风档、旧条目切换与恢复、重命名、重配、行程重启、旧 YAML 迁移和回退、每周时间表、跨午夜、偏好保存与取消、设备变更和恢复冲突、学习模式、重置样本与自适应启动时机 |
| `marketplace` | 使用 HA 2026.11.3 内置的商店代码检查目录识别、提取结果和清单。传入源码归档时对照真实的 Git 文件树 |
| `arrival` | 第一人到家、状态交接、客厅连续上报和卧室达标时收热 |
| `cold` | 低温保护、读数失效、手动操作、设备断开与恢复 |
| `humidifier` | 在原值和翻译模式下分别验证冷天封顶、手动优先、回读、仅记录、模式、离线、重载、°F 天气、设备范围、卸载、定期存盘，以及离家降档、提前恢复、湿度断报、站内提醒和撤销、手机两档提醒与重载去重、推送阻塞期间恢复湿度和卸载。使用合成手机注册和模拟通知服务，不向真实设备发消息 |
| `panel` | 温控说明页的加载、中英文标题、夜间决策与离家行程的说明、单设定设备、重载后只保留一个页面、停用和移除，以及页面注册失败或地址被占用时温控照常运行 |

[运行脚本](../verify_ha.py) 将组件、测试、示例、研究脚本及可选的 Git 源码归档打包后通过标准输入传给容器。Docker 使用 `--pull never`、`--network none` 和 `--rm`。`/config`、`/src`、`/tmp` 与 `/evidence` 都在容器内存中。它不挂载家庭目录，不使用生产密钥，退出后不保留容器内的文件。

完整流程使用 HA `2026.11.3`，其中 Marketplace 验证使用该版本的内部接口。测试 HA `2026.10.4` 时跳过尚不存在的 Marketplace，使用 `--only unit startup config arrival cold humidifier panel`。配置流测试通过 HA 的流管理器提交合成数据。测试不连接 GitHub、真实设备或云模型，不能替代用户在真实界面的安装确认。

历史基线 1.14.0b1 在 Home Assistant `2027.1.0.dev202612010222` 上的完整检查覆盖 332 项单元测试、启动与重启、20 个到家与均衡场景及 21 个低温场景。其他版本请用目标镜像复测。离线运行时，Analytics 或 Marketplace 可能报告联网初始化失败。请逐项检查组结果、退出码和异常来源。平台加载异常、断言失败、超时和未完成的场景都需要排查。

## 翻译与升级回归

`test_boost_review`、`test_boost_thermostat` 和 `test_night_control` 覆盖临时加热的半小时复评、回读与重试、单设定和上下限设备、到家交接与次日恢复。隔离 HA 的 `arrival` 组包括两个交接场景。`boost_preheat_raise` 检查预热上调后的延迟回读，`legacy_boost_night_takeover` 检查旧版留下的临时设定能否交给本地夜间控制。

运行 `python3 -B -m unittest test_localization test_release` 检查两种语言的状态码、属性、选择器、设备恢复信息和表单占位符。修改温控或加湿器状态时，同步检查 [中英文取值](automation.md)、[状态转换](../custom_components/bedroom_heat/presentation.py) 和两份语言文件。英文文件必须与 `strings.json` 逐字节相同。

`config` 组的 `native_precision` 用模拟的原生 `ClimateEntity` 和 HA 自带的温控服务，核对设备步长与回读精度不同时的可选温度、离家及到家回读，并验证手动温度被取整时的让出。另一个用例 `fine_grid` 检查直接提供精确状态的设备仍可用 0.25°C。

在隔离的 HA 中运行 `config` 组可验证控件默认值、系统语言更改、状态回读、重配时的控制权检查、YAML 混合迁移及自定义 ID。该组模拟不含显示选项的旧条目。验证跨版本升级时，另用原版安装包创建带行程的合成实例，保留该实例的配置与存储，替换完整组件目录后启动候选版，核对行程、学习次数、ID 与设备调用次数。不要将真实家庭配置复制到测试目录。

## 温控说明页

`test_explain` 核对预热提前量各部分与控制器的结果一致、决策与原因代码、跨夏令时的时段，以及文字表的中英文条目和占位符。它还检查页面脚本只发出读取请求。`panel` 组在隔离的 HA 中确认读取页面前后控制器状态不变。

自动检查不能代替查看版面。修改 [panel.js](../custom_components/bedroom_heat/panel.js) 后，用合成数据在独立的 HA 中打开页面，分别查看中文和英文、浅色和深色，以及约 390 像素宽的手机版面。

## 升温学习验收

`python3 -B -m unittest test_learning` 用合成的连续上报生成行程，先保存预测再生成结果。测试快升温、慢升温、未达标、升温波动、设备变更、样本过期、改期、冷天限制、读数缺失及重试。七天连续模拟从空存储开始，在切换到自适应后核对旧分档是否停止重复修正。

隔离 HA 的 `config` 组还包括 `learning`、`learning_restart` 和 `adaptive_start`。它们通过配置向导切换模式，用真实的 HA 存储读回合成样本，验证重启后样本分组、提前量和服务调用。检查预热计划时请同时查看标准提前量、建议值和实际修正。不要用住宅中的离家按钮做回归测试。

## 回放已有数据

[回放脚本](../replay_balance.py) 从标准输入读取 JSON，只输出两个优先时段的汇总。输入可以是复制到仓库外的 `bedroom_heat.night` 文件，也可以是包含 `decisions` 的 JSON 对象。记录可能含有模型回答和家庭作息，切勿提交原件。

```sh
python3 -B replay_balance.py --since 2025-01-01T17:00:00+00:00 < /path/outside-repo/bedroom_heat.night
```

`--since` 需要明确的 UTC 偏移量。截止点之前的记录可以提供趋势依据，不计入区间汇总。程序不使用后续读数、模型理由或事后结果来判断当时的趋势。

常规决策通常相隔约半小时，无法据此确定中间是否持续过热。只有另外提供 `reports` 时，输出才有 `potential_stops`。如果恒温器有特定步长，请在用于判断的报告中提供当时的 `target_temp_step`、`min_temp` 与 `max_temp`。缺少步长时回放按 0.5°C 处理。下面的合成样本展示一次可能的收热时刻。

```json
{
  "decisions": [],
  "reports": [
    {"at": 1800000000, "priority": "living_room", "living_c": 25.0, "observe_only": true},
    {"at": 1800000360, "priority": "living_room", "living_c": 25.1, "observe_only": true},
    {"at": 1800000600, "priority": "living_room", "living_c": 25.1, "observe_only": true},
    {"at": 1800000610, "priority": "living_room", "living_c": 25.1, "bedroom_c": 22.1, "wall_c": 24.6, "heat_setpoint_c": 25.5, "upper_bound_c": 30, "tick": true}
  ]
}
```

- 两个数组各自按 `at` 递增排列，时间单位为 Unix 秒。按观测时实际优先房间填写 `priority`，客厅为 `living_room`，卧室为 `bedroom`。
- 偏好有改动时，给每条报告和计时行带上当时生效的 `sleep_low_c`、`sleep_high_c` 以及 `living_limit_c` 或 `bedroom_limit_c`。省略的字段按默认值解读。`bedroom_below_22` 始终统计低于 22°C 的次数，`hot_and_cold` 使用当时的阻升线和睡眠下限。
- `observe_only` 表示只登记一次实测。`tick` 表示检查此刻能否收热，不能把同一读数反复算作新上报。其他行会先登记再判断。
- 只为检查时点填入当时已知且有效的读数。过期、无效或无法查证的值用 `null`。保留中途降温、不可用和时段切换记录，避免把两段高温误连在一起。
- 回放只统计可能触发的时刻。同一段持续高温最多算一次。真实系统还会核对控制权、手动操作、近期指令和设备反馈。改变早先设定后，后续室温也会变化。

## 独立的卧室温度预测研究

[历史回测](../forecast_backtest.py) 和[影子预测](../forecast_shadow.py) 使用 NumPy。默认时区为 UTC，示例实体只用于演示。请在隔离环境提供与本地数据一致的设置。

| 环境变量 | 用途 |
| --- | --- |
| `BEDROOM_HEAT_TIME_ZONE` | 本地时区，如 `Europe/Paris` |
| `BEDROOM_HEAT_ROOM` | 卧室温度传感器 |
| `BEDROOM_HEAT_WALL` | 墙上恒温器 |
| `BEDROOM_HEAT_WEATHER` | 天气实体 |
| `BEDROOM_HEAT_PLACEMENT_START` | 影子预测使用的当前传感器位置起始时间，建议附 UTC 偏移量 |

两个脚本都以只读方式查询 `/config/home-assistant_v2.db`。回测的三个时间参数依次为传感器位置固定的起点、开始检验的时刻和观测结束时刻。使用已结束的时间段。

```sh
python3 -B forecast_backtest.py 2025-01-15T00:00 2025-01-15T08:00 2025-01-15T20:50
```

影子预测要求 `/config/.bedroom-heat-study/` 已存在且可写，在其中创建或更新 `forecasts-v1.sqlite3`。`python3 -B forecast_shadow.py --start` 可以签发首条预测。脚本单次执行后退出。结果用于评估预测误差，不能直接证明节电或舒适度改善。传感器移动后应分段评估。

返回[项目说明](../README.md)或查看[控制规则](control.md)。
