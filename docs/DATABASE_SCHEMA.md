# AI Lab Autopilot: Database Schema

PostgreSQL 18. This is the logical design; the Alembic migrations are the executable source of truth. The table `idempotency_keys` is planned and does not exist yet.
Context: [ARCHITECTURE.md](ARCHITECTURE.md)

## 1. Conventions

- Primary keys are `uuid` with default `uuidv7()`, which is time-ordered and index-friendly.
- All timestamps are `timestamptz` in UTC. Labs store an IANA time zone for operating hours.
- Tenant-owned tables have `org_id uuid NOT NULL`.
- **Composite foreign keys** such as `(org_id, lab_id) → labs(org_id, id)` make cross-tenant references impossible. Each parent has `UNIQUE (org_id, id)`.
- Status columns are `text` with `CHECK` constraints, which are easier to change than native enums.
- `created_at` exists on every table, and `updated_at` on mutable ones. They are omitted below.
- Secrets are stored only as hashes.

## 2. Relationships

```mermaid
erDiagram
  organizations ||--o{ labs : has
  organizations ||--o{ role_assignments : grants
  users ||--o{ role_assignments : holds
  users ||--o{ sessions : opens
  labs ||--o{ computers : contains
  labs ||--o{ enrollment_tokens : issues
  computers ||--o{ agent_credentials : authenticates
  computers ||--o{ metric_samples : reports
  computers ||--o{ metric_rollups_hourly : summarizes
  computers ||--o{ computer_snapshots : describes
  computers ||--o{ health_findings : has
  computers ||--o{ alerts : raises
  alert_rules ||--o{ alerts : triggers
  computers ||--o{ diagnoses : examined_by
  alerts |o--o{ diagnoses : prompts
  diagnoses ||--o{ diagnosis_steps : records
  diagnoses ||--o{ ai_egress_records : sends
  organizations ||--o{ monitoring_pauses : pauses
  organizations ||--o{ process_monitoring_selections : selects
  mcp_sessions |o--o{ action_requests : proposes
  users ||--o{ mcp_sessions : connects
  computers ||--o{ action_requests : targets
  action_requests ||--o| action_approvals : decided_by
  action_requests ||--o{ action_commands : dispatched_as
  action_requests |o--o{ audit_events : logged_in
```

## 3. Identity and tenancy

### `organizations`

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `name`, `slug` | text | `slug` unique |
| `status` | text | `active`, `suspended` |
| `maintenance_enabled` | boolean | Default `false`; the maintenance switch |
| `require_distinct_approver` | boolean | Default `true`; applies to high risk |
| `monitoring_enabled` | boolean | Default `true`; stops all monitoring when off |
| `process_monitoring_enabled` | boolean | Default `false` |
| `ai_diagnosis_enabled` | boolean | Default `false` |
| `daily_diagnosis_limit` | integer | Default 100 |
| `mcp_access_enabled` | boolean | Default `false`; AI clients of staff |
| `health_checked_at`, `alerts_checked_at` | timestamptz | When the worker last ran each check; written by the worker only |

### `process_monitoring_selections`

`org_id`, `process_key`, `selected_by`. Primary key `(org_id, process_key)`. Keys must exist in `packages/process-catalog`. Has no effect unless `process_monitoring_enabled` is on.

### `monitoring_pauses`

`id`, `org_id`, `started_at`, `ended_at` (null while paused), `started_by`, `ended_by`, `reason`. At most one open pause per organization. Ingest rejects any sample whose `ts` falls inside a pause.

### `users` (global)

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `email` | text | Unique on `lower(email)` |
| `email_verified_at` | timestamptz null | Set only by a link that was sent to this address |
| `password_hash` | text | Argon2id |
| `display_name` | text | |
| `status` | text | `active`, `disabled` |
| `platform_role` | text null | `support` for our own staff; gives no access by itself |

Users are global because one person may work with several organizations. All access comes from `role_assignments`.

