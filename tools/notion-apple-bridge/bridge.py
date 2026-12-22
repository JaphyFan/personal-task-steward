#!/usr/bin/env python3
"""Durable on-demand coordinator. Notion I/O uses the connected Notion tools."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from bridge_timezone import local_time, zone_for
from reminder_plan import PlanError, parse_section, propose, resolve
from task_details import DetailsError, parse_details, note_lines, priority, parse_summary, summary_lines
import media
import native_result
from json_output import reserve_output, save_output

MARKER = "NotionAppleBridge/v1"
TASK_OPERATIONS = {'create', 'target_update', 'notion_complete', 'notion_update', 'native_media'}
TRASH_DELETION = 'notion_trash_delete'


class Blocked(ValueError):
    pass


def require_writeback(config, disabled=False):
    """Apple-to-Notion writes require both an explicit profile and an enabled call."""
    if config.get('sync_mode') != 'limited' or disabled:
        raise Blocked('Notion writeback is outside this invocation; requires sync_mode=limited and an authorized call')


def encoded(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sid(url):
    m = re.search(r"([0-9a-f]{32})(?:[?/#]|$)", url)
    return str(uuid.UUID(m[1] if m else url))


def source_project_id(row):
    """Read a single Project relation without changing the stored Notion snapshot."""
    projects = row.get('Project')
    if projects is None or projects == '':
        return None
    if isinstance(projects, str):
        projects = json.loads(projects)
    if not isinstance(projects, list) or len(projects) > 1:
        raise Blocked('Project must be an array with at most one Notion project')
    if not projects:
        return None
    if not isinstance(projects[0], str):
        raise Blocked('Project must contain a Notion page URL or UUID')
    return sid(projects[0])


def instant(v):
    if not v:
        return None
    d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise Blocked("datetime needs timezone")
    return d.astimezone(timezone.utc).isoformat(timespec="seconds")


def source_link(url):
    if not isinstance(url, str) or not re.fullmatch(r'https://app\.notion\.com/p/[0-9a-f]{32}', url):
        raise Blocked('one exact Notion task URL required; migrate legacy targets explicitly')
    return url


def observed(desired):
    result = {k:v for k,v in desired.items() if k not in
              ('due_kind','due','preserve_history','historical_day','historical_clear','system_timezone')}
    result.setdefault('reminders', [result['reminder']] if result.get('reminder') else [])
    return result


def source_row(page, ds):
    if page.get('in_trash') is True:
        raise Blocked('Notion source is deleted; never synchronize a trashed page as an active task')
    if page.get("truncated") or page.get("unknown_block_count"):
        raise Blocked("source content is incomplete")
    text = page["text"]
    if re.search(r'<page\s[^>]*\bdeleted(?:\s|>)',text):
        raise Blocked('Notion source is deleted; never synchronize a trashed page as an active task')
    if f'<parent-data-source url="collection://{ds}"' not in text:
        raise Blocked("source outside configured database")
    m = re.search(r"<properties>\n(.*?)\n</properties>", text, re.S)
    if not m:
        raise Blocked("source properties missing")
    row = json.loads(m[1])
    if sid(row["url"]) != sid(page["id"]):
        raise Blocked("source ID mismatch")
    tail = re.sub(r"^\n<iconMetadata>.*?</iconMetadata>", "", text[m.end():], count=1, flags=re.S)
    schema_suffix=(r'(?:\n\n<parent-data-source-schema url="collection://'+re.escape(ds)+
                   r'">.*?</parent-data-source-schema>)?\s*')
    body = re.fullmatch(r"\n<content>\n(.*)</content>\n</page>"+schema_suffix, tail, re.S)
    if body:
        content = body[1].removesuffix("\n")
    elif re.fullmatch(r"\n<blank-page>This page is blank and has no content.</blank-page>\n</page>"+schema_suffix, tail,re.S):
        content = ""
    else:
        raise Blocked("full source content required")
    if not page.get("page_last_edited_at"):
        raise Blocked("source edit metadata required")
    row["_body_hash"] = hashlib.sha256(content.encode()).hexdigest()
    row["_page_last_edited_at"] = page["page_last_edited_at"]
    plan = parse_section(content)
    if plan is not None:
        row['_reminder_plan'] = plan
    summary = parse_summary(content,row["url"])
    if summary: row["_task_summary"] = summary
    details = parse_details(content)
    if details is not None:
        row['_task_details'] = details
    from native_features import parse
    features=parse(content)
    if features is not None: row['_native_policy']=features
    return row



def task_source(page, c):
    """One canonical source representation shared by core and media phases."""
    row = source_row(page, c['source_ds'])
    for field in task_relation_fields(page, c, row):
        if field not in row:
            row[field] = []
    if c.get('parent_property') or c.get('children_property'):
        import task_graph
        parents=task_graph.relations(row[c['parent_property']]);children=task_graph.relations(row[c['children_property']])
        if len(parents)>1: raise Blocked('multiple task parents are unsupported')
        row['_parent_task']=parents[0] if parents else None;row['_child_tasks']=children
    return row


def task_relation_fields(page, config, properties):
    """Resolve relation fields after a complete Codex page envelope was checked."""
    fields = [config.get('parent_property'), config.get('children_property')]
    if not any(fields):
        return []
    if not all(fields):
        raise Blocked('configured hierarchy observation is missing')
    suffix = page['text'].rsplit('\n</page>', 1)[-1]
    reference = 'collection://' + re.escape(config['source_ds'])
    wrapped = r'\{\{' + reference + r'\}\}'
    schema = re.fullmatch(
        r'\n\n<parent-data-source-schema url="' + reference + r'">(.*?)</parent-data-source-schema>\s*',
        suffix, re.S)
    legacy = wrapped + r' data source(?:, you must "view" ' + wrapped + r' to query this column)?'
    current = reference + r' data source, you must "fetch" ' + reference + r' to query this column'
    for field in fields:
        declaration = (r'^\s*"' + re.escape(field) + r'" TEXT,? -- JSON array of page URLs relating to (?:'
                       + legacy + '|' + current + r')\s*$')
        if field not in properties and (not schema or not re.search(declaration, schema[1], re.M)):
            raise Blocked('configured hierarchy observation is missing')
    return fields

class DeletionExecutorNotStarted(Blocked):
    """The OS rejected launch of the fixed adapter before any deletion could be sent."""


def _run_deletion(command):
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except (FileNotFoundError, PermissionError) as error:
        raise DeletionExecutorNotStarted('OS rejected launch of the EventKit adapter') from error
    with process:
        try:
            stdout, stderr = process.communicate(timeout=120)
        except BaseException:
            process.kill()
            process.wait()
            raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def native(q):
    if os.environ.get('NOTION_APPLE_GUI_TRANSPORT')=='1':
        if q.get('action') in {'delete_reminder', 'deletion_status'}:
            raise Blocked('Apple deletion requires the fixed local EventKit adapter')
        raise Blocked('GUI transport is not bundled. Use the local EventKit adapter.')
    with tempfile.TemporaryDirectory(prefix="notion-apple-") as folder:
        p = Path(folder) / "request.json"
        p.write_text(encoded(q))
        p.chmod(0o600)
        if q.get('provider') == 'eventkit':
            runtime=Path(__file__).resolve().parents[2]/'.local-runtime/notion-apple-bridge'
            command=[str(runtime/'NotionAppleBridge.app/Contents/MacOS/NotionAppleBridge'),str(p),str(runtime/'eventkit-allowlist.json')]
        else:
            if q.get('action') not in ('get',):
                raise Blocked('Legacy adapter accepts exact get only; use EventKit')
            command=["/usr/bin/osascript", "-l", "JavaScript",str(Path(__file__).with_name("reminders.js")),str(p)]
        deletion = q.get('action') == 'delete_reminder' and q.get('provider') == 'eventkit'
        r = (_run_deletion(command) if deletion
             else subprocess.run(command, capture_output=True, text=True, timeout=120))
        if r.returncode:
            try: result=json.loads(r.stdout)
            except (ValueError,TypeError): result=None
            if q.get('action') in native_result.ACTIONS and native_result.structured(result): return result
            raise Blocked(r.stderr.strip() or r.stdout.strip() or 'native adapter failed')
        return json.loads(r.stdout)


def normalized(t, c):
    if (t.get("account_id"), t.get("list_id")) != (c["account_id"], c["list_id"]):
        raise Blocked("target moved outside account/list")
    ad, due = t.get("allday_due_date"), t.get("due_date")
    if c.get('provider')=='eventkit':
        alarms=t.get('alarms')
        if alarms is None:
            raise Blocked('unsupported alarm type or incomplete alarms')
        timed_alarms=[a for a in alarms if not a.get('geofence')]
        if len(timed_alarms)>2:
            raise Blocked('unsupported number of native time alarms')
        if all(a.get('absolute') and not a.get('relative') for a in alarms) and instant(alarms[0]['absolute'] if len(alarms)==1 else None)!=instant(t.get('remind_me_date')):
            raise Blocked('alarm readback is inconsistent')
        reminders=[]
        for alarm in timed_alarms:
            if alarm.get('absolute'): reminders.append(instant(alarm['absolute']))
            elif t.get('start_date') and type(alarm.get('relative')) in (int,float) and alarm['relative']<=0:
                reminders.append(instant((datetime.fromisoformat(instant(t['start_date']))+timedelta(seconds=alarm['relative'])).isoformat()))
            else: raise Blocked('unrecognized relative alarm semantics')
        reminders.sort()
        if len(set(reminders)) != len(reminders):
            raise Blocked('duplicate alarm instants')
    else:
        reminders = [instant(t['remind_me_date'])] if t.get('remind_me_date') else []
    return {"url": source_link(t.get('url')), "name": t["name"], "body": t["body"], "completed": t["completed"],
            "native_due":instant(due), "native_day":instant(ad),
            "reminder": reminders[0] if len(reminders)==1 else None,
            "reminders": reminders,
            "native_has_time":t.get('due_has_time') if c.get('provider')=='eventkit' else None,
            "priority": t["priority"]}


def projection(row, c, now=None):
    state = row["Status"]
    allowed = c["active_statuses"] + [c["done_status"], c["archived_status"]]
    if state not in allowed:
        raise Blocked("unknown source status")
    terminal = state in (c["done_status"], c["archived_status"])
    if not terminal and row.get("date:Due:end"):
        permitted = c.get('date_range_start_source_ids', [])
        if not isinstance(permitted, list) or sid(row['url']) not in permitted:
            raise Blocked("date ranges require an explicit policy")
        if not row.get('date:Due:is_datetime') or not row.get('date:Due:start'):
            raise Blocked('range start policy requires explicit timed endpoints')
        if instant(row['date:Due:end']) <= instant(row['date:Due:start']):
            raise Blocked('range end must follow start')
    retired = state == c["archived_status"]
    source_due = row.get("date:Due:start")
    due = None if terminal else source_due
    day = bool(due) and not row.get("date:Due:is_datetime", 0)
    zone = zone_for(c['timezone'])
    if day:
        due = datetime.fromisoformat(due).date().isoformat()
        at = None if row.get('_reminder_plan') else local_time(datetime.fromisoformat(due).replace(hour=9), zone)
    elif due:
        due = instant(due)
        at = datetime.fromisoformat(due)
    else:
        at = None
    now = now or datetime.now(timezone.utc)
    reminder = at.isoformat(timespec="seconds") if at and at > now and state in c["active_statuses"] else None
    reminders = [instant(reminder)] if reminder else []
    if not terminal and row.get('_reminder_plan'):
        import reminder_roles
        roles = reminder_roles.schedule(row, c, now)
        schedule = resolve(row['_reminder_plan'], row, now)
        reminders = ([roles['primary']['alarm']] if roles and roles['primary']['alarm'] else []) if roles else (schedule['times'] if state in c['active_statuses'] else [])
        if len(reminders)>c.get('max_alarms',1):
            raise Blocked('multiple reminders require verified capability before applying')
        reminder = reminders[0] if len(reminders)==1 else None
    url = "https://app.notion.com/p/" + sid(row["url"]).replace("-", "")
    body = '\n'.join(summary_lines(row))
    if retired:
        body += ('\n' if body else '') + "已归档，请勿执行"
        if source_due:
            body += '\n原截止日：' + source_due
    native_day = None
    if due:
        local_due = datetime.fromisoformat(due)
        if not day:
            local_due = local_due.astimezone(zone)
        midnight = local_due.replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        native_day = local_time(midnight, zone).isoformat()
    native_due = None if retired else reminder if day and reminder and c.get('provider')!='eventkit' else native_day if day else due
    return {"url":url, "name": row[c["title_property"]], "body": body,
            "completed": state == c["done_status"], "due_kind": "day" if day else "time" if due else None,
            "due": due, "native_due":instant(native_due), "native_day":instant(native_day),
            "native_has_time":bool(due and not day and not retired) if c.get('provider')=='eventkit' else None,
            "reminder": instant(reminder), "reminders": reminders, "priority": priority(row)}


def system_timezone(row, config):
    plan = row.get('_reminder_plan') or {}
    if config['timezone'] == 'system' or plan.get('timezone') == 'system':
        return zone_for('system').key
    return None


def preserve_history(desired, before, config, preserve_body=True):
    """Keep the observed historical frame, never reschedule an elapsed alarm."""
    current = normalized(before, config)
    for key in ('native_due', 'native_day', 'native_has_time', 'reminder', 'reminders'):
        desired[key] = current[key]
    desired['due_kind'] = 'time' if current['native_has_time'] else 'day' if current['native_due'] else None
    if preserve_body:
        desired['body'] = before['body']
    desired['preserve_history'] = True
    return desired


def native_fields(d, c):
    day = (datetime.fromisoformat(d['native_day']).astimezone(zone_for(c['timezone'])).isoformat()
           if d['due_kind']=='day' and d['native_day'] else None)
    result = {"url":source_link(d['url']), "name": d["name"], "body": d["body"], "completed": d["completed"],
            "due_date": d["native_due"] if d["due_kind"] == "time" else None,
            "allday_due_date": day, "remind_me_date": d["reminder"], "priority": d['priority']}
    if len(d.get('reminders',[]))>1:
        result.pop('remind_me_date')
        result['reminder_dates']=d['reminders']
    return result


def equal_source(a, b, completed=False):
    expected = dict(a)
    if completed:
        expected["Status"] = "Done"
        return {k:v for k,v in expected.items() if k != "_page_last_edited_at"} == {
            k:v for k,v in b.items() if k != "_page_last_edited_at"}
    return a == b


def write_fields(desired, before, config):
    fields=native_fields(desired,config)
    if before:
        previous=normalized(before,config)
        dates_changed=(any(previous[x]!=desired[x] for x in ('native_due','native_day','native_has_time')) or
                       not desired.get('preserve_history') and desired['native_due'] is None and before.get('start_date') is not None)
        alarms_changed=previous['reminders']!=observed(desired)['reminders']
        fields={k:v for k,v in fields.items() if
                (k not in ('due_date','allday_due_date','remind_me_date','reminder_dates') and before.get(k)!=v) or
                (k in ('due_date','allday_due_date') and dates_changed) or
                (k in ('remind_me_date','reminder_dates') and alarms_changed)}
    return fields


def date_clear_intent(op, before, config):
    """Prove the issued payload cleared dates, without reinterpreting old writes."""
    if op['desired']['native_due'] is not None:
        return False
    receipt=json.loads(op.get('receipt') or '{}')
    if 'native_request_fields' in receipt:
        fields=receipt['native_request_fields']
        return isinstance(fields,dict) and all(k in fields and fields[k] is None for k in ('due_date','allday_due_date'))
    # The original payload always initialized dates on create, or cleared them
    # for an actual nonempty->empty date transition. A newly introduced residue
    # repair rule cannot prove a legacy title-only operation sent Dateclear.
    if before is None: return True
    old=normalized(before,config)
    return old['native_due'] is not None or old['native_day'] is not None or old['native_has_time'] is True


class Bridge:
    def __init__(self, path):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS pairs (source_id TEXT PRIMARY KEY, target_id TEXT UNIQUE NOT NULL,
          source TEXT NOT NULL, target TEXT NOT NULL, retired INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, source_id TEXT NOT NULL,
          kind TEXT NOT NULL, source TEXT NOT NULL, desired TEXT NOT NULL, target_before TEXT,
          state TEXT NOT NULL, dispatched INTEGER NOT NULL DEFAULT 0, receipt TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS pending_source ON operations(source_id)
          WHERE state IN ('prepared','sent','unknown');
        """)
        media.setup(self.db)
        import reconciliation
        reconciliation.setup(self.db)
        import native_features
        native_features.setup(self.db)
        import reminder_roles
        reminder_roles.setup(self.db)

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def initialize(self, c):
        c = {'timezone': 'system', **c}
        for k in ("source_ds","account_id","list_id","timezone","title_property","active_statuses","done_status","archived_status"):
            if not c.get(k):
                raise Blocked("incomplete configuration")
        zone_for(c['timezone'])
        if c.get('sync_mode', 'notion_only') not in ('notion_only', 'limited'):
            raise Blocked('sync_mode must be notion_only or limited')
        if c["done_status"] != "Done" or c.get("completion_timestamp_policy") != "preserve":
            raise Blocked("accepted completion policy required")
        if c.get('provider')!='eventkit':
            raise Blocked('new profiles require the EventKit provider')
        if c.get('multi_reminder_mode') and not (c.get('multi_reminder_mode')=='candidate_roles' and c.get('isolation_test') is True):
            raise Blocked('new profiles can only test candidate roles; activation requires phone delivery evidence')
        if c.get('managed_only') and not c.get('source_ids'):
            raise Blocked('shared lists require explicit source identities')
        with self.transaction():
            old = self.db.execute("SELECT value FROM config").fetchone()
            if c.get('max_alarms',1)!=1 and not old:
                raise Blocked('new profiles start with one alarm; enable-multi requires delivery evidence')
            if old and old[0] != encoded(c):
                raise Blocked("registry scope is immutable")
            self.db.execute("INSERT OR IGNORE INTO config VALUES(1,?)",(encoded(c),))
        return c

    def config(self):
        r = self.db.execute("SELECT value FROM config").fetchone()
        if not r:
            raise Blocked("registry not initialized")
        return json.loads(r[0])

    def enroll(self, q):
        """Enroll a single explicit source in the existing managed profile."""
        with self.transaction():
            c=self.config()
            if not c.get('managed_only'):
                raise Blocked('enrollment requires a managed-only profile')
            import_done = q.get('import_done') is True
            if import_done == (q.get('new_task') is True):
                raise Blocked('select exactly one explicit intake mode')
            row=task_source(q['page'],c) if import_done else source_row(q['page'],c['source_ds'])
            source_id=sid(row['url'])
            if self.blocking_pending(source_id):
                raise Blocked('enrollment conflicts with a pending intent')
            if source_id in c['source_ids']:
                raise Blocked('source already enrolled; use existing pairing')
            if source_project_id(row) != c.get('project_id'):
                raise Blocked('task project does not match explicitly bound destination')
            if import_done:
                if row['Status'] != c['done_status'] or row.get('_native_policy'):
                    raise Blocked('historical intake requires a Done task without native feature policies')
            elif row['Status'] not in c['active_statuses']:
                raise Blocked('historical done/archived tasks cannot enroll')
            op_id=str(uuid.UUID(q['operation_id']))
            new={**c,'source_ids':[*c['source_ids'],source_id]}
            self.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?,0,?)',
                (op_id,source_id,'enroll_done' if import_done else 'enroll',
                 encoded(row),encoded(new),'null','verified',encoded({'previous_config':c})))
            self.db.execute('UPDATE config SET value=? WHERE id=1',(encoded(new),))
        return {'state':'verified','source_id':source_id,'config':new,
                'next':'read allowlist and authorize this exact source URL; snapshot only this new source'}

    def enable_multi(self, q):
        raise Blocked('enable-multi retired; use independently verified separate reminder roles')

    def done_enrollment(self, source_id):
        enrollment = self.db.execute(
            "SELECT source FROM operations WHERE source_id=? AND kind='enroll_done' AND state='verified'",
            (source_id,)).fetchone()
        return json.loads(enrollment['source']) if enrollment else None

    def authorize_enrolled(self, q, allow_path=None):
        """Audited exact-URL allowlist change after enrollment, never a whole-list grant."""
        source_id=sid(q['source_id'])
        path=Path(allow_path) if allow_path else Path(__file__).resolve().parents[2]/'.local-runtime/notion-apple-bridge/eventkit-allowlist.json'
        lock=path.with_name(path.name+'.enroll-lock')
        try:
            fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        except FileExistsError as error:
            raise Blocked('allowlist change occupied; reconcile instead of replay') from error
        try:
            with self.transaction():
                c=self.config()
                if not c.get('managed_only') or source_id not in c['source_ids'] or self.blocking_pending(source_id):
                    raise Blocked('registered managed source without conflicting pending operations required')
                before=json.loads(path.read_text())
                if before.get('account_id')!=c['account_id'] or c['list_id'] not in before.get('list_ids',[]):
                    raise Blocked('existing exact account/list permission required')
                link='https://app.notion.com/p/'+source_id.replace('-','')
                managed=before.get('managed_sources',{})
                if c['list_id'] not in managed:
                    raise Blocked('destination must already have a restricted source allowlist')
                if link in managed[c['list_id']]:
                    return {'state':'already_allowed','source_id':source_id}
                if self.blocking_pending(source_id, allowlist_write=True):
                    raise Blocked('pending allowlist intent must be verified before another append')
                after=json.loads(encoded(before))
                after['managed_sources'][c['list_id']].append(link)
                op_id=str(uuid.UUID(q['operation_id']))
                self.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?,1,?)',
                    (op_id,source_id,'allow_source',encoded(before),encoded(after),'null','sent',None))
            try:
                if json.loads(path.read_text())!=before:
                    raise Blocked('allowlist changed before write')
                temporary=path.with_name(path.name+'.'+op_id)
                with temporary.open('x') as handle:
                    temporary.chmod(0o600)
                    handle.write(encoded(after)+'\n')
                    handle.flush();os.fsync(handle.fileno())
                os.replace(temporary,path)
                if json.loads(path.read_text())!=after:
                    raise Blocked('allowlist readback differs')
            except BaseException as error:
                self.db.execute("UPDATE operations SET state='unknown',receipt=? WHERE id=? AND state='sent'",
                                (encoded({'error':str(error)}),op_id))
                raise
            self.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=? AND state='sent'",
                            (encoded(after),op_id))
            return {'state':'verified','source_id':source_id}
        finally:
            os.close(fd);lock.unlink()

    def verify_allowlist(self, q, allow_path=None):
        path=Path(allow_path) if allow_path else Path(__file__).resolve().parents[2]/'.local-runtime/notion-apple-bridge/eventkit-allowlist.json'
        with self.transaction():
            op=self.operation(q['id'])
            if op['kind']!='allow_source' or op['state'] not in ('sent','unknown'):
                raise Blocked('unresolved allowlist intent required')
            actual=json.loads(path.read_text())
            if actual!=op['desired']:
                raise Blocked('allowlist outcome not confirmed; do not replay')
            self.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",(encoded(actual),op['id']))
        return {'state':'verified','id':op['id']}

    def prepare_test_recovery(self, q):
        """Reconcile documented isolated-test drift back to the unchanged Notion source.

        Does not adopt target drift or edit pairs. The resulting operation must go
        through claim, dispatch and verify like every normal target update.
        """
        with self.transaction():
            c=self.config()
            if q.get('purpose')!='isolation_test_cleanup' or self.status()['pending']:
                raise Blocked('explicit isolated-test recovery with no pending intents required')
            source=source_row(q['page'],c['source_ds'])
            source_id=sid(source['url'])
            pair=self.db.execute('SELECT * FROM pairs WHERE source_id=?',(source_id,)).fetchone()
            if not pair or source['Status']!=c['archived_status'] or not equal_source(json.loads(pair['source']),source):
                raise Blocked('recovery requires unchanged archived source and original pairing')
            original=json.loads(pair['target'])
            if normalized(original,c)!=normalized(q['before'],c) or original['id']!=q['before']['id']:
                raise Blocked('test baseline does not match registry')
            cursor=q['before']
            protected=('id','external_id','account_id','list_id','creation_date','priority','completed','completion_date')
            if not q.get('steps'):
                raise Blocked('test intent/receipt evidence required')
            for step in q['steps']:
                request,receipt=step['request'],step['receipt']
                if request.get('action')!='update' or request.get('id')!=original['id'] or request.get('account_id')!=c['account_id'] or request.get('list_id')!=c['list_id']:
                    raise Blocked('test step scope mismatch')
                if normalized(request['expected'],c)!=normalized(cursor,c):
                    raise Blocked('test evidence chain mismatch')
                if any(receipt.get(k)!=original.get(k) for k in protected) or source_link(receipt['url'])!=source_link(original['url']):
                    raise Blocked('test changed protected fields')
                normalized(receipt,c)
                cursor=receipt
            tasks=self.targets(q['snapshot'])
            current=tasks.get(pair['target_id'])
            matches = current is not None and normalized(current,c)==normalized(cursor,c)
            if current and not matches and q.get('allow_observed_test_alarm_truncation') is True:
                old_state,new_state=normalized(cursor,c),normalized(current,c)
                matches = (set(new_state['reminders']) < set(old_state['reminders']) and
                           {k:v for k,v in old_state.items() if k not in ('reminder','reminders')} ==
                           {k:v for k,v in new_state.items() if k not in ('reminder','reminders')})
            if not matches or any(current.get(k)!=original.get(k) for k in protected):
                raise Blocked('target drift beyond recorded test')
            desired=projection(source,c)
            op_id=str(uuid.UUID(q['operation_id']))
            self.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?,0,?)',
                (str(uuid.uuid4()),source_id,'test_recovery_evidence',encoded(source),encoded(desired),encoded(current),'verified',encoded(q)))
            self.db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,0,?)",
                (op_id,source_id,'target_update',encoded(source),encoded(desired),encoded(current),'prepared',encoded({'recovery_evidence':q})))
        return {'operations':[self.operation(op_id)],'source_count':1}

    def targets(self, snapshot):
        c = self.config()
        if snapshot.get("complete") is not True or (snapshot.get("account_id"),snapshot.get("list_id")) != (c["account_id"],c["list_id"]):
            raise Blocked("complete exact target snapshot required")
        if c.get('managed_only'):
            selected = snapshot.get('selected_source_ids', c['source_ids'])
            if not selected or len(set(selected))!=len(selected) or not set(selected).issubset(c['source_ids']):
                raise Blocked('selected sources outside registered scope')
            expected_urls = {'https://app.notion.com/p/' + sid(s).replace('-','') for s in selected}
            expected_ids = {p['target_id'] for p in self.db.execute('SELECT source_id,target_id FROM pairs') if p['source_id'] in selected}
            expected_ids.update(p['target_id'] for p in self.db.execute('SELECT source_id,target_id FROM reminder_roles') if p['source_id'] in selected)
            if set(snapshot.get('source_urls',[])) != expected_urls or set(snapshot.get('target_ids',[])) != expected_ids:
                raise Blocked('complete managed scope required for shared list')
        tasks = {t["id"]:t for t in snapshot["tasks"]}
        if len(tasks) != len(snapshot["tasks"]):
            raise Blocked("duplicate target ID")
        for t in tasks.values():
            normalized(t,c)
        return tasks

    def snapshot_request(self, selected=None):
        c=self.config()
        q={k:c[k] for k in ('provider','account_id','list_id')}
        q['action']='snapshot'
        q['timezone'] = zone_for(c['timezone']).key
        if c.get('managed_only'):
            selected = c['source_ids'] if selected is None else selected
            if not selected or len(set(selected))!=len(selected) or not set(selected).issubset(c['source_ids']):
                raise Blocked('selected sources outside registered scope')
            q['selected_source_ids']=selected
            q['source_urls']=['https://app.notion.com/p/'+sid(s).replace('-','') for s in selected]
            q['target_ids']=[p['target_id'] for p in self.db.execute('SELECT source_id,target_id FROM pairs') if p['source_id'] in selected]
            q['target_ids'] += [p['target_id'] for p in self.db.execute('SELECT source_id,target_id FROM reminder_roles') if p['source_id'] in selected]
        elif selected is not None:
            raise Blocked('partial runs require managed-only profiles')
        return q

    def plan(self, rows, snapshot, source_complete, *, no_notion_writeback=False):
        from trash_deletion import verified as verified_deletion
        c = self.config()
        if source_complete is not True:
            raise Blocked("complete configured source scope required")
        indexed = {sid(r["url"]):r for r in rows}
        if len(indexed) != len(rows) or any(not r.get("_body_hash") or not r.get("_page_last_edited_at") for r in rows):
            raise Blocked("unique full source observations required")
        selected = snapshot.get('selected_source_ids',c.get('source_ids',list(indexed)))
        if "source_ids" in c and set(indexed) != set(selected):
            raise Blocked("explicit source scope mismatch")
        tasks = self.targets(snapshot)
        media.check_registered(self, snapshot)
        result = []
        with self.transaction():
            pending = (self.blocking_pending(next(iter(indexed)))
                       if c.get('managed_only') and len(indexed) == 1 else self.status()['pending'])
            if pending:
                raise Blocked("pending intent: reconcile; never replay")
            pairs = {p["source_id"]:p for p in self.db.execute("SELECT * FROM pairs") if p['source_id'] in selected}
            if set(tasks) - {p["target_id"] for p in pairs.values()}:
                raise Blocked("unregistered target; never adopt by title")
            if set(pairs) - set(indexed):
                raise Blocked("source missing; deletion never propagates")
            for source_id, row in indexed.items():
                if verified_deletion(self, source_id):
                    raise Blocked('original Apple pairing was deleted; planning cannot recreate or reuse it')
                pair = pairs.get(source_id)
                enrollment = self.done_enrollment(source_id) if not pair else None
                if enrollment is not None and enrollment != row:
                    raise Blocked('historical source changed before its first pairing')
                import_done = enrollment is not None
                if not pair and row["Status"] not in c["active_statuses"] and not import_done:
                    continue
                system_zone = system_timezone(row, c)
                desired = projection(row,c)
                if import_done:
                    desired['completed'] = False
                before, kind = None, "create"
                if pair:
                    before = tasks.get(pair["target_id"])
                    if before is None:
                        raise Blocked("target missing; restore original ID or resolve explicitly")
                    previous, current = normalized(json.loads(pair["target"]),c), normalized(before,c)
                    old_source = json.loads(pair["source"])
                    if row["Status"] == c["archived_status"] and current["completed"]:
                        desired["completed"] = True
                    completion = not previous["completed"] and current["completed"]
                    other_changes = {k:v for k,v in current.items() if k!="completed"} != {
                        k:v for k,v in previous.items() if k!="completed"}
                    if other_changes and completion:
                        from role_structure import main_alarm_reduction
                        if main_alarm_reduction(self,source_id,json.loads(pair['target']),before):
                            other_changes = {k:v for k,v in current.items() if k not in ('completed','reminder','reminders')} != {k:v for k,v in previous.items() if k not in ('completed','reminder','reminders')}
                    if other_changes:
                        raise Blocked("target fields drifted; no silent overwrite")
                    if completion and not pair["retired"] and row["Status"] in c["active_statuses"]:
                        require_writeback(c, no_notion_writeback)
                        from reconciliation import ordinary
                        ordinary(row,before,snapshot.get('media',{}).get(before['id']))
                        if not equal_source(old_source,row):
                            raise Blocked("source drift conflicts with completion")
                        kind = "notion_complete"
                        desired = {"Status":"Done"}
                    else:
                        # Elapsed reminders remain recorded without being rescheduled.
                        due_keys=('date:Due:start','date:Due:end','date:Due:is_datetime','_reminder_plan')
                        rule=(row.get('_native_policy') or {}).get('recurrence')
                        old_rule=(old_source.get('_native_policy') or {}).get('recurrence')
                        ui_rule=self.db.execute('SELECT value FROM native_pairs WHERE source_id=?',(source_id,)).fetchone()
                        from reconciliation import source_values
                        same_due=False
                        if row['Status'] in c['active_statuses']:
                            old_date=source_values(old_source,c)['date'];new_date=source_values(row,c)['date']
                            same_due=all(old_date[k]==new_date[k] for k in ('start','end','timed'))
                        known_series=bool(old_rule)
                        advanced_series=known_series and same_due and current['native_due']!=projection(old_source,c)['native_due']
                        if row['Status'] in c['active_statuses'] and advanced_series and old_rule!=rule:
                            raise Blocked('advanced series recurrence change requires explicit current-period Due reconciliation; never reset the generated date')
                        if row['Status'] in c['active_statuses'] and advanced_series and old_source.get('_reminder_plan')!=row.get('_reminder_plan'):
                            raise Blocked('advanced series reminder plan requires explicit current-period Due reconciliation; never reset its generated date')
                        series_current=bool(rule) and (old_source.get('_native_policy') or {}).get('recurrence')==rule and (bool(before.get('recurrence')) or bool(ui_rule and json.loads(ui_rule[0]).get('recurrence')==rule))
                        # Retiring a series first clears native repeat through
                        # its UI intent. Its generated Due remains the current
                        # period's date even after that repeat proof is cleared.
                        if row['Status']==c['done_status'] or (row['Status']!=c['archived_status'] and old_rule and old_rule==rule and same_due and old_source.get('_reminder_plan')==row.get('_reminder_plan')):
                            desired['native_due']=current['native_due'];desired['native_day']=current['native_day'];desired['native_has_time']=current['native_has_time']
                            desired['due_kind']='time' if current['native_has_time'] else 'day' if current['native_due'] else None
                        same_native_date = all(current[k] == desired[k] for k in ('native_due', 'native_day', 'native_has_time'))
                        if all(old_source.get(k) == row.get(k) for k in due_keys) and row['Status'] in c['active_statuses']:
                            keep_alarms = series_current or same_native_date
                            if system_zone and not series_current and current['reminders'] != desired['reminders']:
                                # The local alarm can change even when the Due instant does not.
                                # Keep snoozes and elapsed alarms, including across a move west.
                                previous_write = self.db.execute(
                                    "SELECT desired FROM operations WHERE source_id=? AND state='verified' "
                                    "AND kind IN ('create','target_update') ORDER BY rowid DESC LIMIT 1",
                                    (source_id,)).fetchone()
                                last = json.loads(previous_write[0]) if previous_write else {}
                                if last.get('system_timezone') and last['system_timezone'] != system_zone:
                                    keep_alarms = (current['reminders'] != last.get('reminders') or
                                                   not any(datetime.fromisoformat(t) > datetime.now(timezone.utc)
                                                           for t in current['reminders']))
                            if keep_alarms:
                                desired["reminder"] = current["reminder"]
                                desired["reminders"] = current["reminders"]
                            if series_current:
                                for key in ('native_due', 'native_day', 'native_has_time'):
                                    desired[key] = current[key]
                        if row['Status'] == c['done_status'] and not rule and not old_rule:
                            preserve_history(desired, before, c,
                                preserve_body=old_source.get('_body_hash') == row.get('_body_hash'))
                        if current == observed(desired) and not (not desired.get('preserve_history') and desired['native_due'] is None and before.get('start_date') is not None):
                            self.db.execute("UPDATE pairs SET source=?,target=? WHERE source_id=?",(encoded(row),encoded(before),source_id))
                            continue
                        kind = "target_update"
                if system_zone and kind in ('create', 'target_update'):
                    desired['system_timezone'] = system_zone
                op = {"id":str(uuid.uuid4()),"source_id":source_id,"kind":kind,
                      "source":row,"desired":desired,"target_before":before}
                self.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
                    (op["id"],source_id,kind,encoded(row),encoded(desired),encoded(before)))
                result.append(op)
        required = [source_id for source_id, row in indexed.items()
                    if source_id in pairs or row['Status'] in c['active_statuses'] or self.done_enrollment(source_id)==row]
        return {"operations":result,"source_count":len(rows),"pairs":len(pairs),"media_required":required}

    def operation(self, op_id):
        r = self.db.execute("SELECT * FROM operations WHERE id=?",(op_id,)).fetchone()
        if not r:
            raise Blocked("unknown operation")
        op = dict(r)
        for k in ("source","desired","target_before"):
            op[k] = json.loads(op[k])
        return op

    def refresh_unissued_alarms(self, op, c):
        """Drop elapsed new alarms before any dispatch; persist the actual intended set."""
        if op['kind']=='notion_complete':
            return
        planned_zone = op['desired'].get('system_timezone')
        if planned_zone and planned_zone != zone_for('system').key:
            raise Blocked('Mac time zone changed after planning; replan only an unissued operation')
        fields=write_fields(op['desired'],op['target_before'],c)
        if 'remind_me_date' not in fields and 'reminder_dates' not in fields:
            return
        now=datetime.now(timezone.utc)
        old=observed(op['desired'])['reminders']
        remaining=[v for v in old if datetime.fromisoformat(v)>now]
        if remaining!=old:
            op['desired']['reminders']=remaining
            op['desired']['reminder']=remaining[0] if len(remaining)==1 else None
            self.db.execute('UPDATE operations SET desired=? WHERE id=?',(encoded(op['desired']),op['id']))

    def claim(self, op_id, source, snapshot, *, completion_resolution=None):
        c = self.config()
        tasks = self.targets(snapshot)
        with self.transaction():
            op = self.operation(op_id)
            if op['kind'] == TRASH_DELETION:
                raise Blocked('Apple deletion requires the explicitly authorized sync entry')
            if 'location' in op['desired']:
                raise Blocked('native Location write is unavailable; reconcile without replay')
            if op['kind'] == 'notion_complete':
                require_writeback(self.config())
            if op['kind'] == 'notion_update':
                raise Blocked('Notion field updates require reconciliation.claim')
            if op['kind'] == 'native_media':
                return media.claim(self, op, source, snapshot)
            media.check_registered(self, snapshot)
            if op["state"] != "prepared":
                raise Blocked("already claimed; never replay")
            if op['source_id'] not in snapshot.get('selected_source_ids',[op['source_id']]):
                raise Blocked('operation source absent from selected snapshot')
            if source != op["source"]:
                raise Blocked("source changed before write")
            before = op["target_before"]
            if before and tasks.get(before["id"]) != before:
                raise Blocked("target changed before write")
            if op['desired'].get('historical_clear'):
                import completion_history
                completion_history.validate_claim(self, op, source, before, snapshot, completion_resolution)
            if op['desired'].get('historical_day'):
                info = snapshot.get('media',{}).get(before['id'],{})
                if (info.get('url'),info.get('parent_count'),info.get('parent_urls'),
                        info.get('child_count'),info.get('child_urls')) != (before['url'],0,[],0,[]):
                    raise Blocked('historical date target structure changed before write')
            if (op['kind']=='target_update' and before and not before['completed']
                    and op['desired']['completed'] and self.done_enrollment(op['source_id'])==source):
                info = snapshot.get('media',{}).get(before['id'],{})
                if (info.get('parent_count'),info.get('parent_urls'),
                        info.get('child_count'),info.get('child_urls')) != (0,[],0,[]):
                    raise Blocked('historical completion requires a freshly verified flat Apple item')
            if not before and any(source_link(t['url']) == source_link(op['desired']['url']) for t in tasks.values()):
                raise Blocked("source already has a target; reconcile")
            if op['kind']!='notion_complete':
                self.refresh_unissued_alarms(op,c)
            if op['desired'].get('historical_clear'):
                self.db.execute("UPDATE operations SET state='sent',receipt=? WHERE id=?",
                                (encoded({'historical_authorization': completion_resolution}), op_id))
            else:
                self.db.execute("UPDATE operations SET state='sent' WHERE id=?",(op_id,))
        if op["kind"] == "notion_complete":
            return {"page_id":op["source_id"],"command":"update_properties","properties":{"Status":"Done"}}
        return {"action":"create" if op["kind"]=="create" else "update","provider":c.get('provider','applescript'),"account_id":c["account_id"],"list_id":c["list_id"],
                "id":before["id"] if before else None,"expected":before,"timezone":zone_for(c['timezone']).key,
                "desired":write_fields(op['desired'],before,c)}

    def dispatch(self, op_id, shortcut_id=None, *, completion_resolution=None):
        if self.operation(op_id)['kind'] == TRASH_DELETION:
            raise Blocked('Apple deletion requires the explicitly authorized sync entry')
        if shortcut_id is not None:
            try:
                return media.dispatch_silent(self, op_id, shortcut_id)
            except BaseException:
                # Only this call's pre-dispatch failure can release the claim.
                # Once the persisted dispatch flag is consumed, even a timeout
                # must remain unresolved and must never become replayable.
                with self.transaction():
                    self.db.execute("UPDATE operations SET state='prepared' WHERE id=? "
                                    "AND kind='native_media' AND state='sent' AND dispatched=0", (op_id,))
                raise
        with self.transaction():
            op = self.operation(op_id)
            if 'location' in op['desired']:
                raise Blocked('native Location write is unavailable; reconcile without replay')
            if op['kind'] == 'native_media':
                return media.dispatch(self, op)
            if op["state"]!="sent" or op["dispatched"] or op["kind"]=="notion_complete":
                raise Blocked("not dispatchable; never replay")
            historical = op['desired'].get('historical_clear')
            if historical and (completion_resolution != historical or
                    json.loads(op['receipt'] or '{}').get('historical_authorization') != historical):
                raise Blocked('historical disposition must be dispatched with its original authorization')
            self.refresh_unissued_alarms(op,self.config())
            fields=write_fields(op['desired'],op['target_before'],self.config())
            c, before = self.config(), op["target_before"]
            q = {"action":"create" if op["kind"]=="create" else "update","provider":c.get('provider','applescript'),"account_id":c["account_id"],"list_id":c["list_id"],
                 "operation_id":op_id,"id":before["id"] if before else None,"expected":before,"desired":fields,
                 "timezone":zone_for(c['timezone']).key,
                 "preserve_native_features":bool(op['source'].get('_native_policy'))}
            receipt=json.loads(op['receipt'] or '{}')
            receipt.update(native_request_fields=fields,issued_at=datetime.now(timezone.utc).isoformat(),**native_result.manifest(q))
            self.db.execute("UPDATE operations SET dispatched=1,receipt=? WHERE id=?",(encoded(receipt),op_id))
        try:
            result = getattr(self, 'native_runner', native)(q)
        except BaseException as e:
            self.db.execute("UPDATE operations SET state='unknown',receipt=? WHERE id=? "
                            "AND state IN ('sent','unknown')",(encoded({**receipt,"error":str(e)}),op_id))
            raise
        return native_result.accept_live(self,op_id,q,result)

    def verify(self, op_id, source, snapshot, *, require_creation_receipt=False):
        c, tasks = self.config(), self.targets(snapshot)
        with self.transaction():
            op = self.operation(op_id)
            if op['kind'] == TRASH_DELETION:
                raise Blocked('Apple deletion requires its exact native absence readback')
            if op['kind'] == 'native_media':
                return media.verify(self, op, source, snapshot)
            media.check_registered(self, snapshot)
            if op["state"] not in ("sent","unknown"):
                raise Blocked("issued operation required")
            if op['source_id'] not in snapshot.get('selected_source_ids',[op['source_id']]):
                raise Blocked('operation source absent from selected snapshot')
            if not equal_source(op["source"],source,op["kind"]=="notion_complete"):
                raise Blocked("source changed outside accepted Status mutation")
            if op["target_before"]:
                task = tasks.get(op["target_before"]["id"])
            else:
                marker = source_link(op['desired']['url'])
                candidates = [t for t in tasks.values() if source_link(t['url']) == marker]
                if len(candidates)!=1:
                    raise Blocked("creation has zero/multiple matches; never resend")
                task = candidates[0]
                receipt = json.loads(op['receipt'] or '{}')
                if require_creation_receipt and not receipt.get('id'):
                    raise Blocked('creation has no verified native identity receipt; retain unknown')
                if receipt.get('id') and task['id'] != receipt['id']:
                    raise Blocked('created target ID differs from receipt; never pair a replacement')
            if not task or not isinstance(task.get("id"),str) or not task["id"]:
                raise Blocked("original target missing")
            if op["kind"]=="notion_complete":
                if task != op["target_before"] or not task["completed"]:
                    raise Blocked("completion target changed during Notion write")
            elif normalized(task,c)!=observed(op["desired"]):
                raise Blocked("target readback differs")
            if op['desired'].get('historical_day') and task.get('completion_date')!=op['target_before'].get('completion_date'):
                raise Blocked('historical date changed the original completion timestamp')
            if op['desired'].get('historical_clear'):
                import completion_history
                receipt = json.loads(op['receipt'] or '{}')
                if (not op['dispatched'] or 'native_request_fields' not in receipt
                        or receipt.get('historical_authorization') != op['desired']['historical_clear']):
                    raise Blocked('historical disposition was not issued with its original authorization')
                completion_history.verify_clear(self, op, source, task, snapshot)
            if (source['Status']==c['archived_status'] and op['target_before']
                and op['target_before']['completed'] and op['desired'].get('completed')
                and task.get('completion_date')!=op['target_before'].get('completion_date')):
                raise Blocked('archival changed the existing completion timestamp')
            if op['desired'].get('preserve_history'):
                old = op['target_before']
                keys = ('due_date','allday_due_date','due_components','start_date','alarms','remind_me_date')
                if any(task.get(key) != old.get(key) for key in keys) or (old['completed'] and task.get('completion_date') != old.get('completion_date')):
                    raise Blocked('completed history changed during core write')
            if op['kind']!='notion_complete' and op['desired']['native_due'] is None:
                if date_clear_intent(op,op['target_before'],c):
                    if task.get('start_date') is not None or task.get('due_components') is not None:
                        raise Blocked('date cancellation left native date components or a start anchor; preserve unknown')
                elif op['target_before'] and task.get('start_date')!=op['target_before'].get('start_date'):
                    raise Blocked('unowned native start change; original payload did not prove Dateclear')
            if op['target_before'] and task.get('recurrence',[])!=op['target_before'].get('recurrence',[]):
                raise Blocked('core write altered recurrence rules')
            if op['target_before'] and [a.get('geofence') for a in task.get('alarms',[]) if a.get('geofence')]!=[a.get('geofence') for a in op['target_before'].get('alarms',[]) if a.get('geofence')]:
                raise Blocked('core write altered location triggers')
            self.db.execute("INSERT INTO pairs VALUES(?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET source=excluded.source,target=excluded.target,retired=excluded.retired",
                (op["source_id"],task["id"],encoded(source),encoded(task),int(source["Status"]==c["archived_status"])))
            self.db.execute("UPDATE operations SET state='verified' WHERE id=?",(op_id,))
            import reconciliation
            reconciliation.acknowledge_core(self,self.operation(op_id),source,snapshot)
        return {"id":op_id,"state":"verified","target_id":task["id"]}

    def accept_relocation(self, q):
        """Record a user-authorized move only after its native receipt and independent readback."""
        with self.transaction():
            c=self.config()
            if self.status()['pending']:
                raise Blocked('resolve pending intent before relocation')
            pair=self.db.execute('SELECT * FROM pairs WHERE source_id=?',(q['source_id'],)).fetchone()
            if not pair or self.db.execute('SELECT COUNT(*) FROM pairs').fetchone()[0]!=1:
                raise Blocked('relocation currently requires one exact registered source')
            if c.get('source_ids')!=[q['source_id']] or c['list_id']==q['destination_list_id']:
                raise Blocked('relocation requires exact source scope and a different destination')
            before,after,receipt=q['before'],q['after'],q['receipt']
            if json.loads(pair['source'])!=q['source'] or pair['target_id']!=before['id']:
                raise Blocked('relocation source or identity drift')
            if normalized(json.loads(pair['target']),c)!=normalized(before,c):
                raise Blocked('relocation target drift')
            new={**c,'list_id':q['destination_list_id'],'managed_only':True}
            if receipt.get('before')!=before or receipt.get('after')!=after or after['list_id']!=new['list_id']:
                raise Blocked('move receipt and independent readback differ')
            if source_link(after['url'])!=source_link(before['url']) or after['body']!=projection(q['source'],new)['body']:
                raise Blocked('relocation task link or notes differ')
            ignored={'id','external_id','list_id','body','modification_date'}
            if {k:v for k,v in before.items() if k not in ignored}!={k:v for k,v in after.items() if k not in ignored}:
                raise Blocked('move changed protected reminder fields')
            normalized(after,new)
            op_id=str(uuid.UUID(q['operation_id']))
            self.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?,1,?)',
                (op_id,q['source_id'],'relocate',encoded(q['source']),encoded(new),encoded(before),'verified',encoded(receipt)))
            self.db.execute('UPDATE config SET value=? WHERE id=1',(encoded(new),))
            self.db.execute('UPDATE pairs SET target_id=?,target=? WHERE source_id=?',(after['id'],encoded(after),q['source_id']))
        return {'state':'verified','target_id':after['id'],'config':new}

    def cancel(self, op_id):
        with self.transaction():
            if self.operation(op_id)["state"]!="prepared":
                raise Blocked("cannot cancel an issued operation")
            self.db.execute("UPDATE operations SET state='cancelled' WHERE id=?",(op_id,))
        return {"state":"cancelled"}

    def resolve_location_no_effect(self, q):
        """Close an ended Location-only call with proven no effect; never retry it.

        This is not a successful Location verification or a generic cancellation
        of an uncertain write. All source, core and native media evidence must
        agree, and the provider failure is persisted with the original receipt.
        """
        with self.transaction():
            c = self.config()
            op = self.operation(q['id'])
            if c.get('provider') != 'eventkit' or op['kind'] != 'target_update' or op['state'] not in ('sent', 'unknown') or not op['dispatched']:
                raise Blocked('issued EventKit Location-only operation required')
            if [r['id'] for r in self.status()['pending']] != [op['id']]:
                raise Blocked('resolve other pending intents first')
            if q.get('execution_stopped') is not True or not q.get('stop_evidence'):
                raise Blocked('positive ended-execution evidence required; timeout is insufficient')
            source = q['source']
            if source != op['source']:
                raise Blocked('source changed; no-effect resolution refused')
            pair = self.db.execute('SELECT * FROM pairs WHERE source_id=?', (op['source_id'],)).fetchone()
            before = op['target_before']
            if not pair or pair['target_id'] != before['id'] or json.loads(pair['source']) != source:
                raise Blocked('original pairing and source baseline required')
            desired = dict(op['desired'])
            address = desired.pop('location', None)
            if not isinstance(address, str) or not address or before.get('location') != '' or observed(desired) != normalized(before, c):
                raise Blocked('only a nonempty Location-only attempt from an observed empty field can resolve')
            receipt = json.loads(op['receipt'] or '{}')
            comparable = lambda value: {k: v for k, v in value.items() if k != 'modification_date'}
            if comparable(receipt) != comparable(before):
                raise Blocked('original successful-return receipt must prove unchanged fields')
            tasks = self.targets(q['snapshot'])
            current = tasks.get(before['id'])
            if not current or 'location' not in current or comparable(current) != comparable(before):
                raise Blocked('fresh target differs from original; preserve unknown outcome')
            baseline = self.db.execute('SELECT * FROM media_pairs WHERE source_id=?', (op['source_id'],)).fetchone()
            if not baseline or baseline['target_id'] != before['id'] or json.loads(baseline['actual']) != media.read_media(q['snapshot'], before['id']):
                raise Blocked('fresh native images and tags must equal the registered baseline')
            read_at = q['snapshot']['media'][before['id']]['observed_at']
            if not receipt.get('modification_date') or instant(read_at) <= instant(receipt['modification_date']):
                raise Blocked('independent observation must follow the ended native call')
            block = {'operation_id': op['id'], 'reason': 'EventKit save did not retain Location', 'retry': False}
            new = {**c, 'native_location_write_blocked': block}
            evidence = {'resolution': 'no_effect', 'native_result': receipt, 'evidence': q,
                        'capability': 'unsupported', 'no_replay': True}
            self.db.execute("UPDATE operations SET state='cancelled',receipt=? WHERE id=?", (encoded(evidence), op['id']))
            self.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?,1,?)',
                            (str(uuid.uuid4()), 'capability', 'native_location_disabled', encoded(c), encoded(new), 'null', 'verified', encoded(block)))
            self.db.execute('UPDATE config SET value=? WHERE id=1', (encoded(new),))
        return {'state': 'NO_EFFECT', 'id': op['id'], 'native_location': 'unsupported',
                'retry_write': False, 'pending': self.status()['pending']}

    def status(self):
        return {"pairs":self.db.execute("SELECT COUNT(*) FROM pairs").fetchone()[0],
                "pending":[dict(r) for r in self.db.execute("SELECT id,source_id,kind,state,dispatched FROM operations WHERE state IN ('prepared','sent','unknown')")]}

    def blocking_pending(self, source_id, *, allowlist_write=False):
        """Keep task-local operations independent when their persisted scope proves it."""
        pending = self.status()['pending']
        if not pending:
            return pending
        config = self.config()
        if config.get('provider') != 'eventkit' or not config.get('managed_only'):
            return pending
        return [item for item in pending if item['source_id'] == source_id
                or not self._independent_pending(item, config, allowlist_write)]

    def _independent_pending(self, item, config, allowlist_write):
        other = item['source_id']
        kind = item['kind']
        if other not in config['source_ids'] or kind not in TASK_OPERATIONS | {'allow_source'}:
            return False
        try:
            op = self.operation(item['id'])
            source, desired, before = op['source'], op['desired'], op['target_before']
            link = 'https://app.notion.com/p/' + other.replace('-', '')
            if kind == 'allow_source':
                list_id = config['list_id']
                managed = source['managed_sources']
                sources = managed[list_id]
                return (not allowlist_write and source['account_id'] == config['account_id']
                        and list_id in source['list_ids'] and isinstance(sources, list) and link not in sources
                        and desired == {**source, 'managed_sources': {**managed, list_id: [*sources, link]}})

            if sid(source['url']) != other or not isinstance(desired, dict):
                return False
            if kind in {'create', 'target_update', 'native_media'} and desired.get('url') != link:
                return False
            pair = self.db.execute('SELECT target_id FROM pairs WHERE source_id=?', (other,)).fetchone()
            if kind == 'create':
                return before is None and pair is None
            if (not pair or before['id'] != pair['target_id'] or before['url'] != link
                    or before['account_id'] != config['account_id'] or before['list_id'] != config['list_id']):
                return False

            receipt = json.loads(op['receipt'] or '{}')
            if kind == 'target_update':
                return not (desired.get('historical_clear') or desired.get('historical_day')
                            or receipt.get('recovery_evidence') or source.get('_native_policy')
                            or before.get('recurrence')
                            or (desired.get('completed') != before.get('completed')
                                and (source.get('_parent_task') or source.get('_child_tasks'))))
            if kind == 'native_media':
                # The shortcut selects by visible fields. Only an existing exact
                # URL guards it against matching a different, newly created item.
                return (before['_media']['url'] == link
                        and not {'qa_executor', 'url_continuation', 'image_continuation'}.intersection(receipt)
                        and receipt.get('packet', {}).get('execution') in (None, 'shortcuts_cli_once'))
            return True
        except (ValueError, KeyError, TypeError, AttributeError):
            return False


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db")
    parser.add_argument("--input")
    parser.add_argument("--output")
    parser.add_argument("command",choices=["native","init","plan","claim","dispatch","verify","cancel","status","config","extract","snapshot-request","accept-relocation","propose-reminders","enroll","authorize-enrolled","verify-allowlist","enable-multi","prepare-test-recovery","media-assets","media-plan","media-resolve-unchanged"])
    a=parser.parse_args()
    reserved=None
    b=None
    try:
        reserved=reserve_output(a.output,[a.input],a.db)
        q=json.loads(sys.stdin.read() if a.input == '-' else Path(a.input).read_text()) if a.input else {}
        if a.command=="native":
            if q.get('action') in ('create','create_preparation','update','delete_reminder'):
                raise Blocked('task writes must use plan/claim/dispatch/verify; direct native writes are disabled')
            result=native(q)
        elif a.command=="extract": result=[source_row(p,q["source_ds"]) for p in q["pages"]]
        elif a.command=="propose-reminders": result=propose(q['source'],q.get('task_type'),q.get('timezone','system'))
        else:
            if not a.db: raise Blocked("--db required")
            b=Bridge(a.db)
            if a.command=="init": result=b.initialize(q)
            elif a.command=="media-assets": result=media.assets(b,q)
            elif a.command=="media-plan": result=media.plan(b,q)
            elif a.command=="media-resolve-unchanged": result=media.resolve_unchanged(b,q)
            elif a.command=="plan": result=b.plan(q["rows"],q["snapshot"],q.get("source_complete"))
            elif a.command=="claim": result=b.claim(q["id"],q["source"],q["snapshot"])
            elif a.command=="dispatch":
                shortcut_id=q.get("shortcut_id")
                if b.operation(q['id'])['kind']=='native_media' and shortcut_id is None:
                    import shortcuts_io
                    try: shortcut_id=shortcuts_io.installed_id()
                    except (OSError,ValueError,KeyError) as error:
                        raise Blocked('install the reusable shortcut and save its identifier before native media dispatch') from error
                result=b.dispatch(q["id"],shortcut_id)
            elif a.command=="verify": result=b.verify(q["id"],q["source"],q["snapshot"])
            elif a.command=="cancel": result=b.cancel(q["id"])
            elif a.command=="snapshot-request": result=b.snapshot_request(q.get('source_ids'))
            elif a.command=="accept-relocation": result=b.accept_relocation(q)
            elif a.command=="enroll": result=b.enroll(q)
            elif a.command=="authorize-enrolled": result=b.authorize_enrolled(q)
            elif a.command=="verify-allowlist": result=b.verify_allowlist(q)
            elif a.command=="enable-multi": result=b.enable_multi(q)
            elif a.command=="prepare-test-recovery": result=b.prepare_test_recovery(q)
            elif a.command=="config": result=b.config()
            else: result=b.status()
        if a.output:
            save_output(result,a.output,reserved)
            print(encoded({"output":str(Path(a.output)),"operations":len(result.get("operations",[])) if isinstance(result,dict) else None}))
        else: print(encoded(result))
    except (ValueError,OSError,sqlite3.IntegrityError,subprocess.TimeoutExpired) as e:
        print(encoded({"state":"BLOCKED","reason":str(e)}));raise SystemExit(2)
    finally:
        if reserved is not None: reserved.unlink(missing_ok=True)
        if b is not None: b.db.close()


if __name__=="__main__":
    main()
