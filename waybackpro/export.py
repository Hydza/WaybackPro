from __future__ import annotations

import base64
import csv
import json
from contextlib import contextmanager
from datetime import datetime
from html import escape
from itertools import chain, groupby, islice
from operator import itemgetter
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import __version__
from .extract import parse_wayback
from .i18n import get_lang, t


def _wayback_view(tweet) -> str | None:
    if not tweet["capture_ts"] or not tweet["capture_url"]:
        return None
    replay = parse_wayback(tweet["capture_url"])
    if not replay:
        return None
    stamp, modifier, original = replay
    # Raw JSON may have no viewer page.
    if modifier not in ("im_", "if_") and tweet["format"] != "json":
        modifier = ""
    return f"https://web.archive.org/web/{stamp}{modifier}/{original}"


_MEDIA_ORDER = {"photo": 0, "gif": 1, "video": 2, "thumbnail": 3}


def _tweet_media(rows):
    files = {r["key"]: {"f": r["file"], "k": r["kind"], "v": r["variant"]}
             for r in rows if r["key"] is not None}
    if len(files) < 2:
        return list(files.values())
    for key in list(files):
        if key.startswith(("video:", "gif:")):
            files.pop("mini:" + key.split(":", 1)[1], None)
    return sorted(files.values(), key=lambda m: _MEDIA_ORDER.get(m["k"], 9))


def _tweets(db, csv_order=False):
    # CSV is chronological, preserving the gallery order for equal dates.
    order = "t.created_at DESC, t.sid DESC, mt.rowid"
    if csv_order:
        order = "COALESCE(t.created_at, '') ASC, " + order
    rows = db.x("""
        SELECT t.sid, t.user, t.name, t.created_at, t.text, t.stats, t.capture_ts, t.capture_url, t.state, t.format,
               t.file IS NOT NULL AS saved_snapshot,
               m.key, m.file, m.kind, m.variant
        FROM tweets AS t
        LEFT JOIN media_tweets AS mt ON mt.sid=t.sid
        LEFT JOIN media AS m ON m.key=mt.key AND m.state='ok' AND m.file IS NOT NULL
                                AND m.kind NOT IN ('avatar','banner')
        ORDER BY """ + order)
    for _, group in groupby(rows, itemgetter("sid")):
        tweet = next(group)
        media = _tweet_media(chain((tweet,), group))
        # Verification can requeue a missing snapshot while its text survives in SQLite.
        if tweet["state"] != "ok" and not media and not (tweet["saved_snapshot"] and tweet["text"]):
            continue
        yield {
            "id": tweet["sid"],
            "user": tweet["user"],
            "name": tweet["name"],
            "date": tweet["created_at"],
            "text": tweet["text"] or "",
            "stats": json.loads(tweet["stats"]) if tweet["stats"] else {},
            "wb": _wayback_view(tweet),
            "tw": f"https://twitter.com/{tweet['user'] or 'i/web'}/status/{tweet['sid']}",
            "m": media,
        }


def _orphans(db):
    # Profiles have their own gallery entries, even when associated with a tweet.
    for row in db.x("""
        SELECT m.file AS f, m.kind AS k, m.variant AS v FROM media AS m
        WHERE m.state='ok' AND m.file IS NOT NULL AND m.kind!='thumbnail'
          AND (m.kind IN ('avatar','banner') OR NOT EXISTS (
              SELECT 1 FROM media_tweets AS mt JOIN tweets AS tw ON tw.sid=mt.sid
              WHERE mt.key=m.key))
        ORDER BY m.rowid"""):
        yield dict(row)


def collect(db) -> dict:
    with db.tx():
        return {"tweets": list(_tweets(db)), "orphans": list(_orphans(db))}


