"""One-level deletion scope over original task pairs and the existing operations ledger."""

from bridge import Blocked, sid
import trash_deletion as deletion


def _member(item):
    return {'main_id': item['scope']['id'], 'preparation_id': item['preparation_id'],
            'url': item['scope']['source_url'], 'parent': item['parent'], 'children': item['children']}


def select(b, selected):
    roots = {item['parent'] or source_id for source_id, item in selected.items()}
    if len(roots) != 1:
        raise Blocked('one registered task tree per deletion request')
    root = roots.pop()
    root_item = selected.get(root) or deletion._identity(b, root)
    if root_item['parent'] or not root_item['children'] or len(set(root_item['children'])) != len(root_item['children']):
        raise Blocked('only one complete level of registered business children can be deleted')
    members = {root: _member(root_item)}
    for key in root_item['children']:
        if key == root:
            raise Blocked('invalid self-referential registered child')
        item = selected.get(key) or deletion._identity(b, key)
        if item['parent'] != root or item['children'] or item['repeating']:
            raise Blocked('registered tree is deeper than one level, recurring, or has an inconsistent edge')
        members[key] = _member(item)
    if root_item['repeating'] or not set(selected).issubset(members):
        raise Blocked('selected tasks do not match the original non-recurring business hierarchy')
    if root in selected and set(selected) != set(members):
        raise Blocked('select and prove each original Notion child is trashed before deleting the parent')
    order = sorted(set(selected) - {root})
    if root in selected:
        order.append(root)
    return {'root': root, 'members': members, 'selected': order}


def _verified_main(b, key, member):
    done = deletion.verified(b, key)
    if not done:
        return None
    op = b.operation(done['id'])
    if op['dispatched'] and op['desired']['id'] == member['main_id']:
        item = deletion._identity(b, key)
        deletion._operation_scope(item, op)
        return op
    return None


def _remaining(b, tree, removed=None):
    return {key for key, member in tree['members'].items()
            if key != removed and not _verified_main(b, key, member)}


def _main_edges(tree, key, remaining):
    member = tree['members'][key]
    parent = member['parent']
    if parent and parent not in remaining:
        raise Blocked('original Apple parent is missing before its registered child')
    return deletion._edges(parents=[tree['members'][parent]['url']] if parent else [],
                           children=[tree['members'][child]['url'] for child in member['children']
                                     if child in remaining])


def main_edges(b, tree, key):
    return _main_edges(tree, key, _remaining(b, tree))


def observe(workflow, tree, removed=None, *, times=None):
    """Read the relevant Apple closure; known URL edges alone cannot prove identity."""
    b = workflow.b
    removed_source, removed_id = removed or (None, None)
    removed_main = (removed_source if removed_source and
                    removed_id == tree['members'][removed_source]['main_id'] else None)
    remaining = _remaining(b, tree, removed_main)
    observation = {}
    for key, member in tree['members'].items():
        item = deletion._identity(b, key)
        if _member(item) != member or item['repeating']:
            raise Blocked('an original Apple tree registration changed')
        snapshot = workflow.raw_snapshot(key)
        main, prep = member['main_id'], member['preparation_id']
        ids = {main} if key in remaining else set()
        if prep and (key, prep) != removed:
            final = _verified_main(b, key, member)
            if key == removed_main:
                pending = deletion._latest(b, key)
                plan = pending['desired'].get('flat_plan') if pending else None
                preserve = plan and prep not in plan['delete_ids']
            elif final:
                plan = final['desired'].get('flat_plan')
                preserve = plan and prep not in plan['delete_ids']
            else:
                step = deletion.verified(b, key)
                preserve = not step or b.operation(step['id'])['desired']['id'] != prep
            if preserve:
                ids.add(prep)
        if key in remaining:
            edges = {main: _main_edges(tree, key, remaining)}
        else:
            edges = {}
        frame = deletion._frame(workflow, snapshot, item['scope'], ids, edges)
        observation[key] = {'ids': sorted(ids), 'main_hierarchy': edges.get(main),
                            'observed_at': snapshot.get('core_observed_at')}
        if times is not None:
            times.append(deletion._observation_times(snapshot))
            observation[key]['frame'] = frame
    return observation


def _registration(b, pages, project_observations):
    entries = [deletion._page_evidence(b, page, project_observations) for page in pages]
    selected = {key: item for key, item, _ in entries}
    if len(entries) != len(selected):
        raise Blocked('duplicate Notion page in the deletion selection')
    tree = select(b, selected)
    trashed = {key for key, _, in_trash in entries if in_trash}
    if trashed != set(selected):
        raise Blocked('every selected Notion page must still be in the trash; only issued readback can continue')
    done = {key: op for key in selected
            if (op := _verified_main(b, key, tree['members'][key]))}
    current = next((key for key in tree['selected'] if key not in done), None)
    if current is None:
        return selected, tree, done, None, None
    op = deletion._latest(b, current)
    return selected, tree, done, current, op


def advance(workflow, pages, *, no_ui_handoff=False, project_observations):
    if not isinstance(pages, list) or not pages:
        raise Blocked('selection requires a nonempty array of complete Notion pages')
    b = workflow.b
    with b.transaction():
        registration = _registration(b, pages, project_observations)
    selected, tree, done, current, op = registration
    if current is None:
        observe(workflow, tree)
        with b.transaction():
            if _registration(b, pages, project_observations) != registration:
                raise Blocked('deletion selection changed during readback')
        return {'state': 'APPLE_DELETION_VERIFIED', 'source_id': tree['root'],
                'operation_ids': {key: value['id'] for key, value in done.items()}}

    def recheck():
        return _registration(b, pages, project_observations) == registration

    proof = {sid(page['id']): deletion._proof(page, project_observations) for page in pages}
    result = deletion._advance(workflow, current, selected[current], op, True, recheck,
                               tree=tree, no_ui_handoff=no_ui_handoff, proof=proof)
    remaining = [key for key in tree['selected'] if key not in done and key != current]
    if result['state'] == 'APPLE_DELETION_VERIFIED' and remaining:
        return {**result, 'state': 'APPLE_DELETION_STEP_VERIFIED', 'remaining_source_ids': remaining}
    return result
