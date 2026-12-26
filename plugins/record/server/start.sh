#!/bin/sh
# Starts the helper with a bare Python 3.15.2 (it needs only the standard library).
# Not with `uv run`: that keeps ~/.cache/uv/.lock open for as long as it runs, and the helper would then always find
# the uv cache in use.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
version=3.15.2
python=$(uv python find --system "$version" 2>/dev/null) || {
    uv python install "$version"
    python=$(uv python find --system "$version")
}
exec "$python" "$here/src/serve.py" "$@"
