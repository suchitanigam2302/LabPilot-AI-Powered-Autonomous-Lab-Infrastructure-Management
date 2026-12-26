# AI Lab Autopilot: API Contracts

FastAPI generates the OpenAPI document, which becomes the executable contract. The web client's TypeScript types are generated from it, and CI fails if they are out of date.
Context: [ARCHITECTURE.md](ARCHITECTURE.md)

## 1. API surfaces

| Prefix | Caller | Authentication | Public |
|---|---|---|---|
| `/api/v1` | Web app | Session cookie | Yes |
| `/agent/v1` | Monitor agents | Device credential | Yes |
| `/ai/v1` | MCP server, for one diagnosis | Delegated token | No, blocked at the proxy |
| `/internal/v1` | Worker, MCP server | Service secret | No, blocked at the proxy |

A credential for one surface is never accepted on another.

## 2. Conventions

- JSON with `snake_case` fields. Timestamps are ISO 8601 in UTC. IDs are UUIDs.
- Unknown request fields are rejected with `422` on `/api`, `/ai` and `/internal`. The agent API ignores them, for compatibility with newer agents.
- **Pagination** uses cursors: `?limit=50&cursor=...` returns `{"items": [], "next_cursor": null}`. The maximum limit is 200.
- **CSRF:** cookie-authenticated writes need an `X-CSRF-Token` header and a matching `Origin`.
- **Idempotency:** creating a diagnosis or action request requires an `Idempotency-Key` header. Reusing a key with a different body returns `409`.
- **Tracing:** every response has an `X-Request-ID`.
- **Versioning:** additive changes stay in `v1`; breaking changes need a new prefix.

### Errors

Errors use `application/problem+json` (RFC 9457):

```json
{
  "type": "https://docs.example.com/errors/approval_not_allowed",
  "title": "Approval not allowed",
  "status": 403,
  "code": "approval_not_allowed",
  "detail": "High-risk actions must be approved by a different administrator.",
  "request_id": "0199a1b2-0000-7000-8000-000000000000"
}
```

| Status | Example codes |
|---|---|
| 401 | `not_authenticated`, `session_expired`, `credential_revoked`, `mfa_required`, `invalid_credentials` |
| 403 | `permission_denied`, `approval_not_allowed`, `reauthentication_required`, `mfa_setup_required`, `csrf_failed`, `origin_not_allowed`, `organization_suspended`, `maintenance_disabled`, `monitoring_disabled`, `ai_disabled` |
| 404 | `not_found`; also used for resources outside the caller's scope |
| 409 | `invalid_state`, `duplicate_request`, `identity_conflict`, `idempotency_conflict` |
| 422 | `validation_failed`, with a list of fields |
| 426 | `agent_upgrade_required` |
| 429 | `rate_limited`, `diagnosis_quota_exceeded`; includes `Retry-After` |
| 503 | `temporarily_unavailable` |

## 3. Web API: identity and administration

Paths below `/orgs/{org_id}` are written as `…`. The organization is always explicit in the URL, so two browser tabs can safely show different organizations.

