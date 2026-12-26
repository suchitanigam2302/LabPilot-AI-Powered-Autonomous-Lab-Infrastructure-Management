#!/bin/sh
# Collects what the installers need in dist/agent and dist/executor.
# Run from the repository root.
set -eu

collect() {
  name=$1; shift
  out=dist/$name
  rm -rf "$out"
  mkdir -p "$out"
  for package in "$@" "autopilot-$name"; do
    uv build --quiet --wheel --package "$package" --out-dir "$out"
  done
  rm -f "$out/.gitignore"
  # Exact versions with hashes, so an installer refuses altered downloads.
  uv export --quiet --package "autopilot-$name" --no-dev --no-emit-workspace \
    --format requirements.txt --output-file "$out/requirements.txt"
  cp "apps/$name"/packaging/linux/* "apps/$name"/packaging/windows/* "$out/"
  echo "Ready in $out"
}

collect agent autopilot-contracts autopilot-process-catalog
collect executor autopilot-contracts autopilot-process-catalog autopilot-action-catalog
