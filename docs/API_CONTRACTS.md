# AI Lab Autopilot: API Contracts

FastAPI generates the OpenAPI document, which becomes the executable contract. The web client's TypeScript types are generated from it, and CI fails if they are out of date.
Context: [ARCHITECTURE.md](ARCHITECTURE.md)

## 1. API surfaces

| Prefix | Caller | Authentication | Public |
|---|---|---|---|
| `/api/v1` | Web app | Session cookie | Yes |
| `/agent/v1` | Monitor agents | Device credential | Yes |
| `/ai/v1` | MCP server, for one AI client | Exchanged token | No, blocked at the proxy |
| `/internal/v1` | MCP server and worker | One service secret each | No, blocked at the proxy |

A credential for one surface is never accepted on another.

## 2. Conventions

- JSON with `snake_case` fields. Timestamps are ISO 8601 in UTC. IDs are UUIDs.
- Unknown request fields are rejected with `422` on `/api`, `/ai` and `/internal`. The agent API ignores them, for compatibility with newer agents.
- **Pagination** uses cursors: `?limit=50&cursor=...` returns `{"items": [], "next_cursor": null}`. The maximum limit is 200.
- **CSRF:** cookie-authenticated writes need an `X-CSRF-Token` header and a matching `Origin`.
- **Repeats:** an identical open action request returns `409 duplicate_request`, so a double click cannot ask twice.
- **Tracing:** every response has an `X-Request-ID`.
- **Versioning:** additive changes stay in `v1`; breaking changes need a new prefix.

### Errors

Errors use `application/problem+json` (RFC 9457):

```json
{
  "type": "about:blank",
  "title": "Forbidden",
  "status": 403,
  "code": "distinct_approver_required",
  "detail": "Another administrator must approve this request.",
  "request_id": "0199a1b2-0000-7000-8000-000000000000"
}
```

| Status | Example codes |
|---|---|
| 401 | `not_authenticated`, `session_expired`, `credential_revoked`, `mfa_required`, `invalid_credentials` |
| 403 | `permission_denied`, `distinct_approver_required`, `reauthentication_required`, `mfa_setup_required`, `csrf_failed`, `origin_not_allowed`, `organization_suspended`, `maintenance_disabled`, `monitoring_disabled`, `ai_disabled` |
| 404 | `not_found`; also used for resources outside the caller's scope |
| 409 | `invalid_state`, `duplicate_request`, `request_changed`, `identity_conflict`, `executor_not_installed`, `action_not_supported`, `limit_reached`, `proposal_limit_reached`, `diagnosis_running`, `description_changed` |
| 411, 413 | `length_required`, `request_too_large`: bodies need a `Content-Length` of at most 256 KB |
| 422 | `validation_failed`, with a list of fields; `invalid_params` for an action |
| 426 | `agent_upgrade_required` |
| 429 | `rate_limited`, `diagnosis_quota_exceeded`; includes `Retry-After` |
| 503 | `temporarily_unavailable`, `ai_not_configured`, `busy` (too many requests at once), `server_upgrade_required` (the agent is newer than the server) |

## 3. Web API: identity and administration

Paths below `/orgs/{org_id}` are written as `…`. The organization is always explicit in the URL, so two browser tabs can safely show different organizations.

