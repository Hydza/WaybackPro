from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .config import DB_FILE
from .extract import media_spec, sniff
from .pipeline import IMAGE_EXTS, VIDEO_EXTS, _safe_path


def _publish(path, dest):
    # Windows rename fails if dest exists, even on volumes without hard links.
    if os.name == "nt":
        os.rename(path, dest)
    else:
        os.link(path, dest)


def _open_source(root):
    db = root / DB_FILE
    if db.resolve(strict=True) != db or not db.is_file():
        raise ValueError("Invalid project database")
    # Immutable mode never creates SQLite sidecars, but ignores uncheckpointed data.
    for suffix in ("-wal", "-journal"):
        sidecar = root / (DB_FILE + suffix)
        if sidecar.is_symlink() or (sidecar.exists() and sidecar.stat().st_size):
            raise ValueError("Close the source project before reuse")
    return sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)


def _copy(arch, root, item, row):
    url, size, sha = row["source_url"], row["size"], row["sha256"]
    if (not isinstance(url, str) or not arch._matches_media(item, url)
            or not isinstance(size, int) or size < 12
            or not isinstance(sha, str) or not re.fullmatch("[a-fA-F0-9]{64}", sha)
            or not isinstance(row["variant"], (str, type(None)))):
        raise ValueError("Invalid media record")
    rel = row["file"]
    if not isinstance(rel, str) or not re.fullmatch(r"media/[^/:\\]+", rel):
        raise ValueError("Invalid media path")
    src = root / rel
    folder = arch.cfg.media_dir
    if (src.resolve(strict=True) != src or not src.is_file() or src.stat().st_size != size
            or folder.resolve(strict=True) != arch.cfg.project_dir.resolve() / "media"):
        raise ValueError("Invalid media file or directory")

    allowed = VIDEO_EXTS if item["kind"] in ("video", "gif") else IMAGE_EXTS
    digest = hashlib.sha256()
    with src.open("rb") as stream:
        ext = sniff(stream.read(12))
        if ext not in allowed:
            raise ValueError("Wrong media type")
        stream.seek(0)
        tmp = tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False)
        path = Path(tmp.name)
        try:
            with tmp:
                while not arch.stop.is_set():
                    chunk = stream.read(256 * 1024)
                    if not chunk:
                        break
                    tmp.write(chunk)
                    digest.update(chunk)
                    if tmp.tell() > size:
                        raise ValueError("Source grew during copy")
            if arch.stop.is_set():
                return False
            if path.stat().st_size != size or digest.hexdigest() != sha.lower():
                raise ValueError("Invalid media checksum")
            base = media_spec(item)["base"]
            dest = _safe_path(folder, f"{base}.{ext}")
            try:
                _publish(path, dest)
            except FileExistsError:
                dest = _safe_path(folder, f"{base}_{path.stem}.{ext}")
                _publish(path, dest)
            try:
                arch.db.update_media(item["key"], state="ok", file=f"media/{dest.name}",
                                     source_url=url, variant=row["variant"], origin="reused",
                                     sha256=sha.lower(), size=size, ext=ext, error=None)
            except BaseException:
                dest.unlink()
                raise
            return True
        finally:
            path.unlink(missing_ok=True)


def reuse_media(arch, sources) -> dict:
    kinds = {"photo", "video", "gif"}
    if arch.cfg.thumbnails:
        kinds.add("thumbnail")
    if arch.cfg.profile_images:
        kinds.update(("avatar", "banner"))
    pending = {m["key"]: m for m in arch.db.q(
        "SELECT key,kind FROM media WHERE state NOT IN ('ok','skipped') " + arch._media_scope()
    ) if m["kind"] in kinds}
    total = len(pending)
    invalid = 0
    for source in sources:
        if not pending or arch.stop.is_set():
            break
        try:
            root = Path(source).resolve(strict=True)
            if root == arch.cfg.project_dir.resolve():
                continue
            with closing(_open_source(root)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema=OFF")
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='media'").fetchone():
                    raise ValueError("Missing media table")
                for key in list(pending):
                    if arch.stop.is_set():
                        break
                    item = pending[key]
                    row = db.execute(
                        "SELECT file,size,sha256,source_url,variant FROM media "
                        "WHERE key COLLATE BINARY=? AND kind COLLATE BINARY=? AND state COLLATE BINARY='ok'",
                        (key, item["kind"])).fetchone()
                    if row is not None:
                        try:
                            if _copy(arch, root, item, row):
                                del pending[key]
                        except (OSError, ValueError, RuntimeError):
                            invalid += 1
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            invalid += 1
    return {"copied": total - len(pending), "invalid": invalid, "unavailable": len(pending)}
