"""One Images-only stage under the original partially applied isolated intent."""
from datetime import datetime,timezone
import json,uuid
from bridge import Blocked,encoded
import media,qa_executor,shortcuts_io
from url_continuation import _time,_same_frame
from recovery_evidence import stopped_before_observations

def _frame(w,op,source,snapshot):
    b=w.b;qa_executor._scope(b,op)
    receipt=json.loads(op['receipt'] or '{}');packet=receipt.get('packet',{})
    before=op['target_before'];wanted=op['desired']
    if (op['state']!='unknown' or op['dispatched']!=1 or source!=op['source']
            or not receipt.get('execution_error') or packet.get('execution')!='shortcuts_cli_once'
            or packet.get('fields')!={k:wanted[k] for k in ('tags','images')}
            or packet.get('target_id')!=before['id']
            or before.get('_media')!={'url':wanted['url'],'tags':[],'images':[]}
            or not wanted['tags'] or not wanted['images'] or media.desired(b,source)!=wanted):
        raise Blocked('exact partial Tags/Images initialization required')
    pair=b.db.execute('SELECT target_id FROM pairs WHERE source_id=?',(op['source_id'],)).fetchone()
    if (not pair or pair['target_id']!=before['id']
            or b.db.execute('SELECT 1 FROM media_pairs WHERE source_id=?',(op['source_id'],)).fetchone()
            or b.db.execute('SELECT 1 FROM sync_common WHERE source_id=?',(op['source_id'],)).fetchone()
            or b.db.execute('SELECT 1 FROM reminder_roles WHERE source_id=?',(op['source_id'],)).fetchone()):
        raise Blocked('initial primary without media/common baseline or roles required')
    targets=b.targets(snapshot);target=targets.get(before['id']);ignored={'_media','modification_date'}
    if (len(targets)!=1 or not target or target.get('completed') is not False or target.get('recurrence')
            or (source.get('_native_policy') or {})
            or {k:v for k,v in target.items() if k not in ignored}!={k:v for k,v in before.items() if k not in ignored}):
        raise Blocked('partial initialization core or policy changed')
    actual=media.read_media(snapshot,before['id']);info=snapshot['media'][before['id']]
    topology={k:info.get(k) for k in ('parent_count','parent_urls','child_count','child_urls')}
    if (actual!={'url':wanted['url'],'tags':wanted['tags'],'images':[]}
            or topology!={'parent_count':0,'parent_urls':[],'child_count':0,'child_urls':[]}):
        raise Blocked('only fully saved URL/Tags and missing Images can continue')
    return {'target':target,'media':{**actual,**topology},'observed_at':info['observed_at'],'core_observed_at':snapshot.get('core_observed_at')}

def _reader(w,receipt):
    value=shortcuts_io.require_installed(w._shortcut())
    if receipt.get('shortcut_template')!=value:raise Blocked('original reader/executor changed')
    return value

def _packet(b,op,frame):
    files = media.image_files(b, op)
    return {'target':frame['target'],'expected':frame['media'],
            'fields':{'images':op['desired']['images']},'image_files':files}

def _proof(b,stage):
    proof=qa_executor._proof(b,stage['executor'])
    return {'shortcut_id':proof['shortcut_id'],'template_sha256':proof['template_sha256']}

def plan(w,page,operation_id,executor,stop):
    source,source_id=w._source(page);w._pending(source_id,operation_id)
    snapshot=w.raw_snapshot(source_id)
    with w.b.transaction():
        op=w._pending(source_id,operation_id);frame=_frame(w,op,source,snapshot)
        receipt=json.loads(op['receipt']);reader=_reader(w,receipt)
        proof=qa_executor._proof(w.b,executor);binding={**executor,**proof}
        old=receipt.get('image_continuation')
        if old:
            if (old['state']!='prepared' or old['dispatched'] or old['reader']!=reader
                    or old['executor']!=binding or not _same_frame(old['before'],frame)):
                raise Blocked('image stage already issued or changed; never re-plan')
            return {'state':'PLANNED','operation_id':operation_id,'continuation':old}
        stopped_before_observations(receipt.get('issued_at'),stop,frame['core_observed_at'],frame['observed_at'])
        packet=_packet(w.b,op,frame);shortcuts_io.write_request(packet)
        stage={'id':str(uuid.uuid4()),'operation_id':operation_id,'source_id':source_id,
            'source_sha256':qa_executor._hash(encoded(source).encode()),'state':'prepared','dispatched':0,
            'executor':binding,'reader':reader,'before':frame,'packet':packet,'stop':stop,
            'prepared_at':datetime.now(timezone.utc).isoformat()}
        receipt['image_continuation']=stage
        w.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
    return {'state':'PLANNED','operation_id':operation_id,'continuation':stage}

