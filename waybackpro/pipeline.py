from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass
from itertools import islice, zip_longest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .aliases import alias_tasks, discover_aliases
from .cdx import cdx_pages, cdx_query
from .db import DB
from .extract import (QUALITY_NAMES, classify, extract_media, extract_page_tweets, is_profile_page, is_video_file, media_spec,
                      normalize_links, parse_snapshot, parse_status, parse_wayback, photo_quality, rank_cdx_rows,
                      referenced_tweets, sniff, snowflake_datetime, urls_in_text, video_area, wayback_url)
from .net import Client, RequestLimit, Stopped, TransientError
from .reposts import recover_reposts
from .i18n import error_text, join_messages, t
from .ui import Clock, fmt_duration, summary_table

IMAGE_EXTS = {"jpg", "png", "gif", "webp"}
VIDEO_EXTS = {"mp4", "webm"}
TEXT_SUFFIXES = {".txt", ".csv", ".log", ".md", ".list"}
ACCOUNT_HOSTS = ("twitter.com", "x.com", "mobile.twitter.com")
SNAP_SUFFIXES = {".json", ".html", ".htm"}
MEDIA_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".mp4", ".webm"}
KIND_ORDER = {"photo": 0, "video": 1, "gif": 2, "avatar": 3, "banner": 4, "thumbnail": 5}
KIND_LABELS = {"photo": "Photos", "video": "Videos", "gif": "GIFs", "avatar": "Avatars", "banner": "Banners",
               "thumbnail": "Thumbnails"}


# Fresh captures can reopen previously exhausted tweets.
PENDING_TWEETS = """(state IN ('pending','failed') OR
                   ((state IN ('empty','no_capture') OR format='page') AND EXISTS
                    (SELECT 1 FROM captures c WHERE c.sid=tweets.sid AND c.state IN ('pending','failed'))))"""


def _qmarks(seq):
    return ",".join("?" * len(seq))


@dataclass
class _Replay:
    key: str
    url: str
    origin: str
    errors: list[str] | None = None
    transient: str | None = None


