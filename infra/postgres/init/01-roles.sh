#!/bin/bash
# Runs once, when the database volume is first created. For a managed database, run it by
# hand (docs/OPERATIONS.md).
# Creates one login per process. None can bypass row-level security.
set -euo pipefail

# Production passes the passwords as files.
for name in APP_MIGRATOR_PASSWORD APP_API_PASSWORD APP_WORKER_PASSWORD APP_DISPATCHER_PASSWORD; do
  file=/run/secrets/${name,,}
  [ ! -f "$file" ] || printf -v "$name" '%s' "$(cat "$file")"
done

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v migrator="$APP_MIGRATOR_PASSWORD" -v api="$APP_API_PASSWORD" \
  -v worker="$APP_WORKER_PASSWORD" -v dispatcher="$APP_DISPATCHER_PASSWORD" <<'SQL'
CREATE ROLE app_migrator LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'migrator';
CREATE ROLE app_api LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'api';
CREATE ROLE app_worker LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'worker';
CREATE ROLE app_dispatcher LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'dispatcher';
-- The administrator of a managed database is no superuser and needs this to name the owner.
GRANT app_migrator TO CURRENT_USER;
CREATE DATABASE autopilot OWNER app_migrator;
REVOKE ALL ON DATABASE autopilot FROM PUBLIC;
GRANT CONNECT ON DATABASE autopilot TO app_api, app_worker, app_dispatcher;
REVOKE app_migrator FROM CURRENT_USER;
SQL
