from __future__ import annotations

import json

from .cdx import cdx_query
from .extract import (_dig, _load_json, _snapshot_text, _v2_media_links, classify, extract_media, is_video_file, parse_status,
                      parse_wayback, snowflake_datetime, wayback_url)
from .i18n import t
from .net import TRANSIENT_STATUS, Stopped, TransientError


def _attachments(body, row, thumbs, requested):
    text, kind = _snapshot_text(body, classify(body))
    obj = _load_json(text) if kind == "json" else None
    data = obj.get("data") if isinstance(obj, dict) else None
    if (not isinstance(data, dict) or str(data.get("id")) != row["source_sid"]
            or str(data.get("author_id")) != row["author_id"]):
        return {}
    keys = _dig(data, "attachments", "media_keys")
    media = _dig(obj, "includes", "media")
    if not isinstance(keys, list) or not isinstance(media, list):
        return {}
    expected = requested.intersection(keys)
    result = {}
    for m in media:
        key = m.get("media_key") if isinstance(m, dict) else None
        if not isinstance(key, str) or key not in expected:
            continue
        links = _v2_media_links(key, m)
        bag = extract_media(" ".join(links), thumbs=thumbs)
        family, number = key.split("_")
        accepted = []
        for item in bag.values():
            if family == "3" and item["kind"] == "photo":
                accepted.append(item)
            elif family == "7" and item["key"] in ("video:" + number, "mini:" + number):
                accepted.append(item)
            elif family == "16" and item["kind"] in ("gif", "thumbnail"):
                accepted.append(item)
        if accepted:
            result[key] = accepted
    return result


def _alternates(arch, original, seen, lookup):
    cfg = arch.cfg
    # Archived Twitter API captures frequently have '-' instead of HTTP 200.
    query = f"{original}:{cfg.since}:{cfg.until}:{cfg.max_captures}"
    captures = None if cfg.force else arch.db.media_index(lookup, query)
    if captures is None:
        captures = cdx_query(arch.client, original, match="exact",
                             from_=cfg.since, to=cfg.until, limit=cfg.max_captures + 1)
        arch.db.save_media_index(lookup, query, captures)
    http = original.replace("https:", "http:")
    targets = {original.lower(): original, http.lower(): http}
    for cap in captures:
        stamp = cap.get("timestamp")
        target = cap.get("original")
        if (not isinstance(stamp, str) or len(stamp) != 14 or not stamp.isdigit() or stamp in seen
                or str(cap.get("statuscode")) not in ("200", "-") or not isinstance(target, str)
                or target.lower() not in targets):
            continue
        if (cfg.since and stamp < cfg.since) or (cfg.until and stamp[:len(cfg.until)] > cfg.until):
            continue
        # Keep the trusted handle spelling even if the index changes its case.
        yield stamp, targets[target.lower()]


def _usable(item):
    return item["kind"] == "photo" or (
        item["kind"] in ("gif", "video") and
        any(is_video_file(url) for url in item["urls"]))


def recover_reposts(arch, rows):
    row = rows[0]
    sid = row["source_sid"]
    date = snowflake_datetime(sid)
    ts = date.strftime("%Y%m%d%H%M%S") if date else row["capture_ts"]
    original = f"https://twitter.com/{row['handle']}/status/{sid}"
    lookup = "repost:" + sid
    recent = {} if arch.cfg.force else {r["url"]: r["status"] for r in arch.db.media_history(lookup)}
    requested = {key for item in rows for key in json.loads(item["media_keys"])}
    videos = {key for key in requested if key.startswith("7_")}
    matches = {}
    recovered = set()
    seen = set()
    replay = error = None
    reason = t("no capture date")

    def read_capture(stamp, target):
        nonlocal replay, reason
        seen.add(stamp)
        url = wayback_url(arch.cfg.wayback_base, stamp, "id_", target)
        if url in recent:
            reason = f"HTTP {recent[url]}"
            replay = replay or url
            return
        response = arch.client.get(url)
        final = parse_wayback(response.url)
        status = parse_status(final[2]) if final else None
        if status and status[1] == sid and len(final[0]) == 14:
            seen.add(final[0])
        if not matches:
            replay = response.url
        if response.status in TRANSIENT_STATUS:
            raise TransientError(f"HTTP {response.status}")
        if response.status != 200:
            arch.db.note_media_response(lookup, url, response.status)
            reason = f"HTTP {response.status}"
            return
        if not status or status[1] != sid or len(final[0]) != 14:
            reason = t("redirect to different tweet")
            return
        found = _attachments(response.body, row, arch.cfg.thumbnails, requested - recovered)
        if found:
            replay = response.url
        reason = None
        for key, items in found.items():
            for item in items:
                matches.setdefault(key, []).append(dict(item, ts=item["ts"] or [final[0]]))
                if _usable(item):
                    recovered.add(key)

    pending = requested
    interrupted = None
    if ts and ts.isdigit():
        try:
            read_capture(ts, original)
            pending = videos - recovered
            if pending and arch.cfg.max_captures > 1:
                for count, (stamp, target) in enumerate(_alternates(arch, original, seen, lookup), start=2):
                    read_capture(stamp, target)
                    if videos <= recovered or count >= arch.cfg.max_captures:
                        break
        except TransientError as exc:
            error = str(exc)
        except Stopped as exc:
            interrupted = exc

    results = set()
    with arch.db.tx():
        for item in rows:
            keys = set(json.loads(item["media_keys"]))
            for key in keys:
                for media in matches.get(key, ()):
                    arch.db.add_media(media, item["sid"])
            missing = keys - recovered
            state, detail = "ok", None
            if missing:
                state = "failed" if error is not None and missing & pending else "missing"
                if interrupted is not None:
                    state = "pending"
                detail = (error if state == "failed" else None) or (reason if not matches else None) or t(
                    "unresolved attachment keys: {keys}", keys=", ".join(sorted(missing)))
            arch.db.x("UPDATE repost_sources SET state=?, replay=?, error=? WHERE sid=? AND source_sid=?",
                      (state, replay, detail, item["sid"], sid))
            results.add(state)
    if interrupted is not None:
        raise interrupted
    return "failed" if "failed" in results else "empty" if "missing" in results else "ok"
