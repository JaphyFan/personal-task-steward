"""Native Shortcuts fields using the existing registry and one-shot operations.

The dispatcher persists its intent before a single Shortcuts invocation.
A separate readback is required; timeouts must never trigger a retry.
"""
import hashlib
import json
from pathlib import Path
import re
import uuid
from datetime import datetime, timezone
from task_details import tags


def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS media_assets (
      source_id TEXT NOT NULL, source_key TEXT NOT NULL,
      digest TEXT NOT NULL, path TEXT NOT NULL,
      PRIMARY KEY(source_id, source_key));
    CREATE TABLE IF NOT EXISTS media_pairs (
      source_id TEXT PRIMARY KEY, target_id TEXT UNIQUE NOT NULL,
      actual TEXT NOT NULL);
    ''')


def observation(value, target_id):
    from bridge import Blocked, instant
    if not isinstance(value, dict) or value.get('target_id') != target_id:
        raise Blocked('exact native media readback required')
    if value.get('complete') is not True or not value.get('evidence'):
        raise Blocked('complete native Tags and Images readback required')
    at = instant(value.get('observed_at'))
    if not at:
        raise Blocked('media observation time required')
    names, images = value.get('tags'), value.get('images')
    url=value.get('url')
    if not isinstance(url,str) or (url and not re.fullmatch(r'https://app\.notion\.com/p/[0-9a-f]{32}',url)):
        raise Blocked('complete native URL readback required')
    if not isinstance(names, list) or tags({'Tags': names}) != sorted(names):
        raise Blocked('invalid or duplicate native tags')
    if not isinstance(images, list) or any(not isinstance(x, str) or not re.fullmatch('[a-f0-9]{128}', x) for x in images):
        raise Blocked('complete native image identities required; count/thumbnail alone is insufficient')
    # Attachment order is not meaningful, but duplicate attachments are.
    return {'url':url, 'tags': sorted(names), 'images': sorted(images)}


def read_media(snapshot, target_id):
    from bridge import Blocked
    value = snapshot.get('media', {}).get(target_id)
    return observation(value, target_id)


def check_registered(b, snapshot):
    from bridge import Blocked
    for task in snapshot['tasks']:
        old = b.db.execute('SELECT actual FROM media_pairs WHERE target_id=?', (task['id'],)).fetchone()
        if old and json.loads(old['actual']) != read_media(snapshot, task['id']):
            raise Blocked('Apple tags/images changed; preserve them and reconcile before syncing')
        if not old:
            expected=initialization_frame(b,task)
            if expected is not None:
                check_initialization_frame(b,task,read_media(snapshot,task['id']))


def initialization_frame(b, task):
    """A verified URL phase is evidence, even before the full media baseline."""
    rows=b.db.execute("SELECT desired,receipt,target_before FROM operations WHERE kind='native_media' AND state='verified' ORDER BY rowid DESC").fetchall()
    for row in rows:
        receipt=json.loads(row['receipt'] or '{}').get('dispatch',{})
        before=json.loads(row['target_before'])
        if receipt.get('initialization_phase')=='url_first' and before['id']==task['id']:
            return json.loads(row['desired'])


def check_initialization_frame(b, task, actual):
    from bridge import Blocked
    expected=initialization_frame(b,task)
    if expected is not None and actual!=expected:
        raise Blocked('native media changed after verified URL initialization; preserve the original phase')


def operation_desired(b, op):
    """Recompute only the explicitly recorded pristine URL-first phase."""
    from bridge import Blocked
    wanted=desired(b,op['source'])
    phase=json.loads(op['receipt'] or '{}').get('initialization_phase')
    if phase is None:return wanted
    if (phase!='url_first'
            or op['target_before']['_media']!={'url':'','tags':[],'images':[]}
            or not (wanted['tags'] or wanted['images'])
            or b.db.execute('SELECT 1 FROM media_pairs WHERE source_id=?',(op['source_id'],)).fetchone()
            or b.db.execute('SELECT 1 FROM sync_common WHERE source_id=?',(op['source_id'],)).fetchone()):
        raise Blocked('URL-first initialization is no longer pristine')
    check_initialization_frame(b,op['target_before'],op['target_before']['_media'])
    return {**wanted,'tags':[],'images':[]}


def cache_path(b, digest, ext):
    from bridge import Blocked
    if not re.fullmatch(r'[0-9a-f]{128}', digest) or ext not in ('.png', '.jpg'):
        raise Blocked('invalid cached image identity')
    root = Path(b.path).resolve().parent / 'media-assets'
    target = root / (digest + ext)
    if root.is_symlink() or target.is_symlink():
        raise Blocked('image cache must not be a symbolic link')
    return target


def cached_image(b, item):
    """Resolve both legacy absolute and portable paths only inside this ledger's cache."""
    from bridge import Blocked
    if not item:
        raise Blocked('Notion image has no verified local original; cache assets before syncing')
    saved = Path(item['path'])
    target = cache_path(b, item['digest'], saved.suffix)
    relative = Path('media-assets') / target.name
    if (saved.is_absolute() and saved.parts[-2:] != relative.parts) or (
            not saved.is_absolute() and saved != relative):
        raise Blocked('unexpected image cache path')
    if not target.is_file() or hashlib.sha512(target.read_bytes()).hexdigest() != item['digest']:
        raise Blocked('restore the verified original in media-assets beside the registry')
    return str(target)


def image_files(b, op):
    return [cached_image(b, b.db.execute(
        'SELECT path,digest FROM media_assets WHERE source_id=? AND digest=?',
        (op['source_id'], digest)).fetchone()) for digest in op['desired']['images']]


def assets(b, q):
    from bridge import Blocked, task_source, sid, encoded
    row = task_source(q['page'], b.config())
    source_id = sid(row['url'])
    refs = (row.get('_task_details') or {}).get('image_refs', [])
    if source_id not in b.config().get('source_ids', []):
        raise Blocked('media assets require an explicitly enrolled source')
    result = []
    with b.transaction():
        if b.blocking_pending(source_id):
            raise Blocked('resolve conflicting pending intent before asset changes')
        for item in q['assets']:
            key = item['source_key']
            if key not in refs:
                raise Blocked('asset is not referenced by this Notion task')
            source = Path(item['path']).expanduser().resolve()
            if source.is_symlink() or not source.is_file() or not 0 < source.stat().st_size <= 20 * 1024 * 1024:
                raise Blocked('local image missing or exceeds 20 MiB')
            data = source.read_bytes()
            # No arbitrary executables, PDFs or network fetching under an image label.
            ext = '.png' if data.startswith(b'\x89PNG\r\n\x1a\n') else '.jpg' if data.startswith(b'\xff\xd8\xff') else None
            if not ext:
                raise Blocked('first version supports PNG and JPEG; retain other files in Notion')
            digest = hashlib.sha512(data).hexdigest()
            old = b.db.execute('SELECT digest FROM media_assets WHERE source_id=? AND source_key=?', (source_id, key)).fetchone()
            if old and old['digest'] != digest:
                raise Blocked('existing source asset changed; do not overwrite cached identity')
            target = cache_path(b, digest, ext)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if target.exists() and target.read_bytes() != data:
                raise Blocked('asset cache drift')
            if not target.exists():
                with target.open('xb') as f:
                    f.write(data)
                target.chmod(0o600)
            relative = (Path('media-assets') / target.name).as_posix()
            b.db.execute('INSERT OR IGNORE INTO media_assets VALUES(?,?,?,?)', (source_id,key,digest,relative))
            result.append({'source_key':key, 'image_id':digest, 'path':str(target)})
    return {'source_id':source_id, 'assets':result}


def desired(b, source):
    from bridge import Blocked, sid
    details = source.get('_task_details') or {}
    refs = details.get('image_refs', [])
    if len(refs) != len(details.get('images', [])):
        raise Blocked('refetch full Notion image blocks; caption-only legacy data is insufficient')
    if 'Tags' in source and 'tags' in details and tags(source) != details['tags']:
        raise Blocked('Notion Tags field and task details disagree')
    names = tags(source)
    if any(re.search(r'[\s#]', name) for name in names):
        raise Blocked('Apple tags cannot contain whitespace or #; preserve exact Notion names')
    images = []
    for key in refs:
        item = b.db.execute('SELECT * FROM media_assets WHERE source_id=? AND source_key=?', (sid(source['url']),key)).fetchone()
        cached_image(b, item)
        images.append(item['digest'])
    if len(images) != len(set(images)):
        raise Blocked('duplicate source images; resolve explicitly')
    return {'url':'https://app.notion.com/p/'+sid(source['url']).replace('-',''), 'tags':names, 'images':sorted(images)}


def plan(b, q):
    from bridge import Blocked, task_source, sid, encoded, normalized
    c = b.config()
    source = task_source(q['page'], c)
    source_id = sid(source['url'])
    wanted = desired(b, source)
    tasks = b.targets(q['snapshot'])
    with b.transaction():
        if b.blocking_pending(source_id):
            raise Blocked('pending intent: read back; never replay')
        pair = b.db.execute('SELECT * FROM pairs WHERE source_id=?', (source_id,)).fetchone()
        if not pair or json.loads(pair['source']) != source:
            raise Blocked('sync and verify the Notion task core before native media')
        before = tasks.get(pair['target_id'])
        if not before or normalized(before,c) != normalized(json.loads(pair['target']),c):
            raise Blocked('target core drift; preserve existing record')
        actual = read_media(q['snapshot'], before['id'])
        old = b.db.execute('SELECT * FROM media_pairs WHERE source_id=?',(source_id,)).fetchone()
        if old and (old['target_id'] != before['id'] or json.loads(old['actual']) != actual):
            raise Blocked('Apple native media drift; never overwrite personal additions')
        if not old:check_initialization_frame(b,before,actual)
        if actual['url'] not in ('',wanted['url']):
            raise Blocked('existing native URL differs; preserve it')
        if not old and {k:v for k,v in actual.items() if k!='url'} != {'tags':[], 'images':[]} and actual != wanted:
            raise Blocked('existing unregistered native media differs from source; preserve it')
        if actual == wanted:
            b.db.execute('INSERT OR REPLACE INTO media_pairs VALUES(?,?,?)',(source_id,before['id'],encoded(actual)))
            return {'operations':[], 'native_media':'verified', 'target_id':before['id']}
        op_id = str(uuid.uuid4())
        before = {**before, '_media':actual}
        receipt=None
        if (not old
                and actual=={'url':'','tags':[],'images':[]} and (wanted['tags'] or wanted['images'])
                and not b.db.execute('SELECT 1 FROM sync_common WHERE source_id=?',(source_id,)).fetchone()):
            wanted={**wanted,'tags':[],'images':[]}
            receipt=encoded({'initialization_phase':'url_first'})
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state,receipt) VALUES(?,?,?,?,?,?,'prepared',?)",
                     (op_id,source_id,'native_media',encoded(source),encoded(wanted),encoded(before),receipt))
        return {'operations':[b.operation(op_id)], 'native_media':'pending'}


def claim(b, op, source, snapshot):
    from bridge import Blocked
    if source != op['source'] or op['state'] != 'prepared':
        raise Blocked('media source changed or already claimed')
    before = {k:v for k,v in op['target_before'].items() if k != '_media'}
    actual = b.targets(snapshot).get(before['id'])
    if actual != before or read_media(snapshot,before['id']) != op['target_before']['_media']:
        raise Blocked('media target changed before write')
    # Re-read and hash originals before consuming the operation.
    if operation_desired(b,op) != op['desired']:
        raise Blocked('media inputs changed')
    b.db.execute("UPDATE operations SET state='sent' WHERE id=?",(op['id'],))
    return {'id':op['id'], 'next':'dispatch once; independently read back native Tags and Images'}


def dispatch(b, op, url_ui=False):
    from bridge import Blocked, encoded
    if op['state'] != 'sent' or op['dispatched']:
        raise Blocked('native media already sent; never replay')
    if operation_desired(b,op) != op['desired']:
        raise Blocked('media inputs changed')
    before = op['target_before']
    files = image_files(b, op)
    fields = {k:v for k,v in op['desired'].items() if v != before['_media'][k]}
    if url_ui and set(fields)!={'url'}:
        raise Blocked('URL-only UI handoff cannot omit Tags or Images changes')
    packet = {'id':op['id'], 'execution':'cua_reminders_url_once' if url_ui else 'shortcuts_ui_once',
              'shortcut_name':'Notion Apple 通用字段同步',
              'target':{k:v for k,v in before.items() if k!='_media'}, 'target_id':before['id'],
              'account_id':before['account_id'], 'list_id':before['list_id'],
              'source_url':op['source']['url'], 'fields':fields,
              'image_files':files if 'images' in fields else [],
              'expected':before['_media'], 'no_replay':True,
              'instructions':'Find exact list + exact Notion link; require exactly one match; Set only changed fields. Empty images means explicit clear. Read Tags and Images independently after running.'}
    if url_ui:
        packet.pop('shortcut_name')
        packet['instructions']='Use cua on the exact Reminders item. Verify list, title, notes, Due and the current URL against target/expected; set only its native URL to fields.url once. Preserve all other fields; save operation-bound AX evidence, then independently settle.'
    receipt={'packet':packet,'issued_at':datetime.now(timezone.utc).isoformat()}
    phase=json.loads(op['receipt'] or '{}').get('initialization_phase')
    if phase is not None:receipt['initialization_phase']=phase
    b.db.execute("UPDATE operations SET dispatched=1,state='unknown',receipt=? WHERE id=?",(encoded(receipt),op['id']))
    return packet


def verify(b, op, source, snapshot):
    from bridge import Blocked, encoded
    if op['state'] not in ('sent','unknown') or not op['dispatched'] or source != op['source']:
        raise Blocked('issued media operation and unchanged source required')
    before = op['target_before']
    actual = b.targets(snapshot).get(before['id'])
    receipt=json.loads(op['receipt'])
    url_first=receipt.get('initialization_phase')=='url_first'
    if url_first and operation_desired(b,op)!=op['desired']:
        raise Blocked('URL initialization inputs changed')
    continuation=receipt.get('url_continuation')
    image_stage=receipt.get('image_continuation')
    if image_stage and (not image_stage.get('call_token') or not image_stage.get('finished_at')
            or datetime.fromisoformat(snapshot['media'][before['id']]['observed_at'].replace('Z','+00:00'))<=datetime.fromisoformat(image_stage['finished_at'].replace('Z','+00:00'))):
        raise Blocked('image continuation must finish before independent full settle')
    if continuation and continuation.get('dispatched') and not any(k in continuation for k in ('execution_result','execution_error')):
        raise Blocked('URL continuation execution is still running; preserve original intent')
    if receipt.get('qa_executor') and (not receipt.get('qa_executor_call') or not any(k in receipt for k in ('execution_result','execution_error'))):
        raise Blocked('QA candidate execution has not independently returned; preserve original intent')
    ignored = {'modification_date','_media'}
    if not actual or {k:v for k,v in actual.items() if k not in ignored} != {k:v for k,v in before.items() if k not in ignored}:
        raise Blocked('media write changed task core; preserve unknown outcome')
    value = snapshot.get('media',{}).get(before['id'])
    if read_media(snapshot,before['id']) != op['desired']:
        raise Blocked('native media readback differs; do not retry or assume completion')
    issued = json.loads(op['receipt'])['issued_at']
    if datetime.fromisoformat(value['observed_at'].replace('Z','+00:00')) <= datetime.fromisoformat(issued):
        raise Blocked('media readback predates dispatch')
    if not url_first:
        b.db.execute('INSERT OR REPLACE INTO media_pairs VALUES(?,?,?)',(op['source_id'],before['id'],encoded(op['desired'])))
    b.db.execute('UPDATE pairs SET target=? WHERE source_id=?',(encoded(actual),op['source_id']))
    if continuation:
        continuation['state']='verified' if continuation.get('dispatched') else 'superseded_by_full_readback'
        continuation['verified_at']=value['observed_at']
    if image_stage:image_stage.update(state='verified',verified_at=value['observed_at'])
    b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",(encoded({'dispatch':receipt, 'readback':value}),op['id']))
    return {'id':op['id'], 'state':'verified','target_id':before['id'], 'native_media':'verified'}


def dispatch_silent(b, op_id, shortcut_id):
    from bridge import Blocked, native, encoded
    import shortcuts_io
    op = b.operation(op_id)
    if op['kind'] != 'native_media' or op['state'] != 'sent' or op['dispatched']:
        raise Blocked('native media is not dispatchable; never replay')
    executor=shortcuts_io.require_installed(shortcut_id)
    import qa_executor
    candidate=qa_executor.selection(b,op,executor)
    writer={'shortcut_id':candidate['shortcut_id'],'template_sha256':candidate['template_sha256']} if candidate else executor
    before = op['target_before']
    current = native(b.snapshot_request([op['source_id']]))
    observed = shortcuts_io.read(shortcut_id, before['id'], before)
    current['media'] = {before['id']: observed}
    expected = {k:v for k,v in before.items() if k != '_media'}
    if b.targets(current).get(before['id']) != expected or read_media(current,before['id']) != before['_media']:
        raise Blocked('target changed before silent write')
    with b.transaction():
        shortcuts_io.require_installed(shortcut_id,executor)
        if qa_executor.selection(b,b.operation(op_id),executor)!=candidate:
            raise Blocked('QA executor changed before dispatch')
        packet = dispatch(b, b.operation(op_id))
        payload = shortcuts_io.write_request(packet)
        receipt = json.loads(b.operation(op_id)['receipt'])
        receipt['packet']['execution'] = 'shortcuts_cli_once'
        receipt['shortcut_id'] = writer['shortcut_id']
        receipt['shortcut_transport'] = 'direct_cli'
        receipt['shortcut_template'] = writer
        if candidate:
            receipt.update(qa_executor=candidate,reader_template=executor)
        b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),op_id))
    # Transaction is committed before the external side effect. No retry path.
    try:
        result = shortcuts_io.run(writer['shortcut_id'], before['id'], payload, timeout=120,gui=False,
            expected_template=writer,qa_operation=(b,op_id) if candidate else None)
        receipt=json.loads(b.operation(op_id)['receipt'])
        receipt['execution_result'] = result
        if receipt.get('qa_executor_call'):receipt['qa_executor_call']['state']='returned'
    except Exception as error:
        receipt=json.loads(b.operation(op_id)['receipt'])
        receipt['execution_error'] = str(error)
        if receipt.get('qa_executor_call'):receipt['qa_executor_call']['state']='unknown'
        b.db.execute("UPDATE operations SET receipt=? WHERE id=? AND state='unknown'",(encoded(receipt),op_id))
        raise Blocked('silent write outcome unknown; read back, do not retry') from error
    b.db.execute("UPDATE operations SET receipt=? WHERE id=? AND state='unknown'",(encoded(receipt),op_id))
    return {'id':op_id, 'state':'unknown', 'execution_result':result,
            'next':'independent fresh Notion, EventKit and native media readback, then verify'}


def resolve_unchanged(b, q):
    """Close a cancelled native invocation only with stop evidence and fresh unchanged readback."""
    from bridge import Blocked, task_source, encoded, instant
    with b.transaction():
        op = b.operation(q['id'])
        receipt = json.loads(op['receipt'] or '{}')
        if op['kind'] != 'native_media' or op['state'] != 'unknown' or not op['dispatched'] or not receipt.get('execution_error'):
            raise Blocked('failed issued native invocation required')
        source = task_source(q['page'],b.config())
        if source != op['source']:
            raise Blocked('source changed; reconcile explicitly')
        before = op['target_before']
        actual = b.targets(q['snapshot']).get(before['id'])
        if actual != {k:v for k,v in before.items() if k != '_media'} or read_media(q['snapshot'],before['id']) != before['_media']:
            raise Blocked('native side effect or drift found; cannot close unchanged')
        obs = q['snapshot']['media'][before['id']]
        from recovery_evidence import stopped_before_observations
        stopped_before_observations(receipt.get('issued_at'),q,q['snapshot'].get('core_observed_at'),obs.get('observed_at'))
        receipt['no_effect_resolution'] = {'stop_evidence':q['stop_evidence'],'stopped_at':q['stopped_at'],
                                          'core_readback':actual,'core_observed_at':q['snapshot']['core_observed_at'],'readback':obs}
        b.db.execute("UPDATE operations SET state='cancelled',receipt=? WHERE id=? AND state='unknown' AND dispatched=1",(encoded(receipt),op['id']))
    return {'id':op['id'],'state':'cancelled','reason':'execution stopped; no native change observed'}
