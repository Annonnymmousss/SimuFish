#!/usr/bin/env sh
# Run a project tool through uv, even when the caller has a minimal PATH.
#
# Why this exists: git hooks started from an IDE, a GUI git client, or any shell
# that has not sourced ~/.local/bin/env do not see uv's install directory, so a
# pre-commit `entry: uv run mypy` dies with "Executable `uv` not found". We look
# uv up in the usual install locations and fall back to the virtualenv that
# `uv sync` already created.
set -eu

if [ "$#" -eq 0 ]; then
  echo "usage: $0 <tool> [args...]" >&2
  exit 2
fi

for candidate in uv "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" /opt/homebrew/bin/uv /usr/local/bin/uv; do
  if command -v "$candidate" >/dev/null 2>&1; then
    exec "$candidate" run "$@"
  fi
done

tool="$1"
shift
if [ -x ".venv/bin/$tool" ]; then
  exec ".venv/bin/$tool" "$@"
fi

echo "uv is not on PATH and .venv/bin/$tool does not exist." >&2
echo "Fix: run 'uv sync --all-groups' (installing uv: https://astral.sh/uv)." >&2
exit 1
