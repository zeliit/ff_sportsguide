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



def main_url_snapshot(enabled=('A', 'B', 'C'), now=None, rows=None):
    """Main URL health is based on simultaneous collection failures."""
    from datetime import timedelta
    now = time.time() if now is None else now
    rows = _read() if rows is None else rows
    selected = tuple(s for s in ('A', 'B', 'C') if s in enabled)
    records = [rows.get(s, {}) for s in selected]
    attempted = [r.get('last_attempt_ts') for r in records if r.get('last_attempt_ts') is not None]
    successes = [r.get('last_success_ts') for r in records if r.get('last_success_ts') is not None]
    last_attempt = max(attempted, default=None)
    last_success = max(successes, default=None)
    def recent(r):
        return (r.get('last_attempt_ts') is not None
                and 0 <= now - r['last_attempt_ts'] < 7200)
    healthy = [r for r in records if recent(r) and r.get('failure_since_ts') is None]
    failed = [r for r in records if recent(r) and r.get('failure_since_ts') is not None]
    all_fail_since = None

    if not selected:
        level, message = 'unconfigured', '메인 URL이 설정되지 않았습니다.'
    elif healthy:
        level = 'healthy'
        message = ('최근 수집이 성공했습니다. 일부 수집원에 오류가 있더라도 '
                   '메인 URL 전체 장애로 판단하지 않습니다.')
    elif len(selected) < 3:
        level, message = 'incomplete', 'A/B/C 중 수집이 비활성화되어 메인 URL 전체 장애를 판단할 수 없습니다.'
    elif len(attempted) < 3:
        level, message = 'unknown', 'A/B/C 수집 결과가 아직 모두 기록되지 않았습니다.'
    elif len(failed) < 3 and any(not recent(r) for r in records):
        level, message = 'stale', '최근 2시간 동안 수집되지 않은 대상이 있어 메인 URL 장애 여부를 판단할 수 없습니다.'
    elif len(failed) == 3:
        all_fail_since = max(r['failure_since_ts'] for r in records)
        elapsed = max(0, now - all_fail_since) / 3600
        level = _severity(elapsed)
        messages = {
            'failing': 'A/B/C 모두 수집 실패: 메인 URL 이상 가능성을 감시 중입니다.',
            'warning': 'A/B/C 모두 6시간 이상 실패: 메인 URL 주소 점검을 권장합니다.',
            'diagnostic': 'A/B/C 모두 12시간 이상 실패: 메인 URL 변경 가능성이 높아 자동 주소 확인 대상입니다.',
            'attention': 'A/B/C 모두 24시간 이상 실패: 메인 URL 관리자 확인이 필요합니다.',
        }
        message = messages[level]
    else:
        level, message = 'unknown', '수집 상태가 불확실합니다. 다음 갱신 결과를 확인합니다.'

    kst = timezone(timedelta(hours=9))
    def kst_stamp(ts):
        return datetime.fromtimestamp(ts, kst).strftime('%Y-%m-%d %H:%M:%S KST') if ts is not None else None

    elapsed_hours = max(0, now - all_fail_since) / 3600 if all_fail_since is not None else 0.0
    return {
        'status': level,
        'message': message,
        'all_failed_since': kst_stamp(all_fail_since),
        'failure_hours': round(elapsed_hours, 1),
        'last_success': kst_stamp(last_success),
        'last_attempt': kst_stamp(last_attempt),
        'sources_monitored': len(selected),
        'sources_healthy': len(healthy),
        'sources_failing': len(failed),
    }
