"""One daily entry over the existing intent ledger, without a second state machine."""
from contextlib import closing
import json
import sqlite3

from bridge import Blocked, TRASH_DELETION
import reconciliation
import trash_deletion


def present(result):
    """Keep technical evidence intact, with a small stable user-facing summary."""
    states = {
        'PLANNED': ('in_progress', '正在同步', '已准备下一步，将继续处理这条任务。'),
        'READBACK_REQUIRED': ('in_progress', '正在核验', '本次调用已结束，正在核对实际保存结果。'),
        'APPLE_DELETION_VERIFIED': ('removed', '已核验 Apple 事项移除', '已独立确认原配对事项不在 Apple 提醒事项中。'),
        'APPLE_DELETION_STEP_VERIFIED': ('in_progress', '已核对本步移除', '原操作已读回，后续步骤需要当前 Notion 回收站证据。'),
        'APPLE_MANUAL_DELETE_REQUIRED': ('needs_attention', '需要在提醒事项中删除', '请按原登记的事项身份和当前层级完成这一步，然后读回。'),
        'APPLE_MANUAL_DELETE_PENDING': ('needs_attention', '等待界面删除和读回', '同一操作仍在等待结果，不重复发出。'),
        'APPLE_DELETION_NO_EFFECT': ('in_progress', '已核验原删除未生效', '如已准备续办，先重新读取 Notion 再执行。'),
        'NOTION_WRITE_REQUIRED': ('in_progress', '正在回写', '正在将允许修改的字段回写 Notion。'),
        'SYNCED': ('synced', '本次同步完成', '任务内容和原生字段已核对；手机通知送达需单独验证。'),
        'SKIPPED': ('skipped', '未创建副本', '这条已完成或归档的历史任务未接入提醒事项。'),
        'NOT_SAVED': ('needs_attention', '本次未保存', '已确认本次没有写入；先处理拒绝原因，再重新读取并同步。'),
        'BLOCKED': ('needs_attention', '需要处理', '同步未完成，已保留成功部分和原操作记录。'),
        'NATIVE_OBSERVATION_REQUIRED': ('needs_attention', '需要核对原生设置', '请核对当前提醒事项设置后继续。'),
        'APPLE_UI_REQUIRED': ('needs_attention', '需要界面操作', '当前功能需要在提醒事项界面完成。'),
        'TREE_RECONCILIATION_REQUIRED': ('needs_attention', '需要同步任务层级', '请按 Notion 的完整父子关系同步这一组任务。'),
    }
    status, label, message = states.get(result['state'],
        ('needs_attention', '需要继续处理', '当前阶段尚未完成，请按返回结果继续。'))
    return {**result, 'display': {'status': status, 'label': label, 'message': message}}


def sync(workflow, page, schema=None, native_observation=None, *,
         no_notion_writeback=False, require_creation_receipt=False, completion_resolution=None,
         no_ui_handoff=False, delete_trashed_reminder=False, deletion_pages=None, deletion_operation_id=None,
         notion_project_observations=None, sync_deletions=False):
    """Choose exactly one phase using a genuinely new connector fetch per call.

    A file timestamp cannot establish freshness. The invoking Skill fetches
    Notion again before each call, and executes an emitted connector request once.
    """
    trash_route = sync_deletions and trash_deletion.has_trash_marker(page)
    if delete_trashed_reminder or trash_route:
        if completion_resolution is not None:
            raise Blocked('Apple deletion cannot be combined with historical field disposition')
        return present(trash_deletion.sync(workflow, page, pages=deletion_pages,
                                           operation_id=deletion_operation_id, no_ui_handoff=no_ui_handoff,
                                           project_observations=notion_project_observations))
    if deletion_pages is not None or deletion_operation_id is not None or notion_project_observations is not None:
        raise Blocked('Apple deletion scope requires the explicit deletion entry')
    _, source_id = workflow._source(page)
    if sync_deletions:
        for operation in workflow.b.status()['pending']:
            if operation['source_id'] == source_id and operation['kind'] == TRASH_DELETION:
                if not operation['dispatched']:
                    raise Blocked('Notion must confirm the page is in the trash before Apple deletion')
                return present(trash_deletion.sync(workflow, None, operation_id=operation['id']))
    if trash_deletion.verified(workflow.b, source_id):
        raise Blocked('original Apple pairing was deleted; ordinary sync cannot recreate or reuse it')
    pending = (workflow.b.status()['pending'] if completion_resolution is not None
               else workflow.b.blocking_pending(source_id))
    if len(pending) > 1 or any(op['source_id'] != source_id for op in pending):
        raise Blocked('another task or multiple pending intents require resolution first')
    options = {'schema': schema, 'native_observation': native_observation}
    if no_notion_writeback:
        options['no_notion_writeback'] = True
    settle_options = ({**options, 'require_creation_receipt': True}
                      if require_creation_receipt else options)
    if completion_resolution is not None:
        options = {**options, 'completion_resolution': completion_resolution}
    if pending:
        op = workflow._pending(source_id, pending[0]['id'], task_local=completion_resolution is None)
        if (completion_resolution is not None
                and op['desired'].get('historical_clear') != completion_resolution):
            raise Blocked('finish the original pending intent before historical disposition')
        if op['state'] == 'prepared':
            if no_ui_handoff and op['kind'] in {'native_feature', 'reminder_role_structure'}:
                raise Blocked('pending Apple UI operation requires the original native workflow')
            result = workflow.apply(page, op['id'], **options)
        else:
            result = workflow.settle(page, op['id'], **settle_options)
    else:
        op = reconciliation.unacknowledged_core(workflow.b, source_id)
        if op and completion_resolution is not None:
            raise Blocked('finish the original pending intent before historical disposition')
        result = (workflow.settle(page, op['id'], **settle_options) if op else
                  workflow.plan(page, **options))
    return present(result)


def local_status(path):
    """Read only the original ledger. No remote read, new table or sync claim."""
    from workflow import existing_registry
    path = existing_registry(path)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        config = json.loads(db.execute('SELECT value FROM config').fetchone()[0])
        pending = [dict(row) for row in db.execute(
            "SELECT id,source_id,kind,state FROM operations "
            "WHERE state IN ('prepared','sent','unknown') ORDER BY rowid")]
        pairs = [{'source_id': row['source_id'], 'target_id': row['target_id'],
                  'title': json.loads(row['source']).get(config['title_property'], '')}
                 for row in db.execute('SELECT source_id,target_id,source FROM pairs')]
    return {'state': 'PENDING' if pending else 'LOCAL_IDLE',
            'remote_refreshed': False, 'pending': pending, 'tasks': pairs,
            'display': {'status': 'needs_attention' if pending else 'not_refreshed',
                        'label': '有待处理操作' if pending else '本地暂无待处理操作',
                        'message': '仅显示已有登记，本次未读取 Notion 或 Apple；再次同步后才能确认当前状态。'}}
