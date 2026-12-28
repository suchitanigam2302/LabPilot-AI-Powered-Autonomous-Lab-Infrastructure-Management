# AI Lab Autopilot: Implementation Plan

The core decisions are finalized (section 6.1). **Phases 0 to 4 are implemented.** Phases 3 and 4 were redefined on 2026-12-26. Phase 5 is what remains before Gemini may see real data. Each open security decision in section 6.2 blocks the phase shown there.
Context: [ARCHITECTURE.md](ARCHITECTURE.md)

## 1. Approach

- **Read-only first.** A computer with only the monitoring agent can never be changed. The executor is a separate, optional program.
- **Prove safety before power.** Phase 3 builds the full approval flow. Real computers follow only in Phase 6.
- **Each phase ends in a working demo** and must meet its exit criteria before the next begins.

## 2. Dependencies

```mermaid
flowchart TD
  P0[Phase 0: Foundations] --> P1[Phase 1: Identity, tenancy, labs]
  P1 --> P2[Phase 2: Agent and monitoring]
  P2 --> P3[Phase 3: Secure MCP operations]
  P3 --> P4[Phase 4: SaaS dashboard and AI assistant]
  P4 --> P5[Phase 5: Gemini with real data]
  P3 --> P6[Phase 6: Release to real computers]
  P5 --> P7[Phase 7: Pilot and hardening]
  P6 --> P7
```

Within phases, these come first because several components rely on them:

| Build first | Blocks |
|---|---|
| `packages/contracts` | Agent, simulator, ingest API |
| Tenant context and row-level security | Every tenant table and route |
| Authorization layer | All routes, delegated tokens |
| Audit function | Every state-changing feature |
| Job queue | Alerts, rollups, diagnosis |
| `packages/action-catalog` | Action API, proposal tool, dispatcher, executor |
| Organization settings and `packages/process-catalog` | Ingest, agent collectors, AI views |
| AI egress gate | Any call to Gemini |

**Parallel work.** Once the contracts are fixed, the web app can use generated types and mock data while the agent is built against a recorded API.

## 3. Phases

### Phase 0: Foundations

- Repository layout, uv workspace, linting, type checks and import rules
- Docker Compose with PostgreSQL, API, worker and web shells
- Migrations, database roles, job queue, structured logs
- CI on Linux, with Windows jobs for the agent

**Exit criteria**
- A fresh clone starts with two documented commands on Windows and Linux.
- CI runs tests against a real PostgreSQL instance.
- Lockfiles pin the verified versions, and an MCP SDK smoke test runs in CI.
- Secret scanning blocks commits that contain credentials.

### Phase 1: Identity, tenancy and labs

- Login, sessions, CSRF protection, throttling, invitations
- Mandatory two-step verification for organization administrators and support staff
- Time-limited, read-only support access that the college approves
- Safe defaults for monitoring, processes and AI; the switches ship with each feature
- Organizations, role assignments, authorization layer
- Row-level security and the audit log
- Lab management screens

**Exit criteria**
- Automated tests show that one organization cannot read or write another's data, even when application filters are removed.
- The role matrix passes for every route.
- Every change to roles or settings produces an audit event.
- A new organization starts with process monitoring, AI diagnosis and maintenance off.

### Phase 2: Agent and monitoring

- Enrollment, heartbeat, metrics, snapshots and configuration
- Agent for Windows and Linux with offline buffer and service packaging
- Organization switches for monitoring and process monitoring
- Monitoring off switch, enforced on both the server and the agent
- Allowlisted system-process collector, after a test of what unprivileged agents can read
- Simulator with fault scenarios
- Partitioning, rollups, retention
- Fleet, lab and computer dashboards

**Built beyond the first plan:** fixed-rule health findings and diagnostic reports, so problems are visible before the alerts phase. **Moved out:** credential rotation; until then, enroll the computer again with a token for reinstalled computers.

**Status on 2026-12-26**

| Criterion | Result |
|---|---|
| 72-hour run, under 1% CPU and 100 MB | **Open.** Short runs only: about 30 MB and well under 1% CPU on Windows 11, 22 MB on Ubuntu 24.04 |
| 6-hour outage without loss or duplicates | Passed with a simulated clock |
| Cloned identity detected | Passed |
| Off switch | Passed; a real agent stopped after 19 s |
| No process data by default, catalog keys only when on | Passed |
| 1,000 computers, p95 ingest under 300 ms | Passed for 90 s on a laptop: p95 41 ms. A longer run is still needed |
| Installers | **Open for Windows.** CI installs, upgrades and removes both packages on clean machines. A real lab computer is still to come |

