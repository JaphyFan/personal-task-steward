"""Advance a hierarchy batch with one full readback per UI handoff."""
from bridge import Blocked, sid
import media
import native_features
import task_graph


def advance(workflow, rows, snapshots, model, batch_id=None):
    b = workflow.b
    targets = {}
    for source_id, identity in model['targets'].items():
        snapshot = snapshots[source_id]
        target = b.targets(snapshot)[identity['id']]
        if media.read_media(snapshot, target['id'])['url'] != target['url']:
            raise Blocked('tree handoff requires the exact visible Notion URL on every node')
        targets[source_id] = target
    pending = b.status()['pending']
    if batch_id is None and pending:
        if len(pending) != 1:
            raise Blocked('settle the original pending operations before advancing this tree')
        pending_op = b.operation(pending[0]['id'])
        binding = pending_op['desired'].get('tree_binding')
        if not binding or pending_op['desired'].get('parent_evidence') != 'native_topology':
            raise Blocked('settle the original pending operation before advancing this tree')
        batch_id = binding['batch_id']
    if batch_id is None:
        if not model['operations']:
            return model
        batch_id = task_graph.register_batch(b, model)['batch_id']
    saved, progress = task_graph.batch_state(b, batch_id)
    if task_graph.verify_batch_readback(b, batch_id, saved, model, progress):
        return {'state': 'TREE_BATCH_COMPLETE', 'batch_id': batch_id, 'verified': progress}

    row_by_id = {sid(row['url']): row for row in rows}
    remaining = [(index, edge) for index, edge in enumerate(saved['operations']) if str(index) not in progress]
    index, edge = remaining[0]
    binding = saved['edge_bindings'].get(str(index))
    op = b.operation(binding['operation_id']) if binding else None
    if op and op['desired'].get('parent_evidence') != 'native_topology':
        raise Blocked('pending edge uses the original AX evidence flow; complete it through the original commands')
    if pending and (not op or any(item['id'] != op['id'] for item in pending)):
        raise Blocked('settle the original pending operation before advancing this tree')

    expected = [candidate for _, candidate in remaining]
    issued = op and op['state'] in ('unknown', 'verified')
    if model['operations'] != expected and not (issued and model['operations'] == expected[1:]):
        raise Blocked('whole-tree topology drifted outside the current edge; retain the original batch')

    if issued:
        if op['state'] == 'unknown':
            source_id = edge['source_id']
            native_features.settle(b, op, row_by_id[source_id], snapshots[source_id], None, tree_native=True)
        result = task_graph.acknowledge(b, batch_id, index, op['id'], model)
        if result['state'] == 'TREE_BATCH_COMPLETE':
            return result
        progress = result['verified']
        index, edge = remaining[1]
        saved, _ = task_graph.batch_state(b, batch_id)
        if str(index) in saved['edge_bindings']:
            raise Blocked('next edge already has a bound operation; resume with a fresh whole-tree read')
        op = None

    for candidate in model['operations']:
        parent = candidate['after']
        if parent and targets[sid(parent)]['completed'] and not targets[candidate['source_id']]['completed']:
            return {'state': 'BLOCKED', 'batch_id': batch_id, 'verified': progress,
                    'source_id': candidate['source_id'], 'parent_source_id': sid(parent),
                    'reason': 'an incomplete child cannot be moved under a completed Apple parent by this workflow',
                    'retry_write': False}

    source_id = edge['source_id']
    row, snapshot = row_by_id[source_id], snapshots[source_id]
    if op is None:
        op = native_features.plan(workflow, row, snapshot, wanted={'parent_url': edge['after']},
                                  tree_binding={'batch_id': batch_id, 'index': index}, tree_native=True)
        if op is None:
            raise Blocked('parent edge no longer requires a UI handoff')

    parent_target = None
    if edge['after']:
        parent_id = sid(edge['after'])
        parent_target = dict(model['targets'][parent_id])
        parent_target['name'] = targets[parent_id]['name']
    with b.transaction():
        current = b.operation(op['id'])
        handoff = native_features.apply(b, current, row, snapshot, None, tree_native=True)
    return {**handoff, 'batch_id': batch_id, 'index': index, 'verified': progress,
            'parent_target': parent_target}
