"""Human-readable Notion reminder plans; no network, clock inference or task creation."""
from datetime import datetime, timedelta, timezone
import re
from bridge_timezone import local_time, zone_for


class PlanError(ValueError):
    pass


HEADER = '## 提醒安排'
TYPES = {'普通', '考试', '面试', '自定义'}


def plan_zone(name):
    try:
        return zone_for(name)
    except ValueError as error:
        raise PlanError(str(error)) from error


def parse_section(content):
    lines = content.splitlines()
    starts = [i for i, line in enumerate(lines) if re.fullmatch(r'#{1,3}\s+提醒安排\s*', line)]
    if not starts:
        return None
    if len(starts) != 1:
        raise PlanError('只能有一个提醒安排区域')
    fields = {}
    section = []
    for line in lines[starts[0] + 1:]:
        if re.match(r'^#{1,6}\s', line):
            break
        # Notion returns ordinary paragraph soft breaks using this documented
        # tag. Normalize only field lines inside the actual heading's region,
        # never turn an inline tag into a synthetic Markdown heading.
        section.extend(line.split('<br />'))
    for line in section:
        line = re.sub(r'^[-*]\s+', '', line.strip())
        if not line:
            continue
        key, separator, value = line.partition('：')
        if not separator or key in fields or key not in {'类型', '时区', '提醒1', '提醒2'}:
            raise PlanError('提醒安排格式无法确定；保留现有提醒，需明确修改')
        fields[key] = value.strip()
    if fields.get('类型') not in TYPES or not fields.get('时区') or not fields.get('提醒1'):
        raise PlanError('提醒安排需要类型、时区和提醒1')
    plan_zone(fields['时区'])
    rules = [parse_rule(fields[k]) for k in ('提醒1', '提醒2') if k in fields]
    if len({str(r) for r in rules}) != len(rules):
        raise PlanError('提醒安排重复')
    return {'version': 1, 'type': fields['类型'], 'timezone': fields['时区'], 'rules': rules}


def parse_rule(value):
    # Notion fetch may escape ASCII colons in otherwise valid clock/ISO text.
    # This is a rule value, never arbitrary Markdown or a permissive date parser.
    value = value.replace(r'\:', ':')
    if value == '按截止时间':
        return {'kind': 'due'}
    m = re.fullmatch(r'提前 (\d+) 天 (\d{2}:\d{2})', value)
    if m:
        days, clock = int(m[1]), m[2]
        try:
            datetime.strptime(clock, '%H:%M')
        except ValueError as error:
            raise PlanError('无效提醒时间') from error
        if not 0 <= days <= 366:
            raise PlanError('提前天数必须在 0 至 366 内')
        return {'kind': 'day', 'days': days, 'clock': clock}
    m = re.fullmatch(r'提前 (\d+) 分钟', value)
    if m and 1 <= int(m[1]) <= 525600:
        return {'kind': 'minutes', 'minutes': int(m[1])}
    m = re.fullmatch(r'指定时间 (.+)', value)
    if m:
        try:
            at = datetime.fromisoformat(m[1].replace('Z', '+00:00'))
            if at.tzinfo is None:
                raise ValueError()
        except ValueError as error:
            raise PlanError('指定时间必须包含时区') from error
        if at.microsecond:
            raise PlanError('提醒时间精度为整秒')
        return {'kind': 'absolute', 'at': at.astimezone(timezone.utc).isoformat(timespec='seconds')}
    raise PlanError('无法识别提醒规则：' + value)


def propose(row, task_type=None, zone_name='system'):
    """Only obvious attendance titles auto-classify; the intake agent supplies explicit context."""
    title = row.get('Task name', '').strip()
    if task_type is None:
        if re.search(r'^(?:参加|报名参加).{0,40}考试(?:\s|$)', title):
            task_type = '考试'
        elif re.search(r'^(?:参加|进行).{0,40}面试(?:\s|$)', title):
            task_type = '面试'
        else:
            task_type = '普通'
    if task_type not in TYPES - {'自定义'}:
        raise PlanError('自定义提醒须明确提供时间')
    day = not row.get('date:Due:is_datetime', 0)
    if task_type == '普通':
        rules = ['提前 0 天 09:00' if day else '按截止时间']
    else:
        rules = ['提前 7 天 20:00' if task_type == '考试' else '提前 1 天 20:00',
                 '提前 1 天 20:00' if day else '提前 60 分钟']
        rules = list(dict.fromkeys(rules))
    plan_zone(zone_name)
    section = '\n'.join([HEADER, '类型：' + task_type, '时区：' + zone_name] +
                        ['提醒' + str(i + 1) + '：' + value for i, value in enumerate(rules)])
    return {'content': section, 'plan': parse_section(section),
            'needs_due': not bool(row.get('date:Due:start')),
            'note': '仅日期不能推算考试或面试的开始时间；临近提醒暂用前一天20:00' if day and task_type != '普通' else ''}


def resolve(plan, row, now):
    if not plan or plan.get('version') != 1:
        raise PlanError('无效提醒安排版本或时区')
    if not 1 <= len(plan['rules']) <= 2:
        raise PlanError('第一版最多两次提醒')
    due = row.get('date:Due:start')
    timed = bool(row.get('date:Due:is_datetime', 0))
    zone = plan_zone(plan.get('timezone'))
    if due:
        event = datetime.fromisoformat(due.replace('Z', '+00:00'))
        if timed and event.tzinfo is None:
            raise PlanError('带时间截止日必须包含时区')
        event = event.astimezone(zone) if timed else event.replace(tzinfo=zone, hour=0, minute=0, second=0)
    else:
        event = None
    values = []
    skipped = []
    for rule in plan['rules']:
        kind = rule['kind']
        if kind == 'absolute':
            at = datetime.fromisoformat(rule['at'])
        elif event is None:
            continue
        elif kind == 'day':
            hour, minute = map(int, rule['clock'].split(':'))
            local = (event - timedelta(days=rule['days'])).replace(
                tzinfo=None, hour=hour, minute=minute, second=0, microsecond=0)
            try:
                at = local_time(local, zone)
            except ValueError as error:
                raise PlanError(str(error)) from error
        elif kind in ('due', 'minutes'):
            if not timed:
                raise PlanError('缺少准确开始时间，不能按分钟推算提醒')
            at = event.astimezone(timezone.utc) - timedelta(minutes=rule.get('minutes', 0))
        else:
            raise PlanError('未知提醒规则')
        target = values if at.astimezone(timezone.utc) > now else skipped
        target.append(at.astimezone(timezone.utc).isoformat(timespec='seconds'))
    return {'times': sorted(set(values)), 'skipped': sorted(set(skipped)), 'needs_due': event is None}
