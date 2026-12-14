from __future__ import annotations

import base64
import http.client
import io
import itertools
import math
import random
import ssl
import threading
import time
import zlib
from email.utils import parsedate_to_datetime
from urllib.parse import unquote, urljoin, urlsplit

from .i18n import Translation, error_text, t

TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504, 509, 520, 521, 522, 523, 524, 525, 526, 598, 599}
REDIRECT_STATUS = {301, 302, 303, 307, 308}
NET_ERRORS = (OSError, http.client.HTTPException, EOFError)


class Stopped(Exception):
    pass


class RequestLimit(Stopped):
    pass


class TransientError(Exception):
    """Temporary failure after exhausting retries (network, 429, 5xx)."""


class ServiceUnavailable(TransientError):
    """A timeout or transient server error on a request with an alternate endpoint."""


class _TransientHTTP(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


class TooLarge(Exception):
    pass


def sleep_interruptible(seconds: float, stop: threading.Event) -> None:
    end = time.monotonic() + max(0.0, seconds)
    while True:
        if stop.is_set():
            raise Stopped()
        left = end - time.monotonic()
        if left <= 0:
            return
        stop.wait(min(left, 0.5))


def describe(e: BaseException) -> str:
    name = type(e).__name__
    text = error_text(e)
    message = f"{name}: {text.strip() or name}"[:240]
    if isinstance(text, Translation):
        return Translation(message, f"{name}: {text.english}"[:240])
    return message


class Gate:
    """Share rate limits, cooldowns and recovery probes across workers."""

    def __init__(self, name: str, rps: float, ui, base_penalty: float, max_penalty: float):
        self.name = name
        self.interval = 1.0 / rps if rps and rps > 0 else 0.0
        self.ui = ui
        self.base = base_penalty
        self.max = max_penalty
        self.lock = threading.Lock()
        self.next_slot = 0.0
        self.cooldown_until = 0.0
        self.penalty = 0.0
        self.streak = 0
        self.requests = 0
        self.penalties = 0
        self.slowdown = 1.0
        self.probe_needed = False
        self.probing = False

    def wait(self, stop: threading.Event, *, defer_cooldown: bool = False) -> bool:
        # A 429 from another worker can extend the delay while this worker sleeps.
        while not stop.is_set():
            with self.lock:
                now = time.monotonic()
                if self.cooldown_until > now and (defer_cooldown or self.cooldown_until - now > self.max):
                    raise TransientError(t("Request to {service} deferred during the shared pause", service=self.name))
                delay = max(self.next_slot, self.cooldown_until) - now
                if self.probing:
                    delay = max(delay, 0.25)
                if delay <= 0:
                    self.next_slot = now + self.interval * self.slowdown * random.uniform(0.85, 1.15)
                    self.requests += 1
                    self.probing, self.probe_needed = self.probe_needed, False
                    return self.probing
            sleep_interruptible(delay, stop)
        raise Stopped()

    def finish_probe(self):
        with self.lock:
            self.probing = False

    def penalize(self, reason: str, retry_after: float | None = None) -> float:
        with self.lock:
            now = time.monotonic()
            self.streak = 0
            if now < self.cooldown_until:
                if retry_after:
                    self.cooldown_until = max(self.cooldown_until, now + retry_after)
                return self.cooldown_until - now
            self.penalty = min(self.max, self.penalty * 2 if self.penalty else self.base)
            wait = max(self.penalty, retry_after or 0.0)
            if wait:
                self.probe_needed = True
                self.slowdown = min(4.0, self.slowdown * 2)
            self.cooldown_until = now + wait
            self.penalties += 1
        if self.ui:
            self.ui.warn(t("  {service}: {reason}. Pausing all requests to this service for {seconds}s.",
                           service=self.name, reason=reason, seconds=int(wait)))
        return wait

    def success(self) -> None:
        with self.lock:
            if time.monotonic() < self.cooldown_until:
                return
            self.streak += 1
            if self.streak >= 15:
                self.penalty = self.penalty / 2 if self.penalty / 2 >= self.base else 0.0
                self.slowdown = max(1.0, self.slowdown / 2)
                self.streak = 0

    def cooling_left(self) -> float:
        return max(0.0, self.cooldown_until - time.monotonic())


class Response:
    __slots__ = ("status", "headers", "body", "url", "reason")

    def __init__(self, status, headers, body, url, reason=""):
        self.status = status
        self.headers = headers
        self.body = body
        self.url = url
        self.reason = reason

    def header(self, name: str, default=None):
        return self.headers.get(name.lower(), default)


def parse_proxy(spec: str) -> dict:
    spec = spec.strip()
    user = pwd = None
    if "://" not in spec and spec.count(":") == 3:  # host:port:user:pass
        host, port, user, pwd = spec.split(":")
    else:
        if "://" not in spec:
            spec = "http://" + spec
        p = urlsplit(spec)
        host, port = p.hostname, p.port or 8080
        user = unquote(p.username) if p.username else None
        pwd = unquote(p.password) if p.password else None
    headers = {}
    if user:
        token = base64.b64encode(f"{user}:{pwd or ''}".encode()).decode()
        headers["Proxy-Authorization"] = f"Basic {token}"
    return {"host": host, "port": int(port), "headers": headers, "key": f"{host}:{port}"}


def _retry_after(value) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            deadline = parsedate_to_datetime(value).timestamp()
        except (ValueError, TypeError, OverflowError, OSError):
            return None
        return max(0.0, deadline - time.time())
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _read_capped(r, limit: int, stop: threading.Event | None = None) -> bytes:
    read = getattr(r, "read1", r.read)
    body = io.BytesIO()
    while True:
        if stop is not None and stop.is_set():
            raise Stopped()
        chunk = read(1 << 20)
        if not chunk:
            return body.getvalue()
        if body.tell() + len(chunk) > limit:
            raise TooLarge(t("over {mb} MB", mb=limit // (1024 * 1024)))
        body.write(chunk)


def _decompress(body: bytes, enc: str, limit: int) -> bytes:
    """Limit decompressed size and tolerate incorrect encoding headers."""
    wbits = [16 + zlib.MAX_WBITS] if "gzip" in enc else [zlib.MAX_WBITS, -zlib.MAX_WBITS]
    for wb in wbits:
        try:
            d = zlib.decompressobj(wb)
            out = d.decompress(body, limit + 1)
            if len(out) > limit:
                raise TooLarge(t("over {mb} MB once decompressed", mb=limit // (1024 * 1024)))
            if not d.eof:
                raise EOFError(t("Incomplete compressed response"))
            return out
        except zlib.error:
            continue
    if body.startswith(b"\x1f\x8b") and "gzip" in enc:
        raise EOFError(t("Invalid gzip response"))
    return body


def _in_domain(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


class Client:
    def __init__(self, cfg, ui, stop: threading.Event):
        self.cfg = cfg
        self.ui = ui
        self.stop = stop
        self.local = threading.local()
        self.ctx = ssl.create_default_context()
        if cfg.insecure:
            self.ctx.check_hostname = False
            self.ctx.verify_mode = ssl.CERT_NONE
        k = cfg.penalty_scale
        self.gates = {
            "wayback": Gate("Wayback", cfg.rps_wayback, ui, 20 * k, 900 * k),
            "cdx": Gate("Wayback CDX", cfg.rps_cdx, ui, 30 * k, 900 * k),
            "twimg": Gate("CDN Twitter", cfg.rps_twimg, ui, 10 * k, 300 * k),
            "other": Gate("other", 2.0, ui, 10 * k, 120 * k),
        }
        self.proxies = [parse_proxy(p) for p in cfg.proxies]
        self._proxy_counter = itertools.count()
        self.index_down_until = 0.0
        self.prefer_timemap = False
        self.request_lock = threading.Lock()
        self.request_count = 0
        self.limit_reached = False

    def _budget(self, *, claim=False):
        with self.request_lock:
            if self.cfg.max_requests is not None and self.request_count >= self.cfg.max_requests:
                self.limit_reached = True
                raise RequestLimit()
            if claim:
                self.request_count += 1
                self.local.requests = self.thread_requests + 1

    @property
    def thread_requests(self):
        """Distinguish a failed lookup from a pause caused by another worker."""
        return getattr(self.local, "requests", 0)

    @property
    def defer_index(self):
        """A download worker can keep processing direct links during an index outage."""
        return getattr(self.local, "defer_index", False)

    @property
    def index_paused(self):
        return time.monotonic() < self.index_down_until

    def gate_for(self, host: str, path: str) -> Gate:
        host = (host or "").lower()
        if _in_domain(host, "archive.org"):
            index = path.startswith("/cdx/") or path.rstrip("/") == "/web/timemap/json"
            return self.gates["cdx"] if index else self.gates["wayback"]
        if _in_domain(host, "twimg.com"):
            return self.gates["twimg"]
        return self.gates["other"]

    def _proxy(self):
        if not self.proxies:
            return None
        if not hasattr(self.local, "proxy_idx"):
            self.local.proxy_idx = next(self._proxy_counter)
        return self.proxies[self.local.proxy_idx % len(self.proxies)]

    def _rotate_proxy(self) -> None:
        if self.proxies:
            self.local.proxy_idx = getattr(self.local, "proxy_idx", 0) + 1

    def _conns(self) -> dict:
        if not hasattr(self.local, "conns"):
            self.local.conns = {}
        return self.local.conns

    def _drop(self, key) -> None:
        c = self._conns().pop(key, None)
        getattr(self.local, "idle_since", {}).pop(key, None)
        if c is not None:
            try:
                c.close()
            except OSError as exc:
                self.ui.debug(f"Connection close failed: {exc}")

    def close(self) -> None:
        for key in list(self._conns()):
            self._drop(key)

    def _connection(self, scheme: str, host: str, port: int):
        proxy = self._proxy()
        key = (scheme, host, port, proxy["key"] if proxy else None)
        conns = self._conns()
        c = conns.get(key)
        last = getattr(self.local, "idle_since", {}).get(key)
        if c is not None and last is not None and time.monotonic() - last >= 30:
            # The peer may have closed keep-alive during a long shared pause.
            self._drop(key)
            c = None
        if c is None:
            tmo = self.cfg.timeout
            address = (proxy["host"], proxy["port"]) if proxy else (host, port)
            if scheme == "https":
                c = http.client.HTTPSConnection(*address, timeout=tmo, context=self.ctx)
                if proxy:
                    c.set_tunnel(host, port, headers=proxy["headers"])
            else:
                c = http.client.HTTPConnection(*address, timeout=tmo)
            conns[key] = c
        return c, key, proxy

    def _once(self, url: str, timeout: float | None = None) -> Response:
        parts = urlsplit(url)
        orig_host = parts.hostname or ""
        mapped = self.cfg.host_map.get(orig_host)
        target_host = urlsplit(mapped) if mapped else parts
        scheme = target_host.scheme or "https"
        host = target_host.hostname or ""
        port = target_host.port or (443 if scheme == "https" else 80)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        c, key, proxy = self._connection(scheme, host, port)
        tmo = timeout or self.cfg.timeout
        if c.timeout != tmo:
            c.timeout = tmo
            if c.sock is not None:
                c.sock.settimeout(tmo)
        target = url if (proxy and scheme == "http") else path
        headers = {
            "User-Agent": self.cfg.user_agent,
            "Accept": "*/*",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
        }
        if proxy and scheme == "http":
            headers.update(proxy["headers"])
        if mapped:
            headers["X-Original-Host"] = orig_host
        try:
            c.request("GET", target, headers=headers)
            r = c.getresponse()
            # HTTPResponse.length decreases as the body is read.
            expected = r.length
            if expected is not None and expected > self.cfg.max_bytes:
                raise TooLarge(f"{expected // (1024 * 1024)} MB")
            body = _read_capped(r, self.cfg.max_bytes, self.stop)
            if expected is not None and len(body) != expected:
                raise EOFError(t("Incomplete HTTP response ({received} of {expected} bytes)",
                                 received=len(body), expected=expected))
            enc = (r.getheader("Content-Encoding") or "").lower()
            if "gzip" in enc or "deflate" in enc:
                body = _decompress(body, enc, self.cfg.max_bytes)
        except BaseException:
            self._drop(key)
            raise
        if r.will_close:
            self._drop(key)
        else:
            if not hasattr(self.local, "idle_since"):
                self.local.idle_since = {}
            self.local.idle_since[key] = time.monotonic()
        hdrs = {k.lower(): v for k, v in r.getheaders()}
        return Response(r.status, hdrs, body, url, r.reason)

    def _follow(self, url: str, max_redirects: int, timeout: float | None = None, on_redirect=None) -> Response:
        seen = set()
        cur = url
        resp = None
        for _ in range(max_redirects + 1):
            self._budget()
            parts = urlsplit(cur)
            gate = self.gate_for(parts.hostname or "", parts.path)
            defer = (gate is self.gates["cdx"] and self.defer_index
                     or getattr(self.local, "media_worker", False))
            probe = gate.wait(self.stop, defer_cooldown=defer)
            try:
                self._budget(claim=True)
                resp = self._once(cur, timeout)
            except NET_ERRORS as e:
                gate.penalize(describe(e))
                self._rotate_proxy()
                if isinstance(e, ConnectionRefusedError) and gate in (self.gates["cdx"], self.gates["wayback"]):
                    # Both endpoints share the same host, so a refused connection affects both.
                    self.index_down_until = max(self.index_down_until, gate.cooldown_until)
                    if gate is self.gates["cdx"]:
                        raise TransientError(describe(e)) from e
                raise
            else:
                if resp.status in TRANSIENT_STATUS:
                    gate.penalize(f"HTTP {resp.status}", _retry_after(resp.header("retry-after")))
                    # Record the rate limit before the next budget check.
                    if resp.status == 429 and defer and gate.cooling_left():
                        raise TransientError("HTTP 429")
                    raise _TransientHTTP(resp.status)
            finally:
                if probe:
                    gate.finish_probe()
            loc = resp.header("location")
            if resp.status in REDIRECT_STATUS and loc:
                nxt = urljoin(cur, loc.strip())
                if nxt in seen or nxt == cur or urlsplit(nxt).scheme.lower() not in ("http", "https"):
                    return resp
                if on_redirect is not None and on_redirect(cur, nxt, resp.status) is False:
                    return resp
                seen.add(cur)
                cur = nxt
                continue
            gate.success()
            resp.url = cur
            return resp
        return resp

    def get(self, url: str, retries: int | None = None, max_redirects: int = 8, timeout: float | None = None,
            *, fail_on_unavailable: bool = False, on_redirect=None) -> Response:
        retries = self.cfg.retries if retries is None else retries
        attempt = 0
        while True:
            if self.stop.is_set():
                raise Stopped()
            try:
                return self._follow(url, max_redirects, timeout, on_redirect)
            except TooLarge as e:
                raise TransientError(t("file too large ({error})", error=e))
            except _TransientHTTP as e:
                if fail_on_unavailable and (e.status == 408 or e.status >= 500):
                    raise ServiceUnavailable(str(e)) from e
                last = str(e)
            except NET_ERRORS as e:
                if fail_on_unavailable and isinstance(e, (TimeoutError, ConnectionResetError, EOFError,
                                                         http.client.IncompleteRead, http.client.RemoteDisconnected)):
                    raise ServiceUnavailable(describe(e)) from e
                last = describe(e)
            attempt += 1
            if attempt > retries:
                raise TransientError(last)
            self._budget()
            self.ui.debug(t("    retry {attempt}/{total} ({error}) {url}", attempt=attempt, total=retries, error=last, url=url))
            sleep_interruptible(min(60, 2 ** attempt) * random.uniform(0.7, 1.3) * self.cfg.penalty_scale, self.stop)
