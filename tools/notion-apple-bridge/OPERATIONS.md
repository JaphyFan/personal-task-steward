# 维护与恢复

首次配置见[在 Mac 上接入](../../docs/macos.md)。普通操作使用[日常流程](../../skills/notion-apple-reminders/references/workflow.md)。下列维护操作需要与具体对象和影响相符的授权。遇到未决状态保留原库、配对、回执和原操作 ID。

## 单条新任务登记

首条任务由初始化配置绑定。其他获准的新任务运行 `run.py enroll`，输入 `new_task:true` 和完整的 `page`。脚本在已绑定数据源、Project 和活动状态内登记本条身份，并向既有 `managed_sources` 追加精确 URL。已有账号和清单许可必须匹配。写入未知时核对原登记，不直接修改 SQLite 或删除锁文件。`verify-allowlist` 用于对照原操作核实白名单变更。

用户明确指定首次接入的已完成记录，可对单条完整读回使用 `run.py enroll --db <既有登记库> --input -`，输入 `{"page": <完整读回>, "import_done": true}`。只接受 Done 且无原生功能策略的记录，沿用原清单及精确 URL 许可。随后每阶段新 fetch 并运行 `sync`。Apple 先创建无通知事项并读回配对，再核对仍为平级后标记完成。Notion 保留原记录与状态。未登记历史、归档记录和整库补迁仍不进入此路径。层级继续走整树流程。

对用户明确指定日期、已配对且 Apple 日期为空的单条普通已完成事项，可用 `run.py history-day-plan --db <既有登记库> --input -`，输入 `{"page": <完整读回>, "day": "YYYY-MM-DD"}`。填入今天或更早的全天日期后按普通 `sync` 写入和读回。原 Notion 记录、Apple ID 和已完成时间保持，不设置通知。原生已有其他日期、提醒或层级时停止。

普通单条操作按原登记、精确 Notion 链接和 Apple 配对判断范围。确认为其他任务的单条操作可与当前任务的登记、白名单追加、附件缓存和普通同步并行。同源操作仍走原意图。同一登记库有未核验的白名单追加时，保留其他任务已完成的本地登记，白名单追加等原操作核验后继续。整树、历史、周期、原生专项和范围无法确认的操作沿用各自的保护条件。

## 日期与状态

