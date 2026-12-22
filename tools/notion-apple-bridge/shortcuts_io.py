"""Parameter transport for one reusable shortcut. Never retry a timed-out run.

Writes are called only after the bridge has persisted its one-shot intent.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def installed_id(path=None):
    path = Path(path) if path else Path(__file__).resolve().parents[2]/'.local-runtime/notion-apple-bridge/shortcuts.json'
    value = json.loads(path.read_text(encoding='utf-8'))['shortcut_id']
    if not re.fullmatch(r'[A-Fa-f0-9-]{36}', value):
        raise ValueError('invalid installed shortcut identifier')
    return value


def installed_template(path=None):
    path = Path(path) if path else Path(__file__).resolve().parents[2]/'.local-runtime/notion-apple-bridge/shortcuts.json'
    value = json.loads(path.read_text(encoding='utf-8'))
    identifier, digest = value.get('shortcut_id'), value.get('template_sha256')
    if not isinstance(identifier,str) or not re.fullmatch(r'[A-Fa-f0-9-]{36}',identifier) or not isinstance(digest,str) or not re.fullmatch(r'[a-f0-9]{64}',digest):
        raise ValueError('installed shortcut ID and verified template hash required')
    return {'shortcut_id':identifier,'template_sha256':digest}


def require_installed(identifier,expected=None):
    current=installed_template()
    current={**current,'shortcut_id':current['shortcut_id'].upper()}
    pinned={**expected,'shortcut_id':expected['shortcut_id'].upper()} if expected else None
    if identifier.upper()!=current['shortcut_id'] or pinned is not None and current!=pinned:
        raise ValueError('installed shortcut identity or template changed before dispatch')
    return current


def read_request(target):
    if not isinstance(target, dict) or any(not isinstance(target.get(k),str) for k in ('id','name','body','list_name','url')):
        raise ValueError('complete exact registered target required')
    if not target['id'] or not target['name'] or not target['list_name'] or not re.fullmatch(r'https://app\.notion\.com/p/[0-9a-f]{32}',target['url']):
        raise ValueError('registered identity, list and canonical source URL required')
    date_text=''
    if target.get('due_date'):
        due=datetime.fromisoformat(target['due_date'].replace('Z','+00:00'))
        if due.tzinfo is None:
            raise ValueError('native due timezone required')
        if due.microsecond:
            raise ValueError('subsecond native due cannot be matched without precision loss')
        # Match the native ISO formatter's full local offset at this instant.
        # No Text->Date coercion or rounding is used by the v6 locator.
        date_text=due.astimezone().isoformat(timespec='seconds')
    return {'match_notes':target['body'], 'match_title':target['name'], 'match_list':target['list_name'],
            'match_completed':bool(target.get('completed',False)),
            'match_has_due':int(bool(target.get('due_date'))),'match_due':target.get('due_date') or '',
            'match_due_text':date_text,
            'write_any':0, 'write_url':0, 'write_tags': 0, 'write_images': 0,
            'expected_url':'', 'url':'', 'tags': [], 'images': []}


def parse_readback(text, target_id, shortcut_id):
    if not isinstance(text, str) or not text.startswith('URL:\n') or text.count('\nTags:\n')!=1 or text.count('\nImages:\n') != 1:
        raise ValueError('missing or incomplete shortcut output')
    url, rest = text[5:].split('\nTags:\n')
    if url and not re.fullmatch(r'https://app\.notion\.com/p/[0-9a-f]{32}',url):
        raise ValueError('conflicting or unrecognized native URL')
    tag_text, remainder = rest.split('\nImages:\n')
    topology={}
    if '\nParent Count:\n' in remainder:
        image_text,tail=remainder.split('\nParent Count:\n')
        pc,tail=tail.split('\nParent URLs:\n')
        parents,tail=tail.split('\nChild Count:\n')
        cc,children=tail.split('\nChild URLs:\n')
        if not re.fullmatch(r'\d+',pc.strip()) or not re.fullmatch(r'\d+',cc.strip()):
            raise ValueError('native hierarchy counts are incomplete')
        p=[v.strip() for v in parents.splitlines() if v.strip()]
        ch=[v.strip() for v in children.splitlines() if v.strip()]
        if any(not re.fullmatch(r'https://app\.notion\.com/p/[0-9a-f]{32}',v) for v in p+ch):
            raise ValueError('native hierarchy contains an opaque or conflicting URL')
        topology={'parent_count':int(pc),'parent_urls':p,'child_count':int(cc),'child_urls':ch}
        if len(p)!=int(pc) or len(ch)!=int(cc) or len(p)>1 or len(set(ch))!=len(ch):
            raise ValueError('native hierarchy includes an unregistered or duplicate boundary')
    else:
        image_text=remainder
        # Old read evidence does not prove topology. It cannot authorize ordinary
        # completion or a tree write; the current template always returns counts.
        topology={'parent_count':None,'parent_urls':None,'child_count':None,'child_urls':None}
    tags = [v.strip() for v in tag_text.splitlines() if v.strip()]
    images = [v.strip() for v in image_text.splitlines() if v.strip()]
    # Names must be the independently observed native attachment identities.
    images = [re.sub(r'\.(?:png|jpg|jpeg)$', '', v, flags=re.I) for v in images]
    if len(tags) != len(set(tags)) or any(re.search(r'[\s#]', v) for v in tags):
        raise ValueError('ambiguous native tag readback')
    if any(not re.fullmatch('[a-f0-9]{128}', v) for v in images):
        raise ValueError('unrecognized native image identity')
    return {'target_id': target_id, 'url':url, 'tags': sorted(tags), 'images': sorted(images),**topology,
            'complete': True, 'observed_at': datetime.now(timezone.utc).isoformat(),
            'evidence': 'shortcuts CLI readback: ' + shortcut_id}


def run(shortcut_id, target_id, payload, timeout=55, *, gui=None,expected_template=None,qa_operation=None,qa_stage=None):
    if not re.fullmatch(r'[A-Fa-f0-9-]{36}', shortcut_id):
        raise ValueError('use the installed shortcut identifier, not an ambiguous name')
    if gui is not None and not isinstance(gui,bool):
        raise ValueError('transport must be selected by the caller, not the payload')
    if qa_stage is not None and (qa_operation is None or gui is not False):
        raise ValueError('QA image stage requires an operation and explicit direct transport')
    if gui is False:
        if qa_operation is not None:
            if qa_stage is not None:
                import image_continuation
                image_continuation.authorize_call(qa_operation[0],qa_operation[1],qa_stage,shortcut_id,expected_template,payload)
            else:
                import qa_executor
                qa_executor.authorize_call(qa_operation[0],qa_operation[1],shortcut_id,expected_template,payload)
        else:require_installed(shortcut_id,expected_template)
    elif qa_operation is not None:
        raise ValueError('QA executor requires explicit direct CLI transport')
    if gui is True or gui is None and os.environ.get('NOTION_APPLE_GUI_TRANSPORT')=='1':
        raise ValueError('GUI transport is not bundled. Use the local Shortcuts CLI.')
    with tempfile.TemporaryDirectory(prefix='apple-bridge-read-') as folder:
        root = Path(folder)
        request, output = root/'request.json', root/'response.txt'
        request.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        request.chmod(0o600)
        # Files avoid waiting on an inherited stdout pipe after a process timeout.
        with (root/'stdout').open('w+') as stdout, (root/'stderr').open('w+') as stderr:
            try:
                result = subprocess.run(['/usr/bin/shortcuts', 'run', shortcut_id,
                    '--input-path', str(request), '--output-path', str(output),
                    '--output-type', 'public.plain-text'], stdout=stdout, stderr=stderr,
                    timeout=timeout, check=False)
            except subprocess.TimeoutExpired as error:
                raise RuntimeError('shortcut invocation timed out; no retry and no verified observation') from error
            if result.returncode != 0 or not output.is_file():
                raise RuntimeError('shortcut did not return a complete readback')
        observation = parse_readback(output.read_text(encoding='utf-8'), target_id, shortcut_id)
        if payload.get('write_url') or payload.get('write_tags') or payload.get('write_images'):
            observation['complete'] = False
            observation['evidence'] = 'execution output only; independent read required'
        return observation


def read(shortcut_id, target_id, target, timeout=55):
    if not isinstance(target,dict) or target.get('id')!=target_id:
        raise ValueError('native locator target ID differs')
    return run(shortcut_id, target_id, read_request(target), timeout)


def write_request(packet):
    import base64
    import hashlib
    payload = read_request(packet['target'])
    fields = packet['fields']
    if not fields or set(fields) - {'url', 'tags', 'images'}:
        raise ValueError('only explicitly changed native fields are accepted')
    payload.update(write_any=1,expected_url=packet['expected']['url'])
    if 'url' in fields:
        if fields['url']!=packet['target']['url'] or packet['expected']['url'] not in ('',fields['url']):
            raise ValueError('native URL must match registered source without overwriting another link')
        payload.update(write_url=1, url=fields['url'], expected_url=packet['expected']['url'])
    if 'tags' in fields:
        names = fields['tags']
        if not isinstance(names, list) or any(not isinstance(x,str) or not x or re.search(r'[\s#]',x) for x in names):
            raise ValueError('invalid native tags')
        payload.update(write_tags=1, tags=names)
    if 'images' in fields:
        data = [Path(p).read_bytes() for p in packet['image_files']]
        if sorted(hashlib.sha512(v).hexdigest() for v in data) != sorted(fields['images']):
            raise ValueError('image material changed before dispatch')
        payload.update(write_images=1, images=[base64.b64encode(v).decode('ascii') for v in data])
    return payload


if __name__ == '__main__':
    import argparse
    from json_output import reserve_output, save_output
    p = argparse.ArgumentParser(description='Read native URL/tags/images without UI prompts; no writes')
    p.add_argument('--shortcut-id', help='defaults to the installed local template')
    p.add_argument('--input', required=True, help='JSON containing target_id and the complete exact EventKit target')
    p.add_argument('--output', required=True)
    a = p.parse_args()
    reserved = None
    try:
        reserved = reserve_output(a.output, [a.input])
        q = json.loads(Path(a.input).read_text())
        value = read(a.shortcut_id or installed_id(), q['target_id'], q['target'])
        save_output(value, a.output, reserved)
    except (ValueError, OSError, RuntimeError) as error:
        print(json.dumps({'state': 'BLOCKED', 'reason': str(error)}, ensure_ascii=False))
        raise SystemExit(2)
    finally:
        if reserved is not None: reserved.unlink(missing_ok=True)
