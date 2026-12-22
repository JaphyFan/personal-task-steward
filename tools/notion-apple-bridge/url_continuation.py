"""One URL-only continuation for an evidenced, partially applied QA initialization.

The parent intent stays unknown and keeps its original dispatch flag and frames.
Only the original full settle can accept the result and advance common baselines.
"""
from datetime import datetime, timezone
import json
import uuid

from bridge import Blocked, encoded
import media
import shortcuts_io


from recovery_evidence import timestamp as _time, stopped_before_observations


def _frame(w,op,source,snapshot):
    b=w.b
    receipt=json.loads(op['receipt'] or '{}')
    packet=receipt.get('packet',{})
    before=op['target_before']
    desired=op['desired']
    if (b.config().get('isolation_test') is not True or op['kind']!='native_media'
            or op['state']!='unknown' or op['dispatched']!=1 or source!=op['source']
            or packet.get('execution')!='shortcuts_cli_once'
            or set(packet.get('fields',{}))!={'url','tags','images'}
            or before.get('_media')!={'url':'','tags':[],'images':[]}
            or not desired.get('tags') or not desired.get('images')
            or desired.get('url')!=source['url']):
        raise Blocked('only the evidenced partial QA initialization can continue')
    pair=b.db.execute('SELECT target_id FROM pairs WHERE source_id=?',(op['source_id'],)).fetchone()
    if (not pair or pair['target_id']!=before['id']
            or b.db.execute('SELECT 1 FROM media_pairs WHERE target_id=?',(before['id'],)).fetchone()
            or b.db.execute('SELECT 1 FROM reminder_roles WHERE source_id=?',(op['source_id'],)).fetchone()):
        raise Blocked('initial primary identity without a media baseline or roles required')
    targets=b.targets(snapshot)
    target=targets.get(before['id'])
    ignored={'_media','modification_date'}
    if (len(targets)!=1 or not target
            or {k:v for k,v in target.items() if k not in ignored}!={k:v for k,v in before.items() if k not in ignored}
            or target.get('completed') is not False or target.get('recurrence')
            or (source.get('_native_policy') or {})):
        raise Blocked('partial initialization core or policy drifted')
    observed=media.read_media(snapshot,before['id'])
    info=snapshot['media'][before['id']]
    topology={k:info.get(k) for k in ('parent_count','parent_urls','child_count','child_urls')}
    if (observed!={'url':'','tags':desired['tags'],'images':desired['images']}
            or topology!={'parent_count':0,'parent_urls':[],'child_count':0,'child_urls':[]}):
        raise Blocked('only missing URL with fully applied Tags/Images and no hierarchy can continue')
    return {'target':target,'media':{**observed,**topology},'observed_at':info['observed_at'],'core_observed_at':snapshot.get('core_observed_at')}


def _same_frame(left,right):
    return all(left[key]==right[key] for key in ('target','media'))


def _executor(w,receipt):
    manifest=shortcuts_io.installed_template()
    manifest={**manifest,'shortcut_id':str(uuid.UUID(manifest['shortcut_id'])).upper()}
    if w._shortcut()!=manifest['shortcut_id'] or str(uuid.UUID(receipt.get('shortcut_id',''))).upper()!=manifest['shortcut_id']:
        raise Blocked('original installed shortcut identity changed')
    return manifest


def plan(w,page,operation_id,stop):
    source,source_id=w._source(page)
    op=w._pending(source_id,operation_id)
    snapshot=w.raw_snapshot(source_id)
    with w.b.transaction():
        op=w._pending(source_id,operation_id)
        frame=_frame(w,op,source,snapshot)
        receipt=json.loads(op['receipt'] or '{}')
        executor=_executor(w,receipt)
        old=receipt.get('url_continuation')
        if old:
            if old['state']!='prepared' or old['dispatched'] or old['executor']!=executor or not _same_frame(old['before'],frame):
                raise Blocked('URL continuation already sent or its frame changed; never re-plan')
            return {'state':'PLANNED','operation_id':operation_id,'continuation':old}
        result=receipt.get('execution_result',{})
        if result.get('complete') is not False or result.get('target_id')!=op['target_before']['id']:
            raise Blocked('normal execution stop proof and strict post-stop observation required')
        _time(result.get('observed_at'))
        stopped_before_observations(receipt.get('issued_at'),stop,frame['core_observed_at'],frame['observed_at'],result.get('observed_at'))
        stage={'id':str(uuid.uuid4()),'state':'prepared','dispatched':0,'executor':executor,
               'transport':'direct_cli','before':frame,'stop':stop,
               'prepared_at':datetime.now(timezone.utc).isoformat()}
        receipt['url_continuation']=stage
        w.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
    return {'state':'PLANNED','operation_id':operation_id,'continuation':stage}


def apply(w,page,operation_id,continuation_id):
    source,source_id=w._source(page)
    w._pending(source_id,operation_id)
    snapshot=w.raw_snapshot(source_id)
    with w.b.transaction():
        op=w._pending(source_id,operation_id)
        frame=_frame(w,op,source,snapshot)
        receipt=json.loads(op['receipt'] or '{}')
        stage=receipt.get('url_continuation',{})
        if (stage.get('id')!=continuation_id or stage.get('state')!='prepared' or stage.get('dispatched')!=0
                or stage.get('executor')!=_executor(w,receipt)
                or not _same_frame(stage['before'],frame)
                or _time(frame['observed_at'])<=_time(stage['prepared_at'])):
            raise Blocked('prepared URL continuation and unchanged fresh frame required; never replay')
        payload=shortcuts_io.write_request({'target':frame['target'],'expected':frame['media'],
            'fields':{'url':op['desired']['url']},'image_files':[]})
        stage.update(state='unknown',dispatched=1,issued_at=datetime.now(timezone.utc).isoformat(),request=payload)
        w.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
    # Keep EventKit's GUI transport intact; explicitly select only this CLI call.
    try:
        result=shortcuts_io.run(stage['executor']['shortcut_id'],frame['target']['id'],payload,timeout=120,gui=False,expected_template=stage['executor'])
        stage['execution_result']=result
    except Exception as error:
        stage['execution_error']=str(error)
        w.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
        raise Blocked('URL continuation outcome unknown; settle only, never replay') from error
    w.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
    return {'state':'READBACK_REQUIRED','operation_id':operation_id,'continuation_id':continuation_id,
            'next':'fresh Notion fetch and original settle; verify all original fields'}