| Method and path | Minimum role | Purpose |
|---|---|---|
| `POST /api/v1/auth/login` | – | Start a session; throttled by account and IP |
| `POST /api/v1/auth/logout` | signed in | Revoke the session |
| `POST /api/v1/auth/reauthenticate` | signed in | Confirm the password before a sensitive change |
| `POST /api/v1/auth/register` | – | Create an account; closed unless `OPEN_REGISTRATION` is on |
| `POST /api/v1/auth/mfa/verify` | password accepted | Finish signing in with a code or recovery code |
| `POST /api/v1/me/mfa/setup`, `/enable`, `/disable`, `/recovery-codes` | signed in | Manage two-step verification; requires a recent password confirmation |
| `PUT /api/v1/me/password` | signed in | Change the password and sign out other devices |
| `GET, DELETE /api/v1/me/sessions[/{id}]`, `POST …/revoke-others` | signed in | Review and end sessions |
| `GET /api/v1/me` | signed in | Profile, organizations, roles, CSRF token |
| `POST /api/v1/invitations/accept` | – | Accept an invitation, creating an account if needed |
| `POST /api/v1/invitations/preview` | – | Show what an invitation is for |
| `POST /api/v1/orgs` | signed in, with two-step verification | Create an organization; closed unless `OPEN_REGISTRATION` is on |
| `POST, GET /api/v1/support/requests` | support staff | Ask for access, and see your own requests |
| `GET, PATCH …` | viewer, org_admin | Read or update organization settings |
| `GET …/members` | org_admin | List people and roles |
| `POST …/invitations` | org_admin | Invite a person with a role and scope; the link is shown once |
| `GET …/invitations`, `DELETE …/invitations/{id}` | org_admin | List or withdraw open invitations |
| `GET …/support-access` | org_admin | List support requests |
| `POST …/support-access/{id}/approve`, `/deny`, `/revoke` | org_admin | Decide on or end support access |
| `PUT, DELETE …/members/{user_id}/roles` | org_admin | Change or remove access |
| `PUT …/maintenance` | org_admin | Turn the maintenance switch on or off; requires a reason |
| `PUT …/monitoring` | org_admin | Turn all monitoring on or off; requires a reason |
| `GET, PUT …/process-monitoring` | org_admin | Turn on or off and select catalog keys; requires a reason |
| `GET …/process-catalog` | org_admin | Processes that may be selected, with explanations |
| `PUT …/ai-settings` | org_admin | Turn AI diagnosis on or off and set the daily limit; requires a reason |
| `GET …/audit-events` | org_admin | Newest first; filter by `event_type` and `actor_id` |

Turning monitoring off:

```json
{ "enabled": false, "reason": "Examination week" }
```

`PUT …/process-monitoring`:

```json
{ "enabled": true, "process_keys": ["antimalware_engine", "os_update"], "reason": "Investigating slow mornings" }
```

A key outside the catalog returns `422`. There is no field for a custom process name. Turning on process monitoring, AI diagnosis or maintenance requires a recent password confirmation. Turning anything **off** never does, so stopping is always quick.

**Registration.** `OPEN_REGISTRATION` controls whether anyone can create an account and an organization. It is on in local development and **off by default everywhere else**, because email addresses are not verified yet. With it off, people join by invitation, and an operator command creates an organization and invites its first administrator.

The `maintenance`, `monitoring`, `process-monitoring` and `ai-settings` routes are not implemented yet. Each arrives with the feature it controls, so nobody consents to something that does not exist.

## 4. Web API: operations

### Labs and computers

| Method and path | Minimum role | Purpose |
|---|---|---|
| `GET …/overview` | viewer | Counts by presence, alert severity and pending approvals |
| `GET …/labs` | viewer | Labs visible to the caller |
| `POST …/labs` | org_admin | Create a lab |
| `GET, PATCH …/labs/{lab_id}` | viewer, lab_admin | Read or update, including operating hours |
| `DELETE …/labs/{lab_id}` | org_admin | Archive; fails while the lab has active computers |
| `POST …/labs/{lab_id}/enrollment-tokens` | lab_admin | Returns the token once |
| `GET …/labs/{lab_id}/enrollment-tokens` | lab_admin | List without token values |
| `DELETE …/enrollment-tokens/{id}` | lab_admin | Revoke |
| `GET …/computers` | viewer | Filter by `lab_id`, `presence`, `os_family`, `q` |
| `GET …/computers/{id}` | viewer | Details, latest metrics and snapshots |
| `PATCH …/computers/{id}` | lab_admin | Rename, or move (needs lab_admin in both labs) |
| `POST …/computers/{id}/retire` | lab_admin | Stop monitoring and revoke credentials |
| `GET …/computers/{id}/metrics` | viewer | Time series |

**Metrics query:** `?from=&to=&metrics=cpu_percent,memory_percent`. The server picks the resolution: raw up to 24 h, 5-minute buckets up to 14 days, hourly up to 90 days, daily beyond that. A response has at most about 4,100 points per metric.

