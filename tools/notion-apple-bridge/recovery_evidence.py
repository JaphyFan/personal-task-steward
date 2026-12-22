"""Strict ordering for stopped one-shot writers and independent observations."""
from datetime import datetime,timezone


def timestamp(value):
    from bridge import Blocked
    try:
        result=datetime.fromisoformat(value.replace('Z','+00:00'))
        if result.tzinfo is None or result.utcoffset() is None:raise ValueError()
        if result>datetime.now(timezone.utc):raise ValueError()
        return result
    except (ValueError,TypeError,AttributeError,OverflowError):
        raise Blocked('valid non-future timezone-aware execution and observation times required') from None


def stopped_before_observations(issued_at,stop,core_at,media_at,result_at=None):
    from bridge import Blocked
    if (not isinstance(stop,dict) or stop.get('execution_stopped') is not True
            or not isinstance(stop.get('stop_evidence'),str) or not stop['stop_evidence'].strip()):
        raise Blocked('confirmed execution stop evidence required; timeout alone is insufficient')
    issued,stopped,core,media=map(timestamp,(issued_at,stop.get('stopped_at'),core_at,media_at))
    if not issued<stopped<min(core,media):
        raise Blocked('strict issued < stopped < fresh core and media observations required')
    if result_at is not None and not issued<timestamp(result_at)<=stopped:
        raise Blocked('execution result must follow issue and precede confirmed stop')
