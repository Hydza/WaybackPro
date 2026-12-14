"""Usage: python .github/pypi_readme.py <tag> > README.pypi.md"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = os.environ.get("GITHUB_REPOSITORY")
IMAGE = re.compile(r"\.(?:png|jpe?g|gif|svg|webp)$", re.I)
# A markdown link target, or an HTML src/href attribute, that is not already absolute.
LINK = re.compile(r'(\]\(|(?:src|href)=")(?!https?://|mailto:)([^)"\s]+)')
FENCE = re.compile(r"^```.*?^```[^\n]*$", re.M | re.S)


def _absolute(target: str, ref: str) -> str:
    if target.startswith("#"):
        return f"https://github.com/{REPO}/blob/{ref}/README.md{target}"
    if IMAGE.search(target.split("#")[0]):
        return f"https://raw.githubusercontent.com/{REPO}/{ref}/{target}"
    return f"https://github.com/{REPO}/blob/{ref}/{target}"


def absolute_links(text: str, ref: str) -> str:
    def rewrite(match):
        return match[1] + _absolute(match[2], ref)

    out, last = [], 0
    for block in FENCE.finditer(text):
        out.append(LINK.sub(rewrite, text[last:block.start()]))
        out.append(block.group(0))
        last = block.end()
    out.append(LINK.sub(rewrite, text[last:]))
    return "".join(out)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    if not REPO:
        raise SystemExit("Set GITHUB_REPOSITORY to owner/repository.")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stdout.write(absolute_links((ROOT / "README.md").read_text(encoding="utf-8"), sys.argv[1]))