| Method and path | Minimum role | Purpose |
|---|---|---|
| `POST /api/v1/auth/login` | – | Start a session; throttled by account, IP and browser ([limits](ARCHITECTURE.md#82-roles)) |
| `POST /api/v1/auth/logout` | signed in | Revoke the session |
| `POST /api/v1/auth/reauthenticate` | signed in | Confirm the password before a sensitive change |
| `POST /api/v1/auth/register` | – | Create an account; closed unless `OPEN_REGISTRATION` is on |
| `POST /api/v1/auth/password/forgot` | – | Send a link by email. Always `202`, whether or not the account exists; `email_unavailable` if no email is set up |
| `POST /api/v1/auth/password/reset` | link from the email | Choose a new password. Ends every session; two-step verification stays on |
| `POST /api/v1/auth/email/verify` | link from the email | Confirm the address |
| `POST /api/v1/me/email/verification` | signed in | Send the confirmation link again |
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
| `POST …/invitations` | org_admin | Invite a person with a role and scope; the link is shown once, and also emailed if email is set up (`emailed`) |
| `GET …/invitations`, `DELETE …/invitations/{id}` | org_admin | List or withdraw open invitations |
| `GET …/support-access` | org_admin | List support requests |
| `POST …/support-access/{id}/approve`, `/deny`, `/revoke` | org_admin | Decide on or end support access |
| `PUT, DELETE …/members/{user_id}/roles` | org_admin | Change or remove access |
| `GET, PUT …/maintenance` | org_admin | See or change the maintenance switch, the two-person rule and allowed actions; requires a reason |
| `PUT …/action-policies/{action_key}` | org_admin | Allow or forbid one action; requires a reason |
| `PUT …/mcp-access` | org_admin | Allow or forbid AI clients; requires a reason |
| `GET, POST …/mcp-sessions` | technician | List AI clients (an org_admin sees everyone's), or connect one; the token is shown once |
| `DELETE …/mcp-sessions/{id}` | technician | Disconnect your own AI client; an org_admin can disconnect any |
| `PUT …/monitoring` | org_admin | Turn all monitoring on or off; requires a reason |
| `GET, PUT …/process-monitoring` | org_admin | See the catalog with explanations; turn on or off and select keys; requires a reason |
| `GET …/ai-settings` | viewer | Whether AI diagnosis is on, its limit and use, and which provider answers |
| `PUT …/ai-settings` | org_admin | Turn AI diagnosis on or off and set the daily limit; requires a reason |
| `GET …/audit-events` | org_admin | Newest first; filter by `event_type`, `category` (the part before the dot) and `actor_id` |

Turning monitoring off:

```json
{ "enabled": false, "reason": "Examination week" }
```

`PUT …/process-monitoring`:

```json
{ "enabled": true, "process_keys": ["antimalware_engine", "os_update"], "reason": "Investigating slow mornings" }
```

A key outside the catalog returns `422`. There is no field for a custom process name. Turning on process monitoring, AI diagnosis, AI clients, maintenance or an action, and turning off the two-person rule, requires a recent password confirmation. Turning any of these features **off** never does, so stopping is always quick.

**Registration.** `OPEN_REGISTRATION` controls whether anyone can create an account and an organization. It is on in local development and **off by default everywhere else**, because it has not been reviewed for public use. Where it is on, creating an organization also needs a confirmed address, unless `REQUIRE_VERIFIED_EMAIL` is off. With it off, people join by invitation, and an operator command creates an organization and invites its first administrator.

Raising the daily AI limit also needs a recent password confirmation. Lowering it does not.

## 4. Web API: operations

### Labs and computers

| Method and path | Minimum role | Purpose |
|---|---|---|
| `GET …/overview` | viewer | Number of computers in each health state |
| `GET …/dashboard` | viewer | Health, current averages, labs, computers that need attention, alerts, outages, and requests that wait for the caller |
| `GET …/dashboard/metrics` | viewer | Average use over time, for every visible lab or one `lab_id` |
| `GET …/labs` | viewer | Labs visible to the caller |
| `POST …/labs` | org_admin | Create a lab. `operating_hours`: null means not known, so offline alerts stay off; `{}` means always open |
| `GET, PATCH …/labs/{lab_id}` | viewer, lab_admin | Read or update, including operating hours. A null field stays unchanged, so known hours cannot be forgotten |
| `DELETE …/labs/{lab_id}` | org_admin | Archive; fails while the lab has active computers |
| `POST …/labs/{lab_id}/enrollment-tokens` | lab_admin | Returns the token once. `reinstall: true` also accepts computers that are already in this lab, and needs a recent password |
| `GET …/labs/{lab_id}/enrollment-tokens` | lab_admin | List without token values |
| `DELETE …/enrollment-tokens/{id}` | lab_admin | Revoke |
| `GET …/computers` | viewer | Filter by `lab_id`, `health`, `q` |
| `GET …/computers/{id}` | viewer | Details, latest metrics and snapshots |
| `PATCH …/computers/{id}` | lab_admin | Rename, or move (needs lab_admin in both labs) |
| `POST …/computers/{id}/retire` | lab_admin | Stop monitoring and revoke credentials |
| `GET …/computers/{id}/metrics` | viewer | Time series |
| `GET …/computers/{id}/diagnostic-report` | viewer | Findings, next steps and statistics from fixed rules, without AI |

**Metrics query:** `?period=24h`, `7d`, `30d` or `90d`, with steps of 5 minutes, 30 minutes, 3 hours and 8 hours. The last two use hourly summaries.

```json
{
  "start": "2026-12-25T09:00:00Z",
  "end": "2026-12-26T09:00:00Z",
  "step_seconds": 300,
  "points": [{"at": "2026-12-26T08:55:00Z", "cpu": 41.2, "memory": 62.0, "disk": 81.5}]
}
```

Gaps are omitted rather than filled, so charts show missing data honestly.

### Alerts

| Method and path | Minimum role | Purpose |
|---|---|---|
| `GET …/alerts` | viewer | Filter by status, severity, lab and computer |
| `GET …/alerts/{id}` | viewer | Includes the rule as it was when triggered |
| `POST …/alerts/{id}/acknowledge` | technician | Take ownership |
| `GET, PUT …/alert-email` | viewer | The caller's own [alert emails](ARCHITECTURE.md#alert-emails): kinds, labs, quiet hours and time zone. Not for support staff. A lab that the caller cannot see gives `404` |
| `GET …/alert-rules` | viewer | List |
| `POST, PATCH, DELETE …/alert-rules[/{id}]` | lab_admin for a lab rule, org_admin for an organization-wide rule | Manage |

Alerts resolve when the condition clears. People can acknowledge but not close them, so an alert's status always reflects the machine.

Changing anything but a rule's name ends its active alerts, and the next check opens them again if they still apply. The measure, service and lab of a rule never change. Deleting a rule keeps its old alerts.

The dashboard counts only labs that the caller can see. Its averages use computers with a reading from the last 10 minutes, and `reporting` says how many those are.

### Diagnoses

| Method and path | Minimum role | Purpose |
|---|---|---|
| `POST …/diagnoses` | technician | Returns `202` |
| `POST …/diagnoses/description-preview` | technician | Returns the sanitized text for confirmation; stores and logs nothing |
| `GET …/diagnoses` | viewer | List by computer or alert |
| `GET …/diagnoses/{id}` | viewer | Status, report, tool steps and proposed actions |
| `GET …/diagnoses/{id}/sent-data` | org_admin | Exactly what was sent to Gemini |

```json
{ "computer_id": "0199…", "alert_id": "0199…", "symptom": "slow", "description": "slow after login since the last update" }
```

`symptom` is one of `slow`, `freezing`, `unexpected_restarts`, `overheating`, `disk_space`, `network`, `printing`, `clock` or `other`. `description` is optional and must already be [sanitized](ARCHITECTURE.md#75-data-sent-to-google): the server sanitizes it again and returns `409 description_changed` if the result differs. Requests return `403 ai_disabled` or `403 monitoring_disabled` when that setting is off, `409 diagnosis_running` while the computer already has one, and `503 ai_not_configured` when the platform has no AI provider.

Completed response, shortened:

```json
{
  "id": "0199…",
  "status": "completed",
  "provider": "gemini",
  "model": "gemini-3.8-flash",
  "report": {
    "summary": "The system drive is nearly full.",
    "probable_causes": [
      {"cause": "Old temporary files fill the drive", "confidence": "medium", "evidence_ids": ["E2"]}
    ],
    "evidence": [{"id": "E2", "finding": "The system drive is 96% full"}],
    "recommendations": ["Move large course files to shared storage"],
    "limitations": ["The size of single folders is not collected"]
  },
  "steps": [{"seq": 2, "evidence_id": "E2", "tool_name": "get_computer", "outcome": "ok"}],
  "proposals": [{"action_key": "clear_temp_files", "status": "pending_approval"}]
}
```

A failed diagnosis has a `failure_code` and no report:

| Cause | Codes |
|---|---|
| Something was turned off | `ai_disabled`, `monitoring_disabled`, `computer_retired` |
| The person lost access | `invalid_token`, `permission_denied`, `mfa_setup_required` |
| The platform | `ai_not_configured`, `mcp_unavailable`, `interrupted`, `waited_too_long`, `timed_out`, `internal_error` |
| The provider | `provider_unavailable`, `provider_refused`, `provider_unexpected_reply` |
| A check stopped it | `egress_blocked`, `invalid_report` |

### Actions

| Method and path | Minimum role | Purpose |
|---|---|---|
| `GET …/computers/{id}/available-actions` | viewer | Actions with parameter schemas and risk, or `blocked_by` with the reason that there are none |
| `POST …/computers/{id}/action-requests` | technician | Create a request |
| `GET …/action-requests` | viewer | Filter by `status` and `computer_id` |
| `GET …/action-requests/{id}` | viewer | Includes decision, result, timeline and what the caller may do |
| `POST …/action-requests/{id}/approve` | by risk | **Browser session only** |
| `POST …/action-requests/{id}/reject` | by risk | **Browser session only**; requires a comment |
| `POST …/action-requests/{id}/cancel` | requester or lab_admin | Until the computer has received it; browser session only |

Create:

```json
{
  "action_key": "clear_temp_files",
  "params": {"min_age_days": 14},
  "reason": "Disk at 96%"
}
```

Approve:

```json
{ "request_hash": "sha256:4f1c…", "comment": "Confirmed with the lab instructor" }
```

The client sends back the hash of the request it displayed. If it does not match, the API returns `409 request_changed`, so an administrator can never approve something other than what they saw.

The response to creating or approving a request never says that the action has run. Clients poll `GET …/action-requests/{id}`.

Requests are refused with `403 maintenance_disabled` when the maintenance switch or the action's policy is off, and with `409 executor_not_installed` when the computer is monitoring-only.

## 5. Agent API

Every request except `enroll` needs two headers:

- `Authorization: Bearer <device credential>`. The organization and computer come from it, **never from the request body**.
- `X-Agent-Fingerprint`, the hashed [hardware identity](ARCHITECTURE.md#52-enrollment). A mismatch returns `409 identity_conflict`.

| Method and path | Success | Limits |
|---|---|---|
| `POST /agent/v1/enroll` | `201` | 300 failures per 15 minutes per IP, then one attempt every 2 seconds |
| `POST /agent/v1/heartbeat` | `200` | – |
| `POST /agent/v1/metrics` | `202` | 60 samples |
| `POST /agent/v1/snapshot` | `202` | – |
| `POST /agent/v1/commands/{command_id}/events` | `202` | – |

All requests are limited to 256 KB, and to 40 per minute per computer and API process. A college often shares one public IP address, so the per-IP limit counts only failed enrollments.

The models are in [`packages/contracts`](../packages/contracts/src/autopilot_contracts/__init__.py). Credential rotation is not implemented; enroll the computer again with a token for reinstalled computers.

### Enroll

```json
{
  "protocol_version": 1,
  "enrollment_token": "ale_…",
  "fingerprint_hash": "sha256:…",
  "hostname": "LAB1-PC07",
  "os_family": "windows",
  "os_version": "Windows 11 (build 26100)",
  "agent_version": "0.1.0"
}
```

```json
{ "computer_id": "0199…", "org_id": "0199…", "credential": "ald_…", "server_time": "2026-12-26T09:00:00Z" }
```

Enrolling a fingerprint that is already active in the organization returns `409 identity_conflict`, which prevents a stolen token from silently taking over a computer.

The exception is a token created with `reinstall: true`. If the computer is active in the token's lab, the reply contains its old `computer_id` and a new credential, and the old credential stops working. A computer of another lab, or one that reported in the last 5 minutes without shutting down, is still refused with `409`. A refused attempt does not use up the token.

### Heartbeat

```json
{ "protocol_version": 1, "agent_version": "0.1.0", "boot_time": "2026-12-26T03:10:00Z",
  "executor": { "version": "0.1.0", "actions": { "sync_time": 1, "clear_temp_files": 1 } } }
```

`executor` is null when the maintenance program is not installed. Such a computer is never given a command.

`shutting_down: true` marks the last heartbeat before a normal stop. The server then shows the computer as `switched_off`, ignores `executor` and offers no command. The next ordinary heartbeat ends this state.

```json
{
  "server_time": "2026-12-26T09:00:30Z",
  "monitoring_enabled": true,
  "config": {"heartbeat_seconds": 30, "snapshot_seconds": 300, "process_keys": []},
  "command": {"command_id": "0199…", "envelope": "eyJ…"}
}
```

`command` is usually null. It is offered again until the computer accepts it or it expires, and the computer ignores repeats.

The settings are small, so each reply carries all of them and there is no separate config route.

**Refusals.** Only `403 monitoring_disabled` makes the agent delete its stored readings. After any other refusal it stops measuring, keeps what it has for up to 24 hours, and asks again every 5 minutes. After a `5xx` or `429` it continues to measure and tries again later.

**Versions.** The server accepts the current `protocol_version` and the one before it. Older agents get `426 agent_upgrade_required`.

When `monitoring_enabled` is `false`, the agent stops collecting, deletes its buffer, and then sends only its versions every 5 minutes. The server does not record presence.

### Snapshot

```json
{
  "protocol_version": 1,
  "inventory": {"hostname": "LAB1-PC07", "os_version": "Windows 11 (build 26100)", "cpu_cores": 8, "memory_bytes": 17179869184},
  "system_processes": [
    {"process_key": "antimalware_engine", "state": "running", "cpu_percent": 3.4, "memory_bytes": 432013312}
  ]
}
```

Both parts are optional. The schema has no field for a process name, path, PID, user or command line. Entries with an unselected key are discarded, and so is usage that the catalog does not allow.

### Metrics

```json
{
  "protocol_version": 1,
  "samples": [
    {
      "ts": "2026-12-26T09:00:00Z",
      "cpu_percent": 37.5,
      "memory_percent": 62.1,
      "volumes": [{"name": "system", "total_bytes": 511000000000, "free_bytes": 21000000000}]
    }
  ]
}
```

```json
{ "accepted": 1, "duplicates": 0, "rejected": 0 }
```

- `ts` is a whole minute, and the sample describes the minute that starts then.
- Samples are checked one by one, so one bad sample cannot block the rest. The agent deletes all of them after a `202`.
- While monitoring is off, the reply is `403 monitoring_disabled`, and the agent deletes its buffer. After resuming, samples from the paused period are rejected.
- Samples more than 5 minutes in the future or older than 25 hours are rejected. Agents keep 24 hours.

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
- `code` comes from a fixed list, and each action has a fixed list of `metrics`. The server discards everything else. Raw command output is never sent, because it could contain personal data or prompt-injection text.
- Events for a command that belongs to another computer return `404`.

## 6. AI API

Only the MCP server calls these routes, with an exchanged token. The response models are in [`ai.py`](../packages/contracts/src/autopilot_contracts/ai.py) and hold IDs, numbers and fixed texts, never names or addresses.

| Method and path | Scope |
|---|---|
| `GET /ai/v1/labs`, `/labs/{id}` | `computers:read` |
| `GET /ai/v1/computers` | `computers:read` |
| `GET /ai/v1/computers/{id}/summary` | `computers:read` |
| `GET /ai/v1/computers/{id}/system-processes` | `computers:read` |
| `GET /ai/v1/computers/{id}/metric-summary` | `metrics:read` |
| `GET /ai/v1/computers/{id}/lab-comparison` | `metrics:read` |
| `GET /ai/v1/computers/{id}/diagnostic-report` | `metrics:read` |
| `GET /ai/v1/computers/{id}/alerts` | `metrics:read` |
| `GET /ai/v1/computers/{id}/available-actions` | `actions:read` |
| `GET /ai/v1/computers/{id}/action-history` | `actions:read` |
| `GET /ai/v1/action-requests/{id}` | `actions:read` |
| `POST /ai/v1/action-proposals` | `actions:propose` |

- Response models are separate from the web models, so adding a field to a web page can never expose it to AI.
- Every call checks that the session is active, that monitoring is on, and the person's current role. It also checks the matching switch: AI clients for staff, AI diagnosis for the assistant.
- Every authorized call is audited, including those that then fail.
- `system-processes` returns `available: false` when process monitoring is off.

## 7. Internal API

| Method and path | Purpose |
|---|---|
| `POST /internal/v1/token-exchange` | Exchange an AI client's token for an `/ai/v1` token with the same rights and at most 5 minutes |
| `GET /internal/v1/jwks.json` | Public key for verifying tokens |
| `POST /internal/v1/diagnoses/{id}/mcp-token` | For the worker only: the single 5-minute token of a running diagnosis |

Claims of an exchanged token:

```json
{
  "iss": "autopilot-api",
  "aud": "autopilot-ai-api",
  "sub": "0199…",
  "org_id": "0199…",
  "sid": "0199…",
  "scope": "actions:read computers:read metrics:read",
  "iat": 1798275600,
  "exp": 1798275900,
  "jti": "0199…"
}
```

- Effective permission is the **intersection** of the token's scopes and the person's *current* role. Removing a role takes effect at once.
- Requests made with such a token are always recorded as `requester_type = "ai"`. The client cannot override this.
- These tokens work only on `/ai/v1`. All other routes refuse them, so a new web route cannot be exposed to AI by accident.
- A diagnosis token works for one computer only. Every other computer looks nonexistent, and lists of labs are refused. It stops working when the diagnosis ends.

## 8. Contract tests

- Compare OpenAPI against the previous release and block breaking changes within `v1`.
- Run schema-based fuzzing over all routes.
- Check that every route declares its authentication type and permission; missing metadata fails the build.
- Compare `/ai/v1` response schemas with an approved snapshot; any new field needs a privacy review.
- Replay recorded payloads from each supported agent version.
