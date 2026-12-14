from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__

DB_FILE = "project.db"
LOG_FILE = "run.log"
GALLERY_FILE = "gallery.html"
MISSING_FILE = "missing.txt"
LEGACY_FILES = {"registro.log": LOG_FILE, "galeria.html": GALLERY_FILE, "faltantes.txt": MISSING_FILE}


def is_project(folder: Path) -> bool:
    return (folder / DB_FILE).exists() or (folder / "proyecto.db").exists()


@dataclass
class Config:
    project_dir: Path = Path(".")
    threads: int = 4
    # All workers share each service's rate limit.
    rps_wayback: float = 1.0
    rps_cdx: float = 0.35
    rps_twimg: float = 6.0
    timeout: float = 45.0
    index_timeout: float | None = None
    retries: int = 4
    proxies: list = field(default_factory=list)
    insecure: bool = False
    cdn: bool = True
    profile_images: bool = False
    thumbnails: bool = True
    max_captures: int = 4
    max_direct: int = 4
    max_cdx_media: int = 8
    max_pages: int = 600
    since: str | None = None
    until: str | None = None
    profiles: bool = True
    aliases: bool = True
    expand: bool = True
    syndication: bool = True
    force: bool = False
    limit: int = 0
    max_requests: int | None = None
    max_bytes: int = 600 * 1024 * 1024
    user_agent: str = f"WaybackPro/{__version__} (personal archiver; Python)"
    verbose: bool = False
    lang: str = "en"
    wayback_base: str = "https://web.archive.org"
    penalty_scale: float = 1.0
    host_map: dict = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.project_dir / DB_FILE

    @property
    def tweets_dir(self) -> Path:
        return self.project_dir / "tweets"

    @property
    def media_dir(self) -> Path:
        return self.project_dir / "media"

    @property
    def log_path(self) -> Path:
        return self.project_dir / LOG_FILE

    @property
    def gallery_path(self) -> Path:
        return self.project_dir / GALLERY_FILE

    @property
    def missing_path(self) -> Path:
        return self.project_dir / MISSING_FILE

    def ensure_dirs(self) -> None:
        for folder in (self.tweets_dir, self.media_dir):
            folder.mkdir(parents=True, exist_ok=True)

    def adopt_legacy_files(self) -> None:
        if not self.project_dir.is_dir():
            return
        old_db = self.project_dir / "proyecto.db"
        if old_db.exists():
            # A WAL must stay with its original database until checkpointed.
            if self.db_path.exists():
                return
            for suffix in ("-wal", "-shm", "-journal"):
                sidecar = self.project_dir / (DB_FILE + suffix)
                if sidecar.exists():
                    raise FileExistsError(str(sidecar))
            if any((self.project_dir / (old_db.name + s)).exists() for s in ("-wal", "-journal")):
                with closing(sqlite3.connect(str(old_db))) as conn:
                    if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                        raise sqlite3.OperationalError("database is locked")
            old_db.rename(self.db_path)
        for old, new in LEGACY_FILES.items():
            src, dst = self.project_dir / old, self.project_dir / new
            if src.exists() and not dst.exists():
                src.replace(dst)


def proxies_from_env() -> list:
    proxies = os.environ.get("WAYBACK_PROXY", "").split(",")
    return [proxy for proxy in map(str.strip, proxies) if proxy]
