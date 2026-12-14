from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS tweets(
  sid TEXT PRIMARY KEY,
  user TEXT,
  state TEXT NOT NULL DEFAULT 'pending',
  text TEXT, created_at TEXT, name TEXT, lang TEXT, stats TEXT,
  file TEXT, capture_ts TEXT, capture_url TEXT, format TEXT,
  error TEXT, attempts INTEGER NOT NULL DEFAULT 0, updated REAL
);
CREATE TABLE IF NOT EXISTS captures(
  sid TEXT NOT NULL, ts TEXT NOT NULL, original TEXT NOT NULL,
  statuscode TEXT, mimetype TEXT, source TEXT,
  state TEXT NOT NULL DEFAULT 'pending', error TEXT, updated REAL,
  PRIMARY KEY(sid, ts, original)
);
CREATE TABLE IF NOT EXISTS media(
  key TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  ext TEXT,
  urls TEXT NOT NULL DEFAULT '[]',
  ts_hints TEXT NOT NULL DEFAULT '[]',
  state TEXT NOT NULL DEFAULT 'pending',
  file TEXT, origin TEXT, variant TEXT, source_url TEXT, size INTEGER, sha256 TEXT,
  error TEXT, attempts INTEGER NOT NULL DEFAULT 0, updated REAL
);
CREATE TABLE IF NOT EXISTS media_tweets(
  key TEXT NOT NULL, sid TEXT NOT NULL, PRIMARY KEY(key, sid)
);
CREATE TABLE IF NOT EXISTS media_http(
  key TEXT NOT NULL, url TEXT NOT NULL, status INTEGER NOT NULL,
  target TEXT, updated REAL NOT NULL, PRIMARY KEY(key, url)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS media_index(
  key TEXT NOT NULL, prefix TEXT NOT NULL, candidates TEXT NOT NULL,
  updated REAL NOT NULL, PRIMARY KEY(key, prefix)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS repost_sources(
  sid TEXT NOT NULL, source_sid TEXT NOT NULL, author_id TEXT NOT NULL, handle TEXT NOT NULL,
  media_keys TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', replay TEXT, error TEXT,
  PRIMARY KEY(sid, source_sid)
);
CREATE TABLE IF NOT EXISTS pages(
  ts TEXT NOT NULL, original TEXT NOT NULL, user TEXT,
  state TEXT NOT NULL DEFAULT 'pending', found INTEGER, error TEXT, updated REAL,
  PRIMARY KEY(ts, original)
);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE INDEX IF NOT EXISTS ix_tweets_state ON tweets(state);
CREATE INDEX IF NOT EXISTS ix_media_state ON media(state);
CREATE INDEX IF NOT EXISTS ix_mt_sid ON media_tweets(sid);
CREATE INDEX IF NOT EXISTS ix_cap_sid ON captures(sid);
"""

TWEET_FIELDS = {"user", "state", "text", "created_at", "name", "lang", "stats", "file", "capture_ts",
                "capture_url", "format", "error", "attempts"}
MEDIA_FIELDS = {"kind", "ext", "urls", "ts_hints", "state", "file", "origin", "variant", "source_url",
                "size", "sha256", "error", "attempts"}


SCHEMA_VERSION = 3

# Legacy projects stored these values in Spanish.
_STATES = {"pendiente": "pending", "fallo": "failed", "no_existe": "missing", "vacio": "empty",
           "sin_captura": "no_capture", "omitido": "skipped"}
_KINDS = {"foto": "photo", "miniatura": "thumbnail"}
_VARIANTS = {"grande": "large", "estándar": "standard", "mediana": "medium", "pequeña": "small",
             "miniatura": "thumbnail", "desconocida": "unknown", "archivada": "archived"}
_STATS_KEYS = {"me_gusta": "likes", "respuestas": "replies", "citas": "quotes", "vistas": "views"}
_META_KEYS = {"usuarios": "users", "busqueda_incompleta": "incomplete_search"}


def _case(column: str, mapping: dict) -> tuple[str, list]:
    whens = " ".join("WHEN ? THEN ?" for _ in mapping)
    args = [x for pair in mapping.items() for x in pair]
    return f"CASE {column} {whens} ELSE {column} END", args


def _migrate(db: "DB") -> None:
    conn = db.conn
    version = int(db.meta_get("schema_version", 0))
    if version >= SCHEMA_VERSION:
        return
    with db.tx():
        # Earlier builds checked only a single date for reposted videos.
        conn.execute("""UPDATE repost_sources SET state='pending'
                        WHERE state='missing' AND instr(media_keys, '"7_') > 0""")
        if version == 2:
            db.meta_set("schema_version", SCHEMA_VERSION)
            return
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tweets)")}
        if "formato" in cols:
            if "format" in cols:
                conn.execute("UPDATE tweets SET format=COALESCE(format, formato)")
            elif sqlite3.sqlite_version_info >= (3, 25, 0):
                conn.execute("ALTER TABLE tweets RENAME COLUMN formato TO format")
            else:
                conn.execute("ALTER TABLE tweets ADD COLUMN format TEXT")
                conn.execute("UPDATE tweets SET format=formato")
        expr, args = _case("state", _STATES)
        for table in ("tweets", "captures", "media", "pages"):
            conn.execute(f"UPDATE {table} SET state={expr}", args)
        for column, mapping in (("kind", _KINDS), ("variant", _VARIANTS), ("origin", {"importado": "imported"})):
            expr, args = _case(column, mapping)
            conn.execute(f"UPDATE media SET {column}={expr}", args)
        conn.execute("UPDATE captures SET source='list' WHERE source='lista'")
        conn.execute("UPDATE tweets SET format='page' WHERE format='pagina'")
        conn.execute("UPDATE tweets SET capture_ts='imported' WHERE capture_ts='importado'")
        for old, new in _STATS_KEYS.items():
            conn.execute("UPDATE tweets SET stats=replace(stats, ?, ?) WHERE stats LIKE ?",
                         (f'"{old}"', f'"{new}"', f'%"{old}"%'))
        for old, new in _META_KEYS.items():
            conn.execute("UPDATE OR IGNORE meta SET k=? WHERE k=?", (new, old))
        db.meta_set("schema_version", SCHEMA_VERSION)


class DB:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=60)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        _migrate(self)

    def close(self):
        with self.lock:
            self.conn.close()

    @contextmanager
    def tx(self):
        """Nested calls share the outer transaction."""
        with self.lock:
            if self.conn.in_transaction:
                yield
                return
            self.conn.execute("BEGIN")
            with self.conn:
                yield

    def x(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args)

    def q(self, sql, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args)]

    def one(self, sql, args=()):
        with self.lock:
            r = self.conn.execute(sql, args).fetchone()
            return dict(r) if r else None

    def meta_get(self, k, default=None):
        r = self.one("SELECT v FROM meta WHERE k=?", (k,))
        return json.loads(r["v"]) if r else default

    def meta_set(self, k, v):
        self.x("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))

    def upsert_tweet(self, sid, user=None) -> bool:
        with self.lock:
            cur = self.conn.execute("INSERT OR IGNORE INTO tweets(sid,user,updated) VALUES(?,?,?)", (sid, user, time.time()))
            if cur.rowcount == 0 and user:
                self.conn.execute("UPDATE tweets SET user=? WHERE sid=? AND user IS NULL", (user, sid))
            return cur.rowcount > 0

    def add_capture(self, sid, ts, original, statuscode=None, mimetype=None, source="cdx") -> bool:
        cur = self.x(
            "INSERT OR IGNORE INTO captures(sid,ts,original,statuscode,mimetype,source,updated) VALUES(?,?,?,?,?,?,?)",
            (sid, ts, original, statuscode, mimetype, source, time.time()),
        )
        return cur.rowcount > 0

    def captures_for(self, sid) -> list[dict]:
        return self.q(
            """SELECT * FROM captures WHERE sid=? ORDER BY
                 CASE state WHEN 'pending' THEN 0 WHEN 'failed' THEN 1 ELSE 2 END,
                 CASE source WHEN 'list' THEN 0 ELSE 1 END,
                 CASE WHEN statuscode IS NULL OR statuscode IN ('200','-') THEN 0 ELSE 1 END,
                 CASE WHEN mimetype LIKE '%json%' THEN 0 ELSE 1 END,
                 ts ASC""",
            (sid,),
        )

    def set_capture(self, sid, ts, original, state, error=None):
        self.x("UPDATE captures SET state=?, error=?, updated=? WHERE sid=? AND ts=? AND original=?",
               (state, error, time.time(), sid, ts, original))

    def get_tweet(self, sid):
        return self.one("SELECT * FROM tweets WHERE sid=?", (sid,))

    def update_tweet(self, sid, **f):
        bad = set(f) - TWEET_FIELDS
        if bad:
            raise ValueError(bad)
        if "stats" in f and not isinstance(f["stats"], (str, type(None))):
            f["stats"] = json.dumps(f["stats"], ensure_ascii=False)
        cols = ", ".join(f"{k}=?" for k in f)
        self.x(f"UPDATE tweets SET {cols}, updated=? WHERE sid=?", (*f.values(), time.time(), sid))

    def note_media_response(self, key, url, status, target=None, *, when=None, invalid_body=False):
        if not target and status not in (403, 404, 410) and not (status == 200 and invalid_body):
            return
        self.x("""INSERT OR REPLACE INTO media_http(key,url,status,target,updated)
                  VALUES(?,?,?,?,?)""", (key, url, status, target, time.time() if when is None else when))

    def media_history(self, key):
        # Redirects remain useful after a CDN miss expires.
        now = time.time()
        return self.q("""SELECT url,status,target FROM media_http WHERE key=?
                         AND (target IS NOT NULL OR updated>CASE WHEN status=200 THEN ? ELSE ? END)
                         ORDER BY updated DESC""", (key, now - 300, now - 3600))

    def media_index(self, key, prefix):
        row = self.one("""SELECT candidates FROM media_index WHERE key=? AND prefix=? AND updated>?""",
                       (key, prefix, time.time() - 3600))
        return json.loads(row["candidates"]) if row else None

    def save_media_index(self, key, prefix, rows):
        self.x("""INSERT OR REPLACE INTO media_index(key,prefix,candidates,updated) VALUES(?,?,?,?)""",
               (key, prefix, json.dumps(rows), time.time()))

    def defer_media_index(self, key, prefix, *, when=None):
        """JSON null means the query failed. Only a successful lookup can store []."""
        stamp = time.time() if when is None else when
        self.x("""INSERT INTO media_index(key,prefix,candidates,updated) VALUES(?,?,'null',?)
                  ON CONFLICT(key,prefix) DO UPDATE SET candidates='null', updated=excluded.updated
                  WHERE media_index.candidates='null' OR media_index.updated<=?""",
               (key, prefix, stamp, stamp - 3600))

    def media_index_deferred(self, key, prefix):
        return bool(self.one("""SELECT 1 FROM media_index WHERE key=? AND prefix=?
                                AND candidates='null' AND updated>?""", (key, prefix, time.time() - 300)))

    def add_repost(self, sid, source):
        if not source:
            return
        self.x("""INSERT INTO repost_sources(sid,source_sid,author_id,handle,media_keys)
                  VALUES(?,?,?,?,?) ON CONFLICT(sid,source_sid) DO UPDATE SET
                  media_keys=excluded.media_keys, handle=excluded.handle, state='pending'
                  WHERE author_id=excluded.author_id AND
                  (media_keys!=excluded.media_keys OR handle!=excluded.handle)""",
               (sid, source["source_sid"], source["author_id"], source["handle"], json.dumps(source["keys"])))

    def add_media(self, item: dict, sid=None) -> bool:
        with self.lock:
            row = self.conn.execute("SELECT urls, ts_hints, ext, state FROM media WHERE key=?", (item["key"],)).fetchone()
            new = row is None
            if new:
                self.conn.execute(
                    "INSERT INTO media(key,kind,ext,urls,ts_hints,updated) VALUES(?,?,?,?,?,?)",
                    (item["key"], item["kind"], item.get("ext"), json.dumps(item.get("urls") or []),
                     json.dumps(item.get("ts") or []), time.time()),
                )
            else:
                urls = json.loads(row["urls"])
                hints = json.loads(row["ts_hints"])
                before = len(urls) + len(hints)
                for values, field in ((urls, "urls"), (hints, "ts")):
                    for value in item.get(field) or ():
                        if value not in values:
                            values.append(value)
                changed = len(urls) + len(hints) > before
                if changed or (item.get("ext") and not row["ext"]):
                    # A new URL or timestamp can make a missing file recoverable.
                    state = "pending" if (changed and row["state"] == "missing") else row["state"]
                    self.conn.execute(
                        "UPDATE media SET urls=?, ts_hints=?, ext=COALESCE(ext, ?), state=? WHERE key=?",
                        (json.dumps(urls), json.dumps(hints), item.get("ext"), state, item["key"]),
                    )
            if sid:
                self.conn.execute("INSERT OR IGNORE INTO media_tweets(key,sid) VALUES(?,?)", (item["key"], sid))
            return new

    def get_media(self, key):
        r = self.one("SELECT * FROM media WHERE key=?", (key,))
        if r:
            r["urls"] = json.loads(r["urls"])
            r["ts_hints"] = json.loads(r["ts_hints"])
        return r

    def update_media(self, key, **f):
        bad = set(f) - MEDIA_FIELDS
        if bad:
            raise ValueError(bad)
        for k in ("urls", "ts_hints"):
            if k in f and not isinstance(f[k], str):
                f[k] = json.dumps(f[k])
        cols = ", ".join(f"{k}=?" for k in f)
        self.x(f"UPDATE media SET {cols}, updated=? WHERE key=?", (*f.values(), time.time(), key))

    def tweets_of_media(self, key) -> list[dict]:
        return self.q("SELECT t.* FROM tweets t JOIN media_tweets mt ON mt.sid=t.sid WHERE mt.key=? ORDER BY t.created_at",
                      (key,))

    def counts(self, table) -> dict:
        return {r["state"]: r["n"] for r in self.q(f"SELECT state, COUNT(*) n FROM {table} GROUP BY state")}

    def media_counts_by_kind(self) -> dict:
        out = {}
        for r in self.q("SELECT kind, state, COUNT(*) n FROM media GROUP BY kind, state"):
            out.setdefault(r["kind"], {})[r["state"]] = r["n"]
        return out
