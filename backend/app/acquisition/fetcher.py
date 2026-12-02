"""Polite, safe downloader: host allow-list, SSRF guard, robots.txt, per-host rate limit, size cap.
Never solves or evades CAPTCHAs or logins: such responses end the fetch with status `blocked_human_required`.
"""
import ipaddress
import re
import socket
import threading
import time
import urllib.robotparser
from dataclasses import dataclass
from typing import Dict, Optional
from urllib.parse import urlparse

import httpx

from app.acquisition.sources import Source

USER_AGENT = "LegalRAG-Acquisition/1.0 (research; respects robots.txt)"
MAX_BYTES = 40 * 1024 * 1024
_lock = threading.Lock()
_last: Dict[str, float] = {}
_robots: Dict[str, Optional[urllib.robotparser.RobotFileParser]] = {}
CAPTCHA_RE = re.compile(r"captcha|g-recaptcha|hcaptcha|are you a robot|verify you are human", re.I)


class FetchRefused(Exception):
    pass


@dataclass
class Fetched:
    url: str
    content: bytes
    content_type: str
    status: int = 200


def _check_url(url: str, src: Source, allow_private: bool = False) -> str:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise FetchRefused("only http(s) URLs are allowed")
    host = u.hostname.lower()
    if src.allowed_hosts and host not in src.allowed_hosts:
        raise FetchRefused(f"host {host} is not in the allowed hosts of source '{src.id}'")
    if not src.allowed_hosts:
        raise FetchRefused(f"source '{src.id}' has no allowed_hosts configured")
    if not allow_private:
        try:
            for fam, *_x, sa in socket.getaddrinfo(host, None):
                ip = ipaddress.ip_address(sa[0])
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                    raise FetchRefused("host resolves to a private/loopback address")
        except socket.gaierror:
            raise FetchRefused("host does not resolve")
    return host


def _robots_ok(url: str, client: httpx.Client) -> bool:
    u = urlparse(url)
    base = f"{u.scheme}://{u.netloc}"
    if base not in _robots:
        rp = urllib.robotparser.RobotFileParser()
        try:
            r = client.get(base + "/robots.txt", timeout=10)
            if r.status_code == 200:
                rp.parse(r.text.splitlines())
            elif r.status_code in (401, 403):
                rp.disallow_all = True           # access restricted: treat as disallowed
            else:
                rp.allow_all = True
            _robots[base] = rp
        except httpx.HTTPError:
            _robots[base] = None                 # unreachable robots.txt: be conservative
    rp = _robots[base]
    return rp is not None and rp.can_fetch(USER_AGENT, url)


def _throttle(host: str, seconds: float) -> None:
    with _lock:
        wait = _last.get(host, 0) + seconds - time.time()
        _last[host] = time.time() + max(wait, 0)
    if wait > 0:
        time.sleep(wait)


def fetch(url: str, src: Source, allow_private: bool = False, headers: Optional[Dict[str, str]] = None) -> Fetched:
    host = _check_url(url, src, allow_private)
    if not src.enabled:
        raise FetchRefused(f"source '{src.id}' is disabled")
    if src.access == "restricted" and src.method == "manual" and not url.lower().split("?")[0].endswith((".pdf", ".html", ".htm")):
        raise FetchRefused("restricted source: only direct document URLs are allowed, no search automation")
    with httpx.Client(headers={"User-Agent": USER_AGENT, **(headers or {})}, follow_redirects=False, timeout=60) as c:
        if src.respect_robots and not _robots_ok(url, c):
            raise FetchRefused("disallowed by robots.txt")
        _throttle(host, src.rate_limit_seconds)
        cur = url
        for _ in range(4):                       # manual redirects so every hop is re-validated
            with c.stream("GET", cur) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    cur = str(httpx.URL(cur).join(r.headers["location"]))
                    _check_url(cur, src, allow_private)
                    continue
                if r.status_code in (401, 403, 429):
                    raise FetchRefused(f"blocked_human_required: HTTP {r.status_code} (login/limit); not bypassed")
                r.raise_for_status()
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf += chunk
                    if len(buf) > MAX_BYTES:
                        raise FetchRefused("document larger than 40 MB")
                ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if "html" in ctype and CAPTCHA_RE.search(buf[:200000].decode("utf-8", "ignore")):
                    raise FetchRefused("blocked_human_required: CAPTCHA page; not bypassed")
                return Fetched(cur, bytes(buf), ctype, r.status_code)
        raise FetchRefused("too many redirects")
