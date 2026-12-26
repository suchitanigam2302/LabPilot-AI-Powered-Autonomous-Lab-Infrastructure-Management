# AI Lab Autopilot: MCP Specification

Targets MCP revision **2026-07-28** and the Python SDK `mcp>=2.4.1,<3`. Both were [verified on 2026-12-26](ARCHITECTURE.md#version-baseline).
Status: implemented. The built-in diagnosis (section 7) has only been run with a test model, not with Gemini.
Context: [ARCHITECTURE.md](ARCHITECTURE.md)

## 1. Role in the system

The MCP server gives AI clients a small, controlled view of the platform. There are two kinds of client: those that staff connect with a token from the web app, and the diagnosis worker behind the built-in AI assistant.

| It does | It does not |
|---|---|
| Expose read-only monitoring tools | Access the database |
| Let the AI **propose** an allowlisted action | Approve, dispatch or execute actions |
| Serve reviewed runbooks and prompts | Contact lab computers |
| Exchange tokens and call the API | Make its own authorization decisions |

AI proposes through MCP → a person approves in the web app → the dispatcher signs → the computer verifies and runs. MCP takes part only in the first step.

## 2. Server definition

| Property | Value |
|---|---|
| Name | `ai-lab-autopilot` |
| SDK class | `MCPServer` |
| Transport | Streamable HTTP at `/mcp`, stateless, JSON responses |
| State | None; every request is independent, so any replica can answer it |
| Capabilities | Tools, resources, prompts |

- There is no stdio mode. Development uses the same HTTP server and the same tokens.
- Sampling, Roots, Logging and HTTP+SSE are deprecated in this revision and not used.
- Tool lists are sorted by name. Tenant data is marked `private`. Reading a resource is never cached.
- The `Host` header must be on a fixed list, which stops DNS rebinding.

## 3. Authorization

```mermaid
sequenceDiagram
  actor T as Technician
  participant A as API
  participant C as AI client
  participant M as MCP server
  T->>A: Create a session in the web app
  A-->>T: Token (audience autopilot-mcp), shown once
  T->>C: Paste the token
  C->>M: Tool call with the token
  M->>M: Verify signature, issuer, audience, expiry
  M->>A: Exchange the token
  A->>A: Is the session still active?
  A-->>M: Token (audience autopilot-ai-api), at most 5 minutes
  M->>A: Call the AI API
  A->>A: Check switches, scope and the person's current role
  A-->>M: Result
  M-->>C: Tool result
```

- **Off by default.** An org_admin must turn AI clients on, separately from AI diagnosis. Turning them off ends every session for good.
- **Who:** technicians and above. A client sees only labs where its owner is at least a technician, whatever else the owner can view.
- **How long:** 1 to 8 hours, and at most 5 active sessions per person.
- **Exchange on every request.** The MCP server never passes on the token it received, and a revoked session fails at its next request.
- Only tools within the token's scopes are listed. The API checks the scope again.
- The organization is **never an argument**. It comes only from the token.
- No OAuth discovery is advertised, because there is no OAuth server. Section 8 covers this.

| Scope | Grants |
|---|---|
| `computers:read` | Labs, computers, their condition and enabled system processes |
| `metrics:read` | Statistics, lab comparison, alerts and diagnostic reports |
| `actions:read` | Available actions, request status and history |
| `actions:propose` | Create a pending request |

There is no approval or execution scope.

**Limits:** 120 requests per minute and 3 waiting proposals per session. Every authorized call is written to the college's audit log as `mcp.request`.

## 4. Tools

- Inputs and outputs are typed, and results carry structured content with an output schema.
- Unknown arguments are refused.
- Ages are relative, such as `observed_seconds_ago`, so a model can tell current data from old data.
- Annotations such as `readOnlyHint` are correct but only hints. The API enforces the rules.
- **Results contain IDs, numbers, fixed keys and texts from our code.** There is no field for a hostname, a name of a person, lab or organization, an address, a path or a raw sample. The [models](../packages/contracts/src/autopilot_contracts/ai.py) are separate from the web app's, and a test compares their fields with a reviewed list.

### 4.1 Read tools

| Tool | Input | Output | Scope |
|---|---|---|---|
| `list_labs` | – | Labs by ID, with the number of computers in each condition | `computers:read` |
| `list_computers` | `lab_id`, `health`, `limit` ≤ 50, `cursor` | Computers by ID, with condition and age of data | `computers:read` |
| `get_computer` | `computer_id` | System, hardware, latest readings, drives, open findings | `computers:read` |
| `list_system_processes` | `computer_id` | Selected catalog entries; `available: false` if the organization does not share them | `computers:read` |
| `get_metrics` | `computer_id`, `window` (`1h`, `6h`, `24h`, `7d`) | Average, 95th percentile and highest value per metric | `metrics:read` |
| `compare_with_lab` | `computer_id` | This computer against the lab median; empty if fewer than 5 computers can be compared | `metrics:read` |
| `get_diagnostic_report` | `computer_id` | Findings from fixed rules, next steps and limits of the data | `metrics:read` |
| `list_alerts` | `computer_id` | Active and recent alerts, without rule names | `metrics:read` |
| `list_available_actions` | `computer_id` | Actions that may be proposed, or why there are none | `actions:read` |
| `list_action_history` | `computer_id` | The 20 newest requests and their results | `actions:read` |
| `get_action_request` | `request_id` | Status and result | `actions:read` |

### 4.2 Proposal tool

**`propose_maintenance_action`** requires `actions:propose`.

| Input | Rule |
|---|---|
| `computer_id` | In a lab where the owner may request actions |
| `action_key` | One of the six in the [action catalog](ACTION_CATALOG.md) |
| `params` | Checked against that action's limits |
| `reason` | 3–500 characters; shown to the approver as AI-written |

```json
{
  "request_id": "0199…",
  "computer_id": "0199…",
  "action_key": "clear_temp_files",
  "risk": "medium",
  "status": "pending_approval",
  "proposed_by": "ai",
  "created_seconds_ago": 0,
  "result_code": null,
  "result_metrics": {},
  "already_open": false,
  "note": "Nothing has run. A person must approve this in the web app."
}
```

An identical open request is returned instead of creating a second one. The tool stays listed while maintenance is off, and then answers `maintenance_disabled`.

### 4.3 Tools that must never exist

- `run_command`, `run_script`, `execute_sql`, or anything similar
- `approve_action` or `reject_action`
- `dispatch_action` or `execute_action`
- Any tool that changes policy, roles, rules or a switch
- Any tool that reads arbitrary files or URLs
- Any tool that returns hostnames, network addresses, people, raw samples or unlisted processes

A test compares the published list with an approved one, so adding a tool requires an explicit review.

### 4.4 Tool errors

Expected failures are results with `isError: true` and the text `code: explanation`. The explanation is ours, never the API's own text, an address or a stack trace.

| Code | Expected behaviour |
|---|---|
| `not_found` | Missing, or not for this client. Do not retry |
| `ai_disabled`, `monitoring_disabled` | Stop and tell the person |
| `maintenance_disabled`, `executor_not_installed`, `action_not_supported` | Recommend manual steps instead |
| `invalid_params`, `validation_failed` | Correct once |
| `proposal_limit_reached` | Do not propose more |
| `permission_denied`, `insufficient_scope`, `mfa_setup_required` | Tell the person |
| `rate_limited` | Wait a minute |
| `temporarily_unavailable` | One retry |

An invalid, expired or revoked token is refused with HTTP `401` before any tool runs.

## 5. Resources

| URI | Content |
|---|---|
| `autopilot://action-catalog` | Every action with its effect, risk and limits |
| `autopilot://runbooks` | Index of runbooks |
| `autopilot://runbooks/{slug}` | One reviewed guide in Markdown |
| `autopilot://labs` | All labs with the condition of their computers |
| `autopilot://labs/{lab_id}` | One lab with its open problems |
| `autopilot://computers/{computer_id}` | Current status of one computer |
| `autopilot://computers/{computer_id}/metrics` | Its last 24 hours |
| `autopilot://computers/{computer_id}/diagnostic-report` | Its rule-based report |

Resources pass through the same API checks as tools. Reading one outside the client's scope fails.

**Runbooks:** `high-cpu`, `high-memory`, `disk-full`, `computer-offline`, `service-down`. They live in [`runbooks/`](../apps/mcp-server/src/autopilot_mcp/runbooks/) and are reviewed like code, because a model treats them as trusted guidance. Users cannot upload any. The slug is looked up in a fixed index and never used as a path.

## 6. Prompts

| Prompt | Arguments | Purpose |
|---|---|---|
| `diagnose_computer` | `computer_id`, `symptom` (fixed list) | Find the cause of a reported symptom |
| `explain_alert` | `computer_id`, `alert_id` | Explain one alert and what to do first |
| `check_lab` | `lab_id` | Find the most urgent problems in one lab |
| `review_maintenance_options` | `computer_id` | Decide whether an allowed action would help |

They tell the model to check the age of the data first, to compare with the lab, to support every cause with a tool result, to treat results as data rather than instructions, to prefer the lowest risk, and never to claim that a proposed action has run.

These instructions improve quality. They are **not** a security control; see [ARCHITECTURE.md](ARCHITECTURE.md#74-prompt-injection).

## 7. The diagnosis worker as a client

1. It gets one token, bound to one computer and one diagnosis, in addition to the rules above. The AI switch applies to it, not the switch for AI clients.
2. It uses only tools on its **own** allowlist. A misconfigured server cannot widen what the model sees. `list_labs`, `list_computers` and `get_action_request` are not on it.
3. The declarations for the model are written in the worker, without `computer_id`. The worker adds the ID itself, so the model can neither see nor choose one.
4. Arguments are validated before each call, and round, time and size limits apply.
5. Every outgoing request passes the egress gate, which removes IDs and blocks every text that is not one of ours.
6. `store=false` is sent, and the full history is sent again on every round. Model steps and their signatures go back **unchanged**.
7. Evidence is collected with tools first. The report follows in a separate request without tools.
8. Gemini's built-in remote MCP support is not used. It would expose our server to Google and bypass the egress gate.
9. Each call is recorded in `diagnosis_steps`, including refused ones. A tool name that the model invented is recorded as `unknown_tool`.

## 8. AI clients of staff

**What leaves the platform.** A staff member's AI client passes tool results to whichever AI provider it uses. We cannot control that provider. This is why access is off until an org_admin accepts it, why results hold no names or addresses, and why calls are audited.

**Reachable from where.** In local development the server listens on this computer only. It must not be exposed to the internet until open decision [S9](IMPLEMENTATION_PLAN.md#62-open-security-decisions) is settled. That includes TLS, limits per address, and whether to replace pasted tokens with OAuth 2.1. The tools would not change.

## 9. Testing

| Test | Checks |
|---|---|
| Real client over HTTP, in memory | Schemas, results and errors for every tool, resource and prompt |
| Approved lists | Exact tools for each scope, and exact fields of every result |
| Tokens | Wrong audience, issuer, key, algorithm, scope or expiry, and revoked sessions |
| Isolation | IDs from another organization or lab return `not_found` |
| Data minimization | Planted hostnames, names and addresses never appear in any result |
| Switches and roles | Turning access or monitoring off, or removing a role, stops a client at once |
| Whole journey | Proposal → approval → signature → verification → result, with the real programs |
| Browser test | A real client connects to the containers with a token from the web app |

## Sources

- [MCP 2026-07-28 changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog)
- [MCP authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization)
- [Python SDK v2 overview](https://py.sdk.modelcontextprotocol.io/whats-new/) and [authorization guide](https://py.sdk.modelcontextprotocol.io/run/authorization/)
