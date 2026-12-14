from __future__ import annotations

import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher

from .cdx import cdx_query
from .extract import (_load_json, _snapshot_text, classify, parse_status, parse_wayback,
                      snowflake_datetime, wayback_url)
from .i18n import t
from .net import TransientError

MAX_CANDIDATES = 4
WINDOW_DAYS = 14


def _identity(body, sid):
    # A reply or quote can introduce another author in the same capture.
    text, kind = _snapshot_text(body, classify(body))
    obj = _load_json(text) if kind == "json" else None
    if not isinstance(obj, dict):
        return None
    data = obj.get("data")
    if isinstance(data, dict) and str(data.get("id")) == sid:
        uid = str(data.get("author_id") or "")
        includes = obj.get("includes")
        users = includes.get("users") if isinstance(includes, dict) else None
        if not isinstance(users, list):
            return None
        names = {u["username"] for u in users if isinstance(u, dict) and str(u.get("id")) == uid
                 and isinstance(u.get("username"), str)}
        if len(names) != 1:
            return None
        handle = names.pop()
    elif str(obj.get("id_str") or obj.get("id")) == sid and isinstance(obj.get("user"), dict):
        user = obj["user"]
        uid = str(user.get("id_str") or user.get("id") or "")
        handle = user.get("screen_name")
    else:
        return None
    if re.fullmatch(r"[1-9][0-9]{0,19}", uid) and isinstance(handle, str) and re.fullmatch(r"\w{1,30}", handle, re.ASCII):
        return uid, handle
    return None


def _read_author(arch, row, user):
    sid = row["sid"]
    for modifier in ("id_", ""):
        request = wayback_url(arch.cfg.wayback_base, row["ts"], modifier, row["original"])
        resp = arch.client.get(request)
        if resp.status != 404:
            break
    if resp.status != 200:
        return None
    replay = parse_wayback(resp.url)
    path = rf"https?://(?:(?:www|mobile|m)\.)?(?:twitter|x)\.com/{re.escape(user)}/status(?:es)?/{sid}(?:[/?#].*)?"
    if not replay or not re.fullmatch(path, replay[2], re.I | re.ASCII):
        return None
    identity = _identity(resp.body, sid)
    if identity and identity[1].lower() == user.lower():
        return dict(account_id=identity[0], user=identity[1], sid=sid, url=resp.url)
    return None


def _stem(handle):
    return handle[:min(8, len(handle) - 1)] if len(handle) >= 7 else ""


def _candidates(rows, user, boundary, forward):
    handles = {}
    user = user.lower()
    stem = _stem(user)
    for r in rows:
        original = r["original"]
        if not re.match(r"^https?://(?:(?:mobile|www)\.)?(?:twitter|x)\.com/\w{1,30}/status(?:es)?/", original, re.I | re.ASCII):
            continue
        st = parse_status(original)
        if not st or not st[0] or str(r.get("statuscode")).startswith(("4", "5")):
            continue
        name, sid = st
        key = name.lower()
        stamp = r["timestamp"]
        if key == user or not key.startswith(stem) or not re.fullmatch(r"\d{14}", stamp):
            continue
        if (forward and stamp < boundary) or (not forward and stamp > boundary):
            continue
        handles.setdefault(key, []).append(dict(user=name, sid=sid, ts=stamp, original=original))
    ranked = []
    for key, items in handles.items():
        items.sort(key=lambda r: r["ts"], reverse=not forward)
        distance = abs(int(items[0]["ts"][:8]) - int(boundary[:8]))
        similarity = SequenceMatcher(None, key, user).ratio()
        ranked.append(((distance, -similarity, key), items))
    return [items for _, items in sorted(ranked)[:MAX_CANDIDATES]]


def _author(arch, rows, user):
    failure = None
    seen = set()
    for row in rows:
        if row["sid"] in seen:
            continue
        seen.add(row["sid"])
        try:
            author = _read_author(arch, row, user)
            if author:
                return author
        except TransientError as exc:
            failure = exc
        if len(seen) >= 3:
            break
    if failure:
        raise failure
    return None


def _seeds(arch, user, forward, since, until):
    order = "DESC" if forward else "ASC"
    return arch.db.q(f"""SELECT c.sid, c.ts, c.original FROM captures c JOIN tweets t USING(sid)
                       WHERE t.user = ? COLLATE NOCASE AND c.ts BETWEEN ? AND ?
                       AND length(c.ts)=14 AND (c.statuscode IS NULL OR c.statuscode IN ('-', '200'))
                       ORDER BY c.ts {order}, c.sid LIMIT 6""",
                     (user, (since or "").ljust(14, "0"), (until or "").ljust(14, "9")))


