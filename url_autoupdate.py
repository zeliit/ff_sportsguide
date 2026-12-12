"""Telegram-announced URL reconciliation, restricted to the known announcement channel.

Only changes the provider root after repeated collection failures and positive
verification of all three existing sports-list pages. No redirect-following.
"""
import ipaddress
import json
import os
import socket
import time
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from .portable_lock import locked_file
from .storage_paths import RUNTIME_DIR, LOCK_DIR

ANNOUNCEMENT_URL = "https://t.me/s/kktvinfo"
STATE = RUNTIME_DIR / "url_autoupdate_state.json"
LOCK = LOCK_DIR / "url_autoupdate.lock"
CHECK_INTERVAL_SECONDS = 3600
FAILURE_TRIGGER_SECONDS = 12 * 3600
PAGE_PATHS = ("live/sportstv", "live/sportstvb", "live/sportstv2")


def _load():
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _store(data):
    tmp = STATE.with_name(STATE.name + ".tmp." + str(os.getpid()))
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, STATE)
    finally:
        tmp.unlink(missing_ok=True)


def status():
    return _load()


def requires_check(health, enabled, now=None):
    """Only replace a shared base URL when all enabled sources fail >=12 hours."""
    now = time.time() if now is None else now
    if not enabled:
        return False
    return all(
        (health.get(source) or {}).get("failure_since_ts") is not None
        and now - (health[source]["failure_since_ts"]) >= FAILURE_TRIGGER_SECONDS
        for source in enabled
    )


def _validate_public_root(value):
    candidate = str(value or "").strip()
    parsed = urlsplit(candidate)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/")
            or parsed.port not in (None, 443)):
        raise ValueError("공개 HTTPS 도메인 루트가 아닙니다.")
    host = parsed.hostname.lower()
    if not host or len(host) > 253:
        raise ValueError("잘못된 도메인입니다.")
    # DNS/IP validation prevents fetching internal resources from the remote announcement.
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("공개 IP 주소가 아닙니다.")
    return "https://" + host + "/"


def extract_announced_url(html):
    soup = BeautifulSoup(html, "html.parser")
    posts = soup.select(".tgme_widget_message_text")
    for post in reversed(posts):
        body = post.get_text(" ", strip=True)
        label = "킹콩티비 현재 접속 주소"
        if label not in body:
            continue
        # Announcements can include other promotion and notice links.
        # Only read the first HTTPS link after the exact "current address" label.
        suffix = body.split(label, 1)[1]
        for a in post.find_all("a", href=True):
            href = a.get("href", "").strip()
            shown = a.get_text(" ", strip=True)
            if href.startswith("https://") and (href in suffix or shown in suffix):
                return _validate_public_root(href)
    return None


def fetch_announced_url():
    response = requests.get(
        ANNOUNCEMENT_URL,
        headers={"User-Agent": "Mozilla/5.0 (compatible; SportsGuide-URLMonitor/1.0)"},
        timeout=(5, 12), allow_redirects=False,
    )
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("텔레그램 안내 페이지가 리다이렉트되었습니다.")
    found = extract_announced_url(response.text)
    if not found:
        raise ValueError("공식 채널에서 현재 접속 주소를 찾지 못했습니다.")
    return found


def validate_candidate(candidate):
    base = _validate_public_root(candidate)
    session = requests.Session()
    for path in PAGE_PATHS:
        response = session.get(
            base + path,
            headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html,*/*"},
            timeout=(5, 12),
            allow_redirects=False,
        )
        try:
            if response.status_code != 200 or "text/html" not in response.headers.get("content-type", "").lower():
                raise ValueError("경기 목록 페이지 응답이 정상적이지 않습니다: " + path)
            text = response.text
            if "킹콩티비" not in text or "스포츠" not in text:
                raise ValueError("경기 목록 페이지의 서비스 식별에 실패했습니다: " + path)
        finally:
            response.close()
    return base


def run(current_base, health, enabled, set_url, force=False, now=None):
    """Return a status dict; never modify anything without successful validation."""
    now = time.time() if now is None else now
    if not force and not requires_check(health, enabled, now=now):
        return {"result": "no_trigger"}
    with locked_file(LOCK, blocking=False):
        record = _load()
        if not force and now - record.get("last_checked_ts", 0) < CHECK_INTERVAL_SECONDS:
            return {"result": "cooldown", "last": record.get("result")}
        record["last_checked_ts"] = now
        old_parsed = urlsplit(str(current_base or ""))
        if old_parsed.scheme != "https" or not old_parsed.hostname:
            raise ValueError("현재 메인 URL 형식이 잘못되었습니다.")
        old = "https://" + old_parsed.hostname.lower() + "/"
        try:
            found = fetch_announced_url()
            record["announced_url"] = found
            if old == found:
                record["result"] = "unchanged"
                record["message"] = "안내 주소와 현재 설정이 동일합니다."
            else:
                validate_candidate(found)
                # The callback holds the plugin settings lock and writes the local config atomically.
                set_url(old, found)
                record["previous_url"] = old
                record["current_url"] = found
                record["changed_at_ts"] = now
                record["result"] = "updated"
                record["message"] = "안내 주소를 확인하고 메인 URL을 교체했습니다."
        except Exception as exc:
            record["result"] = "error"
            record["message"] = str(exc)[:180]
        _store(record)
        return dict(record)
