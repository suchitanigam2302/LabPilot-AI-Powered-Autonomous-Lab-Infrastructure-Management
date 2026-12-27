#!/bin/sh
# Installs, upgrades and removes the agent. Changes this computer, so use it only on
# a disposable one: sudo ./linux.sh OLD.deb NEW.deb
set -eu
old=$1 new=$2
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
data=/var/lib/autopilot-agent
seen=$(mktemp)

fail() { echo "FAILED: $1" >&2; journalctl -u autopilot-agent --no-pager | tail -30 >&2; exit 1; }
check() { what=$1; shift; "$@" >/dev/null 2>&1 || fail "$what"; echo "ok: $what"; }
wait_for() { # what, seconds, command...
  what=$1 left=$2; shift 2
  while ! "$@" >/dev/null 2>&1; do
    [ "$left" -gt 0 ] || fail "$what"
    left=$((left - 1)); sleep 1
  done
  echo "ok: $what"
}
absent() { ! "$@" >/dev/null 2>&1; }

apt-get install -y "$old" >/dev/null 2>&1 || fail "install"
check "runs before it belongs to a lab" systemctl is-active autopilot-agent
check "starts with the computer" systemctl is-enabled autopilot-agent
wait_for "Python of its own" 20 sh -c 'readlink /proc/$(systemctl show -P MainPID autopilot-agent)/exe | grep ^/opt/autopilot-agent/'
check "account without rights" sh -c '[ "$(ps -o user:32= -p "$(systemctl show -P MainPID autopilot-agent)")" = autopilot-agent ]'
check "private data folder" [ "$(stat -c '%a %U' $data)" = "700 autopilot-agent" ]
check "trusted certificates are found" /opt/autopilot-agent/bin/python3.12 -I -c "import ssl; assert ssl.get_default_verify_paths().capath == '/etc/ssl/certs'"
AUTOPILOT_ENROLLMENT_TOKEN=ale_for-the-installer-test \
  autopilot-agent setup --server http://127.0.0.1:9180 >/dev/null & # The server is still off.
sleep 3
python3 "$here/fake_server.py" "$seen" & server=$!
trap 'kill $server' EXIT
wait_for "joins once the server answers" 60 test -f $data/identity.json
wait_for "the token is deleted" 10 absent test -f $data/setup.json
check "the credential is private" [ "$(stat -c '%a %U' $data/identity.json)" = "600 autopilot-agent" ]
wait_for "readings arrive" 130 grep -q metrics "$seen"
if journalctl -u autopilot-agent | grep -q ale_; then fail "no token in the log"; fi

before=$(cat $data/identity.json)
apt-get install -y "$new" >/dev/null 2>&1 || fail "upgrade"
check "runs after the upgrade" systemctl is-active autopilot-agent
check "the new version is installed" sh -c 'dpkg-query -W -f "\${Version}" autopilot-agent | grep "^0.1.1$"'
check "still the same computer" [ "$before" = "$(cat $data/identity.json)" ]
check "joined only once" [ "$(grep -c enroll "$seen")" = 1 ]

apt-get remove -y autopilot-agent >/dev/null 2>&1 || fail "removal"
check "the server was told" [ "$(tail -n 1 "$seen")" = goodbye ]
check "the program is gone" absent test -e /opt/autopilot-agent
check "the enrollment is kept" test -f $data/identity.json
apt-get install -y "$new" >/dev/null 2>&1 || fail "second install"
check "runs again" systemctl is-active autopilot-agent
check "starts with the computer again" systemctl is-enabled autopilot-agent
apt-get purge -y autopilot-agent >/dev/null 2>&1 || fail "purge"
check "nothing is left" absent ls -d $data /opt/autopilot-agent /usr/bin/autopilot-agent
check "the account is gone" absent id autopilot-agent
echo "All checks passed."
