# 运行契约

适用于日常录入后的同步、已登记任务更新和完成回写。依赖 Python 标准库、已有 EventKit 应用、已安装并授权的通用快捷指令，以及 Notion 连接器。脚本不存储或替代 Notion 凭据。

## 固定入口

从这份仓库根目录操作。先按[接入说明](../../../docs/macos.md)核对登记库、方向和依赖。下方示例是单向同步，每轮保留相同参数。`notion_only` 或未配置方向时，脚本会阻止从 Apple 回写 Notion，包括旧的待派发回写。仅在明确授权有限双向且 profile 为 `limited` 时移除 `--no-notion-writeback`，保留 `--require-creation-receipt`。发现需要额外授权的操作时停止相关步骤。

```sh
python3.12 <skill目录>/scripts/run.py sync-status --db <registry.sqlite>
python3.12 <skill目录>/scripts/run.py sync --no-notion-writeback --require-creation-receipt --db <registry.sqlite> --input <fresh-page.json> --output <result.json>
```

日常统一调用 `sync`，沿用原 operations。当前任务无未决时计划，prepared 时派发，sent/unknown 时只核验，核心已验证但共同基线尚未确认时补原确认。每次最多推进一个阶段，下一轮必须重新调用 Notion 连接器取得完整页面。可凭既有登记和原意图确认范围的其他单条任务操作可独立处理。共享资源、专用维护或范围无法确认的未决操作仍按对应流程处理。`plan/apply/settle` 仍为维护接口，普通用户无需选择。

`--input -` 接收标准输入；内容为 `{"page": <完整 Notion fetch>, "schema": <当前完整数据源 fetch>}`，保留 id/text/page_last_edited_at。有限双向使用 schema 核对现有选项。脚本不能凭文件时间或 last_edited_at 证明重新访问过源；实际 fetch 由 Skill 完成。JSON 与日志只放私有运行目录，输出默认 0600。

`sync-status` 和维护命令 `inspect` 只读本地登记，不访问 Notion/Apple，不证明远端最新状态。没有未决操作时，`sync-status` 返回 `LOCAL_IDLE`，`inspect` 返回 `READY`。有未决操作时两者都返回 `PENDING`。登记库必须已存在、已初始化、provider=eventkit、managed_only=true；路径错误不新建空库。每次只处理传入页面，不扫描整库。通用快捷指令按 shortcuts.json 中的精确 UUID 使用，不按名称定位。

## 只读观察

规划、复盘只读核对 Apple 时使用 `python3.12 -B <skill目录>/scripts/run.py observe --db <既有登记库> --input -`，输入为 `{"source_ids":["当次选定且已登记的Notion-page-UUID"]}`，一次1–50项。禁止 `--output` 等写入流程参数；在任何输出预留或 Bridge 初始化之前返回。

该入口以 SQLite `mode=ro` 读取现有 config、选定配对、提醒角色和相关 pending。缺库/表不初始化、不迁移。固定直接 EventKit `get` 已登记目标 ID，遵循已有账户/清单/源 URL allowlist；不调用 sync、snapshot、清单枚举、GUI transport、快捷指令、URL搜索或权限申请。逐目标给核心观察时间，结束后重核登记，变化则相应失效。

