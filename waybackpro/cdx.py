from __future__ import annotations

import json
from typing import Iterator
from urllib.parse import urlencode

from .i18n import t
from .net import ServiceUnavailable, TransientError

DEFAULT_FL = "timestamp,original,statuscode,mimetype,length"


def cdx_pages(client, url: str, *, match: str | None = None, filters=(), fl: str = DEFAULT_FL,
              collapse: str | None = None, from_: str | None = None, to: str | None = None,
              limit: int | None = None, page_size: int = 5000, max_rows: int | None = 500_000,
              cursor: dict | None = None) -> Iterator[list[dict]]:
    # A negative limit requests the last N captures.
    base = client.cfg.wayback_base.rstrip("/")
    timemap = base + "/web/timemap/json"
    cdx = base + "/cdx/search/cdx"
    # Only the endpoint that issued a cursor can resume it.
    use_timemap = (cursor.get("timemap") if cursor and cursor.get("key")
                   else getattr(client, "prefer_timemap", False) is True)
    endpoint = timemap if use_timemap else cdx
    timeout = client.cfg.index_timeout or client.cfg.timeout
    fields = fl.split(",")
    params = [("url", url)]
    if match:
        params.append(("matchType", match))
    params.extend([("output", "json"), ("fl", fl)])
    for f in filters:
        params.append(("filter", f))
    if collapse:
        params.append(("collapse", collapse))
    if from_:
        params.append(("from", from_))
    if to:
        params.append(("to", to))
    paged = not limit or limit > 0
    remaining = abs(limit) if limit else max_rows
    resume = cursor.get("key") if cursor else None
    seen = {resume} if resume else set()
    while True:
        p = list(params)
        size = min(remaining, page_size) if remaining is not None else page_size
        p.append(("limit", str(size if paged else limit)))
        if paged:
            p.append(("showResumeKey", "true"))
        if resume:
            p.append(("resumeKey", resume))
        query = "?" + urlencode(p)
        if getattr(client, "index_paused", False) is True:
            raise TransientError(t("Both indexes are temporarily unavailable"))
        if resume:
            resp = client.get(endpoint + query, timeout=timeout, fail_on_unavailable=True)
            if cursor is not None and resp.status in (400, 404, 410):
                cursor.clear()  # The next retry must request a fresh first page.
        else:
            try:
                resp = client.get(endpoint + query, timeout=timeout, fail_on_unavailable=True)
            except ServiceUnavailable:
                endpoint = cdx if endpoint == timemap else timemap
                if getattr(client, "defer_index", False) is True and client.gates["cdx"].cooling_left():
                    client.prefer_timemap = endpoint == timemap
                    raise TransientError(t("Index lookup deferred during the shared pause"))
                if endpoint == timemap:
                    client.ui.info(t("  CDX unavailable. Trying TimeMap after the shared pause."))
                else:
                    client.ui.info(t("  TimeMap unavailable. Trying CDX after the shared pause."))
                try:
                    resp = client.get(endpoint + query, timeout=timeout, fail_on_unavailable=True)
                except ServiceUnavailable:
                    client.index_down_until = client.gates["cdx"].cooldown_until
                    raise
        if resp.status != 200:
            raise TransientError(f"CDX HTTP {resp.status}")
        text = resp.body.decode("utf-8", "replace").strip()
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise TransientError(t("Invalid CDX response: {error}", error=e)) from None
        if not isinstance(data, list):
            raise TransientError(t("Unexpected CDX response format"))
        first_page = not resume
        resume = None
        rows = []
        for i, row in enumerate(data):
            if i == 0 and row == fields:
                continue
            if row == []:
                # The cursor is a final one-cell row after a blank separator.
                key = data[i + 1] if i + 2 == len(data) else None
                if not isinstance(key, list) or len(key) != 1 or not isinstance(key[0], str) or not key[0].strip():
                    raise TransientError(t("Invalid CDX resume key"))
                resume = key[0]
                if resume in seen:
                    if cursor is not None:
                        cursor.clear()
                    raise TransientError(t("Repeated CDX resume key"))
                seen.add(resume)
                break
            if not isinstance(row, list) or len(row) != len(fields):
                raise TransientError(t("Malformed CDX result row"))
            rows.append(dict(zip(fields, row)))
        if first_page:
            client.prefer_timemap = endpoint == timemap
        more = bool(resume)
        if remaining is not None:
            if len(rows) > remaining:
                more = True
                del rows[remaining:]
            remaining -= len(rows)
        if rows:
            if cursor is not None:
                cursor.clear()
                if resume:
                    cursor.update(key=resume, timemap=endpoint == timemap)
            yield rows
        if remaining == 0:
            if more and not limit:
                raise TransientError(t("CDX scan incomplete after {rows} rows", rows=max_rows))
            return
        if not paged or not resume:
            return


def cdx_query(client, url: str, *, match: str | None = None, filters=(), fl: str = DEFAULT_FL,
              collapse: str | None = None, from_: str | None = None, to: str | None = None,
              limit: int | None = None, page_size: int = 5000, max_rows: int | None = 500_000) -> list[dict]:
    pages = cdx_pages(client, url, match=match, filters=filters, fl=fl, collapse=collapse,
                      from_=from_, to=to, limit=limit, page_size=page_size, max_rows=max_rows)
    return [row for page in pages for row in page]