```json
{
  "computer_id": "0199…",
  "resolution_seconds": 300,
  "series": [
    {
      "metric": "cpu_percent",
      "supported": true,
      "points": [{"ts": "2026-12-26T09:00:00Z", "avg": 41.2, "max": 78.0}]
    }
  ]
}
```

Gaps are omitted rather than filled, so charts show missing data honestly.

### Alerts

| Method and path | Minimum role | Purpose |
|---|---|---|
| `GET …/alerts` | viewer | Filter by status, severity, lab and computer |
| `GET …/alerts/{id}` | viewer | Includes the rule as it was when triggered |
| `POST …/alerts/{id}/acknowledge` | technician | Take ownership |
| `GET …/alert-rules` | viewer | List |
| `POST, PATCH, DELETE …/alert-rules[/{id}]` | lab_admin for a lab rule, org_admin for an organization-wide rule | Manage |

Alerts resolve when the condition clears. People can acknowledge but not close them, so an alert's status always reflects the machine.

### Diagnoses

| Method and path | Minimum role | Purpose |
|---|---|---|
| `POST …/diagnoses` | technician | Returns `202` |
| `POST …/diagnoses/description-preview` | technician | Returns the sanitized text for confirmation; stores and logs nothing |
| `GET …/diagnoses` | viewer | List by computer or alert |
| `GET …/diagnoses/{id}` | viewer | Status, report and tool steps |
| `GET …/diagnoses/{id}/sent-data` | org_admin | Exactly what was sent to Gemini |

```json
{ "computer_id": "0199…", "alert_id": "0199…", "symptom": "slow", "description": "slow after login since the last update" }
```

