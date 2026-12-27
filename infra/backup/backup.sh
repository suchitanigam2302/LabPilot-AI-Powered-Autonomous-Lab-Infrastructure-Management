#!/bin/bash
# Encrypted backups of the whole database, and restoring them.
#   backup daily            one now, then one every day (what the service runs)
#   backup once             one now
#   backup check            succeeds if the newest backup is recent
#   backup restore FILE     into the empty database at PGHOST; reads the private key from stdin
#   backup verify           checks a restored database and prints what it holds
#
# Backups are encrypted for BACKUP_RECIPIENT. Its private key is not on this server, so
# someone who breaks in cannot read old backups.
set -euo pipefail
folder=/backups
keep_days=${BACKUP_KEEP_DAYS:-30}
export PGUSER=postgres PGDATABASE=autopilot
[ ! -f /run/secrets/postgres_password ] || PGPASSWORD=$(cat /run/secrets/postgres_password)
export PGPASSWORD

once() {
  local name
  name=$folder/autopilot-$(date -u +%Y%m%dT%H%M%SZ).dump.age
  # Renamed only when complete, so half a file is never taken for a backup.
  pg_dump --format=custom | age --encrypt --recipient "${BACKUP_RECIPIENT:?}" >"$name.partial"
  mv "$name.partial" "$name"
  find "$folder" -name 'autopilot-*.dump.age' -mtime "+$keep_days" -delete
  find "$folder" -name '*.partial' -mmin +720 -delete
  # Read by the watch, which tells us when this stops. The backup counts even if it fails.
  psql -qc "INSERT INTO platform_marks (name) VALUES ('backup')
    ON CONFLICT (name) DO UPDATE SET marked_at = now()" ||
    echo '{"event": "backup_not_marked"}' >&2
  echo "{\"event\": \"backup_finished\", \"file\": \"${name##*/}\", \"bytes\": $(stat -c %s "$name")}"
}

case ${1:-} in
  daily)
    trap 'exit 0' TERM INT
    while true; do
      if once; then pause=86400; else
        echo '{"event": "backup_failed"}' >&2
        pause=900
      fi
      sleep "$pause" & wait $!
    done ;;
  once) once ;;
  check) [ -n "$(find "$folder" -name 'autopilot-*.dump.age' -mmin -1560)" ] ;; # 26 hours
  restore)
    file=$folder/$(basename "${2:?Name the backup}")
    tables=$(psql -Atc "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
    [ "$tables" = 0 ] || { echo "The database is not empty. Nothing was changed." >&2; exit 1; }
    # Nothing is kept if any part fails.
    age --decrypt --identity <(cat) "$file" |
      pg_restore --exit-on-error --single-transaction --dbname "$PGDATABASE"
    echo "Restored ${file##*/}." ;;
  verify)
    psql -v ON_ERROR_STOP=1 -At <<'SQL'
SELECT 'schema ' || version_num FROM alembic_version;
SELECT 'organizations ' || count(*) FROM organizations;
SELECT 'users ' || count(*) FROM users;
SELECT 'computers ' || count(*) FROM computers;
SELECT 'readings ' || count(*) FROM metric_samples;
SELECT 'audit events ' || count(*) FROM audit_events;
DO $$
DECLARE
    org uuid;
    broken bigint;
    leaking text;
BEGIN
    FOR org IN SELECT id FROM organizations LOOP
        PERFORM set_config('app.org_id', org::text, true);
        SELECT verify_audit_chain() INTO broken;
        IF broken IS NOT NULL THEN
            RAISE EXCEPTION 'the audit log of % is broken at entry %', org, broken;
        END IF;
    END LOOP;
    SELECT string_agg(c.relname, ', ') INTO leaking
        FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'org_id'
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
            AND NOT c.relispartition AND c.relname <> 'jobs'
            AND NOT (c.relrowsecurity AND c.relforcerowsecurity);
    IF leaking IS NOT NULL THEN
        RAISE EXCEPTION 'without tenant isolation: %', leaking;
    END IF;
END $$;
SELECT 'audit logs and tenant isolation are intact';
SQL
    ;;
  *) echo "Usage: backup daily|once|check|restore FILE|verify" >&2; exit 2 ;;
esac
