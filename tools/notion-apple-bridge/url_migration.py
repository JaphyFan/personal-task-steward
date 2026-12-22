"""Explicit one-time conversion of registered reminder identities to URL.

The first write only adds the API URL. A native-fields intent then sets the
visible URL, and a field-only intent clears notes without consuming pending
completion changes. No legacy fallback exists in ordinary sync.
"""
import argparse
from datetime import datetime, timezone
import json
import re
import uuid

from bridge import Bridge, Blocked, encoded, native, sid, source_row


def business(source):
    return {k:v for k,v in source.items() if k != '_page_last_edited_at'}


def unchanged(target):
    return {k:v for k,v in target.items() if k not in {'modification_date', 'url', 'list_name'}}


def same_baseline(current, baseline):
    """Allow a pending completion, but never consume it during field migration."""
    def fields(target):
        return {**{k:v for k,v in unchanged(target).items() if k not in {'completed','completion_date','location'}},
                'location':target.get('location') or ''}
    return fields(current)==fields(baseline) and (
        (current['completed']==baseline['completed'] and current.get('completion_date')==baseline.get('completion_date'))
        or (not baseline['completed'] and current['completed']))


def save_baseline(b, source_id, current):
    old=json.loads(b.db.execute('SELECT target FROM pairs WHERE source_id=?',(source_id,)).fetchone()[0])
    kept={**current,'completed':old['completed'],'completion_date':old.get('completion_date')}
    b.db.execute('UPDATE pairs SET target=? WHERE source_id=?',(encoded(kept),source_id))


def prepare(b, source, before):
    source_id = sid(source['url'])
    link = 'https://app.notion.com/p/' + source_id.replace('-', '')
    c = b.config()
    with b.transaction():
        if b.status()['pending']:
            raise Blocked('resolve pending intent before URL migration')
        pair = b.db.execute('SELECT * FROM pairs WHERE source_id=?', (source_id,)).fetchone()
        if not pair or (before.get('id'), before.get('account_id'), before.get('list_id')) != (
                pair['target_id'], c['account_id'], c['list_id']):
            raise Blocked('migration requires the original registered target')
        if business(source) != business(json.loads(pair['source'])):
            raise Blocked('source business drift; migration cannot advance its baseline')
        if not same_baseline(before,json.loads(pair['target'])):
            raise Blocked('registered target drift; preserve existing fields')
        links = re.findall(r'^(?:Notion: )?(https://app\.notion\.com/p/[0-9a-f]{32})$', before['body'], re.M)
        if links != [link] or before.get('url') not in (None, '', link):
            raise Blocked('legacy source link or existing URL conflicts')
        op_id = str(uuid.uuid4())
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
            (op_id, source_id, 'url_migration', encoded(source), encoded({'url':link}), encoded(before)))
    return b.operation(op_id)


def request(b, action, target):
    return {**{k:b.config()[k] for k in ('provider', 'account_id', 'list_id')},
            'action':action, 'id':target['id']}


def apply(b, op_id, source, before):
    with b.transaction():
        op = b.operation(op_id)
        if op['kind'] != 'url_migration' or op['state'] != 'prepared' or op['dispatched']:
            raise Blocked('migration already issued; read back, never replay')
        if source != op['source'] or before != op['target_before']:
            raise Blocked('source or target changed before migration')
        b.db.execute("UPDATE operations SET state='unknown',dispatched=1,receipt=? WHERE id=?",
            (encoded({'issued_at':datetime.now(timezone.utc).isoformat()}), op_id))
    result = native({**request(b, 'migrate_url', before), 'expected':before, 'desired':op['desired']})
    b.db.execute('UPDATE operations SET receipt=? WHERE id=?', (encoded({'execution':result}), op_id))
    return {'state':'READBACK_REQUIRED', 'operation_id':op_id}


