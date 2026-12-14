"""Usage: python .github/build_release.py <tag> [output_dir]"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = os.environ.get("GITHUB_REPOSITORY")
INCLUDE = ("waybackpro/", "wayback.py", "WAYBACK.bat", "wayback.sh", "pyproject.toml",
           "README.md", "README.es.md", "CHANGELOG.md", "LICENSE", "SECURITY.md")


def program_version() -> str:
    text = (ROOT / "waybackpro" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'^__version__ = "([^"]+)"', text, re.M).group(1)


def release_notes(version: str) -> str:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(r"^## \[%s\][^\n]*\n(.*?)(?=^## \[|^\[[^\]]+\]: |\Z)" % re.escape(version), text, re.S | re.M)
    if not m:
        raise SystemExit(f"CHANGELOG.md has no section for {version}")
    return m.group(1).strip() + "\n"


def tracked_files() -> list[str]:
    out = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return [f for f in out.decode("utf-8").split("\0") if f]


def build(tag: str, out_dir: Path) -> tuple[Path, Path]:
    version = tag[1:] if tag.startswith("v") else tag
    current = program_version()
    if version != current:
        raise SystemExit(f"tag {tag} does not match the program version {current}")
    out_dir.mkdir(parents=True, exist_ok=True)
    folder = f"WaybackPro-{version}"
    zip_path = out_dir / f"{folder}.zip"
    include = INCLUDE if REPO else INCLUDE + ("docs/img/",)
    files = [f for f in tracked_files() if f.startswith(include) and "__pycache__" not in f]
    if REPO:
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        images = f"https://raw.githubusercontent.com/{REPO}/{revision}/docs/img/".encode("ascii")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(files):
            info = zipfile.ZipInfo.from_file(ROOT / name, f"{folder}/{name}")
            info.compress_type = zipfile.ZIP_DEFLATED
            if name.endswith(".sh"):
                info.external_attr = 0o100755 << 16  # executable on Linux and macOS
            data = (ROOT / name).read_bytes()
            if REPO and name in ("README.md", "README.es.md"):
                data = re.sub(rb'(\]\(|src=")docs/img/', rb'\1' + images, data)
            z.writestr(info, data)
    notes = out_dir / "notes.md"
    notes.write_text(release_notes(version), encoding="utf-8")
    return zip_path, notes


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    z, n = build(sys.argv[1], Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "dist")
    print(z)
    print(n)