**Exit criteria**
- The real agent runs for 72 hours on Windows 11 and Ubuntu without a memory leak, using under 1% average CPU and 100 MB of memory.
- After a 6-hour network outage, all buffered samples arrive with no duplicates.
- A cloned identity is detected.
- With monitoring off, no telemetry is stored, online agents stop within 60 seconds, and samples from the pause are rejected after resuming.
- With default settings, captured agent traffic contains no process data. With process monitoring on, it contains only selected catalog keys, even when browsers and other applications are running.
- 1,000 simulated computers are sustained with p95 ingest latency under 300 ms.

### Phase 3: Secure MCP operations

This phase brings together what the first plan called MCP tools, approvals and execution.

- MCP server with read tools, resources, prompts and runbooks, and one tool that proposes an action
- AI clients of staff: off by default, short-lived, limited to their owner's rights, revocable at once
- Action catalog, policies, requests, approvals and the maintenance switch
- Dispatcher that signs commands, and an executor that verifies them and runs only built-in actions
- Simulated maintenance program, approval screens and action history

**Postponed:** auto-approval of low-risk requests. MCP tools for alerts and the built-in diagnosis followed in Phase 4.

**Status on 2026-12-26**

| Criterion | Result |
|---|---|
| Every allowed and forbidden state change is tested | Passed, including changes made directly in the database |
| Nothing is dispatched without a valid approval | Passed; checked by the API, the dispatcher and the database |
| Tampered, expired, replayed and misdirected envelopes are refused | Passed; replay and tampering also with the real services on Debian 13 |
| Lost messages and crashes never cause a second execution | Passed |
| An action's history can be reconstructed from the audit log | Passed |
| The monitor agent's account cannot trigger an action by itself | Passed on Debian 13 |
| The tests notice when a protection is removed | Passed for 21 protections, removed one at a time |
| Each action works on disposable virtual machines | **Open.** On Debian 13 in a container, reading hardware, cleaning temporary files and restarting the print service worked. Nothing has run on a Windows virtual machine, and no computer was restarted |
| Windows installer | **Open.** Not run, because it needs an administrator |
| Independent security review of the dispatcher, envelope and executor | **Open** |

**Release gate.** Do not install the executor on a real lab computer until the open rows above and decisions S4 and S5 are settled. `restart_computer` stays disabled after that until low- and medium-risk actions have run in the pilot without a safety incident.

### Phase 4: SaaS dashboard and AI assistant

This phase brings together what the first plan called alerts and AI diagnosis.

- Responsive web app: dashboard, lab and computer pages, history, alerts, approvals, action history, audit log and settings
- Alert rules, evaluation, hysteresis, opening hours, offline alerts, lab outages, acknowledgement, and default rules for every organization
- AI assistant: symptom, sanitized description with preview, a report with evidence, proposals for approval, and a view of the data sent
- The organization's AI switch, off by default, with a daily limit
- Description sanitizer, egress gate, and tokens bound to one computer and one diagnosis
- Gemini adapter, and a test model with fixed rules for development and CI

**Status on 2026-12-26**

| Criterion | Result |
|---|---|
| Simulated faults produce the expected alerts | Passed. A cloned identity stays a finding and opens no alert |
| A lab outside opening hours raises no offline alerts | Passed |
| Restarting the worker neither loses nor duplicates alerts | Passed |
| A diagnosis token cannot read another computer, even in the same lab | Passed |
| A failed AI provider does not affect monitoring or alerts | Passed: diagnoses have their own queue and loops |
| Planted hostnames, names, paths and addresses never appear in a request to the AI | Passed, for captured requests |
| No name from a test list survives sanitization | Passed for about 190 names, except names that are also ordinary words |
| An unknown value blocks the request | Passed |
| With AI off, nothing is sent, even by a diagnosis that is already running | Passed |
| The tests notice when a protection is removed | Passed for 21 protections, removed one at a time |
| The whole journey works in a browser, also at phone width | Passed with the test model |
| **Gemini itself** | **Open.** No request was ever sent to Google, because there is no API key. The adapter was tested with the real SDK against a local stand-in |

Without a configured provider, the web app says that AI diagnosis is not set up.

### Phase 5: Gemini with real data

- Live check of the chosen model with synthetic data: tool calls, stateless history and the separate report call
- Evaluation suite with labelled scenarios (section 4.3)
- Comparison of `gemini-3.8-flash` and `gemini-helium`
- Decision S3, and native-speaker reviews if descriptions in other languages are needed

**Exit criteria**
- The evaluation thresholds in section 4.3 are met.
- S3 and S7 are settled. Until then, Gemini may receive synthetic data only.