### `sessions` (global)

`id`, `user_id`, `token_hash` (unique), `state` (`mfa_pending`, `active`), `mfa_verified_at`, `reauthenticated_at`, `last_seen_at`, `expires_at`, `revoked_at`, `ip`, `user_agent`.

The CSRF token is derived from the session token, so it is not stored.

### `user_mfa` and `user_recovery_codes` (global)

- **`user_mfa`**: `user_id` (primary key), `secret_encrypted`, `enabled_at`, `last_used_step`. The secret is encrypted with AES-256-GCM and bound to its user. The key is outside the database. `last_used_step` stops a code from being used twice.
- **`user_recovery_codes`**: `id`, `user_id`, `code_hash`, `used_at`.

### `account_tokens` (global)

`id`, `user_id`, `purpose` (`password_reset`, valid for one hour; `email_verification`, 7 days), `token_hash` (unique), `expires_at`, `used_at`. A new link replaces the earlier one.

The worker cannot read this table, `users` or `invitations`. It makes a random token, and a `SECURITY DEFINER` function stores the hash and returns only the address to write to. No token is ever in `jobs`.

### `support_access_grants`

`id`, `org_id`, `organization_slug`, `support_user_id`, `reason`, `requested_minutes`, `status` (`pending`, `approved`, `denied`, `revoked`), `decided_by`, `decided_at`, `expires_at`, `revoked_by`, `revoked_at`.

The database itself refuses access longer than 8 hours and self-approval. Expiry is checked on every request, so it needs no background job.

### `role_assignments`

| Column | Type | Notes |
|---|---|---|
| `id`, `org_id`, `user_id` | uuid | |
| `role` | text | `org_admin`, `lab_admin`, `technician`, `viewer` |
| `lab_id` | uuid null | Null means the whole organization |
| `granted_by` | uuid | |

- `CHECK (role <> 'org_admin' OR lab_id IS NULL)`
- `UNIQUE NULLS NOT DISTINCT (org_id, user_id, lab_id)`: one role per scope.
- The effective role for a lab is the higher of the organization-wide and lab-specific roles.
- The service layer blocks removal of the last `org_admin`, using a row lock on the organization.

### `invitations`

`id`, `org_id`, `email`, `role`, `lab_id`, `token_hash`, `emailed_token_hash`, `invited_by`, `expires_at`, `accepted_at`, `revoked_at`.

The emailed link differs from the one that the administrator sees. Only the emailed one confirms the address.

## 4. Labs and computers

### `labs`

`id`, `org_id`, `name`, `location`, `timezone`, `operating_hours` (jsonb null, weekly schedule), `archived_at`. Null hours mean that nobody has set them; an empty schedule means always open. Unique on `(org_id, name)` where not archived.

### `computers`

| Column | Type | Notes |
|---|---|---|
| `id`, `org_id`, `lab_id` | uuid | |
| `hostname` | text | Not unique; clones and renames happen |
| `display_name` | text null | Shown instead of the hostname |
| `os_family` | text | `windows`, `linux` |
| `os_version`, `agent_version` | text | |
| `fingerprint_hash` | text | Detects cloned images; unique among an organization's active computers |
| `identity_conflict_at` | timestamptz null | Last time another computer used this identity |
| `last_seen_at`, `boot_time` | timestamptz | |
| `shut_down_at` | timestamptz null | Set by the agent's last message before a normal stop, cleared by its next heartbeat |
| `executor_version`, `executor_actions` | text, jsonb | What the maintenance program reported: its version, and its actions with their versions. Null and `{}` without one |
| `executor_seen_at` | timestamptz null | Last report of the maintenance program |
| `status` | text | `active`, `retired` |

Health, including offline, is computed when read and is not stored. Index: `(org_id, lab_id, status)`.

### `enrollment_tokens`