`symptom` is one of `slow`, `unresponsive`, `no_space`, `network_problem`, `overheating`, `unexpected_restarts`, `service_problem` or `other`. `description` is optional and must already be [sanitized](ARCHITECTURE.md#75-data-sent-to-google): the server sanitizes it again and returns `409 description_changed` if the result differs. Requests return `403 ai_disabled` or `403 monitoring_disabled` when that setting is off.

Completed response:

```json
{
  "id": "0199…",
  "status": "completed",
  "model": "gemini-3.8-flash",
  "report": {
    "summary": "The system drive is nearly full, mostly due to old temporary files.",
    "probable_causes": [
      {"cause": "System drive at 96%", "confidence": "high", "evidence_ids": ["step-2"]}
    ],
    "evidence": [
      {"id": "step-2", "tool": "get_metrics", "observation": "Disk usage rose from 88% to 96% in 7 days"}
    ],
    "recommendations": ["Move large course files to shared storage"],
    "proposed_action_ids": ["0199…"],
    "limitations": ["File-level disk usage is not collected"]
  }
}
```

### Actions

| Method and path | Minimum role | Purpose |
|---|---|---|
| `GET …/action-catalog` | technician | Actions, parameter schemas, risk and organization policy |
| `PUT …/action-policies/{action_key}` | org_admin | Enable, disable or set auto-approval (low risk only) |
| `POST …/action-requests` | technician | Create a request |
| `GET …/action-requests` | viewer | Filter by status, computer and requester |
| `GET …/action-requests/{id}` | viewer | Includes decision, result and timeline |
| `POST …/action-requests/{id}/approve` | by risk | **Browser session only** |
| `POST …/action-requests/{id}/reject` | by risk | **Browser session only**; requires a comment |
| `POST …/action-requests/{id}/cancel` | requester or lab_admin | Before dispatch only; browser session only |

Create:

```json
{
  "computer_id": "0199…",
  "action_key": "clear_temp_files",
  "params": {"min_age_days": 14},
  "reason": "Disk at 96%"
}
```

Approve:

```json
{ "request_hash": "sha256:4f1c…", "comment": "Confirmed with the lab instructor" }
```

The client sends back the hash of the request it displayed. If it does not match, the API returns `409`, so an administrator can never approve something other than what they saw.

The response to creating or approving a request never says that the action has run. Clients poll `GET …/action-requests/{id}`.

Requests are refused with `403 maintenance_disabled` when the maintenance switch or the action's policy is off, and with `409 executor_not_installed` when the computer is monitoring-only.

## 5. Agent API

Authentication: `Authorization: Bearer <device credential>`. The organization and computer come from the credential, **never from the request body**. The exception is `enroll`, which uses an enrollment token.

| Method and path | Success | Limits |
|---|---|---|
| `POST /agent/v1/enroll` | `201` | 10 per minute per IP, with bursts for lab rollouts |
| `POST /agent/v1/heartbeat` | `200` | 6 per minute |
| `POST /agent/v1/metrics` | `202` | 60 samples, 256 KB |
| `POST /agent/v1/snapshot` | `202` | 256 KB |
| `GET /agent/v1/config` | `200` or `304` | – |
| `POST /agent/v1/credentials/rotate` | `200` | The old credential works for 10 more minutes |
| `POST /agent/v1/commands/{command_id}/events` | `202` | Safe to repeat |

A college often shares one public IP address, so per-IP limits apply only to enrollment and failed authentication. Other limits are per device.

### Enroll

```json
{
  "protocol_version": 1,
  "enrollment_token": "ale_…",
  "fingerprint_hash": "sha256:…",
  "hostname": "LAB1-PC07",
  "os_family": "windows",
  "os_version": "Windows 11 24H2",
  "agent_version": "0.1.0",
  "capabilities": {"temperature": false, "executor": false}
}
```

```json
{
  "computer_id": "0199…",
  "credential": "ald_…",
  "server_time": "2026-12-26T09:00:00Z",
  "config": {
    "version": 3,
    "heartbeat_seconds": 30,
    "metrics_seconds": 60,
    "snapshot_seconds": 300,
    "monitoring_enabled": true,
    "process_monitoring": {"enabled": false, "process_keys": []},
    "watched_services": ["print_spooler"]
  }
}
```

Enrolling a fingerprint that is already active in the organization returns `409 identity_conflict`. A lab_admin must retire the old record first, which prevents a stolen token from silently taking over a computer.

### Heartbeat

```json
{
  "protocol_version": 1,
  "fingerprint_hash": "sha256:…",
  "agent_version": "0.1.0",
  "executor_version": null,
  "config_version": 3,
  "boot_time": "2026-12-26T03:10:00Z",
  "buffered_samples": 0
}
```

```json
{ "server_time": "2026-12-26T09:00:30Z", "config_version": 3, "monitoring_enabled": true, "commands": [] }
```

When `monitoring_enabled` is `false`, the agent stops collecting, deletes its buffer, and then sends only `protocol_version` and `fingerprint_hash` every 5 minutes. The server returns no commands and does not record presence.

`commands` holds signed envelopes that are unexpired and not yet acknowledged. It can repeat an envelope if a response was lost; the executor ignores duplicates by `command_id`.

### Snapshot

```json
{
  "protocol_version": 1,
  "kind": "system_processes",
  "collected_at": "2026-12-26T09:00:00Z",
  "data": [
    {"process_key": "antimalware_engine", "running": true, "cpu_percent": 34.0, "memory_mb": 412}
  ]
}
```

`kind` is `inventory`, `services` or `system_processes`. The schema has no field for a name, path, PID, user or command line. Entries with an unselected key are discarded.

### Metrics

```json
{
  "protocol_version": 1,
  "samples": [
    {
      "ts": "2026-12-26T09:00:00Z",
      "cpu_percent": 37.5,
      "memory_percent": 62.1,
      "swap_percent": 3.0,
      "disks": [{"mount": "C:\\", "total_bytes": 511000000000, "used_bytes": 490000000000}],
      "net_rx_bps": 120400,
      "net_tx_bps": 20480,
      "temperature_c": null,
      "uptime_seconds": 21000
    }
  ]
}
```

```json
{ "accepted": 1, "duplicates": 0, "rejected": [] }
```

- Invalid samples are listed in `rejected` with a reason, and the agent discards them. One bad sample cannot block the rest.
- While monitoring is off, all samples are discarded with `403 monitoring_disabled`. The agent deletes them and does not retry. After resuming, samples from the paused period are listed in `rejected`.
- Samples more than 5 minutes in the future or older than 24 hours are rejected. The age limit has 1 hour of tolerance.

### Command envelope

A compact JWS with a fixed `EdDSA` algorithm, header type `ala-cmd+jwt` and a `kid` naming the key:

```json
{
  "iss": "autopilot-dispatcher",
  "aud": "autopilot-executor",
  "command_id": "0199…",
  "action_request_id": "0199…",
  "org_id": "0199…",
  "computer_id": "0199…",
  "action_key": "clear_temp_files",
  "action_version": 1,
  "params": {"min_age_days": 14},
  "iat": 1798275600,
  "exp": 1798275900
}
```

There is no field for command text, scripts, paths or URLs.

### Command events

```json
{
  "status": "succeeded",
  "occurred_at": "2026-12-26T09:02:11Z",
  "result": {"code": "ok", "metrics": {"files_deleted": 412, "bytes_freed": 3221225472}}
}
```

- `status` is `accepted`, `rejected`, `succeeded`, `failed` or `unknown`.
- `result` has a fixed schema for each action. Raw command output is never sent, because it could contain personal data or prompt-injection text.
- Events for a command that belongs to another computer return `404`.

## 6. AI API

Only the MCP server calls these routes, using a delegated token for one computer and one diagnosis. Responses contain only the [fields allowed for Gemini](ARCHITECTURE.md#75-data-sent-to-google), except for the computer and request IDs, which the worker replaces with aliases.

| Method and path | Scope |
|---|---|
| `GET /ai/v1/computers/{id}/summary` | `computers:read` |
| `GET /ai/v1/computers/{id}/services` | `computers:read` |
| `GET /ai/v1/computers/{id}/system-processes` | `computers:read` |
| `GET /ai/v1/computers/{id}/metric-summary` | `metrics:read` |
| `GET /ai/v1/computers/{id}/lab-comparison` | `metrics:read` |
| `GET /ai/v1/computers/{id}/alerts` | `alerts:read` |
| `GET /ai/v1/computers/{id}/available-actions` | `actions:read` |
| `GET /ai/v1/computers/{id}/action-history` | `actions:read` |
| `GET /ai/v1/action-requests/{id}` | `actions:read` |
| `POST /ai/v1/action-proposals` | `actions:propose` |

- Response models are separate from the web models, so adding a field to a web page can never expose it to AI.
- Every call checks that AI diagnosis and monitoring are still on and that the diagnosis is still running.
- `system-processes` returns `not_enabled` when process monitoring is off.

## 7. Internal API

| Method and path | Caller | Purpose |
|---|---|---|
| `POST /internal/v1/diagnoses/{id}/mcp-token` | Worker | Token for the MCP server; only while the diagnosis is running |
| `POST /internal/v1/token-exchange` | MCP server | Exchange an MCP token for an `/ai/v1` token with the same or narrower rights |
| `GET /internal/v1/jwks.json` | MCP server | Public keys for verifying tokens |

Delegated token claims:

```json
{
  "iss": "https://api.internal",
  "aud": "ai-api",
  "sub": "user:0199…",
  "act": {"sub": "service:ai-diagnosis"},
  "org_id": "0199…",
  "computer_id": "0199…",
  "diagnosis_id": "0199…",
  "scope": "computers:read metrics:read alerts:read actions:read actions:propose",
  "exp": 1798275900
}
```

- Effective permission is the **intersection** of the token's scopes, the computer restriction and the user's *current* role. Removing a user's role takes effect at once.
- `act` marks the caller as AI. The server sets `requester_type = "ai"` from it, and the client cannot override this.
- Delegated tokens work only on `/ai/v1`. All other routes refuse them, so a new web route cannot be exposed to AI by accident.

## 8. Contract tests

- Compare OpenAPI against the previous release and block breaking changes within `v1`.
- Run schema-based fuzzing over all routes.
- Check that every route declares its authentication type and permission; missing metadata fails the build.
- Compare `/ai/v1` response schemas with an approved snapshot; any new field needs a privacy review.
- Replay recorded payloads from each supported agent version.
