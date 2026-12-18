#!/usr/bin/env bash
# One-time setup for the local SEOFlag scan: a private virtualenv next to this file.
# Free: installs only open-source packages, needs no account or API key.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
py="${PYTHON:-}"
if [ -z "$py" ]; then
  for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then py="$c"; break; fi
  done
fi
[ -n "$py" ] || { echo "Python 3.11 or newer is needed (brew install python@3.12, or python.org)." >&2; exit 1; }
"$py" -m venv "$here/.venv"
"$here/.venv/bin/pip" install -q --upgrade pip
"$here/.venv/bin/pip" install -q -r "$here/requirements.txt"
echo "Ready. Try: $here/.venv/bin/python $here/scripts/scan.py https://example.com"