未另设提醒规则时，全天任务默认当天 09:00 提醒，带时间的任务按 Due 提醒，过去的通知不补发。日期、规则和时区都不变时，标题更新不重写日期或提醒。使用 `system` 时，重新同步会按 [Mac 当前时区](../../docs/macos.md#时区设置)计算尚未到点的普通提醒，固定时区仍按原设置计算。业务 Archived 保留副本，备注标记“已归档，请勿执行”，取消原生日期及提醒、保持 `completed=false`，保留源 Due。Notion 再激活复用原 ID。

普通完成只接受已登记一次性事项由未完成变为完成，且独立确认无业务父子关系或周期；已完整验证的主项→准备项辅助边可从业务判断中排除，但保存前后仍核验原始物理关系。关联日期/状态/结构并发冲突会停止。入站计划及派发保持完整源和原目标前态校验，只写 `Status=Done`，保留 Completed At、验收结果、正文和其他业务字段。普通已完成主项保留原日期、完成时间、历史 alarm 与正文未变时的备注；独立准备项已完成或仅有过去通知时也保留历史，仅取消仍未完成准备项的未来通知。业务父项完成仅由 Notion 发起、整树闭合核验；周期完成写执行履历，不把系列 Done。完成不等于验收通过。

稳定 workflow 的有限双向允许标题/单点日期/Priority/Tags 回写；删除、项目清单移动、父子关系、重复规则及重开不回写。两端同时修改同一关联字段组时停止，未知结果不重发。普通同步保留原配对，按登记身份处理。原生 ID 变更只有 series-next 等专用身份凭证入口可以登记，不宣称总能恢复原字符串 ID。

## 删除范围

用户明确要求清理已回收页面的副本时，按[按需同步删除](../../skills/notion-apple-reminders/references/workflow.md#按需同步删除)核实原配对、层级和影响。保留已完成的准备项与历史，普通同步不得删除或重新接管已移除的配对。Notion 暂不可用时只核对已派发步骤。

## URL 与备注字段迁移

当前字段契约：Notion canonical 页面链接放 Apple 原生 URL，备注只保留 Outcome、正文执行摘要、地址/地图及归档等任务内容，无内容则为空。普通同步只接受 URL 身份，不解析旧备注链接。唯一身份仍是原 SQLite `pairs` 中的 Notion page ID 与 Apple reminder ID，并受原账户、清单及精确源白名单约束。

EventKit URL 与界面可见 URL 分别核对。快捷指令先按标题和备注筛选，有日期时再核对 Due。执行前需唯一匹配，核对实际清单和旧 URL。出现歧义时停止。

用户明确要求更新既有记录时，用 `url_migration.py`，不手改配对，不直接清理备注。每个阶段都提供新取得的完整 Notion `page`；先独立核对原 ID、业务基线、当前核心字段和媒体。三组阶段顺序执行：

1. `plan` → `apply` → `settle`：以原 target ID 定位，暂留旧备注，只增加 API URL。旧备注解析仅存在于此专项入口。
2. `visible-plan` → `visible-apply` → `visible-settle`：持久记录同一 operations 表中的 native_media 意图，只补可见 URL，独立核对 Tags/Images 和核心字段。
3. 确认可见 URL 后，`notes-plan` → `notes-apply` → `notes-settle`：只改 body，独立读回两种 URL 和全部保护字段，返回 FIELDS_MIGRATED。

```sh
python3.12 tools/notion-apple-bridge/url_migration.py plan --db <existing.sqlite> --input <fresh-page.json>
python3.12 tools/notion-apple-bridge/url_migration.py apply --db <existing.sqlite> --input <refetched-page.json> --operation-id <id>
python3.12 tools/notion-apple-bridge/url_migration.py settle --db <existing.sqlite> --input <post-write-page.json> --operation-id <id>
```

其余两组用相同参数更换阶段名，先结清当前阶段。未知结果不重发。快捷指令从 `shortcuts.json` 读取确切 ID，重新导入后要复核身份。

字段迁移不推进 `pairs.source`。若 Apple 已由未完成变为完成，只保留这个待回写变化；`pairs.target` 的完成基线与原 completion_date 不被迁移吞掉，本次不顺带写 Notion Done。其他业务或目标漂移停止。缺失目标/已删除清单不补建。

## 已完成历史的受控恢复

普通已完成主项保留历史提醒。仅旧 `target_update` 已正常返回、保存了可选备注而未清除原 alarm 的已知部分效果，可使用：

```sh
python3.12 skills/notion-apple-reminders/scripts/run.py resolve-completed-history --db <existing.sqlite> --operation-id <original-id> --input <fresh-recovery.json>
```

输入为完整新 fetch 的 `page` 和 `stop:{execution_stopped:true,stopped_at:<实际确认停止时间>,stop_evidence:<真实调用已返回证据>}`。原请求 bytes/SHA256、精确身份、前态及已发字段必须完整绑定；字段仅限 `remind_me_date:null` 加可选 body。必须有原完成回写的 verified 记录及 Notion/Apple 完成共同基线。原始正常返回、停止后独立 core/media 读回必须证明只发生已发备注变化，alarm、日期、完成时间、媒体与零业务层级未漂移；周期、角色或特殊 native 策略不接受此恢复。

成功返回 `SUPERSEDED`，原清理操作状态为 `superseded`，保留原 source/desired/target_before/dispatched 与原回执，追加实际部分效果和新读回证据。该状态不表示原清理成功或完全无效果，不派发远端写入，且不推进 `sync_common`。随后重新 fetch 原页并运行日常 `sync`，到 `SYNCED` 才报告本次任务同步完成。未知返回、源/目标/媒体漂移或缺少实际停止证据继续阻断，不直接编辑登记库、不重发。

## 更换目标与停止运行

目标身份变化后停止相关写入。换清单前保留原配置、配对、完整目标和未决回执。只有适用的受控迁移能完整核对原身份和目标时才继续。`accept-relocation` 用于核验既有单一来源的变更，不能当作跨项目重建配对。暂停同步时停止后续调用，保留登记库和原任务。不要清空登记库重试。
