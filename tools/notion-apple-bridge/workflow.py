"""Single-task workflow. Notion connector I/O stays with the invoking Skill.

No second registry and no automatic retry: plan -> apply -> settle. Each phase
receives a freshly fetched full Notion page and reads Apple itself. A successful
settle plans the next phase, including native tags/images and completion cleanup.
"""
import argparse
from contextlib import closing
from datetime import date, datetime, time, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid
from bridge_timezone import local_time, zone_for

import bridge
from bridge import Blocked, Bridge, encoded, sid, source_link, task_source
import media
import shortcuts_io
import reconciliation
import native_features
import reminder_roles
import role_structure
from reminder_plan import propose
from json_output import reserve_output, save_output


SUPPORTED_OPERATIONS = bridge.TASK_OPERATIONS | {'native_feature', role_structure.KIND} | reminder_roles.KINDS
PLUGIN_CONTRACT = {'version': 1, 'capabilities': [
    'atomic_claim', 'no_notion_writeback', 'completion_resolution', 'inline_contract_check']}
WORKFLOW_ERRORS = (ValueError, KeyError, TypeError, RuntimeError, OSError,
                   sqlite3.Error, subprocess.SubprocessError)


def existing_registry(path):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise Blocked('registry does not exist; routine sync never initializes or replaces it')
    # URI read-only mode prevents a typo or a non-database file becoming a registry.
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        row = db.execute('SELECT value FROM config WHERE id=1').fetchone()
        if not row:
            raise Blocked('registry is not initialized')
        config = json.loads(row[0])
        if not isinstance(config, dict) or config.get('provider') != 'eventkit' or not config.get('managed_only'):
            raise Blocked('workflow requires an existing EventKit managed-only profile')
    return path


def inspect_registry(path):
    path = existing_registry(path)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        config = json.loads(db.execute('SELECT value FROM config WHERE id=1').fetchone()[0])
        pending = [dict(row) for row in db.execute(
            "SELECT id,source_id,kind,state,dispatched FROM operations "
            "WHERE state IN ('prepared','sent','unknown') ORDER BY rowid")]
        return {'state': 'PENDING' if pending else 'READY', 'config': config,
                'pairs': db.execute('SELECT count(*) FROM pairs').fetchone()[0],
                'pending': pending}