@contextmanager
def _atomic_text(path: Path, encoding: str = "utf-8"):
    stream = NamedTemporaryFile("w", encoding=encoding, newline="", delete=False,
                                dir=path.parent, prefix=path.name + ".", suffix=".part")
    temp_path = Path(stream.name)
    try:
        with stream:
            yield stream
        temp_path.replace(path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def _csv_safe(value):
    # Spreadsheets may evaluate archived text as a formula.
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _write_gallery(db, html, tweets, title, lang):
    start, end, meta = _gallery_parts(title, lang)
    meta["incomplete"] = bool(db.meta_get("incomplete_search", []))
    html.write(start + '{"tweets": [')
    tweets.write("[")
    rows = _tweets(db)
    first = True
    while batch := list(islice(rows, 8)):
        if not first:
            html.write(", ")
            tweets.write(",")
        first = False
        # Only the outer array owns the brackets and final newline.
        html.write(_script_json(batch)[1:-1])
        tweets.write(json.dumps(batch, ensure_ascii=False, indent=1)[1:-2])
    tweets.write("]" if first else "\n]")
    html.write('], "orphans": [')
    for i, media in enumerate(_orphans(db)):
        if i:
            html.write(", ")
        html.write(_script_json(media))
    html.write('], "meta": ' + _script_json(meta) + "}" + end)


def _write_csv(db, stream):
    writer = csv.writer(stream)
    writer.writerow(["id", "user", "name", "date_utc", "text", "likes", "retweets", "files", "wayback", "twitter"])
    for tweet in _tweets(db, csv_order=True):
        stats = tweet["stats"]
        files = " ".join(media["f"] for media in tweet["m"])
        writer.writerow([
            tweet["id"], _csv_safe(tweet["user"]), _csv_safe(tweet["name"]), tweet["date"],
            _csv_safe(tweet["text"]), stats.get("likes"), stats.get("retweets"), files, tweet["wb"], tweet["tw"],
        ])


def _write_missing(db, stream):
    stream.write(t("# Generated {date}: what could NOT be recovered, and why", date=f"{datetime.now():%Y-%m-%d %H:%M}"))
    pending = db.meta_get("incomplete_search", []) or []
    if pending:
        stream.write("\n\n" + t("## Incomplete searches") + "\n")
    for task in pending:
        spec = {"user": task} if isinstance(task, str) else task
        scope = spec.get("host") or "CDX"
        if spec.get("aliases"):
            scope = t("Handle history")
            if "forward" in spec:
                scope += " / " + (t("after last capture") if spec["forward"] else t("before first capture"))
        elif not spec.get("host") and spec.get("pages"):
            scope = t("Profiles/timelines")
        stream.write(f"[pending] @{spec['user']} | {scope} | {spec.get('since') or '*'} - {spec.get('until') or '*'}\n")
    stream.write("\n\n" + t("## Media") + "\n")
    for row in db.x("SELECT * FROM repost_sources WHERE state!='ok' ORDER BY sid"):
        stream.write(f"[{row['state']}] repost {row['sid']} | {row['error'] or ''} | "
                     f"{row['source_sid']} | {row['media_keys']}\n")
    for media in db.x("SELECT key, kind, state, error, urls FROM media WHERE state NOT IN ('ok','skipped') "
                      "ORDER BY state, kind, key"):
        urls = json.loads(media["urls"])
        url = urls[0] if urls else ""
        stream.write(f"[{media['state']}] {media['kind']} {media['key']} | {media['error'] or ''} | {url}\n")
    stream.write("\n" + t("## Tweets") + "\n")
    for tweet in db.x("""SELECT sid, user, state, error,
                     (SELECT group_concat(DISTINCT c.error) FROM captures c WHERE c.sid=tweets.sid) AS details
                     FROM tweets WHERE state!='ok' ORDER BY state, sid"""):
        reason = tweet["details"] or tweet["error"] or ""
        stream.write(f"[{tweet['state']}] {tweet['sid']} @{tweet['user'] or '?'} | {reason}\n")


def _write_capture_links(db, stream):
    for ts, original in db.x("SELECT DISTINCT ts, original FROM captures ORDER BY ts, original"):
        stream.write(f"https://web.archive.org/web/{ts}/{original}\n")


def write_all(cfg, db, title: str) -> list[Path]:
    tweets = cfg.project_dir / "tweets.json"
    spreadsheet = cfg.project_dir / "tweets.csv"
    capture_links = cfg.project_dir / "capture_links.txt"
    # All exports must see the same SQLite snapshot.
    with db.tx(), _atomic_text(cfg.gallery_path) as html, _atomic_text(tweets) as data:
        _write_gallery(db, html, data, title, cfg.lang)
        # utf-8-sig adds the BOM that Excel needs to detect UTF-8.
        with _atomic_text(spreadsheet, "utf-8-sig") as csv_file, \
             _atomic_text(cfg.missing_path) as missing, _atomic_text(capture_links) as links:
            _write_csv(db, csv_file)
            _write_missing(db, missing)
            _write_capture_links(db, links)
    return [cfg.gallery_path, tweets, spreadsheet, cfg.missing_path]


_ASSETS = Path(__file__).with_name("assets")
_TEMPLATE = (_ASSETS / "gallery.html").read_text(encoding="utf-8")


def _script_json(value) -> str:
    # Archived text must never close the script element.
    return (json.dumps(value, ensure_ascii=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def _gallery_parts(title, lang):
    meta = {"version": __version__, "generated": datetime.now().isoformat(timespec="minutes"),
            "lang": lang or get_lang()}
    safe_title = escape(title or "Archive", quote=False)
    # Split before inserting the title, which may itself contain __DATA__.
    start, end = _TEMPLATE.split("__DATA__")
    try:
        font = (_ASSETS / "atkinson-hyperlegible-next-latin.woff2").read_bytes()
    except OSError:
        css = ""
    else:
        data = base64.b64encode(font).decode("ascii")
        css = ('@font-face{font-family:"Atkinson Hyperlegible Next";font-style:normal;font-weight:200 800;'
               f'font-display:swap;src:url(data:font/woff2;base64,{data}) format("woff2")}}')
    start = start.replace("__FONT__", css).replace("__LANG__", meta["lang"]).replace("__TITLE__", safe_title)
    return start, end, meta


def render_gallery(data: dict, title: str, lang: str | None = None) -> str:
    start, end, meta = _gallery_parts(title, lang)
    return start + _script_json(dict(data, meta=meta)) + end
