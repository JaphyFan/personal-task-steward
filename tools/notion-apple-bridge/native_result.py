"""Request-bound adapter outcomes. Only a live return may cancel an issued intent."""
import hashlib
import json

BINDING=('operation_id','action','account_id','list_id','id','expected','desired')
ACTIONS={'create','update','create_preparation','delete_reminder'}

def request_bytes(request):
    return json.dumps(request,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')

def manifest(request):
    raw=request_bytes(request)
    return {'native_request_bytes':raw.decode('utf-8'),'native_request_sha256':hashlib.sha256(raw).hexdigest()}

def structured(result):
    return isinstance(result,dict) and result.get('adapter')=='eventkit' and type(result.get('protocol')) is int and result.get('protocol')==1 and result.get('outcome') in ('not_saved','unknown')

def not_saved(result,request,saved):
    raw=request_bytes(request)
    return (structured(result) and request.get('provider')=='eventkit' and request.get('action') in ACTIONS
        and bool(request.get('operation_id')) and result.get('outcome')=='not_saved'
        and result.get('phase')=='pre_save' and isinstance(result.get('error'),str) and bool(result['error'])
        and saved==manifest(request) and result.get('request_sha256')==hashlib.sha256(raw).hexdigest()
        and result.get('binding')=={k:request.get(k) for k in BINDING})

def accept_live(b,op_id,request,result):
    """Not a recovery command: call only with the just-returned adapter response."""
    from bridge import TRASH_DELETION, encoded
    with b.transaction():
        op=b.operation(op_id)
        if op['state'] not in ('sent','unknown') or op['dispatched']!=1:
            return {**result,'state':op['state']}
        receipt=json.loads(op['receipt'] or '{}')
        saved={k:receipt.get(k) for k in manifest(request)}
        receipt['native_result']=result
        supported_kind = (op['kind'] in ('create', 'target_update', 'reminder_role_core')
                          or (op['kind'] == TRASH_DELETION and request.get('action') == 'delete_reminder'))
        definitive=(supported_kind
                    and request.get('operation_id')==op_id and not_saved(result,request,saved))
        if definitive:
            state='cancelled'
            receipt['no_effect_resolution']={'reason':'live adapter pre-save refusal','request_sha256':saved['native_request_sha256']}
        elif structured(result) or isinstance(result,dict) and 'error' in result:state='unknown'
        else:state=op['state'];receipt.update(result)
        b.db.execute("UPDATE operations SET state=?,receipt=? WHERE id=? AND state IN ('sent','unknown') AND dispatched=1",
                     (state,encoded(receipt),op_id))
    return {**result,'state':state} if definitive or structured(result) or 'error' in result else result
