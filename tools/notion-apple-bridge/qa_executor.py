"""Bind a reviewed installed candidate to one existing isolated media intent."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import plistlib
import re
import uuid
from xml.parsers.expat import ExpatError

from bridge import Blocked, Bridge, encoded
import build_shortcuts
import media
import shortcuts_io

# Do not inherit approvals for experiments from other installations.
REVIEWED_QA_GRAPHS = {}

def _hash(data):return hashlib.sha256(data).hexdigest()


def graph(value):
    actions=value.get('WFWorkflowActions',[])
    if not actions or value.get('WFWorkflowImportQuestions') or not value.get('WFWorkflowHasShortcutInputVariables'):
        raise Blocked('reviewed noninteractive template required')
    identifiers=[a['WFWorkflowActionParameters']['UUID'] for a in actions]
    if len(identifiers)!=len(set(identifiers)):raise Blocked('duplicate action identity')
    refs={v:'action:'+str(i) for i,v in enumerate(identifiers)};groups={}
    def visit(item,key=None):
        if key in ('UUID','OutputUUID'):
            if item not in refs:raise Blocked('unbound action reference')
            return refs[item]
        if key=='GroupingIdentifier':
            if item not in groups:groups[item]='group:'+str(len(groups))
            return groups[item]
        if isinstance(item,dict):return {k:visit(v,k) for k,v in item.items()}
        if isinstance(item,list):return [visit(v) for v in item]
        return item
    return _hash(encoded(visit(actions)).encode())


def _file(b,path):
    root=Path(b.path).resolve().parent
    p=Path(path).resolve()
    if not p.is_relative_to(root) or not p.is_file() or p.stat().st_size>2*1024*1024:
        raise Blocked('QA evidence must be a bounded file in this registry directory')
    return p,p.read_bytes()


def _scope(b,op):
    if (not isinstance(b,Bridge) or b.config().get('isolation_test') is not True
            or b.config().get('managed_only') is not True or op['kind']!='native_media'
            or op['source_id'] not in b.config()['source_ids']):
        raise Blocked('candidate executor is restricted to an existing isolated media intent')


def _proof(b,binding):
    _,template=_file(b,binding['template_path']);_,export=_file(b,binding['export_path']);_,ax=_file(b,binding['editor_ax_path'])
    if any(binding.get(key,digest)!=digest for key,digest in
           (('template_sha256',_hash(template)),('export_sha256',_hash(export)),('editor_ax_sha256',_hash(ax)))):
        raise Blocked('candidate evidence file changed')
    try:
        expected=REVIEWED_QA_GRAPHS.get(_hash(template),graph(build_shortcuts.workflow()))
        actual=graph(plistlib.loads(template));exported=graph(plistlib.loads(export))
    except (ValueError,KeyError,TypeError,ExpatError,plistlib.InvalidFileException) as error:
        raise Blocked('candidate graph is incomplete') from error
    if (actual!=expected or exported!=expected or binding.get('graph_sha256',expected)!=expected
            or binding.get('template_sha256',_hash(template))!=_hash(template)
            or binding.get('export_sha256',_hash(export))!=_hash(export)
            or binding.get('editor_ax_sha256',_hash(ax))!=_hash(ax)):
        raise Blocked('candidate source, actual export or reviewed graph changed')
    editor=ax.decode('utf-8')
    identifier=str(uuid.UUID(binding['shortcut_id'])).upper()
    if not re.search(r'\bstandard window [^\n]+, ID: '+re.escape(identifier)+r'(?:,|\n|$)',editor):
        raise Blocked('actual candidate editor identity evidence required')
    return {'shortcut_id':identifier,'template_sha256':_hash(template),'export_sha256':_hash(export),
            'editor_ax_sha256':_hash(ax),'graph_sha256':expected}


def bind(w,page,operation_id,request):
    source,source_id=w._source(page);op=w._pending(source_id,operation_id);_scope(w.b,op)
    if op['state']!='prepared' or op['dispatched']:raise Blocked('candidate must be bound before dispatch')
    snapshot=w.raw_snapshot(source_id)
    before=op['target_before'];actual=w.b.targets(snapshot).get(before['id'])
    if (source!=op['source'] or actual!={k:v for k,v in before.items() if k!='_media'}
            or media.read_media(snapshot,before['id'])!=before['_media']):
        raise Blocked('source or native frame changed before candidate binding')
    fields={k:request[k] for k in ('shortcut_id','template_path','export_path','editor_ax_path')}
    binding={**fields,**_proof(w.b,fields),'operation_id':operation_id,'source_id':source_id,
             'source_sha256':_hash(encoded(op['source']).encode()),'before_sha256':_hash(encoded(before).encode()),
             'reader_template':shortcuts_io.require_installed(w._shortcut())}
    with w.b.transaction():
        current=w._pending(source_id,operation_id)
        if current['state']!='prepared' or current['dispatched'] or current['source']!=source:
            raise Blocked('intent changed before candidate binding')
        receipt=json.loads(current['receipt'] or '{}');old=receipt.get('qa_executor')
        if old:
            if {k:v for k,v in old.items() if k!='bound_at'}!=binding:
                raise Blocked('candidate binding is immutable')
            return {'state':'QA_EXECUTOR_BOUND','binding':old}
        binding['bound_at']=datetime.now(timezone.utc).isoformat();receipt['qa_executor']=binding
        w.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
    return {'state':'QA_EXECUTOR_BOUND','binding':binding}


def selection(b,op,reader):
    binding=json.loads(op['receipt'] or '{}').get('qa_executor')
    if not binding:return None
    _scope(b,op);proof=_proof(b,binding)
    if (binding['operation_id']!=op['id'] or binding['source_id']!=op['source_id']
            or binding['reader_template']!=reader
            or binding['source_sha256']!=_hash(encoded(op['source']).encode())
            or binding['before_sha256']!=_hash(encoded(op['target_before']).encode())):
        raise Blocked('candidate operation or reader scope changed')
    return binding


def authorize_call(b,operation_id,identifier,expected,payload):
    with b.transaction():
        op=b.operation(operation_id);_scope(b,op)
        receipt=json.loads(op['receipt'] or '{}')
        reader=shortcuts_io.require_installed(receipt.get('reader_template',{}).get('shortcut_id',''),receipt.get('reader_template'))
        binding=selection(b,op,reader)
        if (op['state']!='unknown' or op['dispatched']!=1 or not binding or receipt.get('qa_executor_call')
                or identifier.upper()!=binding['shortcut_id']
                or expected!={'shortcut_id':binding['shortcut_id'],'template_sha256':binding['template_sha256']}
                or payload!=shortcuts_io.write_request(receipt['packet'])):
            raise Blocked('actual candidate call must match the unconsumed one-shot media request')
        receipt['qa_executor_call']={'state':'issued','issued_at':datetime.now(timezone.utc).isoformat(),
            'shortcut_id':identifier.upper(),'request_sha256':_hash(encoded(payload).encode())}
        b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),operation_id))
