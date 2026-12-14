#!/usr/bin/env python3
import sys

if sys.version_info < (3, 9):
    sys.stderr.write("Python 3.9 or newer is required. You are running %d.%d.\n" % sys.version_info[:2])
    sys.exit(1)

from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from waybackpro.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