`id`, `org_id`, `lab_id`, `token_hash` (unique), `reinstall`, `max_uses`, `used_count`, `expires_at`, `revoked_at`, `created_by`. With `reinstall`, the token may replace the credential of a computer that is already in its lab. The use count is incremented atomically with a guard on `max_uses`.

### `agent_credentials`

`id`, `org_id`, `computer_id`, `token_hash` (unique), `revoked_at`.

### `computer_snapshots`

`org_id`, `computer_id`, `kind` (`inventory`, `system_processes`), `data` jsonb, `received_at`. Primary key `(computer_id, kind)`; only the latest is kept.

`system_processes` holds catalog keys, never process names. Ingest drops keys the organization has not selected, and changing the selection or turning process monitoring off deletes these rows in the same transaction.

## 5. Metrics

### `metric_samples` (partitioned by day on `ts`)

| Column | Type | Notes |
|---|---|---|
| `org_id`, `computer_id` | uuid | |
| `ts` | timestamptz | A whole minute. PK is `(computer_id, ts)`, which removes duplicates and limits a computer to one row per minute |
| `cpu_percent`, `memory_percent` | real null | |
| `disk_max_percent` | real null | Fullest fixed drive; computed by the server |
| `volumes` | jsonb | `[{name, total_bytes, free_bytes}]`, where `name` is `system` or `data_1` and so on |
| `received_at` | timestamptz | Shows upload delay |

The table is wide because each agent reports all metrics together. One row per sample uses far fewer rows than one per metric.

### `metric_rollups_hourly` (partitioned by month)

Primary key `(computer_id, hour)`. Holds average and maximum for CPU, memory and disk, plus `sample_count`.

The hourly job recomputes the last 26 hours, so samples buffered during a 24-hour outage are included.

### Retention and volume

| Data | Kept | Rows at 1,000 computers |
|---|---|---|
| Raw samples | 14 days | About 20 million |
| Hourly rollups | 13 months | About 9.5 million |

Expiry drops whole partitions. The worker calls `maintain_metric_partitions()` every hour, which creates partitions 7 days ahead and drops expired ones. The function takes no arguments, so its caller cannot choose what to delete. Partitions have row-level security and no policy, so they cannot be read directly.

### `health_findings`

