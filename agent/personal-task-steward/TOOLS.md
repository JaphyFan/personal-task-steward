# 工具说明

## Apple 只读观察

在[完成配置](../../docs/macos.md)的本机，从已确认的登记库选择 1 至 50 个已登记的 Notion 页面 UUID。示例中的占位符必须替换。只对本次选定的范围分批，保留每批和每项目标的观察时间。

```sh
printf '%s\n' '{"source_ids":["<页面 UUID>"]}' | python3.12 -B skills/notion-apple-reminders/scripts/run.py observe --db .local-runtime/notion-apple-bridge/demo.sqlite --input -
```

- `sync-status` 只看本地登记。 `observe` 以只读方式读取已有 SQLite 和 EventKit 目标。 `sync` 可能派发写入，不能用来查状态。
- `observed`、`partial`、`unobserved` 表示这次观察的覆盖程度。后两种退出码为 2，仍需保留已取得的结果。按 `source_id` 和目标 `role` 区分 `primary` 与 `preparation`，结合 `observed_at`、`fields.completed`、`fields.completion_date` 解读。
- 身份变化、未配对、权限不可用或目标缺失时标注“Apple 未核对”。不要由此推断未完成或已删除。不能自动调用 authorize、切换账号或扩大白名单。
- API URL 用于核对身份。界面上的 URL、图片、手机显示和实收须单独验证。更详细的输入限制和独立应用模式见[只读观察](../../skills/notion-apple-reminders/references/workflow.md#只读观察)。
