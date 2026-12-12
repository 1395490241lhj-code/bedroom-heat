# Bedroom Heat

一台墙上恒温器，两个升温速度不同的房间。Bedroom Heat 是 Home Assistant 的社区集成，使用卧室温度、墙温以及可选的客厅温度和天气，在离家、回家和夜间安排制热。

**当前版本 1.15.0b2 为测试版。** 新装默认「暂停」和「仅本地」。选择「自动」后，集成可以操作真实设备。安装或更新前请备份 Home Assistant，并确认没有其他自动化同时接管恒温器。

<!-- ha-marketplace:exclude-start -->
## 安装

[**① 在 Marketplace 打开 Bedroom Heat**](https://my.home-assistant.io/redirect/marketplace_repository/?owner=1395490241lhj-code&repository=bedroom-heat&category=integration) · [旧版 HACS 入口](https://my.home-assistant.io/redirect/hacs_repository/?owner=1395490241lhj-code&repository=bedroom-heat&category=integration) · [下载测试版 ZIP](https://github.com/1395490241lhj-code/bedroom-heat/releases/download/1.15.0b2/bedroom_heat.zip)

- **HA 2026.11 及以上** 使用内置 [Marketplace](https://www.home-assistant.io/integrations/marketplace/)。点上方入口，按提示连接 GitHub、添加并确认安装。如果跳转未成功，在「设置 → Marketplace → 从链接添加」填入 `https://github.com/1395490241lhj-code/bedroom-heat`，类型选「集成」。
- **HA 2026.10.4** 使用已有的 HACS。点「旧版 HACS 入口」，或按 [HACS 自定义仓库说明](https://www.hacs.xyz/docs/faq/custom_repositories/) 添加相同地址，类型选 Integration，再下载。
- **选择版本** 时请认准 `1.15.0b2`。商店可能默认隐藏预发布版。可在对应仓库的设备页启用预发布选项。需要精确安装测试版时，使用上面的 ZIP 和 [SHA-256 校验值](https://github.com/1395490241lhj-code/bedroom-heat/releases/download/1.15.0b2/SHA256SUMS)。手动安装请将 ZIP 里的文件直接解压到 `/config/custom_components/bedroom_heat/` 下，确认该目录直接包含 `manifest.json`。不要把它解压到配置根目录。
- 如 HA 提示重启，请在合适的时间重启，随后刷新页面。安装新版本前先阅读 [更新与回退说明](docs/installation.md)。

<!-- ha-marketplace:exclude-end -->

## 首次配置

[**② 添加 Bedroom Heat 集成**](https://my.home-assistant.io/redirect/config_flow_start/?domain=bedroom_heat)

1. 打开上方链接，或进入「设置 → 设备与服务 → 添加集成」搜索 **Bedroom Heat**。每台 HA 配置一套。
2. 选择恒温器和卧室温度传感器。客厅温度、天气、新风开关和加湿器均可选。使用加湿器需要选择天气实体。回家预热设定上限可在 24–25.5°C 之间选择，默认 25.5°C。新装无需编辑 YAML，保留「沿用旧版辅助实体」为关闭。
3. 在设备页核对「卧室回家预热状态」和设备读数。确认温控范围、时区及控制权后再选「自动」。如需更换设备或调整上限，先等行程及恢复结束，切到「暂停」与「仅本地」，再从集成菜单选择「重新配置」。
4. 如需离家和回家控制，将现有在家检测系统的最后一人离家、第一人到家事件分别连接到对应按钮。按钮代表真实居住状态变更。不要在家中随意试按。

| 设备页控件 | 用途 |
| --- | --- |
| 温控模式 | 暂停或自动 |
| 预热和夜间建议 | 仅本地、OpenAI、Claude 或 Gemini |
| 最后一人离家、第一人到家 | 由自动化调用 `button.press` 传入信号 |
| 本次预计到家 | 选择完整的本地日期与时间 |
| 卧室回家预热状态 | 查看版本、居住状态、温度读数与决策 |
| 加湿器调节 | 选了加湿器时出现。关闭、仅记录或自动，新装为关闭 |
| 窗户类型、冷天上限修正 | 老式双层或 Low-E；修正 −20 至 +5 个百分点 |
| 加湿器调节状态 | 查看冷天上限、主人的值、计算目标和提示 |

已有 YAML 用户可以原样升级，继续使用原有按钮与 Apple 家庭自动化。迁移前请看 [旧版兼容、迁移和回退](docs/installation.md)。不要重复添加控制器。

## 适用设备

- Home Assistant 使用摄氏度。恒温器支持 `heat`，在制热模式提供 `current_temperature`、`target_temp_low` 和 `target_temp_high`，并接受上下限一起下发。仅支持单一 `temperature` 设定的设备需要另做适配。
- 卧室使用独立温度传感器，单位为 °C。夜间与低温保护依赖 10 分钟以内的有效读数。建议使用定时上报的设备。
- 接入独立客厅传感器后才能按客厅温度阻止加温。缺少有效读数时，系统无法判断客厅是否过热。
- 天气、新风开关和 AI Task 均可选。风档只考虑设备支持的 `auto`、`low`、`medium`。不会主动选择 `high`。

## 运行规则

| 场景 | 默认行为 |
| --- | --- |
| 离家 | 有明确离家信号才启动离家流程，制热设定为 21.5°C。 |
| 预计回家 | 工作日默认当日 17:30。可指定离家后 36 小时内的到家时间。常规目标为 24°C，最多提前 90 分钟。 |
| 17:00–22:00 | 客厅优先，客厅达到 25.0°C 就拦截继续升温。 |
| 22:00–次日 08:00 | 卧室优先，目标 22–23°C，客厅达到 25.2°C 时拦截继续升温。 |
| 手动调整 | 夜间控制让出 30 分钟。恢复时只接管仍属于自动控制的设定。 |
| 加湿器（可选） | 天冷时把目标临时压到冷天上限，降低窗户结露风险。回暖时最多恢复到主人设定的值。手动调整后让出 30 分钟。需要天气，建议先选「仅记录」。 |

夜间每约半小时决策一次，卧室达到 23°C 有提前收热路径。夜间自动设定范围为 22.5–25.5°C，步进 0.5°C。当前模型假设墙温与制热启动之间约有 1°C 温差。设备读数、回风布局和热惯性会影响这个估算。设定已回读只能证明设备接受了目标，无法证明压缩机正在运行。

更多细节见 [控制逻辑、局限与扩展](docs/control.md)，包括客厅持续偏热时的处理、低温保护、新风恢复和加湿器冷天封顶。

## 可选的 AI Task

在 Home Assistant 中单独配置支持结构化输出的 AI Task 实体。模型名、凭据、推理参数和计费账户都由相应集成管理。这里通过 `ai_task.generate_data` 请求建议。无需在本项目保存 API Key。

- 选「仅本地」时不发出 AI Task 请求。仅暂停设备控制仍可能产生建议请求。
- 选择云端服务后，首选实体不可用、超时或格式错误时，系统可能尝试其他已配置的提供商。每个提供商按实体 ID 排序，使用首个可用实体。若只允许一家处理数据，请先核对可用的 AI Task 实体。
- 预热只在本地预计启动前最多 5 分钟内询问是否提前启动。单个提供商预热超时 8 秒，夜间超时 20 秒。云端都失败时按本地策略运行。
- 夜间提示可能包含本地时间、居住状态、温度与趋势、天气、目标范围、风档和新风状态。不会主动拼接地址、实体列表或凭据。请按自己的数据共享和用量偏好选择服务。

## 验证与研究

[测试说明](docs/testing.md) 提供本地回归、隔离 Home Assistant、决策回放和研究脚本的用法。测试时使用模拟设备，不挂载家中配置。

维护时请只共享源代码、示例和合成测试。真实配置、`.storage`、Recorder、研究日志、截图和会话均应留在仓库之外。
