#!/bin/sh
# Collects what the maintenance program's installers need in dist/executor.
# Run from the repository root. The monitoring agent has packages of its own.
set -eu
out=dist/executor
rm -rf "$out"
mkdir -p "$out"
for package in autopilot-contracts autopilot-process-catalog autopilot-action-catalog \
  autopilot-executor; do
  uv build --quiet --wheel --package "$package" --out-dir "$out"
done
rm -f "$out/.gitignore"
# Exact versions with hashes, so an installer refuses altered downloads.
uv export --quiet --package autopilot-executor --no-dev --no-emit-workspace \
  --format requirements.txt --output-file "$out/requirements.txt"
cp apps/executor/packaging/linux/* apps/executor/packaging/windows/* "$out/"
echo "Ready in $out"
