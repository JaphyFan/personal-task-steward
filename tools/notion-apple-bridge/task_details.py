"""Business details from Notion; no attachment copying or location tracking."""
import json
import hashlib
import html
import re
from urllib.parse import urlencode


class DetailsError(ValueError):
    pass


def priority(row):
    value = row.get('Priority')
    mapping = {None: 0, '': 0, 'High': 1, 'Medium': 5, 'Low': 9}
    if not isinstance(value, (str, type(None))) or value not in mapping:
        raise DetailsError('无法识别 Notion Priority；保留现有优先级')
    return mapping[value]


def tags(row):
    value = row.get('Tags', (row.get('_task_details') or {}).get('tags'))
    if value is None or value == '':
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as error:
            raise DetailsError('Tags 必须是 Notion 多选字段的完整数组') from error
    if not isinstance(value, list) or any(not isinstance(v, str) or not v or v != v.strip() or '\n' in v or '\r' in v for v in value):
        raise DetailsError('无效 Tags；不猜测或拆分标签')
    return sorted(set(value))


def parse_details(content):
    """Only the explicit business section is projected; examples/code are not tasks.

    Image URLs remain in Notion. Even signed URLs are never persisted as reminder
    attachment links: their expiry must not break the phone's reference.
    """
    lines = content.splitlines()
    section = []
    active = False
    seen = False
    fence = None
    for line in lines:
        marker = re.match(r'^\s*(`{3,}|~{3,})', line)
        if marker:
            if fence is None:
                fence = marker[1][0]
            elif marker[1][0] == fence:
                fence = None
            if active:
                raise DetailsError('任务资料中不支持代码块')
            continue
        if fence:
            continue
        if re.fullmatch(r'#{1,3}\s+任务资料\s*', line):
            if seen:
                raise DetailsError('只能有一个任务资料区域')
            seen = active = True
            continue
        if re.match(r'^#{1,6}\s', line):
            active = False
        if active and line.strip() not in ('', '<empty-block/>'):
            section.append(line.strip())
    if not seen:
        return None
    result = {'address': '', 'images': []}
    image_refs = []
    address_seen = False
    for line in section:
        if line.startswith('地址：'):
            if address_seen:
                raise DetailsError('任务资料只能指定一个地址')
            address_seen = True
            result['address'] = line.removeprefix('地址：').strip()
        elif line.startswith('标签：'):
            if 'tags' in result:
                raise DetailsError('任务资料只能指定一组标签')
            raw_tags = re.sub(r'\\([\[\]])', r'\1', line.removeprefix('标签：').strip())
            result['tags'] = tags({'Tags': raw_tags})
        elif re.fullmatch(r'!\[((?:\\.|[^\]\\])*)\]\(.+\)(?:\s+\{[^}]*\})?', line):
            caption = re.match(r'!\[((?:\\.|[^\]\\])*)\]', line)[1]
            result['images'].append(re.sub(r'\\(.)', r'\1', caption).strip())
            ref = re.fullmatch(r'!\[(?:\\.|[^\]\\])*\]\((.+)\)(?:\s+\{[^}]*\})?', line)[1]
            image_refs.append(hashlib.sha256(ref.encode()).hexdigest())
        elif re.fullmatch(r'<image\s+source="[^"]+"(?:\s+caption="[^"]*")?\s*/>', line):
            ref = html.unescape(re.search(r'source="([^"]+)"', line)[1])
            caption = re.search(r'caption="([^"]*)"', line)
            result['images'].append(html.unescape(caption[1]) if caption else '')
            image_refs.append(hashlib.sha256(ref.encode()).hexdigest())
        else:
            raise DetailsError('任务资料只接受地址行和图片块；保留源内容并停止同步')
    if image_refs:
        result['image_refs'] = image_refs
    return result


def note_lines(row):
    result = []
    details = row.get('_task_details') or {}
    address = details.get('address', '')
    if address:
        result.extend(['地址：' + address,
                       '地图：https://maps.apple.com/?' + urlencode({'q': address})])
    # Tags and pictures belong to native fields, never a text-only substitute.
    return result


def parse_summary(content, canonical_url):
    """Extract concise business text only; configuration never becomes notes.

    Prefer an explicit summary, otherwise completion criteria and notes. Whole
    lines preserve links and dates; omitted content remains on the Notion page.
    """
    sections = {'执行摘要': [], '完成标准': [], '备注': []}
    active, fence = None, None
    for raw in content.splitlines():
        marker = re.match(r'^\s*(`{3,}|~{3,})', raw)
        if marker:
            fence = None if fence == marker[1][0] else marker[1][0] if fence is None else fence
            continue
        if fence:
            continue
        heading = re.match(r'^#{1,6}\s+(.+?)\s*$', raw)
        if heading:
            active = heading[1] if heading[1] in sections else None
            continue
        if active is None:
            continue
        line = raw.strip()
        if not line or re.fullmatch(r'(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,}', line) or re.match(r'^(?:[-*]\s+)?\[[xX]\]', line):
            continue
        if line.startswith(('<', '![', '{', '}', '|')):
            continue
        line = re.sub(r'^(?:[-*]\s+)?\[ \]\s*|^[-*]\s+', '', line)
        # Remove the self-link in either Markdown or plain form; other links
        # are actionable business content and must remain usable.
        source_id = re.sub(r'[^0-9a-f]', '', canonical_url.rsplit('/', 1)[-1].lower())
        def remove_self(match):
            url = match[2] or match[3]
            page_id = re.sub(r'[^0-9a-f]', '', url.split('?')[0].rstrip('/').rsplit('/', 1)[-1].lower())
            return '' if len(source_id) == 32 and page_id == source_id else match[0]
        line = re.sub(r'\[([^\]]*)\]\((https?://[^\s)]+)\)|(https?://[^\s)]+)', remove_self, line).strip()
        if line and line not in sections[active]:
            sections[active].append(line)
    candidates = sections['执行摘要'] or sections['完成标准'] + sections['备注']
    result, size = [], 0
    for line in dict.fromkeys(candidates):
        if len(result) >= 6 or size + len(line) > 600:
            result.append('更多内容见 Notion')
            break
        result.append(line)
        size += len(line)
    return result


def summary_lines(row):
    outcome = (row.get('Outcome') or '').strip()
    lines = ([outcome] if outcome else []) + (row.get('_task_summary') or []) + note_lines(row)
    return list(dict.fromkeys(line for line in lines if line))
