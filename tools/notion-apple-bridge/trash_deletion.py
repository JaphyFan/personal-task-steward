"""Delete verified Apple counterparts of an explicitly trashed Notion page."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import uuid

from bridge import Blocked, DeletionExecutorNotStarted, TRASH_DELETION as KIND, encoded, sid, task_relation_fields
import media
import native_result
import reconciliation
import recovery_evidence
import role_structure
import series
import task_graph


def verified(b, source_id):
    return b.db.execute("SELECT id FROM operations WHERE source_id=? AND kind=? AND state='verified' ORDER BY rowid DESC",
                        (source_id, KIND)).fetchone()


def has_trash_marker(page):
    """Select the deletion path; its evidence checks still run before any mutation."""
    if not isinstance(page, dict):
        return False
    if page.get('in_trash') is True:
        return True
    text = page.get('text')
    return isinstance(text, str) and bool(re.match(
        r'\AHere is the result of "fetch" for the Page with URL [^\n]+\n<page url="[^"\n]+" deleted>\n',
        text))


def _unique_properties(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError('duplicate Notion property keys')
    return result


def _stable_fetch(page, source_url, fetched_at):
    if not isinstance(page, dict) or not isinstance(page.get('text'), str):
        raise Blocked('original Codex Notion fetch response required')
    first, _, body = page['text'].partition('\n')
    match = re.fullmatch(rf'Here is the result of "fetch" for the Page with URL {re.escape(source_url)} as of ([\dT:.+Z-]+):', first)
    if not match or recovery_evidence.timestamp(match[1]) > fetched_at:
        raise Blocked('invalid Codex Notion fetch header')
    return {**page, 'text': body}


def _project_readback(page, source_url, config, observation):
    if (not isinstance(observation, dict) or observation.get('origin') != 'notion_ui'
            or observation.get('page_id') != sid(page['id'])
            or observation.get('source_ds') != config['source_ds']
            or observation.get('property') != 'Project'
            or not isinstance(observation.get('evidence'), str) or not observation['evidence'].strip()):
        raise Blocked('missing Project requires a complete same-page Notion UI observation between matching fetches')
    edited, before, observed, after = map(recovery_evidence.timestamp, (
        page.get('page_last_edited_at'), observation.get('before_fetched_at'),
        observation.get('observed_at'), observation.get('after_fetched_at')))
    if not edited <= before < observed < after or datetime.now(timezone.utc) - before > timedelta(minutes=5):
        raise Blocked('Notion Project observation is out of order or stale')
    if _stable_fetch(observation.get('before_fetch'), source_url, before) != _stable_fetch(page, source_url, after):
        raise Blocked('Notion page identity, revision or content changed during Project readback')
    ids = observation.get('relation_ids')
    if (not isinstance(ids, list) or not all(isinstance(value, str) and
            re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value) for value in ids)
            or len(ids) != len(set(ids)) or observation.get('display') != ('related_pages' if ids else 'empty')):
        raise Blocked('Notion UI must show an explicit empty Project or the complete related page IDs')
    return ids


def _codex_evidence(page, source_url, config, project_readback=None):
    data_source = config['source_ds']
    metadata = page.get('metadata')
    text = page.get('text')
    if ('in_trash' in page or 'parent' in page or not isinstance(metadata, dict)
            or metadata.get('type') != 'page' or not isinstance(text, str)
            or not isinstance(page.get('url'), str) or page['url'].split('?', 1)[0] != source_url):
        raise Blocked('exact Codex Notion fetch envelope required')

    url = re.escape(source_url)
    ds = re.escape(data_source)
    header = re.match(
        rf'\AHere is the result of "fetch" for the Page with URL {url} as of [\dT:.+Z-]+:\n'
        rf'<page url="{url}"(?P<deleted> deleted)?>\n<ancestor-path>\n'
        rf'<parent-data-source url="collection://{ds}"(?: name="[^"<>\n]*")?/>\n'
        r'(?:<ancestor-\d+-(?:database|page|data-source) [^<>\r\n]*/>\n)*'
        r'</ancestor-path>\n<properties>\n(?P<properties>[^<]*?)\n</properties>\n', text)
    if not header:
        raise Blocked('Codex fetch did not confirm the original page and direct data source')
    body, closing_tag, tail = text[header.end():].rpartition('\n</page>')
    if not closing_tag or not re.fullmatch(
            rf'(?:\n\n<parent-data-source-schema url="collection://{ds}">'
            r'(?:(?!</?parent-data-source-schema\b)[\s\S])*</parent-data-source-schema>)?\s*', tail):
        raise Blocked('complete Codex Notion page envelope required')
    body = re.sub(r'\A<iconMetadata>[^<>\n]*</iconMetadata>\n', '', body)
    if not (body.startswith('<content>\n') and body.endswith('\n</content>')
            or body == '<blank-page>This page is blank and has no content.</blank-page>'):
        raise Blocked('Codex Notion properties must precede the original page content')
    try:
        properties = json.loads(header['properties'], object_pairs_hook=_unique_properties)
        if properties['url'] != source_url:
            raise ValueError('wrong source URL')
        if 'Project' in properties:
            project = properties['Project']
            projects = task_graph.relations(json.loads(project) if isinstance(project, str) else project)
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        raise Blocked('verify the original Notion page URL and complete Project relation') from error
    if 'Project' not in properties:
        # The connector omits relations on some trashed pages. The registered
        # pairing still binds deletion to its original Apple object and list.
        # Keep the current project unknown rather than inventing an empty one.
        projects = (_project_readback(page, source_url, config, project_readback)
                    if project_readback is not None else None)
    fields = task_relation_fields(page, config, properties)
    relations = [task_graph.relations(properties.get(field, [])) for field in fields]
    return header['deleted'] is not None, projects, relations


def _relation_property(properties, field):
    value = properties.get(field)
    if (not isinstance(value, dict) or value.get('type') != 'relation'
            or value.get('has_more') is not False or not isinstance(value.get('relation'), list)):
        raise Blocked('complete Notion relation required for ' + field)
    return task_graph.relations([item['id'] for item in value['relation']])


def _api_evidence(page, config):
    if type(page.get('in_trash')) is not bool:
        raise Blocked('structured Notion in_trash readback required')
    parent = page.get('parent')
    if not isinstance(parent, dict) or (parent.get('type'), parent.get('data_source_id')) != (
            'data_source_id', config['source_ds']):
        raise Blocked('trashed page is outside the registered Notion data source')
    projects = [{'id': config['project_id']}] if config.get('project_id') else []
    properties = page.get('properties', {})
    if not isinstance(properties, dict):
        raise Blocked('invalid properties on the trashed Notion page')
    if projects or 'Project' in properties:
        if _relation_property(properties, 'Project') != [item['id'] for item in projects]:
            raise Blocked('verify the original Notion project on the trashed page')
    fields = [config.get('parent_property'), config.get('children_property')]
    if any(fields) and not all(fields):
        raise Blocked('configured hierarchy observation is incomplete')
    relations = [_relation_property(properties, field) for field in fields if field]
    return page['in_trash'], [item['id'] for item in projects], relations


def _identity(b, source_id):
    config = b.config()
    if (config.get('provider') != 'eventkit' or not config.get('managed_only')
            or source_id not in config['source_ids']):
        raise Blocked('deletion needs the original managed EventKit registration')

    pair = b.db.execute('SELECT * FROM pairs WHERE source_id=?', (source_id,)).fetchone()
    if pair is None:
        raise Blocked('no original Apple pairing for the trashed page')
    saved_source = json.loads(pair['source'])
    saved_target = json.loads(pair['target'])
    project_id = config.get('project_id')
    projects = [project_id] if project_id else []
    if task_graph.relations(saved_source.get('Project') or []) != projects:
        raise Blocked('original Notion project and the registered Apple profile differ')
    source_url = 'https://app.notion.com/p/' + source_id.replace('-', '')
    scope = {'id': pair['target_id'], 'account_id': config['account_id'],
             'list_id': config['list_id'], 'source_url': source_url}
    if (saved_source.get('url') != source_url or saved_target.get('url') != source_url
            or any(saved_target.get(key) != scope[key] for key in ('id', 'account_id', 'list_id'))):
        raise Blocked('saved source and target no longer match the original Apple pairing')
    roles = [tuple(row) for row in b.db.execute(
        'SELECT role,reminder_key,target_id FROM reminder_roles WHERE source_id=?', (source_id,))]
    if roles and (len(roles) != 1 or roles[0][:2] != ('preparation', 'reminder1') or roles[0][2] == scope['id']):
        raise Blocked('deletion requires the original main and preparation registrations')

    if roles:
        role = b.db.execute('SELECT value FROM reminder_roles WHERE target_id=?', (roles[0][2],)).fetchone()
        target = json.loads(role['value'])['target']
        if (target.get('url') != source_url or target.get('id') != roles[0][2]
                or any(target.get(key) != scope[key] for key in ('account_id', 'list_id'))):
            raise Blocked('original preparation identity no longer matches its registered scope')
    if reconciliation.unacknowledged_core(b, source_id):
        raise Blocked('finish the original Apple readback before deleting its pairing')
    parent = saved_source.get('_parent_task')
    children = sorted(task_graph.relations(saved_source.get('_child_tasks') or []))
    repeating = bool((saved_source.get('_native_policy') or {}).get('recurrence') or saved_target.get('recurrence'))
    return {'scope': scope, 'pair': dict(pair), 'preparation_id': roles[0][2] if roles else None,
            'parent': parent, 'children': children, 'repeating': repeating}


def _page_evidence(b, page, project_observations):
    if (not isinstance(page, dict) or page.get('error') or page.get('truncated') or
            page.get('unknown_block_count') or page.get('unknown_block_ids')):
        raise Blocked('complete, successful Notion readback required for deletion')
    try:
        source_id = str(uuid.UUID(page['id']))
    except (KeyError, ValueError, AttributeError, TypeError) as error:
        raise Blocked('exact Notion page ID required for deletion') from error
    item = _identity(b, source_id)
    config = b.config()
    in_trash, projects, relations = (_codex_evidence(page, item['scope']['source_url'], config,
                                                     project_observations.get(source_id))
                                     if 'text' in page else _api_evidence(page, config))
    if projects is not None and projects != ([config['project_id']] if config.get('project_id') else []):
        raise Blocked('verify the original Notion project on the trashed page')
    expected = [[item['parent']] if item['parent'] else [], item['children']]
    if (relations and [sorted(value) for value in relations] != expected
            or not relations and any(expected)):
        raise Blocked('Notion hierarchy differs from the registered task tree')
    return source_id, item, in_trash


def _latest(b, source_id):
    pending = b.status()['pending']
    if pending and (len(pending) != 1 or pending[0]['source_id'] != source_id or pending[0]['kind'] != KIND):
        raise Blocked('finish the existing pending intent before deleting an Apple reminder')
    done = verified(b, source_id)
    return b.operation(pending[0]['id'] if pending else done['id']) if pending or done else None


def _scope_for(scope, plan, target_id):
    if target_id not in plan['delete_ids']:
        raise Blocked('original deletion target changed')
    remaining = set(plan['before']) - set(plan['delete_ids'][:plan['delete_ids'].index(target_id)])
    return {**scope, 'id': target_id,
            'sibling_ids': sorted((remaining - {target_id}) | set(plan.get('history', {})))}


def _operation_scope(item, op):
    scope = item['scope']
    if not op:
        return scope, None
    desired = op['desired']
    plan = desired.get('flat_plan')
    if not plan:
        if item['preparation_id'] or item['repeating'] or item['parent'] or item['children']:
            raise Blocked('original standalone identity became a complex pairing')
    else:
        if (plan['main_id'] != scope['id'] or plan['preparation_id'] != item['preparation_id']
                or bool(plan.get('series')) != item['repeating']):
            raise Blocked('original Apple pairing changed; do not retarget deletion')
        scope = _scope_for(scope, plan, desired['id'])
    if {key: value for key, value in desired.items() if key != 'flat_plan'} != scope:
        raise Blocked('original deletion scope changed; do not dispatch or retarget')
    return scope, plan


def _status(workflow, scope):
    result = workflow.native_read({'action': 'deletion_status', 'provider': 'eventkit', **scope})
    if (not isinstance(result, dict) or result.get('state') not in ('present', 'missing')
            or any(result.get(key) != value for key, value in scope.items())):
        raise Blocked('exact Apple deletion readback is unavailable')
    return result


def _standalone_snapshot(workflow, source_id, scope, times=None):
    snapshot = workflow.raw_snapshot(source_id)
    tasks = workflow.b.targets(snapshot)
    target = tasks.get(scope['id'])
    if len(tasks) != 1 or not target or target.get('url') != scope['source_url'] or target.get('recurrence') != []:
        raise Blocked('one exact non-recurring Apple target is required for deletion')
    observations = snapshot['media']
    if observations[target['id']].get('url') != scope['source_url']:
        raise Blocked('visible Notion link differs before deletion')
    topology = task_graph.native_topology(observations, {source_id: target})[source_id]
    if topology['parent'] or topology['children']:
        raise Blocked('deletion requires a freshly observed standalone Apple item')
    if times is not None:
        times.append(_observation_times(snapshot))
    return {'target': target, 'media': media.read_media(snapshot, target['id'])}


def _observation_times(snapshot):
    return (snapshot.get('core_observed_at'), [value['observed_at'] for value in snapshot['media'].values()])


def _edges(parents=(), children=()):
    return {'parent_count': len(parents), 'parent_urls': list(parents),
            'child_count': len(children), 'child_urls': sorted(children)}


def _frame(workflow, snapshot, scope, ids, edges=None, repeating=False):
    tasks = workflow.b.targets(snapshot)
    if set(tasks) != set(ids):
        raise Blocked('registered Apple items differ from deletion plan')
    result = {}
    for target_id, task in tasks.items():
        observation = snapshot['media'][target_id]
        expected = edges.get(target_id, _edges()) if edges else _edges()
        actual = {key: observation.get(key) for key in role_structure.EDGE}
        if isinstance(actual['child_urls'], list) and all(isinstance(url, str) for url in actual['child_urls']):
            actual['child_urls'] = sorted(actual['child_urls'])
        recurrence = task.get('recurrence')
        if (task.get('url') != scope['source_url'] or not isinstance(recurrence, list)
                or type(task.get('completed')) is not bool
                or bool(recurrence) != (repeating and target_id == scope['id'])
                or observation.get('url') != scope['source_url'] or actual != expected
                or type(actual['parent_count']) is not int or type(actual['child_count']) is not int):
            raise Blocked('Apple hierarchy, recurrence or visible identity differs from the deletion scope')
        result[target_id] = {'target': task, 'media': media.read_media(snapshot, target_id)}
    return result


def _series_core(workflow, source_id):
    b = workflow.b
    raw = workflow.native_read(b.snapshot_request([source_id]))
    all_items = b.targets(raw)
    current = b.targets(series.live_snapshot(b, source_id, raw))
    history = {key: task for key, task in all_items.items() if key not in current}
    return current, history


def _snapshot(workflow, source_id, repeating):
    if not repeating:
        return workflow.raw_snapshot(source_id), {}
    first = _series_core(workflow, source_id)
    snapshot = workflow.raw_snapshot(source_id)
    if _series_core(workflow, source_id) != first or workflow.b.targets(snapshot) != first[0]:
        raise Blocked('native series changed during deletion observation')
    return snapshot, first[1]


def _new_plan(workflow, source_id, item, tree):
    scope = item['scope']
    main, prep = scope['id'], item['preparation_id']
    repeating = item['repeating']
    if repeating and (tree or prep):
        raise Blocked('repeating task with extra native roles or business hierarchy is unsupported')
    snapshot, history = _snapshot(workflow, source_id, repeating)
    ids = [prep, main] if prep else [main]
    edges = {}
    nested = prep and role_structure.topology(snapshot, main, prep) == 'nested'
    if nested:
        previous = role_structure.registered(workflow.b, source_id)
        if (tree or not previous or previous['desired'].get('mode') != 'nested'
                or previous['desired'].get('main_id') != main or previous['desired'].get('preparation_id') != prep):
            raise Blocked('nested preparation requires its original verified Apple hierarchy')
        edges = {main: _edges(children=[scope['source_url']]), prep: _edges(parents=[scope['source_url']])}
    if tree:
        from trash_tree import main_edges
        edges[main] = main_edges(workflow.b, tree, source_id)
    before = _frame(workflow, snapshot, scope, ids, edges, repeating)
    if repeating:
        old = json.loads(item['pair']['target'])
        target = before[main]['target']
        stable = ('id', 'external_id', 'creation_date', 'start_date', 'due_date', 'due_components', 'recurrence')
        if target.get('completed') is not False or any(old.get(key) != target.get(key) for key in stable):
            raise Blocked('current recurring reminder advanced or changed since the original pairing')
    delete_ids = ids
    if prep and before[prep]['target']['completed']:
        if nested:
            raise Blocked('completed nested preparation must be preserved; main deletion is blocked')
        delete_ids = [main]
    manual_ids = [main] if repeating or tree else []
    if nested:
        manual_ids = [prep, main]
    return {'main_id': main, 'preparation_id': prep, 'delete_ids': delete_ids, 'before': before,
            'edges': edges, 'nested': bool(nested), 'series': repeating, 'history': history,
            'manual_ids': manual_ids, 'tree': tree}


def _observe_plan(workflow, source_id, item, scope, plan, issued, times=None):
    main = plan['main_id']
    target_id = scope['id']
    siblings = set(scope['sibling_ids']) - set(plan.get('history', {}))
    ids = siblings if issued else siblings | {target_id}
    edges = dict(plan.get('edges', {}))
    removed_prep = (plan.get('nested') and main in ids and plan['preparation_id'] not in ids)
    if removed_prep:
        edges[main] = _edges()
    snapshot, history = _snapshot(workflow, source_id, plan.get('series', False))
    if times is not None:
        times.append(_observation_times(snapshot))
    if history != plan.get('history', {}):
        raise Blocked('verified Apple recurrence history changed during deletion')
    frame = _frame(workflow, snapshot, item['scope'], ids, edges, plan.get('series', False))
    for key, value in frame.items():
        before = plan['before'][key]
        if removed_prep and key == main:
            # Detaching the verified preparation can update the parent's timestamp.
            def without_timestamp(entry):
                return {**entry, 'target': {k: v for k, v in entry['target'].items() if k != 'modification_date'}}
            before, actual = without_timestamp(before), without_timestamp(value)
        else:
            actual = value
        if before != actual:
            raise Blocked('Apple pairing changed after deletion was prepared')
    tree_observation = {}
    if plan.get('tree'):
        from trash_tree import observe
        removed = (source_id, target_id) if issued else None
        tree_observation = observe(workflow, plan['tree'], removed, times=times)
    return frame, {'remaining': frame, 'history_ids': sorted(history), 'tree': tree_observation}


def _digest(value):
    return hashlib.sha256(encoded(value).encode('utf-8')).hexdigest()


def _stable_observation(evidence, plan):
    if not plan:
        return evidence
    return {**evidence, 'tree': {key: {k: v for k, v in member.items() if k != 'observed_at'}
                                for key, member in evidence['tree'].items()}}


def _record_native_stop(b, operation_id, receipt, message):
    with b.transaction():
        op = b.operation(operation_id)
        if op['state'] not in ('sent', 'unknown') or json.loads(op['receipt']) != receipt:
            return
        stop = {'origin': 'local_eventkit_launch_rejected', 'operation_id': operation_id,
                'request_sha256': receipt['native_request_sha256'],
                'execution_stopped': True, 'stopped_at': datetime.now(timezone.utc).isoformat(),
                'stop_evidence': message}
        b.db.execute("UPDATE operations SET state='unknown',receipt=? WHERE id=?",
                     (encoded({**receipt, 'executor_stop': stop}), operation_id))


def _proof(page, project_observations):
    proof = {'origin': 'codex_fetch' if 'text' in page else 'structured_in_trash', 'page_sha256': _digest(page)}
    if 'text' in page and (observation := project_observations.get(sid(page['id']))) is not None:
        proof['project_observation_sha256'] = _digest(observation)
    return proof


def _prepare(b, source_id, scope, target, plan=None, proof=None, predecessor=None):
    op_id = str(uuid.uuid4())
    desired = {**scope, 'flat_plan': plan} if plan else scope
    source = {'id': source_id, 'in_trash': True, 'evidence': proof}
    if predecessor:
        source['predecessor_operation_id'] = predecessor
    b.db.execute('INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) '
                 "VALUES(?,?,?,?,?,?,'prepared')",
                 (op_id, source_id, KIND, encoded(source), encoded(desired), encoded(target)))
    return {'state': 'PLANNED', 'source_id': source_id,
            'operation': {'id': op_id, 'kind': KIND, 'state': 'prepared'}}


def _manual(op, scope, plan, target, source_id, evidence):
    target_id = scope['id']
    tree_ids = {item_id for member in evidence['tree'].values() for item_id in member['ids']}
    hierarchy = evidence['tree'].get(source_id, {}).get('main_hierarchy') if target_id == plan['main_id'] else None
    if hierarchy is None:
        hierarchy = (plan.get('edges') or {}).get(target_id, _edges())
    if plan.get('nested') and target_id == plan['main_id']:
        hierarchy = _edges()
    return {
        'operation_id': op['id'], 'source_id': source_id, **scope,
        'list_name': target.get('list_name'), 'target': target,
        'hierarchy': hierarchy,
        'preserve_ids': sorted((set(scope['sibling_ids']) | tree_ids) - {target_id}),
        'recurring_series': plan.get('series', False), 'no_replay': True,
        'action': 'delete_exact_apple_reminder_once',
    }


def _mark_verified(b, op, observation):
    receipt = json.loads(op['receipt'] or '{}')
    receipt['readback'] = observation
    if op['state'] != 'verified':
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",
                     (encoded(receipt), op['id']))


def _finish(b, source_id, op, scope, plan, observed, proof, target, no_ui_handoff):
    _mark_verified(b, op, observed)
    if plan and scope['id'] != plan['main_id']:
        if proof is None or (no_ui_handoff and plan['main_id'] in plan.get('manual_ids', [])):
            return {'state': 'APPLE_DELETION_STEP_VERIFIED', 'source_id': source_id,
                    'operation_id': op['id'], 'remaining_ids': [plan['main_id']]}
        main = plan['main_id']
        next_scope = _scope_for(scope, plan, main)
        return _prepare(b, source_id, next_scope, target, plan, proof)
    return {'state': 'APPLE_DELETION_VERIFIED', 'source_id': source_id, 'operation_id': op['id']}


def _advance(workflow, source_id, item, op, in_trash, recheck, *, tree=None, no_ui_handoff=False,
             proof=None):
    b = workflow.b
    scope, plan = _operation_scope(item, op)
    if not in_trash and (not op or not op['dispatched']):
        raise Blocked('Notion must confirm the page is in the trash before Apple deletion')
    if plan and plan.get('tree') != tree:
        raise Blocked('continue with the original Notion task selection')
    if not op and (item['preparation_id'] or item['repeating'] or tree):
        plan = _new_plan(workflow, source_id, item, tree)
        scope = _scope_for(scope, plan, plan['delete_ids'][0])
    issued = op and op['dispatched']
    if no_ui_handoff and not issued and plan and scope['id'] in plan.get('manual_ids', []):
        raise Blocked('Apple deletion needs the native UI workflow')
    observed = _status(workflow, scope)
    if issued and observed['state'] != 'missing':
        handoff = json.loads(op['receipt'] or '{}').get('ui_request')
        if handoff:
            return {'state': 'APPLE_MANUAL_DELETE_PENDING', 'source_id': source_id, 'operation_id': op['id']}
        raise Blocked('original Apple item still exists; verify the deletion without replay')
    if not issued and observed['state'] != 'present':
        raise Blocked('original Apple item is already missing; no deletion was issued')
    times = [] if not issued and op else None
    if plan:
        frame, evidence = _observe_plan(workflow, source_id, item, scope, plan, issued, times)
        if issued:
            observed = {**observed, **evidence}
            # The post-detach frame supplies the actual pre-state for the next item.
            target = frame.get(plan['main_id'], {}).get('target')
        else:
            target = frame[scope['id']]['target']
    else:
        evidence = None if issued else _standalone_snapshot(workflow, source_id, scope, times)
        target = evidence['target'] if evidence else None

    with b.transaction():
        if not recheck():
            raise Blocked('deletion registration or operation changed; take a fresh readback')
        if issued:
            return _finish(b, source_id, op, scope, plan, observed, proof, target, no_ui_handoff)
        if not op:
            return _prepare(b, source_id, scope, target, plan, proof)
        if target != op['target_before']:
            raise Blocked('Apple reminder changed after deletion was prepared')
        receipt = {'issued_at': datetime.now(timezone.utc).isoformat(), 'notion_evidence': proof,
                   'before_dispatch': _stable_observation(evidence, plan)}
        if plan and scope['id'] in plan.get('manual_ids', []):
            handoff = _manual(op, scope, plan, target, source_id, evidence)
            receipt['ui_request'] = handoff
            b.db.execute("UPDATE operations SET state='unknown',dispatched=1,receipt=? WHERE id=?",
                         (encoded(receipt), op['id']))
            return {'state': 'APPLE_MANUAL_DELETE_REQUIRED', 'source_id': source_id, 'execution_request': handoff}
        request = {'provider': 'eventkit', 'action': 'delete_reminder', 'operation_id': op['id'],
                   'expected': target, **scope}
        receipt.update(native_result.manifest(request))
        b.db.execute("UPDATE operations SET state='sent',dispatched=1,receipt=? WHERE id=?",
                     (encoded(receipt), op['id']))

    from bridge import native
    try:
        runner = getattr(b, 'native_runner', native)
        result = runner(request)
    except DeletionExecutorNotStarted as error:
        if runner is native:
            _record_native_stop(b, op['id'], receipt, str(error))
        else:
            b.db.execute("UPDATE operations SET state='unknown' WHERE id=? AND state='sent'", (op['id'],))
        raise
    except BaseException:
        b.db.execute("UPDATE operations SET state='unknown' WHERE id=? AND state='sent'", (op['id'],))
        raise
    if not native_result.structured(result) and (not isinstance(result, dict)
            or result.get('id') != scope['id'] or result.get('state') != 'removed'):
        result = {'error': 'adapter did not confirm an exact deletion outcome'}
    outcome = native_result.accept_live(b, op['id'], request, result)
    if outcome.get('state') == 'cancelled':
        return {'state': 'NOT_SAVED', 'source_id': source_id, 'operation_id': op['id'],
                'reason': outcome['error']}
    return {'state': 'READBACK_REQUIRED', 'source_id': source_id, 'operation_id': op['id']}


def _recovery_sources(b, source_id, plan, page, pages, project_observations):
    from trash_tree import select

    tree = (plan or {}).get('tree')
    if pages is None:
        pages = [page]
    elif page is not None or not isinstance(pages, list) or not pages:
        raise Blocked('provide the original page or pages for deletion recovery')
    entries = [_page_evidence(b, value, project_observations) for value in pages]
    selected = {key: item for key, item, _ in entries}
    expected = set(tree['selected']) if tree else {source_id}
    if (len(entries) != len(selected) or set(selected) != expected or source_id not in selected
            or tree and select(b, selected) != tree):
        raise Blocked('recovery must preserve the original source selection')
    proof = {sid(value['id']): _proof(value, project_observations) for value in pages}
    return selected[source_id], all(in_trash for _, _, in_trash in entries), proof if tree else proof[source_id]


def resolve_no_effect(workflow, operation_id, *, page=None, pages=None, project_observations=None):
    b = workflow.b
    if project_observations is None:
        project_observations = {}
    if not isinstance(project_observations, dict):
        raise Blocked('Notion Project observations must be keyed by original page ID')
    with b.transaction():
        op = b.operation(operation_id)
        source_id = op['source_id']
        if (op['kind'] != KIND or op['state'] not in ('sent', 'unknown') or op['dispatched'] != 1
                or _latest(b, source_id) != op):
            raise Blocked('no-effect recovery requires the original unresolved issued deletion')
        item, in_trash, proof = _recovery_sources(b, source_id, op['desired'].get('flat_plan'),
                                                  page, pages, project_observations)
        scope, plan = _operation_scope(item, op)
    receipt = json.loads(op['receipt'] or '{}')
    stop = receipt.get('executor_stop')
    digest = receipt.get('native_request_sha256')
    if receipt.get('ui_request'):
        raise Blocked('uncertain UI deletion can only be read back')
    request = {'provider': 'eventkit', 'action': 'delete_reminder', 'operation_id': operation_id,
               'expected': op['target_before'], **scope}
    if (not isinstance(stop, dict) or stop.get('origin') != 'local_eventkit_launch_rejected'
            or stop.get('operation_id') != operation_id
            or any(receipt.get(key) != value for key, value in native_result.manifest(request).items())
            or stop.get('request_sha256') != digest or not receipt.get('before_dispatch')):
        raise Blocked('missing original executor stop binding or full before-dispatch evidence')
    if _status(workflow, scope)['state'] != 'present':
        raise Blocked('original Apple object no longer present; verify the original deletion')
    times = []
    if plan:
        frame, evidence = _observe_plan(workflow, source_id, item, scope, plan, False, times)
        target = frame[scope['id']]['target']
    else:
        evidence = _standalone_snapshot(workflow, source_id, scope, times)
        target = evidence['target']
    if target != op['target_before'] or _stable_observation(evidence, plan) != receipt['before_dispatch']:
        raise Blocked('original Apple pre-state changed; preserve the unresolved deletion')
    for core, media_times in times:
        for observed_at in media_times or [core]:
            recovery_evidence.stopped_before_observations(receipt.get('issued_at'), stop, core, observed_at)
    if _status(workflow, scope)['state'] != 'present':
        raise Blocked('original Apple object changed during recovery')

    with b.transaction():
        if (_latest(b, source_id) != op
                or _recovery_sources(b, source_id, plan, page, pages, project_observations) != (item, in_trash, proof)):
            raise Blocked('original deletion or source scope changed during recovery')
        b.db.execute("UPDATE operations SET state='cancelled' WHERE id=?", (operation_id,))
        replacement = (_prepare(b, source_id, scope, target, plan, proof, predecessor=operation_id)
                       if in_trash else None)
        resolution = {'stop': stop, 'readback': _stable_observation(evidence, plan), 'observed_at': times,
                      'notion_evidence': proof, 'source_in_trash': in_trash,
                      'replacement_operation_id': replacement['operation']['id'] if replacement else None}
        b.db.execute("UPDATE operations SET receipt=? WHERE id=?",
                     (encoded({**receipt, 'no_effect_resolution': resolution}), operation_id))
    return {'state': 'APPLE_DELETION_NO_EFFECT', 'source_id': source_id, 'operation_id': operation_id,
            'replacement_operation': replacement['operation'] if replacement else None}


def sync(workflow, page, *, pages=None, operation_id=None, no_ui_handoff=False, project_observations=None):
    b = workflow.b
    if project_observations is None:
        project_observations = {}
    if not isinstance(project_observations, dict):
        raise Blocked('Notion Project observations must be keyed by original page ID')
    if operation_id is not None:
        if page is not None or pages is not None or project_observations:
            raise Blocked('operation-id is only for readback without a Notion page')
        with b.transaction():
            op = b.operation(operation_id)
            source_id = op['source_id']
            if op['kind'] != KIND or not op['dispatched'] or op['state'] not in ('sent', 'unknown', 'verified'):
                raise Blocked('readback requires the original issued deletion')
            item = _identity(b, source_id)
        def recheck():
            return b.operation(operation_id) == op and _identity(b, source_id) == item
        tree = (op['desired'].get('flat_plan') or {}).get('tree')
        return _advance(workflow, source_id, item, op, False, recheck, tree=tree)
    if pages is not None:
        if page is not None:
            raise Blocked('use page or pages for deletion scope')
        from trash_tree import advance
        return advance(workflow, pages, no_ui_handoff=no_ui_handoff, project_observations=project_observations)
    with b.transaction():
        source_id, item, in_trash = _page_evidence(b, page, project_observations)
        op = _latest(b, source_id)
        if item['children']:
            raise Blocked('use pages to select the original parent and each Notion child')
        if item['parent']:
            from trash_tree import select
            tree = select(b, {source_id: item})
        else:
            tree = None
    def recheck():
        return (_page_evidence(b, page, project_observations) == (source_id, item, in_trash)
                and _latest(b, source_id) == op)
    return _advance(workflow, source_id, item, op, in_trash, recheck, tree=tree, no_ui_handoff=no_ui_handoff,
                    proof=_proof(page, project_observations) if in_trash else None)
