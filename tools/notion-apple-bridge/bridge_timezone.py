"""Resolve system time at use time. Keep a named zone for future DST changes."""
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def zone_for(name):
    if name == 'system':
        # macOS points /etc/localtime into /var/db/timezone/zoneinfo.
        # Read the link itself before resolving any aliases in the tz database.
        try:
            target = Path('/etc/localtime').readlink().as_posix()
        except OSError as error:
            raise ValueError('无法读取系统时区，请检查 Mac 的日期与时间设置或明确指定 IANA 时区') from error
        _, marker, name = target.rpartition('/zoneinfo/')
        if not marker:
            raise ValueError('无法识别系统时区，请检查 /etc/localtime 或明确指定 IANA 时区')
    if not isinstance(name, str) or not name:
        raise ValueError('时区须为 system 或 IANA 时区名称')
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError(f'无法识别时区 {name}，请使用 system 或有效的 IANA 时区名称') from error


def local_time(value, zone):
    """Resolve a local wall clock only when it identifies one instant."""
    first = value.replace(tzinfo=zone, fold=0)
    if first.utcoffset() != first.replace(fold=1).utcoffset():
        raise ValueError(f'{value} 在 {zone.key} 不存在或出现两次，请指定带 UTC 偏移的准确时间')
    return first