class Archiver:
    def __init__(self, cfg, ui, stop: threading.Event | None = None):
        self.cfg = cfg
        self.ui = ui
        self.stop = stop or threading.Event()
        cfg.adopt_legacy_files()
        cfg.ensure_dirs()
        ui.open_log(cfg.log_path)
        self.db = DB(cfg.db_path)
        self.client = Client(cfg, ui, self.stop)
        self._authors_cache: set | None = None
        self.list_only = False

    def begin_list_scope(self):
        # List-only runs must leave unrelated pending work alone.
        self.db.x("CREATE TEMP TABLE listed_tweets(sid TEXT PRIMARY KEY)")
        self.db.x("CREATE TEMP TABLE listed_media(key TEXT PRIMARY KEY)")
        self.list_only = True

    def _tweet_scope(self):
        return "AND sid IN (SELECT sid FROM listed_tweets)" if self.list_only else ""

    def _media_scope(self):
        return ("""AND key IN (SELECT key FROM listed_media UNION
                   SELECT key FROM media_tweets JOIN listed_tweets USING(sid))""" if self.list_only else "")

    def close(self):
        try:
            self.client.close()
        finally:
            self.db.close()

    def add_link(self, url: str, source: str = "list") -> str | None:
        url = normalize_links(url).strip().rstrip("\\")
        capture = parse_wayback(url)
        original = capture[2] if capture else url
        if "twimg.com/" in original.lower():
            bag = extract_media(url, include_profile=True)
            for item in bag.values():
                self.db.add_media(item)
                if self.list_only:
                    self.db.x("INSERT OR IGNORE INTO listed_media VALUES(?)", (item["key"],))
            return "media" if bag else None

        status = parse_status(original)
        if not status:
            return None
        user, sid = status
        self.db.upsert_tweet(sid, user)
        if self.list_only:
            self.db.x("INSERT OR IGNORE INTO listed_tweets VALUES(?)", (sid,))
        if capture and capture[0]:
            self.db.add_capture(sid, capture[0], original.split("#")[0], None, None, source)
        return "tweet"

    def add_text(self, text: str, source: str = "list") -> dict:
        counts = {"tweet": 0, "media": 0}
        with self.db.tx():
            for url in urls_in_text(text):
                kind = self.add_link(url, source)
                if kind:
                    counts[kind] += 1
        return counts

    def import_paths(self, paths, exclude=()) -> dict:
        exclude = {Path(path).resolve() for path in exclude}
        target = self.cfg.project_dir.resolve()
        totals = {"tweet": 0, "media": 0, "snapshots": 0, "media_files": 0, "invalid": 0}
        files = []
        for path in map(Path, paths):
            if not path.is_dir():
                if path.is_file():
                    files.append(path)
                else:
                    self.ui.warn(t("Does not exist: {path}", path=path))
                continue
            # Explicit subfolders are valid inputs, but never import the active project.
            skip = exclude.difference(path.resolve().parents) | {target}
            for file in sorted(path.rglob("*")):
                if not file.is_file():
                    continue
                resolved = file.resolve()
                if resolved not in skip and skip.isdisjoint(resolved.parents):
                    files.append(file)

        for file in files:
            suffix = file.suffix.lower()
            try:
                if suffix in TEXT_SUFFIXES:
                    counts = self.add_text(file.read_bytes().decode("utf-8-sig", "replace"))
                    if counts["tweet"] or counts["media"]:
                        self.ui.info(t("  {name}: {tweets} tweet links, {media} media links",
                                       name=file.name, tweets=counts["tweet"], media=counts["media"]))
                    totals["tweet"] += counts["tweet"]
                    totals["media"] += counts["media"]
                elif suffix in SNAP_SUFFIXES:
                    totals["snapshots"] += self._import_snapshot(file)
                elif suffix in MEDIA_SUFFIXES:
                    imported = self._import_media_file(file)
                    if imported is not None:
                        totals["media_files" if imported else "invalid"] += 1
            except Exception as exc:
                self.ui.warn(t("  Could not import {path}: {error}", path=file, error=exc))
                self.ui.emit(traceback.format_exc(), level="TRACE", console=False)
        return totals

    def _import_snapshot(self, path: Path) -> bool:
        name = path.name
        status = re.search(r"(?<!\d)(\d{15,20})(?!\d)", name)
        if not status:
            return False
        sid = status.group(1)
        stamp = re.search(r"(?<!\d)(\d{14})(?!\d)", name.replace(sid, ""))
        ts = stamp.group(1) if stamp else "imported"
        body = path.read_bytes()
        kind = classify(body)
        if kind not in ("json", "html"):
            return False
        info = parse_snapshot(body, sid, kind, self.cfg.profile_images, self.cfg.thumbnails)
        if not info["useful"]:
            return False
        self.db.upsert_tweet(sid, info.get("user"))
        tweet = self.db.get_tweet(sid)
        dest = _safe_path(self.cfg.tweets_dir, f"{sid}_{ts}.{kind}")
        if not dest.exists():
            _atomic_copy(path, dest)
        if tweet["state"] != "ok":
            self._save_tweet_info(sid, info, ts, None, dest, kind)
        else:
            self.db.add_repost(sid, info.get("repost"))
            for item in info["media"].values():
                self.db.add_media(item, sid)
        return True

    def _import_media_file(self, path: Path) -> bool | None:
        stem = path.stem
        match = re.fullmatch(r"(?:\d{4}-\d{2}-\d{2}_)?(video|gif|mini|avatar|banner)_(.+)", stem)
        if match:
            prefix, identifier = match.groups()
            kind = "thumbnail" if prefix == "mini" else prefix
            key = f"{prefix}:{identifier}"
        else:
            match = re.fullmatch(r"(?:\d{4}-\d{2}-\d{2}_|\d{14}_)?([A-Za-z0-9_-]{8,40})", stem)
            if not match:
                return None
            key, kind = match.group(1), "photo"
        with path.open("rb") as stream:
            head = stream.read(64)
        ext = sniff(head)
        size = path.stat().st_size
        allowed = VIDEO_EXTS if kind in ("video", "gif") else IMAGE_EXTS
        if size < 200 or ext not in allowed:
            return False
        existing = self.db.get_media(key)
        if existing and existing["state"] == "ok" and existing["file"] and (self.cfg.project_dir / existing["file"]).exists():
            return None
        if not existing:
            url = f"https://pbs.twimg.com/media/{key}.{ext}" if kind == "photo" else None
            self.db.add_media({"key": key, "kind": kind, "ext": ext, "urls": [url] if url else [], "ts": []})
        dest = _safe_path(self.cfg.media_dir, f"{stem}.{ext}")
        if not dest.exists() or not path.samefile(dest):
            _atomic_copy(path, dest)
        sha = _sha256_file(dest)
        self.db.update_media(key, state="ok", file=dest.relative_to(self.cfg.project_dir).as_posix(),
                             origin="imported", variant="unknown", size=size, sha256=sha, error=None)
        return True

    def plan_search(self, users, explicit):
        since, until = self.cfg.since, self.cfg.until
        pending = self.db.meta_get("incomplete_search", [])
        tasks = [dict(user=user, since=since, until=until, host=host)
                 for user in users for host in ACCOUNT_HOSTS]
        if self.cfg.aliases:
            for user in explicit:
                tasks.extend(alias_tasks(user, since, until))
        if self.cfg.profiles:
            tasks.extend(dict(user=user, since=since, until=until, pages=True, max_pages=self.cfg.max_pages)
                         for user in users)
        # Legacy entries can be plain handles. Keep their position in the queue.
        existing = {frozenset(task.items()) for task in pending if isinstance(task, dict)}
        for task in tasks:
            identity = frozenset(task.items())
            if identity not in existing:
                pending.append(task)
                existing.add(identity)
        self.db.meta_set("incomplete_search", pending)

    def discover(self, users, since=None, until=None, *, only_host=None) -> int:
        total_new = 0
        for user in users:
            user = user.strip().lstrip("@")
            if not user:
                continue
            self.ui.title(t("Searching Wayback for captures of @{user}", user=user))
            self.db.x("CREATE TEMP TABLE IF NOT EXISTS discovered(sid TEXT PRIMARY KEY)")
            self.db.x("DELETE FROM discovered")
            incomplete = False
            for host in ([only_host] if only_host else ACCOUNT_HOSTS):
                if self.stop.is_set():
                    raise Stopped()
                count = new_tweets = 0
                task = {"user": user, "since": since, "until": until, "host": host}
                checkpoint = f"cursor:{host}:{user.lower()}:{since}:{until}"
                cursor = self.db.meta_get(checkpoint, {}) if only_host else {}
                self.ui.info(t("  Checking {host} for @{user}…", host=host, user=user))
                if cursor:
                    self.ui.info(t("  Continuing from the last saved index page."))
                # TimeMap can return redirects and API captures with no status code.
                try:
                    for rows in cdx_pages(self.client, f"{host}/{user}/", match="prefix",
                                          from_=since, to=until, max_rows=None, cursor=cursor):
                        with self.db.tx():
                            for row in rows:
                                if str(row.get("statuscode")).startswith(("4", "5")):
                                    continue
                                status = parse_status(row["original"])
                                if not status or (status[0] or "").lower() != user.lower():
                                    continue
                                sid = status[1]
                                self.db.x("INSERT OR IGNORE INTO discovered VALUES(?)", (sid,))
                                new_tweets += self.db.upsert_tweet(sid, status[0])
                                self.db.add_capture(sid, row["timestamp"], row["original"], row.get("statuscode"),
                                                    row.get("mimetype"), "cdx")
                                count += 1
                            if cursor:
                                self.db.meta_set(checkpoint, cursor)
                                self._mark_incomplete(task)
                        if cursor:
                            self.ui.info(t("  {host}: saved {n} matches. Requesting the next page.",
                                           host=host, n=count))
                except (TransientError, Stopped, KeyboardInterrupt) as e:
                    if not cursor:
                        self.db.x("DELETE FROM meta WHERE k=?", (checkpoint,))
                    self._mark_incomplete(task)
                    if not isinstance(e, TransientError):
                        raise
                    incomplete = True
                    self.ui.err(t("  {host}: CDX lookup failed ({error}). Run 'retry' to resume.",
                                  host=host, error=e))
                else:
                    self.db.x("DELETE FROM meta WHERE k=?", (checkpoint,))
                    self._clear_incomplete(task)
                    self.ui.info(t("  {host}: {captures} captures → {new} new tweets", host=host, captures=count, new=new_tweets))
                total_new += new_tweets
            n = self.db.one("SELECT COUNT(*) n FROM discovered")["n"]
            if incomplete:
                stored = self.db.one("""SELECT COUNT(*) n FROM tweets t WHERE user=? COLLATE NOCASE
                                      AND EXISTS(SELECT 1 FROM captures c WHERE c.sid=t.sid)""", (user,))["n"]
                self.ui.warn(t("  Search incomplete for @{user}. Indexed IDs in this project: {n}.", user=user, n=stored))
            else:
                self.ui.ok(t("  @{user}: {n} distinct tweets with at least one capture", user=user, n=n))
        return total_new

    def discover_aliases(self, users, since=None, until=None, **kwargs):
        return discover_aliases(self, users, since, until, **kwargs)

    def _mark_incomplete(self, task):
        pending = self.db.meta_get("incomplete_search", [])
        if task not in pending:
            self.db.meta_set("incomplete_search", pending + [task])

    def _clear_incomplete(self, task):
        pending = self.db.meta_get("incomplete_search", [])
        if task in pending:
            pending.remove(task)
            self.db.meta_set("incomplete_search", pending)

    def redo_incomplete_discovery(self, max_pages: int = 600):
        profiles = self.cfg.profiles and max_pages > 0
        for task in self.db.meta_get("incomplete_search", []):
            legacy = isinstance(task, str)
            spec = {"user": task} if legacy else task
            user = spec["user"]
            pages = spec.get("pages", False)
            since, until = spec.get("since"), spec.get("until")
            if spec.get("aliases"):
                if not self.cfg.aliases:
                    continue
                directions = (spec["forward"],) if "forward" in spec else (True, False)
                added = self.discover_aliases([user], since, until, directions=directions, retry=True)
                if profiles and added:
                    self.discover_pages(added, since, until, max_pages)
                if "forward" not in spec:
                    self._clear_incomplete(task)
                continue
            if pages and not profiles:
                continue
            self.ui.info(t("Resuming the search for {users}", users="@" + user))
            if not pages and not spec.get("host"):
                self._clear_incomplete(task)
            try:
                if not pages:
                    self.discover([user], since, until, only_host=spec.get("host"))
                if profiles and (legacy or pages):
                    limit = min(max_pages, spec.get("max_pages", max_pages))
                    self.discover_pages([user], since, until, limit)
                    if pages and limit != spec.get("max_pages"):
                        self._clear_incomplete(task)  # A smaller retry replaces the original scope.
            except BaseException:
                self._mark_incomplete(task)
                raise

    def authors(self) -> set:
        users = {u.lower() for u in self.db.meta_get("users", [])}
        users |= {r["user"].lower() for r in self.db.q("SELECT DISTINCT user FROM tweets WHERE user IS NOT NULL")}
        return users

    def users_from_tweets(self) -> list[str]:
        rows = self.db.q("SELECT user, COUNT(*) n FROM tweets WHERE user IS NOT NULL GROUP BY lower(user) ORDER BY n DESC")
        return [r["user"] for r in rows]

    def discover_pages(self, users, since=None, until=None, max_pages: int = 600) -> int:
        if max_pages <= 0:
            return 0
        added = 0
        self.db.x("""CREATE TEMP TABLE IF NOT EXISTS candidates(
                     ts TEXT, original TEXT, PRIMARY KEY(ts, original)) WITHOUT ROWID""")
        for user in users:
            user = user.strip().lstrip("@")
            if not user:
                continue
            self.ui.title(t("Searching archived profiles and timelines for @{user}", user=user))
            self.db.x("DELETE FROM candidates")
            queries = [(f"{h}/{user}", ["statuscode:200", "!original:.*/status.*"]) for h in ACCOUNT_HOSTS]
            queries += [
                (f"syndication.twitter.com/srv/timeline-profile/screen-name/{user}", ["statuscode:200"]),
                (f"cdn.syndication.twimg.com/timeline/profile?screen_name={user}", ["statuscode:200"]),
                (f"syndication.twitter.com/timeline/profile?screen_name={user}", ["statuscode:200"]),
            ]
            task = {"user": user, "since": since, "until": until, "pages": True, "max_pages": max_pages}
            self._mark_incomplete(task)
            incomplete = False
            profile_link = re.compile(r"(?:/screen-name/|[?&]screen_name=)" + re.escape(user) + r"(?:[/?&#]|$)", re.I)
            for prefix, filters in queries:
                syndicated = prefix.startswith(("syndication.", "cdn.syndication."))
                if self.stop.is_set():
                    raise Stopped()
                self.ui.info(t("  Checking {host} for @{user}…", host=prefix.split("/")[0], user=user))
                try:
                    for rows in cdx_pages(self.client, prefix, match="prefix", filters=filters, collapse="digest",
                                          from_=since, to=until, max_rows=None):
                        with self.db.tx():
                            for row in rows:
                                url = row["original"]
                                matches = profile_link.search(url) if syndicated else is_profile_page(url, user)
                                if not matches:
                                    continue
                                self.db.x("INSERT OR IGNORE INTO candidates VALUES(?,?)", (row["timestamp"], url))
                except TransientError as e:
                    self.ui.err(t("  {host}: CDX lookup failed ({error}). Run 'retry' to resume.",
                                  host=prefix, error=e))
                    incomplete = True
                    self._mark_incomplete(task)
            if not incomplete:
                self._clear_incomplete(task)
            count = self.db.one("SELECT COUNT(*) n FROM candidates")["n"]
            take = min(count, max_pages)
            new = selected = 0
            with self.db.tx():
                for i, (ts, original) in enumerate(self.db.x("SELECT ts, original FROM candidates ORDER BY ts, original")):
                    # Include the first and last snapshots when the sample has room for both.
                    if i != selected * (count - 1) // max(1, take - 1):
                        continue
                    cur = self.db.x("INSERT OR IGNORE INTO pages(ts,original,user,updated) VALUES(?,?,?,?)",
                                    (ts, original, user, time.time()))
                    new += cur.rowcount
                    selected += 1
                    if selected == take:
                        break
            added += new
            self.ui.info(t("  {n} distinct profile/timeline pages ({new} new)", n=take, new=new))
        return added

    def fetch_pages(self) -> dict:
        states = ["pending", "failed"] + (["empty"] if self.cfg.force else [])
        rows = self.db.q(f"SELECT ts, original FROM pages WHERE state IN ({_qmarks(states)}) ORDER BY ts LIMIT ?",
                         (*states, self.cfg.limit or -1))
        self._authors_cache = self.authors()
        return self.run_pool(t("Profiles/timelines"), [(r["ts"], r["original"]) for r in rows], self._page_worker)

    def _page_worker(self, item) -> str:
        ts, original = item
        url = wayback_url(self.cfg.wayback_base, ts, "id_", original)
        try:
            resp = self.client.get(url)
        except TransientError as e:
            self.db.x("UPDATE pages SET state='failed', error=?, updated=? WHERE ts=? AND original=?",
                      (str(e), time.time(), ts, original))
            return "failed"
        kind = classify(resp.body) if resp.status == 200 else "error"
        found = []
        if kind in ("html", "json"):
            found = extract_page_tweets(resp.body, kind, self._authors_cache, self.cfg.profile_images, self.cfg.thumbnails)
        new_tweets = new_media = 0
        for tw in found:
            n_new, n_media = self._register_found(tw, ts, url)
            new_tweets += n_new
            new_media += n_media
        linked = self._queue_references(resp.body, kind, self._authors_cache)
        state = "ok" if found or linked else "empty"
        self.db.x("UPDATE pages SET state=?, found=?, error=?, updated=? WHERE ts=? AND original=?",
                  (state, len(found), None if state == "ok" else t("no tweets ({kind})", kind=kind), time.time(), ts, original))
        if state == "ok":
            self.ui.ok(t("  page {date} {url} → {n} tweets ({new} new), {media} media", date=ts[:8],
                         url=original[:60], n=len(found), new=new_tweets, media=new_media))
        return state

    def _queue_references(self, body, kind, authors, current=None):
        if self.list_only or not authors:
            return 0
        refs = referenced_tweets(body, kind, authors)
        refs.pop(current, None)
        if refs:
            with self.db.tx():
                for sid, user in refs.items():
                    self.db.upsert_tweet(sid, user)
        return len(refs)

    def _register_thread(self, body, kind, authors, page, sid, ts, url):
        if self.list_only or not authors:
            return
        self._queue_references(body, kind, authors, sid)
        for tweet in page:
            if tweet["sid"] != sid and (tweet.get("user") or "").lower() in authors:
                self._register_found(tweet, ts, url)

    def _add_media(self, sid, items, ts) -> int:
        added = 0
        for item in items:
            if not item["ts"] and ts and ts.isdigit():
                item = dict(item, ts=[ts])
            added += self.db.add_media(item, sid)
        return added

    def _register_found(self, found: dict, ts: str, src_url: str) -> tuple[int, int]:
        sid = found["sid"]
        with self.db.tx():
            new = int(self.db.upsert_tweet(sid, found.get("user")))
            self.db.add_repost(sid, found.get("repost"))
            media = self._add_media(sid, found["media"].values(), ts)
            if not (found.get("text") or found.get("repost") or found["media"]):
                return new, media

            # Keep the thread as a fallback until a standalone capture is available.
            tweet = self.db.get_tweet(sid)
            fields = {key: found[key] for key in ("text", "created_at", "user", "name") if found.get(key) and not tweet[key]}
            if not tweet["created_at"] and not fields.get("created_at"):
                date = snowflake_datetime(sid)
                if date:
                    fields["created_at"] = date.isoformat(timespec="seconds")
            if tweet["state"] != "ok" and not tweet["file"]:
                fields.update(state="ok", capture_ts=ts, capture_url=src_url, format="page", error=None)
            if fields:
                self.db.update_tweet(sid, **fields)
        return new, media

    def run_pool(self, label: str, items: list, fn) -> dict:
        total = len(items)
        counts = {"ok": 0, "failed": 0, "empty": 0, "skipped": 0}
        if not total:
            self.ui.info(t("{label}: nothing pending.", label=label))
            return counts
        pending = deque(items)
        lock = threading.Lock()
        clock = Clock()

        def status():
            done = sum(counts.values())
            elapsed = clock.elapsed()
            rate = done / elapsed if elapsed > 0 else 0
            eta = (total - done) / rate if rate else 0
            pause = max((gate.cooling_left() for gate in self.client.gates.values()), default=0)
            extra = t(" | pause {seconds}s", seconds=int(pause)) if pause > 1 else ""
            progress = t("{ok} saved, {failed} failed, {empty} empty", **counts)
            self.ui.set_status(f"{label}: {done}/{total} {progress}"
                               f" | {rate * 60:.1f}/min | ETA {fmt_duration(eta)}{extra}")

        def worker(finished):
            try:
                # CDX fallbacks must not occupy every download slot during an outage.
                self.client.local.defer_index = True
                self.client.local.media_worker = fn == self._media_worker
                while not self.stop.is_set():
                    try:
                        item = pending.popleft()
                    except IndexError:
                        return
                    try:
                        result = fn(item)
                    except Stopped:
                        return
                    except Exception as exc:
                        self.ui.err(t("  Unexpected error with {item}: {error}", item=item, error=exc))
                        self.ui.emit(traceback.format_exc(), level="TRACE", console=False)
                        result = "failed"
                    with lock:
                        counts[result if result in counts else "failed"] += 1
                        status()
            finally:
                finished.set()

        finished = [threading.Event() for _ in range(max(1, min(self.cfg.threads, total)))]
        threads = [threading.Thread(target=worker, args=(event,), daemon=True, name=f"w{i}")
                   for i, event in enumerate(finished)]
        self.ui.title(t("{label}: {total} to process with {threads} threads", label=label, total=total,
                        threads=len(threads)))
        status()
        try:
            for thread in threads:
                thread.start()
            for event in finished:
                while not event.wait(0.5):
                    if self.ui.tty:
                        with lock:
                            status()
        except KeyboardInterrupt:
            self.stop.set()
            self.ui.end_status()
            self.ui.warn(t("Stopping after the current downloads finish…"))
        finally:
            # An interrupted join can return while a worker still uses SQLite.
            for thread, event in zip(threads, finished):
                if thread.ident is None:  # interrupted during startup
                    continue
                while True:
                    try:
                        event.wait()
                        thread.join()
                        break
                    except KeyboardInterrupt:
                        self.stop.set()
        self.ui.end_status()
        summary = t("{label}: {ok} saved, {failed} temporary failures, {empty} empty",
                    label=label, **counts)
        skipped = t(", {n} skipped", n=counts["skipped"]) if counts["skipped"] else ""
        self.ui.info(join_messages(summary, skipped, ", ", fmt_duration(clock.elapsed())))
        if self.stop.is_set():
            raise Stopped()
        if self.client.limit_reached is True:
            raise RequestLimit()
        return counts

    def fetch_dated_links(self, ids) -> int:
        pending = []
        for sid in dict.fromkeys(ids):
            if self.db.one(f"SELECT 1 FROM tweets WHERE sid=? AND {PENDING_TWEETS}", (sid,)):
                pending.append(sid)
                if len(pending) == self.cfg.limit:
                    break
        if pending:
            self._authors_cache = self.authors()
            self.run_pool("Tweets", pending, lambda sid: self._tweet_worker(sid, dated_only=True))
        return len(pending)

    def fetch_tweets(self, *, already_tried=0) -> dict:
        force = " OR state IN ('empty','no_capture')" if self.cfg.force else ""
        rows = self.db.q(f"SELECT sid FROM tweets WHERE ({PENDING_TWEETS}{force}) "
                         f"{self._tweet_scope()} ORDER BY sid LIMIT ?",
                         (max(0, self.cfg.limit - already_tried) if self.cfg.limit else -1,))
        self._authors_cache = self.authors()
        return self.run_pool("Tweets", [r["sid"] for r in rows], self._tweet_worker)

    def _capture_candidates(self, tweet, dated_only=False):
        sid, user = tweet["sid"], tweet["user"]
        captures = self.db.captures_for(sid)
        for capture in captures:
            if self.cfg.force or capture["state"] not in ("missing", "empty"):
                yield capture
        if dated_only or (captures and not any(c["source"] in ("list", "lookup") for c in captures)):
            return
        if not captures and user and not self.cfg.since and not self.cfg.until:
            date = snowflake_datetime(sid)
            if date:
                # A date inferred from the ID needs a matching replay before we store it.
                yield {"ts": date.strftime("%Y%m%d%H%M%S"), "source": "hint",
                       "original": f"https://twitter.com/{user}/status/{sid}"}
        routes = [f"{user}/status", f"{user}/statuses"] if user else ["i/web/status", "i/status"]
        failure = None
        for route in routes:
            for host in ACCOUNT_HOSTS:
                try:
                    rows = cdx_query(self.client, f"{host}/{route}/{sid}", match="prefix",
                                     filters=["!statuscode:[45].."], limit=40,
                                     from_=self.cfg.since, to=self.cfg.until)
                except TransientError as exc:
                    failure = exc
                    continue
                fresh = []
                with self.db.tx():
                    for row in rows:
                        match = parse_status(row["original"])
                        if not match or match[1] != sid:
                            continue
                        if self.db.add_capture(sid, row["timestamp"], row["original"], row.get("statuscode"),
                                               row.get("mimetype"), "lookup"):
                            fresh.append({"ts": row["timestamp"], "original": row["original"], "mimetype": row.get("mimetype")})
                yield from fresh
        if failure:
            raise failure

    def _tweet_worker(self, sid: str, *, dated_only=False) -> str:
        tweet = self.db.get_tweet(sid)
        self.db.update_tweet(sid, attempts=(tweet["attempts"] or 0) + 1)
        transient = None
        tried = 0
        candidates = self._capture_candidates(tweet, dated_only)
        while tried < self.cfg.max_captures:
            try:
                capture = next(candidates)
            except StopIteration:
                break
            except TransientError as e:
                transient = join_messages("CDX: ", error_text(e))
                break
            hint = capture.get("source") == "hint"
            if not hint:
                tried += 1
            if self.stop.is_set():
                raise Stopped()

            stamp, original = capture["ts"], capture["original"]
            # Some API captures only work through the image replay or HTML viewer.
            modifiers = ("id_",)
            if capture.get("source") == "list" or "json" in (capture.get("mimetype") or ""):
                modifiers = ("id_", "im_", "if_", "")
            try:
                for modifier in modifiers:
                    url = wayback_url(self.cfg.wayback_base, stamp, modifier, original)
                    response = self.client.get(url)
                    if response.status != 404:
                        break
            except TransientError as e:
                transient = error_text(e)
                self.db.set_capture(sid, stamp, original, "failed", transient)
                continue
            if response.status != 200:
                self.db.set_capture(sid, stamp, original, "missing", f"HTTP {response.status}")
                continue
            kind = classify(response.body)
            if kind not in ("json", "html", "text"):
                self.db.set_capture(sid, stamp, original, "empty", t("content: {kind}", kind=kind))
                continue
            final = parse_wayback(response.url)
            identity = parse_status(final[2] if final else response.url)
            if identity and identity[1] != sid:
                self.db.set_capture(sid, stamp, original, "missing", t("redirect to different tweet"))
                continue
            page = []
            info = parse_snapshot(response.body, sid, kind, self.cfg.profile_images, self.cfg.thumbnails, page_out=page)
            if hint and (not final or not identity or len(final[0]) != 14
                         or not any(item["sid"] == sid for item in page)
                         or (info.get("user") or "").lower() != tweet["user"].lower()):
                continue
            if not info["useful"]:
                self.db.set_capture(sid, stamp, original, "empty", t("no text or media"))
                continue
            real_ts = final[0] if final else stamp
            ext = "txt" if kind == "text" else kind
            dest = _safe_path(self.cfg.tweets_dir, f"{sid}_{real_ts}.{ext}")
            _atomic_write(dest, response.body)
            with self.db.tx():
                if hint:
                    stamp, original = real_ts, final[2]
                    mime = "application/json" if kind == "json" else "text/html"
                    self.db.add_capture(sid, stamp, original, "200", mime, "replay")
                self.db.set_capture(sid, stamp, original, "ok")
                self._save_tweet_info(sid, info, real_ts, response.url, dest, kind)
            if self._authors_cache is None:
                self._authors_cache = self.authors()
            authors = self._authors_cache | ({tweet["user"].lower()} if tweet["user"] else set())
            self._register_thread(response.body, kind, authors, page, sid, real_ts, response.url)
            n = sum(m["kind"] != "thumbnail" for m in info["media"].values())
            preview = (info.get("text") or "").replace("\n", " ")[:60]
            self.ui.ok(t("  tweet {sid} ({date}) {n} media, {preview}", sid=sid, date=real_ts[:8], n=n, preview=preview))
            return "ok"
        if dated_only:
            # Leave discovery, alternate dates and syndication to the normal pass.
            return "failed" if transient else "skipped"
        if self.cfg.syndication and not self.stop.is_set():
            try:
                if self._try_syndication(sid):
                    return "ok"
            except TransientError as e:
                transient = transient or error_text(e)
        # Another worker may have recovered this tweet inside a thread.
        if self.db.get_tweet(sid)["format"] == "page":
            return "ok"
        if transient:
            self.db.update_tweet(sid, state="failed", error=transient)
            self.ui.warn(t("  tweet {sid}: temporary error ({error}). Queued for retry.", sid=sid, error=transient))
            return "failed"
        # A capped lookup may still have untried routes.
        limited = tried == self.cfg.max_captures and not self.cfg.force
        if self.db.one("SELECT 1 FROM captures WHERE sid=? AND "
                       "(state='pending' OR (? AND source IN ('list','lookup'))) LIMIT 1", (sid, limited)):
            self.db.update_tweet(sid, state="pending", error=t("untried captures remain"))
            return "skipped"
        state = "empty" if tried or self.db.one("SELECT 1 FROM captures WHERE sid=?", (sid,)) else "no_capture"
        self.db.update_tweet(sid, state=state, error=t("captures without useful content") if state == "empty"
                             else t("Wayback has no captures"))
        self.ui.debug(f"  tweet {sid}: {state}")
        return "empty"

    def _try_syndication(self, sid: str) -> bool:
        rows = cdx_query(self.client, f"cdn.syndication.twimg.com/tweet-result?id={sid}", match="prefix",
                         filters=["statuscode:200"], limit=5, from_=self.cfg.since, to=self.cfg.until)
        for r in rows:
            if parse_qs(urlsplit(r["original"]).query).get("id") != [sid]:
                continue
            url = wayback_url(self.cfg.wayback_base, r["timestamp"], "id_", r["original"])
            resp = self.client.get(url)
            if resp.status != 200 or classify(resp.body) != "json":
                continue
            info = parse_snapshot(resp.body, sid, "json", self.cfg.profile_images, self.cfg.thumbnails)
            if info["useful"]:
                dest = _safe_path(self.cfg.tweets_dir, f"{sid}_{r['timestamp']}_syndication.json")
                _atomic_write(dest, resp.body)
                self._save_tweet_info(sid, info, r["timestamp"], url, dest, "json")
                self.ui.ok(t("  tweet {sid} recovered via syndication ({date})", sid=sid, date=r["timestamp"][:8]))
                return True
        return False

    def _save_tweet_info(self, sid, info, ts, url, dest: Path, kind):
        with self.db.tx():
            self.db.add_repost(sid, info.get("repost"))
            tweet = self.db.get_tweet(sid)
            self.db.update_tweet(
                sid, state="ok", text=info.get("text") or tweet["text"], created_at=info.get("created_at") or tweet["created_at"],
                user=info.get("user") or tweet["user"], name=info.get("name") or tweet["name"], lang=info.get("lang") or tweet["lang"],
                stats=info.get("stats") or tweet["stats"] or {}, file=dest.relative_to(self.cfg.project_dir).as_posix(),
                capture_ts=ts, capture_url=url, format=kind, error=None,
            )
            self._add_media(sid, info["media"].values(), ts)

    def fetch_reposts(self):
        states = ["pending", "failed"] + (["missing"] if self.cfg.force else [])
        rows = self.db.q(f"""SELECT r.*, t.capture_ts FROM repost_sources r JOIN tweets t USING(sid)
                            WHERE r.state IN ({_qmarks(states)}) {self._tweet_scope()}
                            ORDER BY r.source_sid LIMIT ?""", (*states, self.cfg.limit or -1))
        if not rows:
            return
        sources = {}
        for row in rows:
            key = row["source_sid"], row["author_id"], row["handle"].lower()
            sources.setdefault(key, []).append(row)
        return self.run_pool(t("Original posts with missing attachments"), list(sources.values()),
                             lambda group: recover_reposts(self, group))

    def fetch_media(self) -> dict:
        states = ["pending", "failed"] + (["missing"] if self.cfg.force else [])
        # With a request limit, give known replays a turn before looking up metadata.
        ready = self._ready_media(states) if self.cfg.max_requests else []
        if ready:
            first = self.run_pool(t("Photos and videos"), ready, self._media_worker)
            if self.cfg.limit and first["ok"] + first["failed"] >= self.cfg.limit:
                return first
        self.fetch_reposts()
        kinds = ["photo", "video", "gif"]
        if self.cfg.thumbnails:
            kinds.append("thumbnail")
        if self.cfg.profile_images:
            kinds.extend(("avatar", "banner"))
        main, thumbnails = self._media_queue(kinds, states)
        if ready:
            reserved = {item.key for item in ready}
            main = [key for key in main if key not in reserved]
            if self.cfg.limit:
                remaining = self.cfg.limit - len(ready)
                main, thumbnails = main[:remaining], thumbnails[:max(0, remaining - len(main))]
            main = [item for item in ready if item.errors is not None] + main
        counts = self.run_pool(t("Photos and videos"), main, self._media_worker)
        if ready:
            # A skipped replay still has alternatives in the second pass.
            counts["ok"] += first["ok"]
            counts["failed"] += first["failed"]
        if thumbnails:
            thumbnail_counts = self.run_pool(t("Thumbnails of videos not recovered"), thumbnails, self._media_worker)
            for key in counts:
                counts[key] += thumbnail_counts[key]
        return counts

    def _ready_media(self, states):
        slots = max(0, self.cfg.max_requests - self.client.request_count)
        if self.cfg.limit:
            slots = min(slots, self.cfg.limit)
        photos = self._ready_kind("photo", states)
        videos = self._ready_kind("video", states)
        pairs = zip_longest(photos, videos)
        return list(islice((item for pair in pairs for item in pair if item), slots))

    def _ready_kind(self, kind, states):
        rows = self.db.x(f"""SELECT key, EXISTS(
                            SELECT 1 FROM media_http h WHERE h.key=media.key AND target IS NOT NULL
                        ) AS redirected FROM media WHERE state IN ({_qmarks(states)})
                        AND kind=? {self._media_scope()}
                        AND (redirected OR instr(urls,'archive.org/web/') OR EXISTS(
                            SELECT 1 FROM media_index i WHERE i.key=media.key
                            AND candidates NOT IN ('[]','null') AND i.updated>?))
                        ORDER BY redirected DESC, attempts, key""", (*states, kind, time.time() - 3600))
        for row in rows:
            key = row["key"]
            media = self.db.get_media(key)
            history = self.db.media_history(key)
            plan = self._media_plan(media, media_spec(media), None, history, known_only=True)
            replay = next(plan, None)
            if replay:
                yield _Replay(key, *replay)

    def _media_queue(self, kinds, states):
        # Resume redirects first, then interleave videos with photos.
        queues = {kind: deque() for kind in kinds}
        main = []
        limit = self.cfg.limit
        for kind in kinds:
            rows = self.db.q(f"""SELECT key, EXISTS(
                                     SELECT 1 FROM media_http h WHERE h.key=media.key AND h.target IS NOT NULL
                                 ) AS resume FROM media
                                 WHERE state IN ({_qmarks(states)}) AND kind=? {self._media_scope()}
                                 ORDER BY resume DESC, attempts, key LIMIT ?""", (*states, kind, limit or -1))
            for row in rows:
                if row["resume"] and kind in ("photo", "video"):
                    main.append(row["key"])
                else:
                    queues[kind].append(row["key"])
        while queues["photo"] or queues["video"]:
            for kind in ("photo", "photo", "video"):
                if queues[kind]:
                    main.append(queues[kind].popleft())
        for kind in ("gif", "avatar", "banner"):
            main.extend(queues.get(kind, ()))
        thumbs = list(queues.get("thumbnail", ()))
        if limit:
            return main[:limit], thumbs[:max(0, limit - len(main))]
        return main, thumbs

    def _media_ts(self, media) -> str:
        if media["ts_hints"]:
            return media["ts_hints"][0]
        for tweet in self.db.tweets_of_media(media["key"]):
            if tweet.get("capture_ts") and tweet["capture_ts"].isdigit():
                return tweet["capture_ts"]
            date = snowflake_datetime(tweet["sid"])
            if date:
                return date.strftime("%Y%m%d%H%M%S")
        return "2020"

    def _parse_media_capture(self, url):
        base = self.cfg.wayback_base.rstrip("/")
        if url.startswith(base + "/web/"):
            url = "https://web.archive.org" + url[len(base):]
        return parse_wayback(url)

    def _matches_media(self, media, url):
        original = (self._parse_media_capture(url) or (None, None, url))[2]
        try:
            parts = urlsplit(original if "://" in original else "https://" + original)
        except ValueError:
            return False
        if parts.scheme not in ("http", "https") or parts.netloc.lower() not in ("pbs.twimg.com", "video.twimg.com"):
            return False
        path = parts.path
        if "//" in path or (media["kind"] in ("video", "gif") and not is_video_file(path)):
            return False
        # An extensionless thumbnail still needs its query delimiter for recognition.
        profile = media["kind"] in ("avatar", "banner")
        bag = extract_media(parts.netloc + path + ("?" if parts.query else ""), include_profile=profile)
        item = bag.items.get(media["key"])
        return bool(item and (profile or any(urlsplit(u).path == path for u in item["urls"])))

    def _media_plan(self, media, spec, ts, history=(), *, known_only=False, exclude=()):
        base = self.cfg.wayback_base
        requested = set(exclude)
        if not self.cfg.force:
            # Skip recent misses and redirects that lead back to them.
            misses = {row["url"] for row in history if not row["target"]}
            for row in history:
                if row["target"] in misses:
                    misses.add(row["url"])
            requested.update(misses)

        for row in history:
            target = row["target"]
            if not target or target in requested or not target.startswith(base.rstrip("/") + "/web/"):
                continue
            replay = self._parse_media_capture(target)
            if replay and len(replay[0]) == 14 and self._matches_media(media, target):
                requested.add(target)
                yield target, "wayback"
        if known_only:
            yield from self._indexed_media(media, spec, requested, cached_only=True)
        exact = []
        exact_originals = set()
        for link in media["urls"]:
            capture = self._parse_media_capture(link)
            if not capture or not self._matches_media(media, capture[2]):
                continue
            stamp, _, original = capture
            exact_originals.add(original)
            url = wayback_url(base, stamp, "id_", original)
            if url not in requested and (not known_only or len(stamp) == 14):
                exact.append((url, original, "wayback"))
        exact = list(dict.fromkeys(exact))
        quality = None
        if media["kind"] == "photo":
            quality = photo_quality
        elif media["kind"] == "video":
            quality = lambda url: -video_area(url)
        if quality:
            exact.sort(key=lambda candidate: quality(candidate[1]))
        if known_only:
            for url, _, origin in exact[:self.cfg.max_direct]:
                yield url, origin
            return
        candidates = [(u, u, "cdn") for u in spec["cdn"]] if self.cfg.cdn else []
        direct = [u for u in spec["direct"] if u not in exact_originals
                  and wayback_url(base, ts, "id_", u) not in requested and self._matches_media(media, u)]
        direct_limit = max(0, self.cfg.max_direct - len(exact))
        selected_direct = direct[:direct_limit]
        observed = set(media["urls"])
        if selected_direct and observed and media["kind"] == "video":
            # Reserve one recorded URL per resolution before trying alternate query strings.
            paths = set()
            preferred, other = [], []
            for url in direct:
                path = url.partition("?")[0]
                if url in observed and path not in paths:
                    preferred.append(url)
                    paths.add(path)
                else:
                    other.append(url)
            selected_direct = (preferred + other)[:direct_limit]
        elif selected_direct and observed and not exact and observed.isdisjoint(selected_direct):
            # Leave room for a recorded URL when generated sizes fill the budget.
            selected_direct[-1] = next((url for url in direct if url in observed), selected_direct[-1])
        archived = exact + [(wayback_url(base, ts, "id_", u), u, "wayback") for u in selected_direct]
        candidates.extend(archived[:self.cfg.max_direct])
        missed_captures = [] if self.cfg.force else [
            self._parse_media_capture(row["url"]) for row in history if not row["target"]
        ]
        if quality:
            # A live miss breaks ties in favor of Wayback at the same resolution.
            archive_first = None in missed_captures
            candidates.sort(key=lambda candidate: (quality(candidate[1]), archive_first and candidate[2] == "cdn"))
        index_first = media["kind"] == "video" and any(missed_captures)
        failure = None
        if index_first:
            try:
                yield from self._indexed_media(media, spec, requested)
            except TransientError as exc:
                failure = exc
            if self.cfg.max_requests is not None:
                missed = {replay[2].partition("?")[0] for replay in missed_captures if replay}
                candidates.sort(key=lambda c: c[1].partition("?")[0] in missed)
        for url, original, origin in candidates:
            if url not in requested and self._matches_media(media, original):
                requested.add(url)
                yield url, origin
        if failure:
            raise failure
        if not index_first:
            yield from self._indexed_media(media, spec, requested)

    def _indexed_media(self, media, spec, requested, *, cached_only=False):
        base = self.cfg.wayback_base
        remaining = self.cfg.max_cdx_media
        if not remaining:
            return
        prefixes = spec.get("cdx_prefix") or []
        if isinstance(prefixes, str):
            prefixes = [prefixes]
        failure = None
        for prefix in prefixes:
            if not prefix:
                continue
            rows = None if self.cfg.force else self.db.media_index(media["key"], prefix)
            if rows is None and cached_only:
                continue
            if rows is None and not self.cfg.force and self.db.media_index_deferred(media["key"], prefix):
                failure = TransientError(t("Recent index failure. Other variants remain eligible."))
                continue
            if rows is None:
                if self.client.gates["wayback"].cooling_left():
                    raise TransientError(t("Index lookup deferred during the shared pause"))
                before = self.client.thread_requests
                try:
                    rows = cdx_query(self.client, prefix, match="prefix", filters=["statuscode:200"],
                                     fl="timestamp,original,mimetype,length", limit=300)
                except TransientError as exc:
                    if self.client.thread_requests != before:
                        self.db.defer_media_index(media["key"], prefix)
                    failure = exc
                    continue
                # The lookup may have used the last request allowed on this run.
                rows = self._rank_media_captures(media, rows, set(), self.cfg.max_cdx_media + self.cfg.max_direct)
                self.db.save_media_index(media["key"], prefix, rows)
            for row in self._rank_media_captures(media, rows, requested, remaining):
                replay = wayback_url(base, row["timestamp"], "id_", row["original"])
                requested.add(replay)
                yield replay, "cdx"
                remaining -= 1
                if not remaining:
                    break
            if not remaining:
                break
        if failure:
            raise failure

    def _rank_media_captures(self, media, rows, requested, limit):
        # Prefer distinct variants before filling spare slots with alternate dates.
        base = self.cfg.wayback_base
        primary, extra = [], []
        seen = {}
        for r in rank_cdx_rows(media["kind"], rows):
            stamp = r.get("timestamp")
            if (not re.fullmatch(r"\d{14}", str(stamp)) or not self._matches_media(media, r["original"])
                    or wayback_url(base, stamp, "id_", r["original"]) in requested):
                continue
            dates = seen.setdefault(r["original"], set())
            if r["timestamp"] in dates:
                continue
            (extra if dates else primary).append(r)
            dates.add(r["timestamp"])
            if len(primary) >= limit:
                break
        return rank_cdx_rows(media["kind"], (primary + extra)[:limit])

    def _media_worker(self, key: str | _Replay) -> str:
        replay = key if isinstance(key, _Replay) else None
        if replay:
            key = replay.key
        media = self.db.get_media(key)
        if media["state"] == "ok" and media["file"] and (self.cfg.project_dir / media["file"]).exists():
            return "skipped"
        if media["kind"] == "thumbnail":
            video_id = key.split(":", 1)[1]
            for k in (f"video:{video_id}", f"gif:{video_id}"):
                video = self.db.get_media(k)
                if video and video["state"] == "ok":
                    self.db.update_media(key, state="skipped", error=t("the video was already downloaded"))
                    return "skipped"
        history = self.db.media_history(key)
        spec = media_spec(media)
        want_video = media["kind"] in ("video", "gif")
        first_pass = replay is not None and replay.errors is None
        attempted = replay is not None and not first_pass
        transient = replay.transient if replay else None
        log = list(replay.errors) if attempted else []
        if first_pass:
            plan = iter([(replay.url, replay.origin)])
        else:
            exclude = [replay.url] if replay else ()
            plan = self._media_plan(media, spec, self._media_ts(media), history, exclude=exclude)

        def remember_redirect(current, target, status):
            if not self._matches_media(media, target):
                return False
            capture = self._parse_media_capture(target)
            if not capture:
                return self.cfg.cdn
            if not target.startswith(self.cfg.wayback_base.rstrip("/") + "/web/"):
                return False
            # Save the target before the next GET can hit the request limit.
            if len(capture[0]) == 14:
                self.db.note_media_response(key, current, status, target)
            return True

        while True:
            if self.stop.is_set():
                raise Stopped()
            try:
                url, origin = next(plan)
            except StopIteration:
                break
            except TransientError as e:
                transient = join_messages("CDX: ", error_text(e))
                break
            if not attempted:
                if self.cfg.max_requests is not None:
                    self.client._budget()
                self.db.update_media(key, attempts=(media["attempts"] or 0) + 1)
                attempted = True
            try:
                retries = min(2, self.cfg.retries) if origin == "cdn" else None
                response = self.client.get(url, retries=retries, on_redirect=remember_redirect)
            except TransientError as e:
                transient = error_text(e)
                log.append(join_messages(f"{origin}: ", transient))
                continue
            if response.status != 200:
                self.db.note_media_response(key, response.url, response.status)
                log.append(f"{origin}: HTTP {response.status}")
                continue
            if response.url != url and not self._matches_media(media, response.url):
                log.append(join_messages(f"{origin}: ", t("redirect to different media")))
                continue
            ext = sniff(response.body)
            if len(response.body) < 200 or ext not in (VIDEO_EXTS if want_video else IMAGE_EXTS):
                # Some replays return an HTML error page with status 200.
                self.db.note_media_response(key, response.url, response.status, invalid_body=True)
                log.append(t("{origin}: not a video", origin=origin) if want_video
                           else t("{origin}: not an image", origin=origin))
                continue
            self._save_media(media, spec, response, ext, origin)
            return "ok"
        if first_pass:
            replay.errors, replay.transient = log, transient
            return "skipped"  # The full pass can still try other variants.
        err = join_messages(*log[-4:], sep="; ") or t("no captures")
        if transient:
            self.db.update_media(key, state="failed", error=f"{transient} | {err}"[:500])
            self.ui.warn(t("  {kind} {key}: temporary error. Queued for retry.", kind=media["kind"], key=key))
            return "failed"
        self.db.update_media(key, state="missing", error=err[:500])
        self.ui.debug(t("  {kind} {key}: not archived ({error})", kind=media["kind"], key=key, error=err))
        return "empty"

    def _save_media(self, media, spec, response, ext, origin):
        key = media["key"]
        final_original = (self._parse_media_capture(response.url) or (None, None, response.url))[2]
        if media["kind"] == "photo":
            variant = QUALITY_NAMES[photo_quality(final_original)]
        elif media["kind"] in ("video", "gif"):
            area = video_area(final_original)
            variant = f"{area}px²" if area else "unknown"
        else:
            variant = "original" if origin == "cdn" else "archived"
        date = None
        for tweet in self.db.tweets_of_media(key):
            if tweet.get("created_at"):
                date = tweet["created_at"][:10]
                break
        name = f"{date}_{spec['base']}.{ext}" if date else f"{spec['base']}.{ext}"
        dest = _safe_path(self.cfg.media_dir, name)
        _atomic_write(dest, response.body)
        sha = hashlib.sha256(response.body).hexdigest()
        self.db.update_media(key, state="ok", file=f"media/{dest.name}", origin=origin, variant=variant,
                             source_url=response.url, size=len(response.body), sha256=sha, ext=ext, error=None)
        kb = len(response.body) // 1024
        src = {"cdn": t("Twitter CDN"), "wayback": "Wayback", "cdx": "Wayback (CDX)"}[origin]
        self.ui.ok(t("  {kind} {key}, {variant}, {kb} KB, {source}", kind=media["kind"], key=key, variant=variant,
                     kb=kb, source=src))

    def reanalyze(self) -> int:
        before = self.db.one("SELECT COUNT(*) n FROM media")["n"]
        authors = self.authors()
        for tweet in self.db.q("SELECT sid, user, file, capture_ts, capture_url FROM tweets WHERE file IS NOT NULL"):
            path = self.cfg.project_dir / tweet["file"]
            if not path.exists():
                continue
            body = path.read_bytes()
            kind = classify(body)
            if kind not in ("json", "html"):
                continue
            ts = tweet["capture_ts"] if (tweet["capture_ts"] or "").isdigit() else None
            page = []
            info = parse_snapshot(body, tweet["sid"], kind, self.cfg.profile_images, self.cfg.thumbnails, page_out=page)
            with self.db.tx():
                self.db.add_repost(tweet["sid"], info.get("repost"))
                fields = {k: info[k] for k in ("text", "created_at", "user", "name", "lang", "stats") if info.get(k)}
                if fields:
                    self.db.update_tweet(tweet["sid"], **fields)
                self._add_media(tweet["sid"], info["media"].values(), ts)
            self._register_thread(body, kind, authors, page, tweet["sid"], ts or "", tweet["capture_url"] or "")
        found = self.db.one("SELECT COUNT(*) n FROM media")["n"] - before
        if found:
            self.ui.ok(t("Re-analysis of saved captures: {n} new media found", n=found))
        return found

    def verify(self, rehash: bool = False) -> dict:
        counts = {"ok": 0, "missing": 0, "damaged": 0}
        for tweet in self.db.q("SELECT sid, file FROM tweets WHERE state='ok' AND file IS NOT NULL"):
            if self.stop.is_set():
                raise Stopped()
            if (self.cfg.project_dir / tweet["file"]).is_file():
                counts["ok"] += 1
            else:
                self.db.update_tweet(tweet["sid"], state="pending", error=t("saved capture missing"))
                counts["missing"] += 1
        rows = self.db.q("SELECT key, file, size, sha256 FROM media WHERE state='ok'")
        for i, media in enumerate(rows, 1):
            if self.stop.is_set():
                raise Stopped()
            path = self.cfg.project_dir / (media["file"] or "")
            if not media["file"] or not path.is_file():
                self.db.update_media(media["key"], state="pending", error=t("file deleted or moved"))
                counts["missing"] += 1
                continue
            damaged = media["size"] is not None and path.stat().st_size != media["size"]
            if not damaged and rehash and media["sha256"]:
                damaged = _sha256_file(path) != media["sha256"]
            if damaged:
                self.db.update_media(media["key"], state="pending", error=t("file damaged (different size/hash)"))
                counts["damaged"] += 1
            else:
                counts["ok"] += 1
            if i % 200 == 0:
                self.ui.set_status(t("Verifying: {i}/{n}", i=i, n=len(rows)))
        self.ui.end_status()
        return counts

    def summary_lines(self) -> list[str]:
        groups = [(t("Tweets"), self.db.counts("tweets"))]
        media = self.db.media_counts_by_kind()
        for kind in sorted(media, key=lambda k: KIND_ORDER.get(k, 9)):
            groups.append((t(KIND_LABELS.get(kind, kind.capitalize())), media[kind]))
        return summary_table(groups)

    def has_transient_failures(self) -> bool:
        if not self.list_only and self.db.meta_get("incomplete_search", []):
            return True
        if self.cfg.profiles and not self.list_only and self.db.one(
                "SELECT 1 x FROM pages WHERE state IN ('failed','pending') LIMIT 1"):
            return True
        return bool(self.db.one(f"SELECT 1 x FROM tweets WHERE {PENDING_TWEETS} {self._tweet_scope()} "
                                f"UNION ALL SELECT 1 FROM repost_sources WHERE state IN ('failed','pending') "
                                f"{self._tweet_scope()} UNION ALL SELECT 1 FROM media WHERE state IN ('failed','pending') "
                                f"{self._media_scope()} LIMIT 1"))


_UNSAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]")


def _safe_path(folder: Path, name: str) -> Path:
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    stem = _UNSAFE_NAME_RE.sub("_", stem).lstrip(".")[:150] or "_"
    ext = _UNSAFE_NAME_RE.sub("_", ext)[:10]
    return folder / (f"{stem}.{ext}" if ext else stem)


def _atomic_copy(source: Path, dest: Path):
    tmp = dest.with_name(dest.name + ".part")
    shutil.copyfile(source, tmp)
    os.replace(tmp, dest)


def _atomic_write(dest: Path, data: bytes):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, dest)


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