def settle(b, op_id, source):
    op = b.operation(op_id)
    if op['kind'] != 'url_migration' or op['state'] not in ('unknown', 'verified') or not op['dispatched']:
        raise Blocked('an issued URL migration is required')
    if source != op['source']:
        raise Blocked('source changed during migration')
    after = native(request(b, 'migration_get', op['target_before']))
    if after.get('url') != op['desired']['url'] or unchanged(after) != unchanged(op['target_before']):
        raise Blocked('URL migration readback differs; notes and intent retained')
    with b.transaction():
        pair = b.db.execute('SELECT * FROM pairs WHERE source_id=?', (op['source_id'],)).fetchone()
        expected = after if op['state'] == 'verified' else op['target_before']
        if not pair or pair['target_id'] != after['id'] or not same_baseline(expected,json.loads(pair['target'])):
            raise Blocked('pair changed during migration')
        save_baseline(b,op['source_id'],after)
        receipt = {'dispatch':json.loads(op['receipt'] or '{}'), 'readback':after,
                   'observed_at':datetime.now(timezone.utc).isoformat()}
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?", (encoded(receipt), op_id))
    return {'state':'URL_STAGED', 'operation_id':op_id, 'target_id':after['id'],
            'next':'visible-plan/visible-apply/visible-settle, then notes-plan/notes-apply/notes-settle'}


def visible_plan(b, source, shortcut_id):
    """Upgrade only the URL component of the registered native-field baseline."""
    from workflow import Workflow
    import media
    source_id=sid(source['url'])
    snapshot=Workflow(b,shortcut_id).snapshot(source_id)
    tasks=b.targets(snapshot)
    with b.transaction():
        if b.status()['pending']:
            raise Blocked('resolve pending intent before visible URL migration')
        pair=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(source_id,)).fetchone()
        before=tasks.get(pair['target_id']) if pair else None
        if not before or business(source)!=business(json.loads(pair['source'])):
            raise Blocked('source business or original target changed')
        if not same_baseline(before,json.loads(pair['target'])) or before['url']!=source['url']:
            raise Blocked('target fields drifted before visible URL migration')
        actual=media.read_media(snapshot,before['id'])
        old=b.db.execute('SELECT actual FROM media_pairs WHERE source_id=? AND target_id=?',(source_id,before['id'])).fetchone()
        baseline=json.loads(old['actual']) if old else {'tags':[],'images':[]}
        if {k:v for k,v in baseline.items() if k!='url'}!={k:v for k,v in actual.items() if k!='url'}:
            raise Blocked('native tags/images drifted; preserve them')
        if actual['url'] not in ('',before['url']):
            raise Blocked('visible URL conflicts')
        wanted={**actual,'url':before['url']}
        op_id=str(uuid.uuid4())
        if actual==wanted:
            b.db.execute('INSERT OR REPLACE INTO media_pairs VALUES(?,?,?)',(source_id,before['id'],encoded(actual)))
            b.db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,0,?)",(op_id,source_id,'url_migration_evidence',encoded(source),encoded(wanted),encoded(before),'verified',encoded(snapshot)))
            return {'state':'URL_VERIFIED','target_id':before['id']}
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
            (op_id,source_id,'native_media',encoded(source),encoded(wanted),encoded({**before,'_media':actual})))
    return b.operation(op_id)


