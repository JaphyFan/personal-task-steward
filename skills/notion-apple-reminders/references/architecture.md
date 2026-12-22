# 架构与能力边界

## 结构与职责

```text
用户输入
  ↓
notion-apple-reminders Skill：语义整理、提醒时机判断、目的地选择、结果解释
  ├─ notion-work-intake + Notion 连接器：正式任务录入、完整读取、有限字段回写
  └─ scripts/run.py：稳定入口，可从其他工作目录或安装链接调用
       ↓
     sync_entry.py：日常 sync 自动选择原阶段；sync-status 只读本地且明确非实时
       ↓
     workflow.py：单任务/专用批次入口，衔接有限双向、核心、媒体与原生设置
       ├─ reconciliation.py：按字段组共同基线比较，Schema 校验与一次性入站交接
       ├─ native_features.py：原生设置/工作区计划、cua 操作交接与持久证据核验
       ├─ task_graph.py / series.py：结构闭合、Notion 级联、周期履历和实例身份
       ↓
     bridge.py + media.py：沿用 SQLite 配对、意图、派发、验证
       ├─ reminder_plan.py / task_details.py：纯规则与投影
       ├─ EventKit：标题、备注、Due、提醒、优先级、完成状态及 API URL 身份锚点
       └─ shortcuts_io.py：复用一个通用快捷指令，处理可见 URL、原生标签和图片
```

Skill 根据用户要求和准备需求选择提醒时机，并将显式安排存入原 Notion 任务；不把事项类型到提醒时间的映射硬编码进引擎。Skill 不承担机械数据校验或数据库更新，脚本只计算已选规则，不猜测用户意图、不直接调用无凭据来源的 Notion HTTP API。连接器读写是明确的交接边界：脚本返回下一步，Skill 在同次已授权操作中完成，无需每个阶段让用户确认。

代码仍放在仓库 `tools/notion-apple-bridge`，Skill 通过稳定入口引用唯一引擎。保持 EventKit 应用路径、快捷指令配置和脚本相对位置。分发时保留 Skill 与 engine 的仓库关系，不能只复制 SKILL.md。

## 这次结构调整解决的问题

- 原流程需要多次人工组装 snapshot、rows、claim 参数和媒体观察；现在日常 sync 入口只交完整新 Notion 页和必要 Schema，由原意图链选择下一步，原生读取由脚本完成。
- 原核心 plan 零操作不保证标签/图片已同步；现在所有已有目标都独立读媒体，最终必须核心与媒体都完成才返回 SYNCED。
- 普通完成回写保留原主项的日期、alarm、完成时间和未改正文对应的备注；仅独立未完成准备项的未来通知需要清理。旧部分清理通过 terminal_history.py 显式核验并结清为 superseded，不放宽 verify。
- 图片缺原件、标签不合法在核心创建/修改前就阻塞。未登记的 Apple 个人标签/图片不符时，也在核心更新前保留并提示冲突。
- 读媒体前后比较 EventKit 目标，拒绝混用不同时间点发生变化的记录。计划与派发之间源漂移仍由完整源校验阻止。
- 单条页面决定读取范围；Project 关系与配置绑定不符时停止，避免悄悄写回旧项目清单。不存在的 registry 不自动创建。

## 权威与持久化

| 内容 | 唯一维护位置 |
|---|---|
| 业务任务、项目、Due、明确提醒安排、Tags、Priority、任务资料 | Notion 正式资源 |
| 配对、配置范围、操作状态和回执 | 原 registry.sqlite 中 config/pairs/operations |
| 有限双向各字段组的共同基线 | 同一 registry 的 sync_common；不由核心零操作/媒体前的整体 pairs.source 更新替代 |
| 原生设置、结构批次、周期履历及旧实例映射 | 同一 registry 的 native_pairs/native_capabilities/tree_batches/series_events/series_targets |
| 可见 URL、原生媒体基线及原图缓存绑定 | 同一 registry 的 media_pairs/media_assets |
| 权限范围和已安装快捷指令 ID | 既有私有运行配置 |
| 理解规则与运行交接 | 本 Skill |
| 日期、备注投影和防重放实现 | 原 bridge 引擎 |

原单任务编排不新增业务库、不迁移身份或移动运行目录。有限双向及原生能力使用同一 registry，父子自关联须走显式 Schema 配置操作。`inspect` 使用只读连接。plan/enroll/cache-assets 可以修改本地登记；apply 才派发外部更改或消耗一次性的连接器/UI 交接资格；settle 只读回并落账/生成下一计划。

本地常规状态为 prepared → sent/unknown → verified。旧已完成主项部分清理可在显式恢复核验后结清为 superseded，原请求、派发标志及回执保留，sync_common 不变。只有本次适配器绑定精确请求的保存前拒绝可取消为 not_saved；旧异常仍 unknown。媒体恢复统一校验停止后双路新观察；树操作在创建时绑定批次和边。未知结果先读回，不自动重发；单次派发标志在外部调用之前持久化。Notion 完成请求也只发出一次，仍只改变 Status。历史 recovery 入口和原证据保留，日常入口不暴露绕过校验的选项。

## 当前能力与证据

功能说明见[桥接入口](../../../tools/notion-apple-bridge/README.md)。设备显示、跨设备与通知送达分别验证。

## 后续扩展方式

“主事项＋准备提醒”已增加独立角色身份 `(source_id, role, reminder_key)`，主事项独占完成回写，准备项只记录自身完成；主事项完成/归档后由同一协调器取消尚未到点的准备提醒，保留记录。快照包含各角色原生 ID，未知副本/无回执创建不认领；使用已核验模板的精确标题/备注/日期与 URL 守卫，不能在 Skill 中临时多建几条记录实现。

新增字段优先扩展纯解析/投影模块；EventKit/Shortcuts 适配器只做真实能力支持的写入和独立读取。新增提醒模式必须先具备身份模型与端到端测试，再更新 Skill 能力说明。候选推理和实际支持始终分开。

## 维护

桥接离线用例在 `tools/notion-apple-bridge/test_*.py`。它们使用隔离登记库和模拟边界。可从[源码导航](../../../README.md)查看目录及运行限制。
