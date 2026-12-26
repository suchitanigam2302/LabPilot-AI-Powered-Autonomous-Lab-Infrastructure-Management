#!/bin/sh
# Usage: sudo ./install.sh https://lab.example.com
# Asks for the enrollment token, or reads AUTOPILOT_ENROLLMENT_TOKEN.
set -eu
server=${1:?Usage: sudo ./install.sh https://lab.example.com}
[ "$(id -u)" = 0 ] || { echo "Run this with sudo." >&2; exit 1; }
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' ||
  { echo "Python 3.12 or later is needed." >&2; exit 1; }

id autopilot-agent >/dev/null 2>&1 ||
  useradd --system --home-dir /var/lib/autopilot-agent --shell /usr/sbin/nologin autopilot-agent
install -d -m 0700 -o autopilot-agent -g autopilot-agent /var/lib/autopilot-agent
# Owned by root, so the agent account cannot change its own program.
python3 -m venv --clear /opt/autopilot-agent
/opt/autopilot-agent/bin/pip install --quiet --require-hashes -r "$here/requirements.txt"
/opt/autopilot-agent/bin/pip install --quiet --no-deps --no-index "$here"/*.whl
install -m 0644 "$here/autopilot-agent.service" /etc/systemd/system/autopilot-agent.service

if [ ! -f /var/lib/autopilot-agent/identity.json ]; then
  setpriv --reuid autopilot-agent --regid autopilot-agent --clear-groups \
    /opt/autopilot-agent/bin/autopilot-agent enroll --server "$server"
fi
systemctl daemon-reload
systemctl enable --quiet autopilot-agent
systemctl restart autopilot-agent
echo "The agent is running. See its log with: journalctl -u autopilot-agent"