`id`, `org_id`, `computer_id`, `kind`, `severity` (`warning`, `critical`), `value`, `opened_at`, `resolved_at`. At most one open finding per computer and kind. The [rules](ARCHITECTURE.md#56-health-findings) are in code. Only the worker opens findings; the API can only close them, when a computer is retired or reinstalled, or when monitoring stops.

## 6. Alerts

### `alert_rules`

| Column | Type | Notes |
|---|---|---|
| `id`, `org_id` | uuid | |
| `lab_id` | uuid null | Null applies to every lab |
| `name` | text | |
| `metric` | text | `cpu_percent`, `memory_percent`, `disk_max_percent`, `offline`, `service_down` |
| `threshold`, `recovery_threshold` | real null | Null for `offline` and `service_down`; recovery is always lower |
| `service_key` | text null | For `service_down` only |
| `duration_minutes` | integer | 5 to 60 |
| `severity` | text | `info`, `warning`, `critical` |
| `enabled` | boolean | |
| `archived_at` | timestamptz null | Deleted rules stay for the history of their alerts |

`create_default_alert_rules()` holds the only definition of the default rules. The migration calls it for existing organizations, and the API for new ones.

### `alerts`

| Column | Type | Notes |
|---|---|---|
| `id`, `org_id`, `rule_id` | uuid | |
| `computer_id`, `lab_id` | uuid null | Exactly one is set. `lab_id` is an outage of the whole lab |
| `status` | text | `open`, `acknowledged`, `resolved` |
| `severity` | text | Copied at creation, so later rule edits do not rewrite history |
| `rule_snapshot` | jsonb | The rule as it was when triggered |
| `trigger_value`, `last_value` | real null | For an outage, the number of silent computers |
| `opened_at`, `acknowledged_at`, `resolved_at` | timestamptz | |
| `acknowledged_by` | uuid null | |
| `resolution` | text null | `recovered`, `rule_changed`, `monitoring_off`, `computer_retired`, `lab_outage` |

One active alert per computer or lab and rule: `UNIQUE (computer_id, rule_id) WHERE status <> 'resolved'`, and the same for `lab_id`.
IDs are ordered by time, so lists use `(org_id, id DESC)`.

### `notification_settings`

One row for each person and organization: `critical`, `summary`, `lab_ids`, `quiet_from`, `quiet_to`, `timezone`. Null means not chosen: the role, all visible labs or the time zone of the first lab applies. The worker adds `critical_sent_at` and `summary_sent_on`, and column grants keep it from changing the choices.

### `alert_emails`

`alert_id`, `user_id`, `org_id`, `batch_id`, `created_at`. One row for each critical alert that was put into a person's email, so none is sent twice. Kept for 7 days.

The worker cannot read `users`. The `SECURITY DEFINER` function `members_with_email()` tells it only the IDs of active members of the current organization with a confirmed address.

## 7. AI diagnosis

### `diagnoses`

| Column | Type | Notes |
|---|---|---|
| `id`, `org_id`, `computer_id` | uuid | |
| `alert_id` | uuid null | |
| `requested_by` | uuid | |
| `status` | text | `queued`, `running`, `completed`, `failed` |
| `symptom` | text | One of a fixed list |
| `description` | text null | Sanitized version only, up to 300 characters |
| `report` | jsonb null | Validated structure; set only when completed |
| `failure_code` | text null | Set only when failed |
| `provider`, `model`, `prompt_version` | text | For reproducibility |
| `input_tokens`, `output_tokens` | integer | |
| `created_at`, `started_at`, `finished_at` | timestamptz | |

One waiting or running diagnosis per computer, enforced by a unique index. A trigger allows only forward changes of the status and refuses any change to a finished diagnosis.

### `diagnosis_steps`

`id`, `org_id`, `diagnosis_id`, `seq`, `tool_name`, `arguments` jsonb, `result` jsonb (as the model saw it), `outcome` (`ok`, `error`, `blocked`), `duration_ms`. Unique `(diagnosis_id, seq)`. In reports, step 3 is evidence `E3`.

### `ai_egress_records`

`id`, `org_id`, `diagnosis_id`, `seq`, `payload` jsonb (exactly what was sent), `schema_version`, `provider`, `configured_model`, `reported_model`, `outcome` (`sent`, `blocked`), `blocked_rule`, `created_at`.

The row is committed **before** the request is sent. For a blocked request, only the rule and field name are stored, not the offending value. `clear_old_ai_data()` clears payloads and step results after 90 days.

## 8. Actions

### `action_policies`

Per-organization restrictions on the catalog: `org_id`, `action_key`, `enabled` (default `false`), `updated_by`. Primary key `(org_id, action_key)`.

The catalog itself lives in code, in `packages/action-catalog`, and not in a table. A database write therefore cannot create an action.

### `action_requests`

| Column | Type | Notes |
|---|---|---|
| `id`, `org_id`, `computer_id` | uuid | |
| `action_key` | text | |
| `action_version` | integer | |
| `params` | jsonb | Validated against the catalog |
| `request_hash` | text | SHA-256 over key, version, computer and canonical parameters |
| `risk` | text | Copied from the catalog |
| `requester_type` | text | `user`, `ai` |
| `requested_by` | uuid | For AI proposals, the person behind the AI client |
| `mcp_session_id` | uuid null | Required when `requester_type = 'ai'` |
| `reason` | text | |
| `status` | text | See the [lifecycle](ARCHITECTURE.md#85-action-lifecycle) |
| `expires_at` | timestamptz | Request deadline, later the approval deadline |
| `result` | jsonb null | |

- A trigger rejects changes to everything except the status, result and an earlier deadline. It also allows only the steps of the lifecycle, requires a matching approval, and lets only the dispatcher's login reach `dispatched`.
- One in-flight action per computer: `UNIQUE (computer_id) WHERE status IN ('dispatched','running')`.
- One identical open request: `UNIQUE (computer_id, request_hash) WHERE status IN ('pending_approval','approved','dispatched','running')`.
- An `unknown` action does not hold the in-flight slot. The UI warns the approver about it.

### `action_approvals`

| Column | Type | Notes |
|---|---|---|
| `id`, `org_id` | uuid | |
| `action_request_id` | uuid | Unique; one decision per request |
| `decision` | text | `approved`, `rejected` |
| `decided_by` | uuid | Always a person |
| `decider_role` | text | Role at decision time |
| `request_hash` | text | Must equal the request's hash |
| `self_approved` | boolean | |
| `comment` | text null | |

### `action_commands`

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | The `command_id` in the envelope |
| `org_id`, `computer_id`, `action_request_id` | uuid | |
| `attempt` | integer | Unique with the request; above 1 only if the previous envelope was never delivered |
| `envelope` | text | Signed token |
| `key_id` | text | Supports key rotation |
| `issued_at`, `expires_at` | timestamptz | |
| `delivered_at` | timestamptz null | Set *before* the envelope is first returned to an agent |
| `accepted_at`, `finished_at` | timestamptz null | |
| `outcome` | text null | `succeeded`, `failed`, `rejected`, `unknown`, `lapsed`, `cancelled` |

A trigger refuses a row unless its request is approved, unexpired and for the same computer. An envelope can live for at most 5 minutes.

### `mcp_sessions`

`id`, `org_id`, `user_id`, `label`, `scopes`, `expires_at` (at most 8 hours), `last_used_at`, `revoked_at`, `diagnosis_id`, `computer_id`. One AI client of one person, or one AI diagnosis. The last two columns are set together, for a diagnosis only. Its session then lasts at most 10 minutes, and each diagnosis can have only one. The token itself is never stored.

## 9. Audit

### `audit_events`

| Column | Type | Notes |
|---|---|---|
| `id` | uuid | |
| `org_id` | uuid | |
| `seq` | bigint | Per organization; unique with `org_id` |
| `occurred_at` | timestamptz | |
| `actor_type` | text | `user`, `support`, `ai`, `agent`, `system` |
| `actor_id`, `actor_role` | uuid / text null | Role at the time |
| `event_type` | text | For example `action.approved`, `role.granted` |
| `target_type`, `target_id` | text / uuid | |
| `action_request_id` | uuid null | Set for action events |
| `data` | jsonb | Before and after values; no secrets |
| `request_id`, `ip` | text / inet null | |
| `prev_hash`, `hash` | bytea | Chain within the organization |

**Action logs** are the view `action_logs`: audit events where `action_request_id` is set. A single table means an action's history cannot disagree with the audit trail. The view uses `security_invoker = true` so row-level security still applies.

- Rows are added only through the function `append_audit_event()`, which takes a per-organization lock to assign `seq` and the hash.
- Application roles have no `INSERT`, `UPDATE` or `DELETE` on the table.
- Retained for 24 months by default. Before old rows are removed, they are exported along with the last hash.

## 10. Infrastructure tables

- **`jobs`**: `id`, `queue` (`default`, `ai`, `dispatch`, `mail`), `kind`, `org_id`, `payload` (IDs only), `run_after`, `attempts`, `max_attempts`, `locked_by`, `locked_until`, `status`, `last_error`, `dedupe_key`. Workers claim rows with `FOR UPDATE SKIP LOCKED`; an expired lock makes a job claimable again, so handlers must be idempotent.
- **`idempotency_keys`**: `org_id`, `user_id`, `key`, `request_hash`, `response`, `expires_at` (24 h).
- **`login_attempts`**: `kind` (`password`, `device` for a known browser, `reauth`, `mfa`, `register`, `enroll`, `mail`), `subject_hash`, `ip`, `occurred_at`, `succeeded`; used for throttling and deleted after one day.

- **`platform_marks`**: `name` (`worker`, `backup`), `marked_at`. When each last did its work.
- **`error_reports`**: `period` (5 minutes), `component`, `kind`, `place` (primary key), `count`, `last_reference`. Unexpected errors without their messages, which could contain personal data. Kept for 30 days.
- `platform_status()` returns one row of totals over all organizations. Only the worker's login and operator commands may call it.

## 11. Tenant isolation

Each transaction sets its context with `SET LOCAL`, which clears automatically and is safe with connection pooling:

```sql
ALTER TABLE computers ENABLE ROW LEVEL SECURITY;
ALTER TABLE computers FORCE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON computers
  USING      (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
  WITH CHECK (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid);
```

With no context set, queries return no rows, so a mistake fails closed.

| Case | Handling |
|---|---|
| Web request | Set `app.user_id`, read that user's `role_assignments`, then set `app.org_id` only if membership is confirmed |
| `role_assignments`, `organizations` | An extra read policy lets users see their own memberships |
| Agent request | A narrow `SECURITY DEFINER` function maps a credential hash to its computer and organization; the same applies to enrollment |
| Worker | Claims a job from `jobs`, which has no tenant policy and holds only IDs, then sets `app.org_id` from it |
| Dispatcher | `open_action_organizations()` returns only the IDs of organizations with open requests. It then works in one organization at a time |
| AI client | The organization comes from the signed token, and the session must exist there |
| Scheduled sweeps | The worker role may list organization IDs, then processes each in its own transaction |
| Partitions | No direct grants; all access goes through the parent table, where the policy applies |

Row-level security isolates **organizations**. Lab-level permissions are enforced in the API's authorization layer.

## 12. Database roles

| Table | `app_api` | `app_worker` | `app_dispatcher` |
|---|---|---|---|
| Labs, computers, roles | read/write | read | read computers and roles |
| `action_policies`, `mcp_sessions` | read/write | – | read policies |
| `metric_samples` | insert, read | read, manage through functions | – |
| `health_findings` | read, close | read/write | – |
| `alert_rules` | read/write | read | – |
| `alerts` | read, acknowledge, resolve | read/write | – |
| `notification_settings` | read, write choices | read, write what was sent | – |
| `alert_emails` | – | insert, read, delete | – |
| `diagnoses` | read, create, stop | read, update | – |
| `diagnosis_steps` | read | insert, read | – |
| `ai_egress_records` | read | insert, read; can add only the reported model | – |
| Organization settings, process selections, pauses | read/write | read | read |
| `action_requests` | read, create, update status | – | read, update status |
| `action_approvals` | read, **insert** | – | read |
| `action_commands` | read, update delivery and results | – | read, **insert**, update |
| `audit_events` | read; append by function | append by function | append by function |

- The process handling AI output has no write access to approvals or commands.
- Request expiry runs in the dispatcher, because the worker cannot update `action_requests`.
- No application role owns tables, is a superuser or has `BYPASSRLS`. Migrations use a separate `app_migrator` role.

## 13. Organization export and deletion

- **Export** runs as a job inside the organization's context, so row-level security limits its contents.
- **Deletion** suspends the organization first, waits through a recovery period, then deletes its rows table by table and drops nothing shared.
- The audit log's final hash and a deletion record are kept without personal data.
- Backups cannot be edited selectively. Deleted data disappears when they expire, and any restore must re-apply recorded deletions.
- The recovery period and backup retention are [open decision S6](IMPLEMENTATION_PLAN.md#62-open-security-decisions).

## 14. Migration rules

- Every new tenant table must have `org_id`, forced row-level security and an isolation test. CI checks the catalog and fails otherwise.
- Use expand-and-contract for breaking changes, because old and new API versions overlap during a deployment.
- Build indexes on large tables concurrently.
- CI upgrades both an empty database and a seeded copy of the previous release.