返回 observed / partial / unobserved 是观察覆盖，不能当作 SYNCED。主事项、准备项分别返回；目标缺失/失败不是未完成。prepared/sent/unknown 保持原样。API URL只用作身份核验，不证明可见 URL、媒体、手机或通知。目录0700、请求文件0600，临时输入退出清理，stdout仅驻内存；每目标20秒超时 kill并回收，无持久任务快照或备用传输。完整工具字段与测试见[管家工具契约](../../../agent/personal-task-steward/TOOLS.md#apple-只读观察)。

需要使用桥接应用自己的授权时，可在宿主支持的执行审批下对 `observe` 显式传 `--independent-app`。只启动固定的已安装桥接应用，传原配对的单条 `get`，并照常重核身份与登记。此模式将原生 stdout 短时保存在私有临时目录，最多接受 64 KiB 的原生输出，结束后清除，仅返回已有核心字段。系统拒绝启动或 20 秒内无完整结果时报告观察缺口，无替代分派。此模式超时不推定独立应用已经退出。

## 阶段结果

| state | 含义 | 下一步 |
|---|---|---|
| LOCAL_IDLE / READY / PENDING | 本地配置与意图状态 | 检查返回的 pending；不把它当远端结论 |
| ENROLLED | 新任务身份与精确源链接已登记 | 新 fetch 后 sync |
| ASSETS_CACHED | 原图已核验并缓存在原登记库旁 | 新 fetch 后 sync |
| PLANNED | 计划已保存，尚未派发 | 新 fetch 后 sync |
| NOTION_WRITE_REQUIRED | 已提供一次性字段回写请求，尚需调用连接器 | 连接器只调用一次；新 fetch 后 sync |
| READBACK_REQUIRED | Apple 调用结束，尚未独立验证 | 新 fetch 后 sync |
| SYNCED | 核心字段、原生媒体已核对，复跑零操作 | 当次结束；不推定手机送达 |
| APPLE_DELETION_VERIFIED | 当次应删除的原 Apple ID 已核对不存在，登记中需保留的事项仍在 | 结束删除，保留原配对和回执 |
| APPLE_DELETION_STEP_VERIFIED | 当前原意图已读回，尚有原范围内的事项 | 新取 Notion 回收站证据后继续 |
| APPLE_MANUAL_DELETE_REQUIRED | 已登记一个准确的 Apple 界面删除请求 | 按请求在 Apple 界面执行一次，随后读回 |
| APPLE_MANUAL_DELETE_PENDING | 已交接的原 Apple 事项仍然存在 | 等待原操作结果，保持原 ID 和原请求 |
| SKIPPED | 未配对的完成/归档记录不接入 | 报告未迁移，不报告同步成功 |
| BLOCKED | 缺字段、漂移、权限或未知结果等 | 保留成功部分和 pending；按具体原因处理 |
| NOT_SAVED | 本次可信适配器在任何保存前明确拒绝，原操作已取消 | 解释原因，新 fetch 后 sync；不自动重放旧操作 |
| NO_EFFECT | 已结束的 Location 专项尝试被证明确实未保存 | 原意图保留为 cancelled/no_effect，写入能力停用；不表示 Location 同步成功 |

`settle` 成功验证本次操作后自动计划后续阶段，可能再次返回 PLANNED。普通已完成主项保留已观察日期、alarm、完成时间和正文未变时的备注，不重写过期提醒；独立准备项仅未完成且有未来通知时因主项完成而清理。每条任务共用原 `operations` 表，最多一个未决意图。最终 `SYNCED` 必须包含 `core=verified`、`native_media=verified`、`repeat_operations=0`，其中原生观察必须包含与 Notion 精确页面链接一致的可见 URL。

有限双向及整体原生功能见 [专用运行契约](native-features.md)。`notion_update` 使用独立 sync_common 字段组基线，只由对应核验推进；完整 page 观察不等于所有媒体字段已同步。新增 NATIVE_OBSERVATION_REQUIRED、APPLE_UI_REQUIRED、TREE_RECONCILIATION_REQUIRED、NOTION_SCHEMA_WRITE_REQUIRED、NOTION_HISTORY_WRITE_REQUIRED 等结果均有明确后续步骤，不能当作 SYNCED。Schema 和 UI 观察通过 input 中 schema/native_observation 传入，不把计划当真实执行证据。

## 同步任务

明确指定页面时使用它的原配对。明确要求整个配置范围时才使用 `daily-*` 流程，配置见[批量同步](../../../docs/macos.md#批量同步)。

| 请求 | 同步范围 |
|---|---|
| 同步这条任务 | 核对指定页面及其原配对，只处理这个任务，直接使用第 3 步。 |
| 同步已配置的全部登记任务 | 默认仅处理配置内已有配对和未决操作。新增接入需另行授权并指定起始时间。 |

已有未决操作须核对原授权是否仍适用。批量读取与回写、增量接入、删除分别确认范围。普通同步不传 `--sync-deletions` 或 `--delete-trashed-reminder`。

本 Skill 使用现有 Codex Notion 连接器组织读取和回写。桥接工具选择登记、计算候选和管理进度。调用方交接请求意图即可。调用 `scripts/run.py <命令> --input -` 从标准输入传 JSON，从标准输出读取结果。

1. `daily-plan` 输入 `{"run_at":"<本次实际开始时间，含时区>"}`。默认 `include_new:false`。仅在已配置 `new_since` 且用户明确授权时传 `include_new:true`。桥接按本地清单解析登记库，输出 `registries`、配对和未决操作。已有原主事项删除且独立读回原 ID 缺失的配对退出扫描，原记录留存。准备项单独删除仍需按原配对处理。点名的正式任务可通过计划返回的登记库和 `sync-status` 核对原配对，即使历史配对本轮没有列为候选。点名的隔离任务使用明确指定且已核验的原登记库。
2. 新取正式 Tasks 数据源 Schema。对 `presence_queries` 中的每个 `request` 调用现有 Notion `query_data_sources`，每批最多 50 个精确 URL。把连接器返回的原始 JSON（工具以文本返回时只解开该层 JSON）按 `key` 传给 `daily-select`，输入为 `{"plan":<原输出>,"presence":{<key>:<结果>}}`。缺结果、截断、重复或范围不符则对该批逐页读取。完整结果中缺行的 ID 也须逐页 `fetch`，仅外层回收站证据可确认删除。
3. 点名单条时直接读取该页面，批量时按返回的 `fetch` 顺序获取完整页。使用原登记库和同次取得的 Schema 逐项执行普通 `sync`，每阶段先重新读取页面。回收站页、缺行、404、读取错误和涉及删除的未决操作单列核对，不自动删除。没有界面执行条件时带 `--no-ui-handoff`。已派发的删除只按下节核对原效果。稳定 Done 或 Archived 每 7 天复核一次，旧配对在首周分散复核。
4. 计划返回 `new_range` 时按该区间查询新任务。对每个时间窗调用 `daily-new-query`，输入 `{"source_ds":"<plan.source_ds>","start":"<含时区开始>","end":"<含时区结束>"}` 后执行返回的 Notion 请求。窗口左闭右开，截断或满 100 条时缩小窗口。若同一刻记录过多且无法完整读取，保留进度并报告窗口。把按时间顺序连续覆盖整段区间的 `[{"start":…,"end":…,"result":…}]` 交给 `daily-new-candidates`，输入为 `{"plan":<原输出>,"windows":[…]}`。只接入活动且无父子或周期等特殊行为的普通任务，须有明确单点 Due 或单次提醒，并唯一匹配现有正式清单。按原页面 ID 去重和原项目映射，隔离配对继续保留。候选逐条重新读取后复用原 `enroll`、精确链接登记和 `sync` 读回。首次从使用者配置的 `new_since` 开始，此后从上次成功点回看 15 分钟。
5. 运行结束调用 `daily-checkpoint`，输入为 `{"plan":<原输出>,"results":{<原页ID>:<最终sync输出>},"windows":[…],"decisions":{<候选ID>:<最终sync输出或接入决定>}}`。已有配对用 `{"state":"registered","reason":"<已核对的配对>"}`，桥接只核对本次明确配置的登记库。明确不符合资格时用 `{"state":"excluded","code":<排除原因码>,"reason":"<实际原因>"}`，原因码为 `inactive`（非活动状态）、`non_ordinary`（特殊或结构任务）、`unsupported_timing`（没有可用的单次时间）、`destination_not_supported`（确无适用正式清单）。候选查不全、暂时不可读、应接未接或还没读回时保留原新增进度。完整核验的既有任务单独保存复核时间。只有完整正式登记范围才能推进共享进度，记录位于私有运行目录的 `daily-sync-progress.json`。

未执行新增接入时传空 `windows` 和 `decisions`，只保存已完成的复核结果。点名单条无需写入整轮进度。

同一份结果区分两端已核验、已删除且读回、新增成功、历史延后和待处理。稳定历史事项的正文、项目及 Apple 字段变化在下次成功复核时检测。两端一致与删除完成分别依据原同步和删除的实际读回。

## 按需同步删除

仅在用户明确授权删除指定副本时进入本节。`--sync-deletions` 是针对已授权范围的自动分流选项，不得用于普通同步。用户要求把已进入 Notion 回收站的任务同步删除到 Apple 时，用 Codex Notion `fetch` 重新读取每个选定页面，并传入工具原始页面对象。单条使用 `{"page": <完整页面>}`，同一层业务树使用 `{"pages": [<各选定页面>]}`。桥接核对页面 ID、外层 URL、正文前的直接数据源、已返回的 Project 以及已配置的父子关系，仅识别外层标签的裸 `deleted`。Codex 连接器省略 Project 时记为未提供，以原登记中的 Apple ID、账户、清单和可见 Notion 链接限定副本；不要求界面补证，不补造空项目。该规则也适用于准备项、树、周期与恢复路径，原有层级、历史保留和单次派发检查继续执行；明确返回的项目冲突仍阻断。原有结构化 `in_trash` 输入保持其完整关系要求。`404`、读取异常和 `Archived` 状态不能签发删除。

```sh
python3.12 -B <skill目录>/scripts/run.py sync --delete-trashed-reminder --db <原registry.sqlite> --input -
```

首次调用保存计划。收到 `PLANNED` 后刷新原范围内的 Notion 页面，用同一入口推进下一步。一次请求沿用同一范围，计划、逐步执行、读回和续办无需分别授权。每次派发前重新观察原清单、同源集合、可见 Notion 链接、完整前态和层级。遇到配对变化、意外同源对象、身份无法对应或范围外子项时停止受影响的步骤。末次观察与 Apple 外部动作之间仍可能有并发变化。

| 配对 | 删除和保留规则 |
|---|---|
| 独立主事项和平级准备项 | 按登记 ID 存意图。先删除并读回未完成准备项，再删除主事项。已完成的平级准备项保留。 |
| 嵌套准备项 | 用原层级记录和当前双方观察确认父子关系。先在 Apple 界面删除未完成准备项，读回父项已无子项后再交接父项。已完成准备项保持原层级，阻断会连带移除它的父项删除。 |
| 一层业务父子任务 | 单个子任务可单独删除，父项和同级任务保留。删除父项须原整树选定，且每个子任务都有自己的回收站证据。各子项独立读回后才交接无子项的父项。业务树上的主事项通过 Apple 界面进行精确删除。 |
| Apple 原生周期事项 | 固定原配对的当前实例，保留通过完成和身份递进证据确认的历史对象。通过 Apple 界面结束这个已回收的系列；看不清范围选项或历史保留条件时停止。当前实例自动递进、出现未登记后继或无法单独保留历史时受阻。拥有独立 Notion 页面和非周期 Apple ID 的实例沿用普通单条路径。 |

收到 `APPLE_MANUAL_DELETE_REQUIRED` 时，按 `execution_request` 操作单个 Apple 事项。界面应能凭原清单、可见 URL、当时的标题、日期与父子关系唯一对应。实际点击删除前重新读取选定 Notion 页面，确认仍在回收站，再核对界面显示的受影响范围与原计划一致。若界面无法唯一对应、选项含义不明确，或提示级联、删除周期历史，则停止。再次读取仍存在时返回 `APPLE_MANUAL_DELETE_PENDING`，沿用已发出的请求；保存结果未知时只读回。

收到 `READBACK_REQUIRED`、界面动作已执行或写入结果未知后，读回原 Apple ID 是否消失，同时核对登记中需保留的同源项和父子边界。如果 Notion 页面已恢复或暂时无法读取，可用原操作 ID 仅结清已派发步骤。这个分支不准备或派发下一条；操作 ID 可在 `sync-status` 的 pending 中查到。

```sh
python3.12 -B <skill目录>/scripts/run.py sync --delete-trashed-reminder --db <原registry.sqlite> --operation-id <原操作ID>
```

当次所有目标核对完后返回 `APPLE_DELETION_VERIFIED`。原配对和回执持续留存；恢复 Notion 页面不会自动重建或重绑旧 Apple 配对。Apple 读取需要已更新的本机 EventKit 适配器和已安装的层级读回快捷指令。原生界面删除、周期历史保留及跨设备结果需要分别实测。

原对象仍在，且桥接已记录操作系统拒绝启动原 EventKit 进程时，可用 `resolve-deletion-no-effect --db <原registry.sqlite> --operation-id <原操作ID> --input -`。传入原选定页面的新读回。该凭证由桥接绑定原操作 ID 和原请求。适配器已启动后的超时或进程退出、旧操作缺少可信凭证，以及 Apple 界面执行结果不明，均保留原回执，只读核验。

桥接在停止之后重新读取原物理目标、应保留事项及相关树。前态和范围完全一致才结清旧回执。仍在回收站时，以原 ID 和原计划创建新 `prepared`，此命令不派发。页面已恢复时仅结清旧回执。下次派发前按原范围重新取证。

### 回收站证据

桥接已接入 Codex `fetch` 响应。只以匹配的外层页面标签的裸 `deleted` 作为该连接器的回收站信号。完整且身份一致的正常响应中没有该属性，可用于恢复或签发前的复查。正文、代码块、嵌套页、任意属性值中的 `deleted`，以及截断、报错或身份缺失的返回，都不能成为删除证据。

Codex `fetch` 省略 `Project` 时直接沿用上述原配对路径，无需新增 Notion 界面观察。若调用方已主动提供旧版 `notion_project_observations`，继续核验其绑定与时效，不用它覆盖连接器明确返回的 Project。旧证据要求如下：两次连接器返回的身份、内容和 `page_last_edited_at` 一致，观察位于两次 fetch 之间、五分钟内有效；界面显示 `Empty` 才能记录空关系，有关联时须取得完整关系页 ID。

仅传入旧版界面证据时，将第二次原始结果放入 `page` 或 `pages`。用 `notion_project_observations` 按省略属性的原页 UUID 分别附上证据。每个对象包含 `origin: notion_ui`、`page_id`、`source_ds`、`property: Project`、`display`（`empty` 或 `related_pages`）、`relation_ids`、`before_fetch`（第一次原始结果）、`before_fetched_at`、`observed_at`、`after_fetched_at` 和实际界面读回的 `evidence`。时间使用带时区的 ISO 8601。脚本校验证据的身份、内容及顺序，当前会话负责从连接器和界面取得实际观察。

## URL 与任务备注

Notion 链接只放原生 URL，备注由非空 Outcome、执行摘要、地址/地图及归档信息组成。摘要优先“执行摘要”，否则取“完成标准”和“备注”；去重、略去已勾选项和代码/配置/图片，最多六行与600字，不截断链接，省略时提示“更多内容见 Notion”。无内容时为空。身份仍为原 registry 的 Notion page ID 与 Apple reminder ID 配对。EventKit `url` 只提供 API 身份锚点；当前系统的可见 URL 由快捷指令读写，两者必须同时与 Notion canonical URL 一致。

快捷指令以当前完整标题与备注相等筛选，要求全局恰好一项，再核对实际清单。空备注合法；标题和备注不充当持久身份。EventKit 原 ID 的前后快照、原生 URL/Tags/Images 独立读回及所有 setter 前的 URL 基线守卫共同防止误覆盖。匹配为空、重复或 URL 冲突均停止。首次创建可能在核心阶段后继续计划原生 URL 初始化，不能提前报告 SYNCED。

新任务的可见 URL、Tags、PNG 默认自动写入：初始媒体全空且还没有完整媒体/共同基线时，先写 URL-only，独立核对后继续 Tags/Images。URL 阶段仅保存原操作证明，不把空标签种为已同步；第二阶段才建立完整基线。主事项和准备项写入均显式使用已安装模板的 direct CLI，EventKit 和媒体读回沿用已有方式；不要额外加 `--url-ui` 或用 cua 填字段。该选项只保留给用户明确选择的、未派发 URL-only 意图，不能用于 unknown 后重发。锁屏执行和手机通知需另行验证。

旧完成清理若已保存备注而保留历史 alarm，不得重发、手改登记或将原操作标记 verified；使用 [受控完成历史恢复](../../../tools/notion-apple-bridge/OPERATIONS.md#已完成历史的受控恢复)，核验后为 SUPERSEDED，再新 fetch、sync。

旧版备注链接不由普通同步解析或自动迁移；已登记 URL 任务仍可正常更新。用户明确要求转换时走[专项字段迁移](../../../tools/notion-apple-bridge/OPERATIONS.md#url-与备注字段迁移)，不重建配对，不把待回写的完成状态当作已处理。日历或提醒事项详情中的 URL 是编辑框；界面字段显示、原生读回和实际打开网页分别验证。

以下为维护接口语义；日常由 sync 选择原阶段，无需手动挑选命令。

若本阶段已验证、后续读取/规划失败，BLOCKED 仍保留 `settled_operation` 与正确的下一步。该操作已结清，不重发或重复 settle；按返回的 next 继续。退出码 0 表示命令完成（可能仍有下一阶段），2 表示阻塞，不能单凭退出码宣称整条任务已同步。

计划派发前的新源或目标变化会被拒绝；有限双向在形成计划之前按允许字段组做三方比较，不自动取消 prepared 再覆盖用户变化。已发送操作禁止重新 apply。unknown 的核验不派发任何写入：只有真实效果符合原意图才可结清；效果不存在或不一致仍保持阻塞。媒体无效果恢复继续使用维护入口 `media-resolve-unchanged`，必须满足 issued_at < stopped_at < 核心及媒体独立读回时间；停止证据含明确执行已结束的记录，超时不等于停止。旧快照不得证明停止后无效果。

媒体派发前的检查或参数准备失败、且派发标志尚未消费时，原计划恢复 prepared，重新读取后可用同一 ID apply；实际派发后的失败仍禁止重放。已 verified 的 settle 可重复读取并检查后续阶段，不重复写入。输出路径在执行前检查，禁止覆盖本次登记库、日志或输入页面。

### 原生 Location 未保存的专项收束

当前原生 Location 写入未通过。普通 plan 不投影该字段，claim/dispatch 拒绝含 Location 的旧意图，原生适配器只提供读回。不要用新的操作编号再次尝试，也不能把地点通知开关或位置 alarm 当作地址字段替代。

仅对此类已有且确已正常结束的 Location-only 操作，使用以下收束入口；它只读远端并更新本地原意图，不派发 Apple 或 Notion 写入：

```sh
python3.12 <skill目录>/scripts/run.py resolve-location-no-effect --db <registry.sqlite> --operation-id <原id> --input <fresh-recovery.json> --output <result.json>
```

输入保留完整新 fetch 的 `page`，另有 `execution_stopped:true` 和明确的 `stop_evidence`。超时或错误本身不足以证明执行结束。原意图必须只修改原空白 Location；原正常返回回执、新读的同一源与目标、原生图片和标签均须证明无其他变化，读回时间须晚于调用。任一证据不符则保留阻塞；符合时同事务保存原回执及证据、cancelled/no_effect、能力停用配置和审计，不修改配对、业务记录或原提醒。返回 NO_EFFECT 后仍不能报告 Location 已同步。

## 当次新任务

```sh
python3.12 <skill目录>/scripts/run.py enroll --db <registry.sqlite> --input <new-task.json>
```

输入为 `{"page": <完整读回>, "new_task": true}`。先通过正式 Notion 入口创建并验证，再登记；true 是调用者对当次范围的声明，不是扫描历史任务的入口。沿用现有 profile 的 source_ds、project_id、account_id/list_id 绑定，只追加当次身份和精确 Notion URL，已存在的配对不重建。

新任务登记、附件缓存与普通同步使用相同的操作范围判断。另一条任务已发出、待核验的普通 Apple 更新可留待原任务结案，本次录入继续。同一登记库已有待核验的精确 URL 白名单追加时，其他任务可保留本地身份登记。需要追加 URL 时先核验原白名单操作，再用已登记的页面继续。已获许可的任务可继续普通同步。

新项目尚无 profile 或目的清单尚未列入许可时，普通入口停止。一次性建立项目清单/配置仍使用 [操作说明](../../../tools/notion-apple-bridge/OPERATIONS.md) 中既有范围约束；不用旧正式库改绑，不凭同名清单认领任务。无项目任务使用已明确的无项目 profile。配置是运行材料，不能把个人账户/任务 ID 硬编码进 Skill。

## 图片输入

```sh
python3.12 <skill目录>/scripts/run.py cache-assets --db <registry.sqlite> --input <assets.json>
```

```json
{
  "page": "此处使用完整页面对象",
  "assets": [{"source_key": "来源引用的SHA256", "path": "/absolute/original.png"}]
}
```

source_key 是任务资料中实际图片引用（Markdown URL 或 Notion image 的 source 属性）的 SHA256；使用已有提取器 `bridge.py extract` 输出的 `_task_details.image_refs`，不要由显示标题猜来源。新录入图片保留上传原图以便绑定；只有不透明 Notion 图片引用且无法取得原图时，明确阻塞，不能编造附件。

输入支持 PNG/JPEG、每张不超过 20 MiB，PNG、JPEG、多图的设备显示须分别验证。缓存在既有登记库旁，按 SHA512 标识内容。缓存登记只接受该页面的来源引用；同一引用的不同内容不静默覆盖。Notion 图片原件始终保留。

## 提醒安排与候选工具

提醒时机由 [Skill 的提醒判断](../SKILL.md#提醒判断) 决定。将选定的单次规则写入原 Notion 任务正文后完整读回，再按普通 sync 入口同步。例如前一天晚间提醒的格式如下；具体选择由上下文决定：

```text
## 提醒安排
类型：自定义
时区：system
提醒1：提前 1 天 20:00
```

`system` 在每次同步时解析为 Mac 当前时区，不能在录入时替换为当时的城市名。用户指定的时区使用 IANA 名称，例如 `Asia/Shanghai`。`propose` 的输入也可在 `source` 同级指定 `timezone`。按天规则按该时区的日历计算，分钟规则按实际间隔计算。遇到夏令时导致的本地时刻歧义，先确认带 UTC 偏移的准确时刻，参见[时区设置](../../../docs/macos.md#时区设置)。

现有解析器支持“提前 N 天 HH:MM”（当天用 0 天）、“提前 N 分钟”、“按截止时间”和“指定时间 带时区的ISO时间”。分钟规则和“按截止时间”要求准确、带时区的 Due；相对天数规则允许只有日期。Due 与提醒分别保存，后续改期按已保存的相对规则重算，不重新猜测用户偏好。未写提醒安排的旧任务仍使用引擎的原始兜底：全天 09:00、带时间按 Due；这不是新录入的语义判断规则。

以下 `propose` 是保留的候选辅助工具，不是日常录入的必经步骤或自动分类依据：

```sh
python3.12 <skill目录>/scripts/run.py propose --input <task-facts.json>
```

`task-facts.json` 为 `{"source":{"Task name":"参加考试","date:Due:start":"2027-05-01","date:Due:is_datetime":0},"task_type":"考试"}`。返回 CANDIDATE，不需要登记库，不写任何外部系统。它仅有有限的普通/考试/面试候选，不能据此判断其他事项是否需要提前提醒，不为补齐类别继续增加硬编码。旧双 alarm 能力未通过送达，返回建议不可直接视作已启用规则。两条规则只有在[独立提醒角色](native-features.md#多次提醒角色)模式启用后才能执行；第一条固定准备，第二条固定主通知。

## 任务资料

任务资料使用以下现有格式；不重复添加已有区域：

```markdown
## 任务资料
地址：用户提供的地址
![材料](https://example.org/material.png)
```

正式库标签使用现有 Tags 属性；只有无 Tags 字段的隔离库可在该区域使用 `标签：["考试","材料"]`。两处不一致、含空白或 # 的标签会阻塞，不自动改名。Priority 复用 High/Medium/Low，不新增选项。