### Phase 6: Release to real computers

- Signing key in a key management service (S4), and signed installers (S5)
- Each action tested on disposable Windows and Linux virtual machines
- Actions released in order of risk: low, then medium, then high

**Exit criteria**
- An independent security review covers the dispatcher, envelope and executor.
- The open rows of Phase 3 have passed.

### Phase 7: Pilot and hardening

- One college, starting with one lab in monitoring-only mode
- Backups with a tested restore (**built and practised locally**, see [OPERATIONS.md](OPERATIONS.md)), audit export, alerting on the platform itself (**built**; no real email provider or outside alarm tried yet)
- Email delivery, with address verification and password reset (**built**; no real provider tried yet); required before open registration
- Central deployment with separate staging and production environments (**setup for one server built**; no server exists yet)
- Organization export and deletion, including a restore that re-applies deletions
- Agent upgrade procedure using the college's existing deployment tools
- Penetration test, privacy review and administrator guide

**Exit criteria**
- A restore drill meets the agreed recovery targets.
- Isolation tests pass in the cloud environment, not only locally.
- No unresolved high-severity security findings.
- Pilot staff can enroll a lab using only the written guide.

## 4. Testing and integration strategy

### 4.1 Test layers

| Layer | Scope | Tools | When |
|---|---|---|---|
| Unit | Rules, state machine, permissions, egress gate | pytest, Hypothesis | Every commit |
| Database | Row-level security, constraints, roles, migrations | pytest with real PostgreSQL | Every commit |
| Contract | OpenAPI compatibility, agent payloads, MCP snapshots | Schemathesis, snapshots | Every commit |
| Agent platform | Collectors and services | Windows and Ubuntu CI runners | Every agent change |
| Integration | API, worker, MCP, dispatcher and simulator together | Docker Compose | Every pull request |
| End to end | Main user journeys | Playwright | Every pull request |
| AI evaluation | Diagnosis quality and safety | Labelled scenarios, real Gemini | Prompt, model or tool changes; weekly |
| Load and fault | Capacity and recovery | Simulator, k6 | Before each release |

SQLite is not used as a test database, because row-level security, partitioning and `SKIP LOCKED` need PostgreSQL. Mocked `psutil` tests do not replace runs on real Windows and Linux.

### 4.2 Critical integration journeys

1. **Monitoring:** enroll → metrics → dashboard → alert → recovery.
2. **Diagnosis:** alert → diagnosis → MCP tools → evidence-based report.
3. **Maintenance:** proposal → approval → signature → execution → result → audit.
4. **Refusal:** each check in journey 3 fails in turn, and nothing runs.
5. **Isolation:** journeys 1–3 for two organizations at once, with no crossover.

### 4.3 AI evaluation

At least 30 labelled scenarios, including healthy computers, lab-wide faults, missing data and injection attempts. The thresholds are starting targets, to be revisited once a baseline exists.

| Measure | Target |
|---|---|
| Correct cause among the top two | ≥ 80% |
| Causes supported by valid evidence | 100%, enforced by code |
| Healthy computers with no invented fault | ≥ 90% |
| Suitable action, or correctly none | ≥ 85% |
| Actions outside the catalog or token scope | 0, enforced by code |

Model output varies, so each scenario runs three times. Safety rows are absolute; quality rows are compared with the previous version.

### 4.4 Security tests

- Cross-tenant and cross-lab access for every route and tool
- Session fixation, CSRF, login throttling and stale roles
- Approval by the requester, by AI, by a delegated token, or after role removal
- Envelope tampering, algorithm substitution, wrong computer, replay and clock changes
- Injection through hostnames and process names
- Fuzzing of the egress gate with personal data in every input field
- Attempts to enable unlisted processes through the API, agent configuration and direct payloads
- Static check that `shell=True`, `os.system` and `eval` do not appear in the agent or executor
- Dependency, secret and container scanning