def _stage(w,op,stage_id,source,frame,issued):
    receipt=json.loads(op['receipt']);stage=receipt.get('image_continuation',{})
    if (stage.get('id')!=stage_id or stage.get('operation_id')!=op['id'] or stage.get('source_id')!=op['source_id']
            or stage.get('source_sha256')!=qa_executor._hash(encoded(source).encode())
            or stage.get('reader')!=_reader(w,receipt) or not _same_frame(stage['before'],frame)
            or stage['packet']!=_packet(w.b,op,frame)
            or (stage.get('state'),stage.get('dispatched'))!=(('unknown',1) if issued else ('prepared',0))):
        raise Blocked('exact unchanged one-shot image stage required')
    _proof(w.b,stage)
    return receipt,stage

def apply(w,page,operation_id,stage_id):
    source,source_id=w._source(page);w._pending(source_id,operation_id);snapshot=w.raw_snapshot(source_id)
    with w.b.transaction():
        op=w._pending(source_id,operation_id);frame=_frame(w,op,source,snapshot)
        receipt,stage=_stage(w,op,stage_id,source,frame,False)
        if _time(frame['observed_at'])<=_time(stage['prepared_at']):raise Blocked('fresh image stage frame required')
        manifest=_proof(w.b,stage);payload=shortcuts_io.write_request(stage['packet'])
        stage.update(state='unknown',dispatched=1,issued_at=datetime.now(timezone.utc).isoformat())
        w.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
    try:
        result=shortcuts_io.run(manifest['shortcut_id'],frame['target']['id'],payload,timeout=120,
            gui=False,expected_template=manifest,qa_operation=(w.b,operation_id),qa_stage=stage_id)
    except Exception as error:
        receipt=json.loads(w.b.operation(operation_id)['receipt']);stage=receipt['image_continuation']
        stage['execution_error']=str(error)
        w.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
        raise Blocked('image stage outcome unknown; never replay') from error
    receipt=json.loads(w.b.operation(operation_id)['receipt']);stage=receipt['image_continuation']
    stage.update(execution_result=result,finished_at=datetime.now(timezone.utc).isoformat())
    stage['call_token']['state']='returned'
    w.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
    return {'state':'READBACK_REQUIRED','operation_id':operation_id,'continuation_id':stage_id}

def authorize_call(b,operation_id,stage_id,identifier,expected,payload):
    from workflow import Workflow
    w=Workflow(b,shortcuts_io.installed_template()['shortcut_id']);op=b.operation(operation_id);w._pending(op['source_id'],operation_id)
    snapshot=w.raw_snapshot(op['source_id'])
    with b.transaction():
        op=w._pending(op['source_id'],operation_id);frame=_frame(w,op,op['source'],snapshot)
        receipt,stage=_stage(w,op,stage_id,op['source'],frame,True)
        manifest=_proof(b,stage)
        if (stage.get('call_token') or identifier.upper()!=manifest['shortcut_id'] or expected!=manifest
                or payload!=shortcuts_io.write_request(stage['packet'])
                or _time(frame['observed_at'])<=_time(stage['issued_at'])):
            raise Blocked('actual image call must match its unconsumed stage ticket')
        stage['call_token']={'state':'issued','issued_at':datetime.now(timezone.utc).isoformat(),
            'request_sha256':qa_executor._hash(encoded(payload).encode()),'shortcut_id':identifier.upper()}
        b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
