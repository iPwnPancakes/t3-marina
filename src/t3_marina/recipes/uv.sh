#!/usr/bin/env bash
# Use the project's Python pin and keep both the interpreter and wheels in the VM.
set -euo pipefail
root="$HOME/fleet"
test "$PWD" = "$root/app" && test -s uv.lock && test -s pyproject.toml
mkdir -p "$root/bin" "$MARINA_CACHE/uv" "$MARINA_CACHE/python"
if [[ ! -x "$root/bin/uv-0.12.10" ]]; then
    (
        cd "$root/bin"
        archive=uv-x86_64-unknown-linux-gnu.tar.gz
        curl -fsSL --retry 3 "https://github.com/astral-sh/uv/releases/download/0.12.10/$archive" -o "$archive"
        echo "173d95a0c32d18c896c46ba6fafbf3cf9c14ab74b033f81b76c883ef492a976b  $archive" | sha256sum -c -
        tar -xzf "$archive" --strip-components=1 uv-x86_64-unknown-linux-gnu/uv
        mv uv uv-0.12.10
        rm "$archive"
    )
fi
cat >"$root/bin/uv" <<'SH'
#!/bin/sh
export UV_CACHE_DIR="$HOME/fleet/cache/uv" UV_PYTHON_INSTALL_DIR="$HOME/fleet/cache/python"
exec "$HOME/fleet/bin/uv-0.12.10" "$@"
SH
chmod 700 "$root/bin/uv"
"$root/bin/uv" sync --locked --all-groups
test -x .venv/bin/python
touch "$root/uv-ready"