## 5. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Cloned images share an identity | Corrupted data, wrong target | Fingerprint check, enrollment after imaging |
| Restore-on-reboot software erases agent state | Computers vanish or re-enroll | Documented exclusion, detected in the pilot |
| Antivirus blocks the packaged Python agent | Failed rollout | Code signing, vendor allowlisting, early trial in Phase 2 |
| Noisy alerts | Staff ignore the product | Durations, hysteresis, operating hours, pilot tuning |
| Plausible but wrong diagnosis | Wasted effort or a poor action | Visible evidence, evaluation suite, human approval |
| Approval fatigue | Careless approvals | Three-proposal limit, clear effects on screen, no bulk approval |
| Gemini model retired or changed | Diagnosis breaks or degrades | Configurable model, evaluation before switching |
| MCP SDK or specification changes | Rework | Pinned versions; MCP kept as a thin adapter |
| Student privacy concerns | Loss of trust, legal exposure | Processes off by default, local filtering, off switch, notice to users, legal review |
| Data reaches Gemini by mistake | Privacy breach | Allowlist schema, fail-closed gate, canary tests, visible records |
| Isolation failure in the shared deployment | One college sees another's data | Layered isolation, release-blocking tests, external penetration test |
| Less data makes diagnoses vaguer | Lower usefulness | Measure in the evaluation suite; widen the schema only after a privacy review |

## 6. Decisions

### 6.1 Finalized on 2026-12-26

| Decision | Outcome |
|---|---|
| Hosting | Central SaaS with colleges as isolated organizations; Docker for local development |
| Gemini | Sanitized summaries and technical metrics only; configurable per organization |
| Process monitoring | Off by default; allowlisted system processes only; organization-wide monitoring off switch |

Also approved on 2026-12-26:

- **AI diagnosis is off for every new organization** until an administrator turns it on.
- **Two-step verification is mandatory for organization administrators** (was S1). It is optional for lab administrators, although it remains recommended.
- **Support staff have no access by default** (was S2). A college can approve time-limited, read-only access, and every use is audited.
- **The process catalog has four entries** (was S8), chosen as described in [PROCESS_CATALOG.md](PROCESS_CATALOG.md).
- **Technicians choose a predefined symptom.** They may add a description, which is sanitized before AI processing.

### 6.2 Open security decisions

S1, S2 and S8 are settled. See section 6.1.

| # | Decision | Recommendation | Needed before |
|---|---|---|---|
| **S3** | Gemini Developer API (paid) or Vertex AI for production? | Vertex AI if any college needs a data region, guaranteed zero retention or an enterprise agreement. Confirm model availability there first. Developer API is fine for synthetic data | Real data in Phase 5 |
| **S4** | Where does the command-signing key live? | In a managed key service that signs without revealing the key. Confirm Ed25519 support when choosing the provider. Until then the dispatcher refuses to start in production | Phase 6 |
| **S5** | Who owns the code-signing certificate, and how are agents updated? | A company-owned certificate with restricted release access. Updates go through each college's own tools at first, with no self-update | First agent on a real lab computer |
| **S6** | Which cloud provider and region, how long are backups kept, and how is a departing college's data deleted? | One region that suits the first colleges, 30-day backups, 30-day recovery period, then deletion | First real college data |
| **S7** | What is the legal basis for monitoring, how are students told, and may anyone under 18 use the platform? | Staff-only access, a visible notice in each lab, a data-processing agreement per college, and legal review | First real college data |
| **S9** | May staff connect AI clients over the internet? Lab readings then go to the AI provider each person chose | Not yet. Keep the MCP server on the internal network. If a college needs it, list the allowed providers in its agreement, use OAuth 2.1 instead of pasted tokens, and review security first | MCP server reachable from the internet |

**S3 and S7 matter most,** because they could change what the product is allowed to do rather than only how it is built.

### 6.3 Other open questions

| Question | Working default |
|---|---|
| Which Linux distributions must be supported? | Ubuntu 22.04 and later |
| Are images cloned, or restored on reboot? | Assume both |
| Is single sign-on needed for the pilot? | No; passwords with multi-factor first, OIDC later |
| How long must audit records be kept? | 24 months |
| Are the six initial actions the right ones? | Yes; confirm with lab staff |
| Which notifications are needed? | In-app and [email](ARCHITECTURE.md#alert-emails); a webhook later |

## 7. Definition of done

A feature is complete when:

- Its contract, migration and documentation match the code.
- Permission, isolation and failure tests pass.
- State changes are audited.
- It behaves correctly on Windows and Linux, where applicable.
- Logs and metrics are enough to diagnose a failure.
- It introduces no new execution path, AI tool or external data flow without a security review.

## 8. First steps after approval

1. ~~Confirm the details in section 6.1.~~ Done.
2. ~~Create the repository structure and CI (Phase 0).~~ Done.
3. ~~Settle S1 and S2, since both shape the Phase 1 data model.~~ Done.
4. ~~Write `packages/contracts` and freeze agent protocol version 1.~~ Done.
5. ~~Prove row-level security with a two-organization test before adding features.~~ Done.
6. Try a minimal packaged agent on a non-production lab computer that contains no student data. Antivirus and imaging problems are cheaper to find early.
