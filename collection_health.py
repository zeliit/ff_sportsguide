"""Local collection health only; never performs network requests or changes URLs."""
import json
import os
import re
import time
from datetime import datetime, timezone
from .storage_paths import RUNTIME_DIR, LOCK_DIR
from .portable_lock import locked_file

STATE = RUNTIME_DIR / 'collection_health.json'
LOCK = LOCK_DIR / 'collection_health.lock'


def _read():
    try:
        data = json.loads(STATE.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _stamp(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts is not None else None


def _severity(hours):
    return 'attention' if hours >= 24 else 'diagnostic' if hours >= 12 else 'warning' if hours >= 6 else 'failing'


def record(source, success, error='', now=None):
    if source not in ('A', 'B', 'C'):
        raise ValueError('unknown source')
    now = time.time() if now is None else now
    with locked_file(LOCK):
        data = _read()
        row = data.get(source, {})
        if now < row.get('last_attempt_ts', 0):
            return None
        previous = row.get('level')
        row['last_attempt_ts'] = now
        if success:
            row.update(last_success_ts=now, failure_since_ts=None, error='', level='healthy')
        else:
            if row.get('failure_since_ts') is None:
                row['failure_since_ts'] = now
            row['error'] = re.sub(r'https?://\S+', '[URL]', str(error))[:240]
            row['level'] = _severity(max(0, now-row['failure_since_ts'])/3600)
        data[source] = row
        tmp = STATE.with_name(STATE.name + '.tmp.' + str(os.getpid()))
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(tmp, STATE)
        finally:
            tmp.unlink(missing_ok=True)
        return row['level'] if row['level'] != previous else None


def snapshot(enabled=('A','B','C'), now=None):
    now = time.time() if now is None else now
    data = _read()
    result = {}
    for source in ('A','B','C'):
        row = data.get(source, {})
        since = row.get('failure_since_ts')
        hours = max(0, now-since)/3600 if since is not None else 0
        last = row.get('last_attempt_ts')
        level = ('disabled' if source not in enabled else 'unknown' if last is None else
                 'stale' if now-last >= 7200 else _severity(hours) if since is not None else 'healthy')
        result[source] = dict(status=level, last_attempt=_stamp(last),
                              last_success=_stamp(row.get('last_success_ts')),
                              failure_since=_stamp(since), failure_hours=round(hours, 1),
                              error=row.get('error', ''))
    return result