def resolve_cancelled_visible(b, op_id, source, snapshot, stop_evidence):
    """Close a stopped, URL-only invocation with no field effect, retaining its audit."""
    import media
    with b.transaction():
        op=b.operation(op_id)
        receipt=json.loads(op['receipt'] or '{}')
        before=op['target_before'] or {}
        old_media=before.get('_media',{})
        if (op['kind']!='native_media' or op['state']!='unknown' or not op['dispatched']
                or not receipt.get('execution_error') or not isinstance(stop_evidence,dict)
                or not stop_evidence.get('proof') or not stop_evidence.get('stopped_at') or source!=op['source']
                or old_media.get('url')!='' or op['desired']!={**old_media,'url':source['url']}):
            raise Blocked('stopped URL-only migration and unchanged source required')
        after=b.targets(snapshot).get(before['id'])
        expected={k:v for k,v in before.items() if k not in {'_media','modification_date'}}
        if not after or {k:v for k,v in after.items() if k!='modification_date'}!=expected:
            raise Blocked('native fields changed; preserve unknown intent')
        observed=snapshot.get('media',{}).get(before['id'],{})
        if media.read_media(snapshot,before['id'])!=old_media:
            raise Blocked('native URL, tags or images changed')
        try:
            issued,stopped,at=[datetime.fromisoformat(v.replace('Z','+00:00')) for v in
                (receipt['issued_at'],stop_evidence['stopped_at'],observed['observed_at'])]
        except (ValueError,TypeError,AttributeError) as error:
            raise Blocked('timestamped execution stop and observation required') from error
        if any(v.tzinfo is None for v in (issued,stopped,at)) or not issued < stopped < at:
            raise Blocked('independent observation must follow confirmed execution stop')
        receipt['no_effect_resolution']={'stop_evidence':stop_evidence,'readback':snapshot,
            'only_ignored_field':'modification_date'}
        b.db.execute("UPDATE operations SET state='cancelled',receipt=? WHERE id=?",(encoded(receipt),op_id))
    return {'state':'NO_EFFECT','operation_id':op_id,'retry_original':False}


def verify_visible(b, op_id, source, snapshot):
    """Verify field-only migration without consuming an unsynchronized completion."""
    import media
    with b.transaction():
        op=b.operation(op_id);before=op['target_before'];receipt=json.loads(op['receipt'] or '{}')
        if op['kind']!='native_media' or op['state']!='unknown' or not op['dispatched'] or source!=op['source']:
            raise Blocked('issued visible URL migration required')
        if op['desired']!={**before['_media'],'url':source['url']}:
            raise Blocked('migration may change only the visible URL')
        after=b.targets(snapshot).get(before['id'])
        if not after or {k:v for k,v in after.items() if k!='modification_date'}!={k:v for k,v in before.items() if k not in {'modification_date','_media'}}:
            raise Blocked('core changed during native URL write')
        obs=snapshot['media'][after['id']]
        if media.read_media(snapshot,after['id'])!=op['desired'] or datetime.fromisoformat(obs['observed_at'].replace('Z','+00:00'))<=datetime.fromisoformat(receipt['issued_at'].replace('Z','+00:00')):
            raise Blocked('fresh native URL, tags and images verification required')
        pair=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(op['source_id'],)).fetchone()
        if not pair or pair['target_id']!=after['id'] or not same_baseline(after,json.loads(pair['target'])):
            raise Blocked('pair changed during native URL migration')
        b.db.execute('INSERT OR REPLACE INTO media_pairs VALUES(?,?,?)',(op['source_id'],after['id'],encoded(op['desired'])))
        save_baseline(b,op['source_id'],after)
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",(encoded({'dispatch':receipt,'readback':obs}),op_id))
    return {'state':'URL_VERIFIED','operation_id':op_id,'target_id':after['id']}


def notes_plan(b, source, snapshot):
    from bridge import projection
    import media
    source_id=sid(source['url'])
    with b.transaction():
        if b.status()['pending']:
            raise Blocked('resolve pending intent before notes migration')
        pair=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(source_id,)).fetchone()
        before=b.targets(snapshot).get(pair['target_id']) if pair else None
        if not before or business(source)!=business(json.loads(pair['source'])) or not same_baseline(before,json.loads(pair['target'])):
            raise Blocked('source, target or pairing drift before notes migration')
        actual=media.read_media(snapshot,before['id'])
        if actual['url']!=before['url'] or before['url']!=source['url']:
            raise Blocked('verify both URLs before removing the old notes link')
        body=projection(source,b.config())['body']
        if before['body']==body:
            return {'state':'FIELDS_MIGRATED','target_id':before['id']}
        op_id=str(uuid.uuid4())
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
            (op_id,source_id,'url_notes_migration',encoded(source),encoded({'body':body,'_media':actual}),encoded(before)))
    return b.operation(op_id)


