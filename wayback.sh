#!/usr/bin/env sh
cd "$(dirname "$0")" || exit 1
for py in python3 python; do
  if command -v "$py" >/dev/null 2>&1; then
    exec "$py" wayback.py "$@"
  fi
done
echo "Python 3.9 or newer is required." >&2
echo "  https://www.python.org/downloads/" >&2
exit 1