class Workflow:
    def __init__(self, coordinator, shortcut_id=None, native_read=None, media_read=None):
        self.b = coordinator
        self.shortcut_id = shortcut_id
        self.native_read = native_read or bridge.native
        self.media_read = media_read or shortcuts_io.read

    def _shortcut(self):
        if self.shortcut_id is None:
            self.shortcut_id = shortcuts_io.installed_id()
        self.shortcut_id = str(uuid.UUID(self.shortcut_id)).upper()
        return self.shortcut_id

    def _source(self, page, enrolled=True):
        if not isinstance(page, dict):
            raise Blocked('page must be the complete Notion connector object')
        c = self.b.config()
        if c.get('provider') != 'eventkit' or not c.get('managed_only'):
            raise Blocked('single-task workflow requires a managed-only EventKit profile')
        row = task_source(page, c)
        source_id = sid(row['url'])
        if enrolled and source_id not in c['source_ids']:
            raise Blocked('source not enrolled; enroll only the explicitly requested new task')
        if bridge.source_project_id(row) != c.get('project_id'):
            raise Blocked('project changed or destination profile differs; resolve routing before sync')
        return row, source_id

    def raw_snapshot(self, source_id):
        import series
        request = self.b.snapshot_request([source_id])
        snapshot = series.live_snapshot(self.b, source_id, self.native_read(request))
        core_observed_at = datetime.now(timezone.utc).isoformat()
        tasks = self.b.targets(snapshot)
        if any(sid(source_link(t['url'])) != source_id for t in tasks.values()):
            raise Blocked('single-task snapshot returned unrelated or URL-drifted targets')
        pair = self.b.db.execute('SELECT target_id FROM pairs WHERE source_id=?', (source_id,)).fetchone()
        known = {r['target_id'] for r in reminder_roles.records(self.b, source_id)}
        if pair:
            known.add(pair['target_id'])
            for pending in self.b.status()['pending']:
                if pending['source_id'] == source_id and pending['kind'] == 'reminder_role_core':
                    op = self.b.operation(pending['id'])
                    if op['target_before']['role'] is None:
                        created_id = (json.loads(op['receipt'] or '{}').get('result') or {}).get('id')
                        if created_id: known.add(created_id)
        if pair and set(tasks) - known or not pair and len(tasks) > 1:
            raise Blocked('single-task snapshot returned unrelated or duplicate targets')
        observations = {}
        for target_id, task in tasks.items():
            observations[target_id] = self.media_read(self._shortcut(), target_id, task)
            media.observation(observations[target_id], target_id)
        if tasks:
            again = series.live_snapshot(self.b, source_id, self.native_read(request))
            core_observed_at = datetime.now(timezone.utc).isoformat()
            if self.b.targets(again) != tasks:
                raise Blocked('target changed during native media readback; take a fresh snapshot')
        return {**snapshot, 'media': observations, 'core_observed_at': core_observed_at}

    def snapshot(self, source_id):
        import series
        snapshot = reminder_roles.split(self.b, source_id, self.raw_snapshot(source_id))
        snapshot = series.live_snapshot(self.b, source_id, snapshot)
        if len(snapshot['tasks']) > 1:
            raise Blocked('single-task snapshot returned unrelated or duplicate targets')
        return snapshot

    def _preflight(self, row, snapshot):
        wanted = media.desired(self.b, row)
        self._shortcut()
        media.check_registered(self.b, snapshot)
        for task in snapshot['tasks']:
            old = self.b.db.execute('SELECT 1 FROM media_pairs WHERE target_id=?', (task['id'],)).fetchone()
            actual = media.read_media(snapshot, task['id'])
            if actual['url'] not in ('', wanted['url']):
                raise Blocked('existing visible URL conflicts; preserve personal link')
            if not old and {k:v for k,v in actual.items() if k!='url'} != {'tags': [], 'images': []} and actual != wanted:
                raise Blocked('unregistered Apple tags/images differ; preserve them before any core write')

    def _pending(self, source_id, operation_id=None, *, task_local=False):
        if operation_id is None:
            pending = self.b.blocking_pending(source_id) if task_local else self.b.status()['pending']
            if pending:
                raise Blocked('pending intent exists; apply prepared intent or settle issued intent, never re-plan')
            return None
        op = self.b.operation(operation_id)
        if op['source_id'] != source_id or op['kind'] not in SUPPORTED_OPERATIONS:
            raise Blocked('operation does not belong to this task or requires the recovery entry point')
        ordinary = (op['kind'] in bridge.TASK_OPERATIONS
                    and not (op['desired'].get('historical_clear') or op['desired'].get('historical_day')))
        pending = self.b.blocking_pending(source_id) if task_local and ordinary else self.b.status()['pending']
        if any(item['id'] != operation_id for item in pending):
            raise Blocked('another pending intent must be resolved first')
        return op

    def _next(self, state, source_id, operation=None, **extra):
        result = {'state': state, 'source_id': source_id, **extra}
        if operation:
            result['operation'] = {k: operation[k] for k in ('id', 'kind', 'state', 'desired')}
            result['next'] = {'action': 'fetch_notion_page', 'page_id': source_id,
                              'then': 'apply' if state == 'PLANNED' else 'settle',
                              'operation_id': operation['id']}
        return result

    def plan(self, page, schema=None, native_observation=None, *,
             no_notion_writeback=False, completion_resolution=None):
        row, source_id = self._source(page)
        from trash_deletion import verified as verified_deletion
        if verified_deletion(self.b, source_id):
            raise Blocked('original Apple pairing was deleted; ordinary planning cannot recreate or reuse it')
        self._pending(source_id, task_local=completion_resolution is None)
        missing_ack=reconciliation.unacknowledged_core(self.b,source_id)
        if missing_ack:
            return self._next('BLOCKED',source_id,missing_ack,
                reason='verified core acknowledgement is incomplete; reconcile the original effect before inbound planning',
                retry_write=False)
        media.desired(self.b, row)
        raw = self.raw_snapshot(source_id)
        if completion_resolution is not None:
            if not isinstance(completion_resolution, dict):
                raise Blocked('completed history decision must be a JSON object')
            import completion_history
            return completion_history.plan(self, row, source_id, raw, completion_resolution)
        structure = role_structure.plan(self, row, raw, detach_only=True)
        if structure:
            return self._next('PLANNED', source_id, structure)
        # Validate all desired fields before even a core create/update is planned.
        times = reminder_roles.schedule(row, self.b.config())
        if (times and times['preparation']['alarm'] and times['primary']['at'] is None
                and not reminder_roles.records(self.b, source_id)):
            raise Blocked('preparation creation requires a resolvable primary reminder; provide Due or an independent primary time')
        snapshot = reminder_roles.split(self.b, source_id, raw)
        c=self.b.config()
        for task in snapshot['tasks']:
            info=snapshot['media'][task['id']]
            if c.get('parent_property'):
                parent=['https://app.notion.com/p/'+row['_parent_task'].replace('-','')] if row.get('_parent_task') else []
                children=sorted('https://app.notion.com/p/'+v.replace('-','') for v in row.get('_child_tasks',[]))
                if info.get('parent_urls')!=parent or sorted(info.get('child_urls') or [])!=children or info.get('parent_count')!=len(parent) or info.get('child_count')!=len(children):
                    # A newly paired tree node needs its visible URL before the
                    # identity-bound tree UI can observe it. This narrow pristine
                    # initialization never acknowledges or changes hierarchy.
                    pair=self.b.db.execute('SELECT * FROM pairs WHERE source_id=?',(source_id,)).fetchone()
                    import_done = self.b.done_enrollment(source_id)==row
                    pristine=(pair and pair['target_id']==task['id']
                        and json.loads(pair['source'])==row and json.loads(pair['target'])==task
                        and (row['Status'] in c['active_statuses'] or import_done)
                        and info.get('parent_count')==0 and info.get('parent_urls')==[]
                        and info.get('child_count')==0 and info.get('child_urls')==[]
                        and media.read_media(snapshot,task['id'])=={'url':'','tags':[],'images':[]}
                        and not self.b.db.execute('SELECT 1 FROM media_pairs WHERE source_id=?',(source_id,)).fetchone()
                        and not self.b.db.execute('SELECT 1 FROM sync_common WHERE source_id=?',(source_id,)).fetchone())
                    if pristine:
                        if import_done and not task['completed']:
                            # Finish the freshly paired flat item before any
                            # hierarchy write can cause a completion cascade.
                            self._preflight(row, snapshot)
                            completion=self.b.plan([row],snapshot,True)
                            if completion['operations']:
                                return self._next('PLANNED',source_id,self.b.operation(completion['operations'][0]['id']))
                        initialization=media.plan(self.b,{'page':page,'snapshot':snapshot})
                        if initialization['operations']:
                            return self._next('PLANNED',source_id,self.b.operation(initialization['operations'][0]['id']))
                    return self._next('TREE_RECONCILIATION_REQUIRED',source_id,reason='Notion-owned hierarchy differs; use full tree-plan, never reverse-write Apple structure')
            elif info.get('parent_count',0) or info.get('child_count',0):
                raise Blocked('native hierarchy exists but Notion hierarchy Schema is not configured')
            pair=self.b.db.execute('SELECT target FROM pairs WHERE source_id=?',(source_id,)).fetchone()
            if row['Status'] in c['active_statuses'] and pair and not json.loads(pair[0])['completed'] and task['completed']:
                reconciliation.ordinary(row,task,info)
        if row['Status'] in (self.b.config()['done_status'],self.b.config()['archived_status']):
            feature=native_features.plan(self,row,snapshot,native_observation)
            if feature:
                if feature.get('state')=='NATIVE_OBSERVATION_REQUIRED': return feature
                return self._next('PLANNED',source_id,feature)
        incoming = reconciliation.plan(self, row, snapshot, schema, no_notion_writeback=no_notion_writeback)
        if incoming:
            return self._next('PLANNED', source_id, incoming)
        self._preflight(row, snapshot)
        for task in snapshot['tasks']:
            if row['Status']==self.b.config()['done_status'] and not task['completed']:
                info=snapshot['media'][task['id']]
                if info.get('parent_count')!=0 or info.get('child_count')!=0:
                    raise Blocked('Notion completion of a hierarchical item requires an explicit complete-tree cascade operation')
        plan = self.b.plan([row], snapshot, True, no_notion_writeback=no_notion_writeback)
        if plan['operations']:
            return self._next('PLANNED', source_id, self.b.operation(plan['operations'][0]['id']))
        pair = self.b.db.execute('SELECT target_id FROM pairs WHERE source_id=?', (source_id,)).fetchone()
        if not pair:
            return self._next('SKIPPED', source_id, reason='unpaired completed/archived task; no historical import')
        plan = media.plan(self.b, {'page': page, 'snapshot': snapshot})
        if plan['operations']:
            return self._next('PLANNED', source_id, self.b.operation(plan['operations'][0]['id']))
        feature=native_features.plan(self,row,snapshot,native_observation)
        if feature:
            if feature.get('state')=='NATIVE_OBSERVATION_REQUIRED': return feature
            return self._next('PLANNED',source_id,feature)
        role = reminder_roles.plan(self, row, snapshot)
        if role:
            return self._next('PLANNED', source_id, role)
        structure = role_structure.plan(self, row, self.raw_snapshot(source_id))
        if structure:
            return self._next('PLANNED', source_id, structure)
        target = snapshot['tasks'][0]
        visible = snapshot['media'][pair['target_id']]
        reconciliation.remember(self.b, row, target, visible)
        return self._next('SYNCED', source_id, target_id=pair['target_id'],
                          core='verified', native_media='verified', repeat_operations=0,
                          verified_target={key: target.get(key) for key in
                              ('list_name','due_date','allday_due_date','due_components','alarms','completed')}
                              | {'visible_url': visible['url']},
                          phone_delivery='not_observed_by_this_workflow')

    def apply(self, page, operation_id, schema=None, native_observation=None, url_ui=False, *,
              no_notion_writeback=False, completion_resolution=None):
        row, source_id = self._source(page)
        op = self._pending(source_id, operation_id, task_local=True)
        if op['state'] != 'prepared':
            raise Blocked('operation already claimed; settle only, never dispatch again')
        if op['desired'].get('historical_clear') != completion_resolution:
            raise Blocked('the same historical disposition authorization is required')
        if op['kind'] == 'notion_complete' or (op['kind'] == 'notion_update' and op['desired']['properties']):
            bridge.require_writeback(self.b.config(), no_notion_writeback)
        if url_ui:
            if op['kind'] not in ('native_media','reminder_role_media'):
                raise Blocked('URL-only UI handoff requires a prepared native URL operation')
            if op['kind']=='native_media' and {k for k,v in op['desired'].items() if v!=op['target_before']['_media'][k]}!={'url'}:
                raise Blocked('URL-only UI handoff cannot omit Tags or Images changes')
        if op['kind'] == role_structure.KIND:
            packet=role_structure.apply(self,op,row)
            return self._next('APPLE_UI_REQUIRED',source_id,self.b.operation(operation_id),execution_request=packet)
        if op['kind'] in reminder_roles.KINDS:
            packet=reminder_roles.apply(self, op, row, url_ui=url_ui)
            if packet and packet.get('state')=='cancelled' and packet.get('outcome')=='not_saved':
                return self._next('NOT_SAVED',source_id,reason=packet.get('error'),retry_write=False,
                                  settled_operation={'id':operation_id,'state':'cancelled','outcome':'not_saved'})
            if url_ui:
                return self._next('APPLE_UI_REQUIRED',source_id,self.b.operation(operation_id),execution_request=packet)
            return self._next('READBACK_REQUIRED', source_id, self.b.operation(operation_id))
        snapshot = self.snapshot(source_id)
        if op['kind']=='native_feature':
            with self.b.transaction():
                return native_features.apply(self.b,op,row,snapshot,native_observation)
        if op['kind']=='notion_update':
            with self.b.transaction():
                request=reconciliation.claim(self.b,op,row,snapshot,schema)
            if not request['properties']:
                return self._next('READBACK_REQUIRED',source_id,self.b.operation(operation_id))
            return self._next('NOTION_WRITE_REQUIRED',source_id,self.b.operation(operation_id),
                              connector_request=request,instruction='update only these properties once; refetch and settle; never replay')
        self._preflight(row, snapshot)
        request = self.b.claim(operation_id, row, snapshot, completion_resolution=completion_resolution)
        if url_ui:
            with self.b.transaction():packet=media.dispatch(self.b,self.b.operation(operation_id),url_ui=True)
            return self._next('APPLE_UI_REQUIRED',source_id,self.b.operation(operation_id),execution_request=packet)
        if op['kind'] == 'notion_complete':
            # Release the connector instruction once. A crash or timeout is settled
            # by reading Notion, never by emitting the update instruction again.
            with self.b.transaction():
                self.b.db.execute('UPDATE operations SET dispatched=1,receipt=? WHERE id=?',
                                  (encoded({'connector_request': request}), operation_id))
            return self._next('NOTION_WRITE_REQUIRED', source_id, self.b.operation(operation_id),
                              connector_request=request,
                              instruction='call the Notion connector once, then fetch the page and settle')
        shortcut_id = self._shortcut() if op['kind'] == 'native_media' else None
        dispatch_options = {'completion_resolution': completion_resolution} if completion_resolution else {}
        dispatched=self.b.dispatch(operation_id, shortcut_id=shortcut_id, **dispatch_options)
        if dispatched and dispatched.get('state')=='cancelled' and dispatched.get('outcome')=='not_saved':
            return self._next('NOT_SAVED',source_id,reason=dispatched.get('error'),retry_write=False,
                              settled_operation={'id':operation_id,'state':'cancelled','outcome':'not_saved'})
        return self._next('READBACK_REQUIRED', source_id, self.b.operation(operation_id))

    def settle(self, page, operation_id, schema=None, native_observation=None, *,
               no_notion_writeback=False, require_creation_receipt=False):
        row, source_id = self._source(page)
        op = self._pending(source_id, operation_id, task_local=True)
        if op['state'] not in ('sent', 'unknown', 'verified'):
            raise Blocked('settle requires an issued intent')
        if op['state']=='verified': result={'id':operation_id,'state':'verified'}
        elif op['kind']==role_structure.KIND: result=role_structure.settle(self,op,row,native_observation)
        elif op['kind'] in reminder_roles.KINDS: result=reminder_roles.settle(self,op,row)
        elif op['kind']=='notion_update': result=reconciliation.verify(self.b,op,row,self.snapshot(source_id))
        elif op['kind']=='native_feature': result=native_features.settle(self.b,op,row,self.snapshot(source_id),native_observation)
        else:
            result = self.b.verify(operation_id, row, self.snapshot(source_id),
                                   require_creation_receipt=require_creation_receipt)
        historical = op['desired'].get('historical_clear')
        if historical:
            return self._next('COMPLETION_HISTORY_VERIFIED', source_id,
                              target_id=op['target_before']['id'], fields=historical['fields'],
                              settled_operation=result)
        # This also plans completion-alarm cleanup and native fields after a core
        # update. New pairing changes the snapshot target_ids, so read again.
        try:
            if op['state']=='verified' and op['kind'] in ('create','target_update','notion_complete'):
                snapshot=self.snapshot(source_id)
                with self.b.transaction(): reconciliation.acknowledge_core(self.b,op,row,snapshot)
            if op['kind'] in ('create','target_update','notion_complete') and not json.loads(self.b.operation(operation_id)['receipt'] or '{}').get('core_acknowledgement'):
                raise Blocked('verified core acknowledgement is incomplete; do not reinterpret its effect as inbound')
            if no_notion_writeback: next_result=self.plan(page,schema,native_observation,no_notion_writeback=True)
            elif native_observation is not None: next_result=self.plan(page,schema,native_observation)
            elif schema is not None: next_result=self.plan(page,schema)
            else: next_result=self.plan(page)
            return {**next_result, 'settled_operation': result}
        except WORKFLOW_ERRORS as error:
            # Verification is already committed. Preserve that fact if a later
            # read/plan fails, so callers do not try to reissue or re-settle it.
            pending = self.b.blocking_pending(source_id)
            core_ack_failure=op['kind'] in ('create','target_update','notion_complete') and not json.loads(self.b.operation(operation_id)['receipt'] or '{}').get('core_acknowledgement')
            return self._next('BLOCKED', source_id, reason=str(error), retry_write=False,
                              settled_operation=result, pending=pending,
                              next={'action': 'inspect' if pending else 'fetch_notion_page',
                                    'page_id': source_id, 'then': 'inspect' if pending else ('settle' if core_ack_failure else 'plan'),
                                    **({'operation_id':operation_id} if core_ack_failure else {})})

    def enroll(self, page, new_task, *, import_done=False):
        row, source_id = self._source(page, enrolled=False)
        if (new_task is True) == (import_done is True):
            raise Blocked('select exactly one explicit intake mode')
        self._pending(source_id, task_local=True)
        if source_id not in self.b.config()['source_ids']:
            self.b.enroll({'page': page, 'new_task': new_task, 'import_done': import_done,
                           'operation_id': str(uuid.uuid4())})
        elif import_done and self.b.done_enrollment(source_id)!=row:
            raise Blocked('already registered under a different intake or source changed')
        result = self.b.authorize_enrolled({'source_id': source_id, 'operation_id': str(uuid.uuid4())})
        return self._next('ENROLLED', source_id, allow_source=result,
                          next={'action': 'fetch_notion_page', 'page_id': source_id, 'then': 'plan'})

    def history_day_plan(self, page, day):
        """Fill one missing Apple day on an explicitly selected, completed task."""
        row, source_id = self._source(page)
        config = self.b.config()
        zone = zone_for(config['timezone'])
        chosen = date.fromisoformat(day)
        if chosen.isoformat() != day or chosen > datetime.now(zone).date():
            raise Blocked('historical date requires an ISO date no later than today')
        if (row['Status'] != config['done_status'] or row.get('date:Due:start')
                or row.get('_native_policy') or row.get('_parent_task') or row.get('_child_tasks')
                or reminder_roles.records(self.b, source_id)):
            raise Blocked('historical date requires a standalone Done task without a business Due or native policy')
        self._pending(source_id)
        snapshot = self.snapshot(source_id)
        pair = self.b.db.execute('SELECT target_id,target FROM pairs WHERE source_id=?',(source_id,)).fetchone()
        target = self.b.targets(snapshot).get(pair['target_id']) if pair else None
        if not target or not target['completed'] or target.get('recurrence') or target.get('alarms') != []:
            raise Blocked('original completed Apple item without recurrence or alarms required')
        info = snapshot['media'][target['id']]
        if (info.get('url') != target['url'] or info.get('parent_count') != 0 or info.get('child_count') != 0
                or info.get('parent_urls') != [] or info.get('child_urls') != []):
            raise Blocked('historical date requires exact visible URL and flat native topology')
        previous = json.loads(pair['target'])
        protected_fields = (set(previous) | set(target)) - {'modification_date'}
        if any(previous.get(field) != target.get(field) for field in protected_fields):
            raise Blocked('Apple target differs from its verified pairing')
        self._preflight(row, snapshot)
        current = bridge.normalized(target, config)
        anchor = bridge.instant(local_time(datetime.combine(chosen, time.min), zone).isoformat())
        if (current['native_due'],current['native_day'],current['native_has_time']) == (anchor,anchor,False):
            return self._next('HISTORY_DAY_VERIFIED',source_id,day=day,target_id=target['id'])
        if any(target.get(key) for key in ('due_date','allday_due_date','start_date','due_components')):
            raise Blocked('historical date only fills an empty Apple date')
        desired = {**current,'native_due':anchor,'native_day':anchor,'native_has_time':False,
                   'due':day,'due_kind':'day','historical_day':day}
        if config['timezone'] == 'system':
            desired['system_timezone'] = zone.key
        operation_id = str(uuid.uuid4())
        with self.b.transaction():
            self._pending(source_id)
            self.b.db.execute(
                "INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
                (operation_id,source_id,'target_update',encoded(row),encoded(desired),encoded(target)))
        return self._next('PLANNED',source_id,self.b.operation(operation_id))

    def url_continuation_plan(self,page,operation_id,stop):
        import url_continuation
        return url_continuation.plan(self,page,operation_id,stop)

    def url_continuation_apply(self,page,operation_id,continuation_id):
        import url_continuation
        return url_continuation.apply(self,page,operation_id,continuation_id)

    def qa_executor_bind(self,page,operation_id,request):
        import qa_executor
        return qa_executor.bind(self,page,operation_id,request)

    def image_continuation_plan(self,page,operation_id,executor,stop):
        import image_continuation
        return image_continuation.plan(self,page,operation_id,executor,stop)

    def image_continuation_apply(self,page,operation_id,stage_id):
        import image_continuation
        return image_continuation.apply(self,page,operation_id,stage_id)

    def resolve_location_no_effect(self, page, operation_id, execution_stopped, stop_evidence):
        source, source_id = self._source(page)
        self._pending(source_id, operation_id)
        return self.b.resolve_location_no_effect({'id': operation_id, 'source': source,
            'snapshot': self.snapshot(source_id), 'execution_stopped': execution_stopped,
            'stop_evidence': stop_evidence})