def _find_change(arch, user, forward, since, until, *, retry=False):
    rows = _seeds(arch, user, forward, since, until)
    if not rows:
        if any(isinstance(task, dict) and task.get("host") and task.get("user") == user
               and task.get("since") == since and task.get("until") == until
               for task in arch.db.meta_get("incomplete_search", [])):
            raise TransientError(t("account index still pending"))
        return None
    try:
        edge = datetime.strptime(rows[0]["ts"], "%Y%m%d%H%M%S")
    except ValueError:
        return None
    source = _author(arch, rows, user)
    if not source:
        return None
    delta = timedelta(days=WINDOW_DAYS)
    start, end = (edge, edge + delta) if forward else (edge - delta, edge)
    created = snowflake_datetime(source["account_id"])
    if created:
        start = max(start, created.replace(tzinfo=None))
    lo = max(start.strftime("%Y%m%d"), since or "")
    hi = end.strftime("%Y%m%d")
    if until and until.ljust(14, "9") < hi.ljust(14, "9"):
        hi = until
    if lo.ljust(14, "0") > hi.ljust(14, "9"):
        return None
    host = re.match(r"^https?://((?:mobile\.)?(?:twitter|x)\.com)/", rows[0]["original"], re.I)
    if not host:
        return None
    # A shorter retry window can avoid truncation on crowded prefixes.
    windows = [(lo, hi)]
    if retry:
        near = timedelta(days=2)
        if forward and (edge + near).strftime("%Y%m%d") < hi[:8]:
            windows.insert(0, (lo, (edge + near).strftime("%Y%m%d")))
        elif not forward and (edge - near).strftime("%Y%m%d") > lo[:8]:
            windows.insert(0, ((edge - near).strftime("%Y%m%d"), hi))
    failure = None
    checked = set()
    for first, last in windows:
        pool = cdx_query(arch.client, host[1] + "/" + _stem(user), match="prefix",
                         from_=first, to=last, limit=3000)
        for group in _candidates(pool, user, rows[0]["ts"], forward):
            name = group[0]["user"]
            if name.lower() in checked or len(checked) >= MAX_CANDIDATES:
                continue
            checked.add(name.lower())
            try:
                candidate = _author(arch, group, name)
            except TransientError as exc:
                failure = exc
                continue
            if candidate and candidate["account_id"] == source["account_id"] and candidate["sid"] != source["sid"]:
                return {"source": source, "match": candidate}
        if len(checked) >= MAX_CANDIDATES:
            break
    if failure:
        raise failure
    return None


def alias_tasks(user, since, until, directions=(True, False)):
    if not _stem(user):
        return []
    return [dict(user=user, aliases=True, forward=d, since=since, until=until) for d in directions]


def discover_aliases(arch, users, since=None, until=None, *, directions=(True, False), retry=False):
    added = []
    known = {name.lower() for name in users}
    for user in users:
        tasks = alias_tasks(user, since, until, directions)
        for task in tasks:
            arch._mark_incomplete(task)
        for task in tasks:
            arch.ui.info(t("  Checking archived handle changes for @{user}…", user=user))
            try:
                evidence = _find_change(arch, user, task["forward"], since, until, retry=retry)
            except TransientError as exc:
                arch.ui.warn(t("  Handle history for @{user} is incomplete ({error}). Run 'retry' to continue.",
                               user=user, error=exc))
                continue
            if evidence:
                alias = evidence["match"]["user"]
                with arch.db.tx():
                    history = arch.db.meta_get("handle_history", [])
                    if evidence not in history:
                        arch.db.meta_set("handle_history", history + [evidence])
                    names = arch.db.meta_get("users", [])
                    if alias.lower() not in {n.lower() for n in names}:
                        arch.db.meta_set("users", names + [alias])
                arch.ui.ok(t("  Verified @{user} and @{alias} with the same author ID {uid}.",
                             user=user, alias=alias, uid=evidence["source"]["account_id"]))
                if alias.lower() not in known:
                    arch.discover([alias], since, until)
                    known.add(alias.lower())
                    added.append(alias)
            arch._clear_incomplete(task)
    return added
