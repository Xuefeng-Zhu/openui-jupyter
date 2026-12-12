#!/usr/bin/env bash
# Run from the checkout after building one sdist and wheel in dist/.
set -euo pipefail
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
tar -xzf dist/*.tar.gz -C "$work" --strip-components=1
test -s "$work/binder/requirements.txt"
test -s "$work/CONFORMANCE.md"

# Use only locked runtime dependencies, never the checkout or test environment.
wheel=(dist/*.whl)
check_example() {
    local example=$1
    shift
    local env_dir="$work/$example"
    local flags=() extra
    for extra in "$@"; do
        flags+=(--extra "$extra")
    done
    UV_PROJECT_ENVIRONMENT="$env_dir" uv sync --offline --locked --no-dev \
        --no-install-project --no-build "${flags[@]}"
    local IFS=,
    uv pip install --offline --no-build --python "$env_dir/bin/python" "${wheel[0]}[$*]"
    uv pip check --python "$env_dir/bin/python"
    (cd "$work" && "$env_dir/bin/python" -I tests/check_examples.py "$example")
}

check_example hello render
check_example demo render charts dataframes