def write_output(value, path=None, reserved=None):
    if path:
        save_output(value, path, reserved)
        print(encoded({'state': value['state'], 'output': str(path)}))
    else:
        print(encoded(value))


def main():
    if sys.argv[1:] == ['--plugin-contract']:
        print(encoded(PLUGIN_CONTRACT))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['observe', 'sync', 'sync-status', 'inspect', 'plan', 'apply', 'settle', 'enroll', 'cache-assets', 'propose', 'resolve-location-no-effect', 'resolve-deletion-no-effect',
        'daily-plan','daily-select','daily-new-query','daily-new-candidates','daily-checkpoint',
        'capabilities','workspace-plan','tree-sync','tree-plan','tree-edge-plan','tree-ack','series-observe','instance-plan','history-day-plan',
        'schema-plan','schema-apply','schema-settle','schema-bind','roles-enable','history-plan','history-apply','history-settle',
        'workspace-prepare','workspace-apply','workspace-settle','tree-complete-plan','tree-complete-apply','tree-complete-settle','record-ui-observation','record-role-structure-observation','series-next','url-continuation-plan','url-continuation-apply','qa-executor-bind','image-continuation-plan','image-continuation-apply','resolve-completed-history'])
    parser.add_argument('--db', help='existing registry; never initialized by this entry point')
    parser.add_argument('--input', help='JSON file, or - for stdin; use a fresh full Notion connector page')
    parser.add_argument('--output')
    parser.add_argument('--independent-app', action='store_true',
                        help='observe only: start the fixed, separately authorized macOS bridge app')
    parser.add_argument('--operation-id', help='existing operation; trash deletion uses it for readback without Notion')
    parser.add_argument('--shortcut-id', help='installed generic shortcut UUID; defaults to local configuration')
    parser.add_argument('--url-ui',action='store_true',help='apply only: consume a URL-only intent for one cua Reminders field edit')
    parser.add_argument('--no-notion-writeback', action='store_true',
                        help='sync only: block newly planned or issued Notion writebacks')
    parser.add_argument('--require-creation-receipt', action='store_true',
                        help='sync only: do not pair a new Apple item without its original native receipt')
    parser.add_argument('--no-ui-handoff', action='store_true',
                        help='sync only: leave unissued UI operations prepared for the native workflow')
    parser.add_argument('--delete-trashed-reminder', action='store_true',
                        help='sync only: process registered Apple counterparts of a trashed Notion page')
    parser.add_argument('--sync-deletions', action='store_true',
                        help='sync only: route a fresh trashed Notion page to the verified Apple deletion flow')
    parser.add_argument('--plugin-contract-version', type=int,
                        help='sync only: require this bridge contract version before opening the registry')
    args = parser.parse_args()
    if args.independent_app and args.command != 'observe':
        parser.error('--independent-app is only valid with observe')
    plugin_sync = args.plugin_contract_version is not None
    if (args.no_notion_writeback or args.require_creation_receipt or args.no_ui_handoff
            or args.delete_trashed_reminder or args.sync_deletions or plugin_sync) and args.command != 'sync':
        parser.error('sync options require the sync command')
    if args.sync_deletions and args.delete_trashed_reminder:
        parser.error('choose automatic deletion routing or the explicit deletion workflow')
    if args.sync_deletions and args.operation_id:
        parser.error('issued deletion readback uses --delete-trashed-reminder with --operation-id')
    if plugin_sync and args.plugin_contract_version != PLUGIN_CONTRACT['version']:
        print(encoded({'state': 'BLOCKED', 'reason': 'bridge_contract'}))
        return 2
    if args.command == 'observe':
        from observation import cli
        return cli(args)
    if args.command.startswith('daily-'):
        from daily_sync import cli
        return cli(args)
    coordinator = None
    reserved = None
    try:
        reserved = reserve_output(args.output, [args.input], args.db)
        if args.url_ui and args.command!='apply':
            raise Blocked('--url-ui is only valid with apply')
        deletion_readback = args.delete_trashed_reminder and args.operation_id is not None
        if args.command not in ('inspect','capabilities','sync-status') and not args.input and not deletion_readback:
            raise Blocked('--input is required')
        q = json.loads(sys.stdin.read() if args.input == '-' else Path(args.input).read_text()) if args.input else {}
        if not isinstance(q, dict):
            raise Blocked('input must be a JSON object')
        if plugin_sync and 'completion_resolution' in q and 'completion_resolution' not in PLUGIN_CONTRACT['capabilities']:
            raise Blocked('bridge_contract')
        if args.command == 'propose':
            if not isinstance(q.get('source'), dict):
                raise Blocked('candidate input requires a source object')
            result = {'state': 'CANDIDATE', **propose(q['source'], q.get('task_type'), q.get('timezone', 'system'))}
        elif args.command == 'workspace-plan':
            result=native_features.workspace_plan(q)
        elif args.command in ('inspect','capabilities','sync-status'):
            if not args.db:
                raise Blocked('--db is required')
            if args.command=='sync-status':
                from sync_entry import local_status
                result=local_status(args.db)
            elif args.command=='inspect': result=inspect_registry(args.db)
            else:
                coordinator=Bridge(existing_registry(args.db))
                result={'state':'CAPABILITY_REPORT','capabilities':native_features.capabilities(coordinator)}
        else:
            if not args.db:
                raise Blocked('--db is required')
            if args.command in ('apply', 'settle', 'resolve-location-no-effect', 'resolve-completed-history',
                                'resolve-deletion-no-effect') and not args.operation_id:
                raise Blocked('--operation-id is required')
            coordinator = Bridge(existing_registry(args.db))
            workflow = Workflow(coordinator, args.shortcut_id)
            page = q.get('page')
            if args.command == 'resolve-deletion-no-effect':
                from sync_entry import present
                from trash_deletion import resolve_no_effect
                result = present(resolve_no_effect(workflow, args.operation_id, page=page, pages=q.get('pages'),
                                                   project_observations=q.get('notion_project_observations')))
            elif args.command=='resolve-completed-history':
                import terminal_history
                result=terminal_history.resolve(workflow,page,args.operation_id,q.get('stop',{}))
            elif args.command=='qa-executor-bind':
                if not args.operation_id:raise Blocked('--operation-id is required')
                result=workflow.qa_executor_bind(page,args.operation_id,q['executor'])
            elif args.command in ('image-continuation-plan','image-continuation-apply'):
                if not args.operation_id:raise Blocked('--operation-id is required')
                if args.command=='image-continuation-plan':result=workflow.image_continuation_plan(page,args.operation_id,q['executor'],q['stop'])
                else:result=workflow.image_continuation_apply(page,args.operation_id,q.get('continuation_id'))
            elif args.command in ('url-continuation-plan','url-continuation-apply'):
                if not args.operation_id:raise Blocked('--operation-id is required')
                if args.command=='url-continuation-plan':result=workflow.url_continuation_plan(page,args.operation_id,q.get('stop',{}))
                else:result=workflow.url_continuation_apply(page,args.operation_id,q.get('continuation_id'))
            elif args.command=='roles-enable':
                result=reminder_roles.enable(coordinator,q['proof_db'],q['proof_source_id'],q['phone_evidence'],Workflow,q['proof_page'])
            elif args.command=='series-next':
                import series
                row,_=workflow._source(page);result=series.rebind_next(workflow,row)
            elif args.command=='record-role-structure-observation': result=role_structure.record_observation(workflow,q)
            elif args.command=='record-ui-observation': result=native_features.record_observation(coordinator,q)
            elif args.command in ('tree-complete-plan','tree-complete-apply','tree-complete-settle'):
                import task_graph
                rows=[workflow._source(p)[0] for p in q['pages']]
                snapshots={sid(r['url']):workflow.snapshot(sid(r['url'])) for r in rows}
                if args.command=='tree-complete-plan':
                    result=task_graph.cascade_plan(coordinator,rows,q['schema'],snapshots,q['parent_property'],q['children_property'],q['root_source_id'],q['native_observation'])
                elif args.command=='tree-complete-apply': result=task_graph.cascade_apply(coordinator,args.operation_id,rows,snapshots,q['native_observation'])
                else: result=task_graph.cascade_settle(coordinator,args.operation_id,rows,snapshots,q['native_observation'])
            elif args.command in ('workspace-prepare','workspace-apply','workspace-settle'):
                if args.command=='workspace-prepare': result=native_features.workspace_prepare(coordinator,q['spec'],q['native_observation'])
                elif args.command=='workspace-apply': result=native_features.workspace_apply(coordinator,args.operation_id,q['native_observation'])
                else: result=native_features.workspace_settle(coordinator,args.operation_id,q['native_observation'])
            elif args.command in ('schema-plan','schema-apply','schema-settle','schema-bind'):
                import schema_config
                if args.command=='schema-plan': result=schema_config.plan(coordinator,q['schema'])
                elif args.command=='schema-bind': result=schema_config.bind(coordinator,q['proof_db'],q['proof_operation_id'],q['schema'])
                else:
                    if not args.operation_id: raise Blocked('--operation-id is required')
                    result=getattr(schema_config,args.command.split('-')[1])(coordinator,args.operation_id,q['schema'])
            elif args.command in ('history-plan','history-apply','history-settle'):
                import series
                row,_=workflow._source(page)
                if args.command=='history-plan': result=series.history_plan(coordinator,page,row,q['occurrence_id'])
                elif args.command=='history-apply': result=series.history_apply(coordinator,args.operation_id,row)
                else: result=series.history_settle(coordinator,args.operation_id,page,row)
            elif args.command=='sync':
                from sync_entry import sync
                result=sync(workflow,page,q.get('schema'),q.get('native_observation'),
                            no_notion_writeback=args.no_notion_writeback,
                            require_creation_receipt=args.require_creation_receipt,
                            completion_resolution=q.get('completion_resolution'),
                            no_ui_handoff=args.no_ui_handoff, delete_trashed_reminder=args.delete_trashed_reminder,
                            deletion_pages=q.get('pages'),
                            deletion_operation_id=args.operation_id if args.delete_trashed_reminder else None,
                            notion_project_observations=q.get('notion_project_observations'),
                            sync_deletions=args.sync_deletions)
            elif args.command in ('plan', 'apply', 'settle'):
                call = getattr(workflow, args.command)
                options={'schema':q.get('schema'),'native_observation':q.get('native_observation')}
                if args.command=='apply':options['url_ui']=args.url_ui
                result = call(page,**options) if args.command == 'plan' else call(page,args.operation_id,**options)
            elif args.command in ('tree-sync','tree-plan','tree-edge-plan','tree-ack'):
                import task_graph
                rows=[workflow._source(p)[0] for p in q['pages']]
                snapshots={sid(r['url']):workflow.snapshot(sid(r['url'])) for r in rows}
                model=task_graph.plan(coordinator,rows,q['schema'],snapshots,q['parent_property'],q['children_property'])
                if args.command=='tree-sync':
                    import tree_sync
                    result=tree_sync.advance(workflow,rows,snapshots,model,q.get('batch_id'))
                elif args.command=='tree-plan': result=task_graph.register_batch(coordinator,model)
                elif args.command=='tree-ack':
                    result=task_graph.acknowledge(coordinator,q['batch_id'],q['index'],q['operation_id'],model)
                else:
                    saved=coordinator.db.execute('SELECT plan FROM tree_batches WHERE id=?',(q['batch_id'],)).fetchone()
                    if not saved: raise Blocked('unknown tree batch')
                    edge=json.loads(saved[0])['operations'][q['index']]
                    if edge not in model['operations']: raise Blocked('tree edge changed or already converged; re-observe batch')
                    row=next(r for r in rows if sid(r['url'])==edge['source_id'])
                    op=native_features.plan(workflow,row,snapshots[edge['source_id']],q.get('native_observation'),{'parent_url':edge['after']},tree_binding={'batch_id':q['batch_id'],'index':q['index']})
                    if op is None:
                        raise Blocked('tree edge has no new operation; refresh the complete tree before continuing')
                    result=op if op.get('state')=='NATIVE_OBSERVATION_REQUIRED' else workflow._next('PLANNED',edge['source_id'],op,batch_id=q['batch_id'],index=q['index'])
            elif args.command=='series-observe':
                import series
                row,_=workflow._source(page);result=series.observe_current(workflow,row)
            elif args.command=='instance-plan':
                import series
                row,_=workflow._source(page)
                for item in q['instances']:
                    child,_=workflow._source(item['page'])
                    if (child.get('_native_policy') or {}).get('recurrence'): raise Blocked('independent instances cannot also enable native repeat')
                result=series.instance_plan(row,q['instances'])
            elif args.command == 'enroll':
                result = workflow.enroll(page, q.get('new_task'), import_done=q.get('import_done', False))
            elif args.command == 'history-day-plan':
                result = workflow.history_day_plan(page,q['day'])
            elif args.command == 'resolve-location-no-effect':
                result = workflow.resolve_location_no_effect(page, args.operation_id,
                    q.get('execution_stopped'), q.get('stop_evidence'))
            else:
                workflow._source(page)
                result = {'state': 'ASSETS_CACHED', **media.assets(coordinator, q)}
        write_output(result, args.output, reserved)
        if result['state'] == 'BLOCKED':
            return 2
    except WORKFLOW_ERRORS as error:
        result = {'state': 'BLOCKED', 'reason': str(error), 'retry_write': False}
        if args.command in ('sync','sync-status'):
            from sync_entry import present
            result=present(result)
        if coordinator:
            result['pending'] = coordinator.status()['pending']
        # An unusable output path must not hide the current state or cause a
        # second filesystem failure; stdout remains available for recovery.
        try:
            write_output(result, args.output if reserved is not None else None, reserved)
        except OSError:
            write_output(result)
        return 2
    finally:
        if reserved is not None:
            reserved.unlink(missing_ok=True)
        if coordinator:
            coordinator.db.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
