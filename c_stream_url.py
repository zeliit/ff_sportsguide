"""Validation for provider C HLS URLs captured from the trusted C iframe.

Do not pin a CDN hostname or a single /live/... path layout here.  The
provider rotates CDN domains and may change path/query signing.  Security is
kept by only accepting normal public-style HTTPS hostnames and safe HLS paths;
callers only sign URLs that were captured from the provider iframe.
"""
import hashlib
import ipaddress
import re
from urllib.parse import parse_qsl, unquote, urlsplit

HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", re.I)
STREAM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,120}$")


def _valid_public_host(host):
    host = str(host or "").strip().lower().rstrip(".")
    if not host or len(host) > 253 or host == "localhost" or host.endswith((".localhost", ".local")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    labels = host.split(".")
    return len(labels) >= 2 and all(HOST_LABEL_RE.fullmatch(label) for label in labels)


def _safe_query(query):
    if not query:
        return True
    if len(query) > 2048:
        return False
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=False, max_num_fields=32)
    except (ValueError, TypeError):
        return False
    if not pairs:
        return False
    for key, value in pairs:
        if not key or len(key) > 128 or len(value) > 1024:
            return False
        if any(ord(ch) < 32 for ch in key + value):
            return False
    return True


def validate_root_stream_url(value):
    url = str(value or "").strip()
    if not url or len(url) > 4096:
        raise ValueError("허용되지 않은 중계 C HLS 주소입니다.")

    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not _valid_public_host(parsed.hostname)
        or parsed.port not in (None, 443)
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise ValueError("허용되지 않은 중계 C HLS 주소입니다.")

    raw_path = parsed.path
    try:
        decoded_path = unquote(raw_path)
    except Exception:
        decoded_path = raw_path
    if (
        not raw_path.startswith("/")
        or not raw_path.lower().endswith(".m3u8")
        or "\\" in decoded_path
        or "\x00" in decoded_path
        or "//" in decoded_path
        or "/./" in decoded_path
        or "/../" in decoded_path
        or decoded_path.endswith("/..")
    ):
        raise ValueError("중계 C HLS 경로 형식이 올바르지 않습니다.")
    if not _safe_query(parsed.query):
        raise ValueError("중계 C HLS 쿼리 형식이 올바르지 않습니다.")

    parts = [part for part in decoded_path.split("/") if part]
    candidate = ""
    if len(parts) >= 2:
        parent = parts[-2]
        if STREAM_ID_RE.fullmatch(parent):
            candidate = parent
    if not candidate:
        stem = parts[-1][:-5] if parts else ""
        if STREAM_ID_RE.fullmatch(stem):
            candidate = stem
    if not candidate:
        candidate = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]

    return url, candidate, parsed.hostname