def notes_apply(b, op_id, source, snapshot):
    import media
    with b.transaction():
        op=b.operation(op_id);before=op['target_before']
        if op['kind']!='url_notes_migration' or op['state']!='prepared' or op['dispatched'] or source!=op['source']:
            raise Blocked('prepared field-only notes migration required; never replay')
        if b.targets(snapshot).get(before['id'])!=before or media.read_media(snapshot,before['id'])!=op['desired']['_media']:
            raise Blocked('target or native fields changed before notes write')
        b.db.execute("UPDATE operations SET state='unknown',dispatched=1,receipt=? WHERE id=?",
            (encoded({'issued_at':datetime.now(timezone.utc).isoformat()}),op_id))
    result=native({**request(b,'update',before),'expected':before,'desired':{'body':op['desired']['body']}})
    b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded({'execution':result}),op_id))
    return {'state':'READBACK_REQUIRED','operation_id':op_id}


def notes_settle(b, op_id, source, snapshot):
    import media
    with b.transaction():
        op=b.operation(op_id);before=op['target_before']
        if op['kind']!='url_notes_migration' or op['state']!='unknown' or not op['dispatched'] or source!=op['source']:
            raise Blocked('issued field-only notes migration required')
        after=b.targets(snapshot).get(before['id'])
        expected={**before,'body':op['desired']['body']}
        if not after or {k:v for k,v in after.items() if k!='modification_date'}!={k:v for k,v in expected.items() if k!='modification_date'}:
            raise Blocked('notes migration changed other target fields')
        if media.read_media(snapshot,after['id'])!=op['desired']['_media']:
            raise Blocked('native URL, tags or images changed during notes migration')
        pair=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(op['source_id'],)).fetchone()
        if not pair or pair['target_id']!=after['id'] or not same_baseline(before,json.loads(pair['target'])):
            raise Blocked('pair drift during notes migration')
        save_baseline(b,op['source_id'],after)
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",
            (encoded({'dispatch':json.loads(op['receipt'] or '{}'),'readback':snapshot}),op_id))
    return {'state':'FIELDS_MIGRATED','operation_id':op_id,'target_id':after['id'],
            'completion_baseline':'preserved_for_later_sync'}


def main():
    from pathlib import Path
    from workflow import existing_registry
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=['plan','apply','settle','visible-plan','visible-apply','visible-settle','notes-plan','notes-apply','notes-settle'])
    p.add_argument('--db', required=True)
    p.add_argument('--input', required=True)
    p.add_argument('--operation-id')
    p.add_argument('--shortcut-id')
    args = p.parse_args()
    b = Bridge(existing_registry(args.db))
    try:
        page = json.loads(Path(args.input).read_text())['page']
        source = source_row(page, b.config()['source_ds'])
        pair = b.db.execute('SELECT target_id FROM pairs WHERE source_id=?', (sid(source['url']),)).fetchone()
        if not pair:
            raise Blocked('source is not paired')
        if args.command.startswith('notes-'):
            from workflow import Workflow
            snapshot=Workflow(b,args.shortcut_id).snapshot(sid(source['url']))
            result=notes_plan(b,source,snapshot) if args.command=='notes-plan' else (
                notes_apply(b,args.operation_id,source,snapshot) if args.command=='notes-apply' else notes_settle(b,args.operation_id,source,snapshot))
        elif args.command.startswith('visible-'):
            from workflow import Workflow
            import shortcuts_io
            shortcut_id=args.shortcut_id or shortcuts_io.installed_id()
            if args.command=='visible-plan':
                result=visible_plan(b,source,shortcut_id)
            elif args.command=='visible-apply':
                b.claim(args.operation_id,source,Workflow(b,shortcut_id).snapshot(sid(source['url'])))
                result=b.dispatch(args.operation_id,shortcut_id)
            else:
                result=verify_visible(b,args.operation_id,source,Workflow(b,shortcut_id).snapshot(sid(source['url'])))
        elif args.command == 'settle':
            result = settle(b, args.operation_id, source)
        else:
            before = native(request(b, 'migration_get', {'id':pair['target_id']}))
            result = prepare(b, source, before) if args.command == 'plan' else apply(b, args.operation_id, source, before)
        print(encoded(result))
    finally:
        b.db.close()


if __name__ == '__main__':
    main()
