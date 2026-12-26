#!/bin/sh
# Usage: sudo ./install.sh <dispatcher-public-key> [--allow restart_computer]
# Optional. Install the monitoring agent first. Without this program, nothing
# can change the computer.
set -eu
key=${1:?Usage: sudo ./install.sh <dispatcher-public-key> [--allow restart_computer]}
shift
[ "$(id -u)" = 0 ] || { echo "Run this with sudo." >&2; exit 1; }
[ -f /var/lib/autopilot-agent/identity.json ] ||
  { echo "Install and enroll the monitoring agent first." >&2; exit 1; }
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)

python3 -m venv --clear /opt/autopilot-executor
/opt/autopilot-executor/bin/pip install --quiet --require-hashes -r "$here/requirements.txt"
/opt/autopilot-executor/bin/pip install --quiet --no-deps --no-index "$here"/*.whl

# The agent may add files to the inbox and read the outbox. Nobody else may enter.
install -d -m 0755 -o root -g root /var/lib/autopilot-exchange
install -d -m 0730 -o root -g autopilot-agent /var/lib/autopilot-exchange/inbox
install -d -m 2750 -o root -g autopilot-agent /var/lib/autopilot-exchange/outbox
/opt/autopilot-executor/bin/autopilot-executor setup \
  --agent-data /var/lib/autopilot-agent --dispatcher-key "$key" "$@"

install -m 0644 "$here/autopilot-executor.service" /etc/systemd/system/autopilot-executor.service
systemctl daemon-reload
systemctl enable --quiet autopilot-executor
systemctl restart autopilot-executor
# The agent's service gains access to the inbox only when it starts.
systemctl restart autopilot-agent
echo "Maintenance is possible. See the log with: journalctl -u autopilot-executor"
