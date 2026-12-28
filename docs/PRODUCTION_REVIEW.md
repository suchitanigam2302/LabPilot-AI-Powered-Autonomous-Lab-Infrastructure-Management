# LabPilot: Production Review

Reviewed on 2026-12-26 at commit `7764408`. The text describes that commit.

**Update, 2026-12-27:** C1 to C9, A1, SEC1, SEC4, M1 and R3 are fixed, each with tests. What remains of them:

- **C1:** not yet tried on a real lab computer.
- **C2:** old agents are accepted but not listed anywhere (M3).
- **C4:** the message at shutdown is not yet tried with a real shutdown of Windows. Sleep and power cuts send none. Holidays still need R5.
- **C6:** no real email provider has been used yet. Alerts by email came with M1.
- **C7:** the [production setup](OPERATIONS.md) was checked only on a developer's computer, including a backup, a practised restore, recovery and rollback. No server, domain, public certificate, email provider or managed database has been chosen or tried (S6). Secrets are in one protected file, not in a secret manager. Everything runs on one server.
- **A1:** the public API does not contain the internal routes at all. The internal API runs only when AI is used, which has not been tried in this setup.
- **SEC1:** checked in a real browser against the production build. HSTS covers one year, without subdomains.
- **SEC4:** a [separate process](OPERATIONS.md#when-you-get-an-alert) emails the platform team, with more checks than the five suggested. It has not been used with a real email provider or outside alarm service. Without such a service, the loss of the whole server goes unnoticed. The limits are estimates, to be adjusted in the pilot. There are no graphs or history of measurements. Logs can still contain personal data in error messages; error reports cannot.
- **M1:** [alerts by email](ARCHITECTURE.md#alert-emails) are built, but have not been used with a real email provider. There is no webhook yet, and no email when an alert ends. Emails give the lab and the number of computers, not their names. The 15 minutes and the summary hours are fixed.
- **SEC3** now matters: two API containers allow twice the limit for agents.
- **C8:** a constant attack from one address can still make it hard to sign in there with a new browser. The limit for one account (SEC7) no longer affects browsers that it used before.
- **C9:** the maintenance program must be installed again by hand on every reinstalled computer.
- **C10:** built, but open until the Windows package has passed on a real computer. The [MSI and deb packages](ARCHITECTURE.md) contain Python and support silent installation, upgrade and removal. The deb passed on Ubuntu 22.04 and 24.04 in containers. CI tests both on clean machines. Nothing is signed (S5), and the maintenance program still needs Python on the computer.
- **R3:** tested with systemd on Ubuntu 22.04 and 24.04 and invented firmware data, not yet on a real Linux laptop. A computer without firmware identifiers gets a new record after a reinstallation. If it also has no built-in network card, a copy of its disk is not noticed.

## Verdict

**LabPilot is not ready for a real college yet.** The security core is stronger than in most products at this stage. The weak parts are ordinary operation: agents on imperfect computers, alerts people can live with, accounts, deployment, and knowing when the platform itself has failed.

Three things to take away:

1. **The agent fails in the situations it exists for.** A full drive stops it, a refused request erases its stored readings, and a re-imaged computer cannot come back.
2. **Alerts are not usable yet.** Nobody is told about them outside the web app, and by default every evening shutdown opens one critical alert per computer.
3. **Stop adding features for now.** Fix section 1, put one lab in monitoring-only mode, and let that experience choose what comes next. AI and maintenance can wait.

## How to read this

| Label | Meaning |
|---|---|
| **P0** | Before any real college computer |
| **P1** | During the pilot, before more colleges or payment |
| **P2** | When the stated need appears |
| **S / M / L** | Size: one module / several modules or a migration / a new component or outside dependency |
| **Tested** | I ran the real code and saw the behavior (see [Evidence](#evidence)) |
| **Read** | Concluded from the code, not reproduced |
| **Known** | Already in the [implementation plan](IMPLEMENTATION_PLAN.md). "Decision S4" and similar refer to its section 6.2 |

## Component summary

| Component | State | Main strength | Main weakness |
|---|---|---|---|
| Frontend | Good | Clear wording, accessible, honest about failures | Only a development server; an outage looks like a sign-out |
| Backend | Good, with one serious fault | Every route declares its access check | Connections run out under modest load (C3) |
| Database | Strong | Forced row-level security, and approval rules enforced by the database | No backups; some data is never deleted |
| Computer agent | Not ready | Small, private, no special rights | Full drives, re-imaging, installation, upgrades |
| Executor | Good design, not proven | Checks signatures and policy on the computer itself | Cannot fix a wrong clock; Windows version never run |
| MCP server | Correct, limited use | Narrow, read-mostly, cannot approve or run | Answers contain only IDs; tokens last 8 hours at most |
| Dispatcher | Good design, blocked | The only holder of the signing key | Refuses to start in production until the key moves (decision S4) |
| Authentication | Good core, incomplete | Argon2, second factor, session control | No password recovery; shared addresses can lock everyone out |
| Deployment | Missing | Reproducible development setup and CI | No production images, TLS, backups or monitoring |

---

## 1. Critical issues

### C1. A full drive silences the agent
**P0 · S · Tested**

- **What happens:** The agent stores each reading in SQLite before sending it. When the drive is full, SQLite raises an error that [the measuring step](../apps/agent/src/autopilot_agent/runner.py#L143) does not catch, so the program ends. The service restarts it, and it fails again.
- **Why it matters:** A full drive is one of the five things the product promises to report, and it is the case in which reporting stops.
- **Impact:** The computer shows no recent data instead of a clear "drive full" alert.
- **Do this:** Catch storage errors, keep recent readings in memory, and keep sending. Test with a really full drive on both systems.

### C2. One refusal erases stored readings, and a protocol change stops every agent
**P0 · M · Tested**

- **What happens:** [Any refusal](../apps/agent/src/autopilot_agent/runner.py#L239) is treated like the off switch: up to 24 hours of stored readings are deleted. After most refusals, the agent asks again only an hour later. The server also accepts [exactly one protocol version](../apps/server/src/autopilot_server/api/agent.py#L138).
- **Why it matters:** Deleting is right when monitoring is switched off. It is wrong for a server mistake, a restored database or an old version. Lab computers can never all be upgraded at the same moment.
- **Impact:** Releasing protocol version 2 would stop the whole fleet and delete its unsent data.
- **Do this:** Delete only for `monitoring_disabled`. Accept the current and the previous protocol version, and warn about old agents before refusing them.

### C3. Twenty simultaneous AI requests make the API fail
**P0 · M · Tested**

- **What happens:** An AI request holds one database connection and [opens a second](../apps/server/src/autopilot_server/api/ai.py#L160) for its audit entry. The [pool](../apps/server/src/autopilot_server/db/engine.py) uses the default limit of 15. With 14 requests all succeeded. With 20, 15 failed with error 500 after about 5 seconds.
- **Why it matters:** Each request waits for a connection that another waiting request holds. Agents and the web app share this pool.
- **Impact:** A few busy AI clients could interrupt monitoring for every college. Support requests, second-factor checks and password confirmation use the same pattern. The last one also [hashes a password while holding a connection](../apps/server/src/autopilot_server/api/auth.py#L119).
- **Do this:** Never need a second connection while holding one. Finish the audit entry first, then open the main transaction, as [enrollment already does](../apps/server/src/autopilot_server/api/agent.py#L150). Return 503 when the pool is full, and add a concurrency test.

### C4. Default alerts produce a flood every evening
**P0 · M · Tested**

- **What happens:** A new lab has no opening hours, which means "always open". The [default offline rule](../apps/server/migrations/versions/0005_alerts_and_diagnoses.py#L174) is critical after 10 minutes. Switching off 30 test computers opened 30 critical alerts. The dashboard did recognise one lab outage, but the alerts stayed separate.
- **Why it matters:** People stop reading alerts within days, and then miss the real ones.
- **Impact:** This would probably be a college's first impression. It also makes notifications (M1) impossible to add safely.
- **Do this:**
  - Ask for opening hours when a lab is created, and keep offline alerts off until they are set.
  - Let the agent report a normal shutdown, so it is not treated as a fault.
  - Open one alert for a lab outage instead of one for each computer.
  - Lower a single offline computer to a warning.

### C5. If the worker stops, sick computers look healthy
**P0 · S · Tested**

- **What happens:** Problems are found by the background worker, but the web app calls a computer healthy when it [has fresh readings and no finding](../apps/server/src/autopilot_server/api/computers.py#L48). With the worker stopped, a computer at 99% processor and memory for over 20 minutes was shown as **Healthy**.
- **Why it matters:** A monitoring product must never turn its own failure into good news.
- **Impact:** All colleges lose alerts at once and nobody notices.
- **Do this:** Save the time of each organization's last evaluation. When it is older than a few minutes, show "Checks are delayed" instead of "Healthy", and alert the platform team (SEC4).

### C6. A forgotten password is a lost account
**P0 · M · Read, Known**

- **What happens:** There is no password reset, neither in the app nor in the [operator commands](../apps/server/src/autopilot_server/cli.py). The platform sends no email, so invitation links are passed on by hand and addresses are never verified.
- **Why it matters:** Forgotten passwords are among the most common support requests of any product.
- **Impact:** If the only administrator forgets theirs, the college is locked out and someone must edit the database.
- **Do this:** Add an email service with password reset, address verification and invitations. The plan has this in Phase 7. It should come before the pilot.

### C7. There is no way to run this in production
**P0 · L · Read, Known**

- **What happens:** The [web image](../infra/docker/) runs the Vite development server, the [API](../compose.yaml#L66) runs with automatic reload, and Compose is the only deployment. There is no TLS, security headers, secret storage, staging, backup or tested restore. The [dispatcher](../apps/server/src/autopilot_server/dispatcher/main.py) deliberately refuses `production`.
- **Why it matters:** One lost disk would remove every college's history, settings and audit log.
- **Impact:** This blocks everything else.
- **Do this:** Start small: one managed PostgreSQL with point-in-time recovery, a static web build, two API containers, one worker, a reverse proxy with TLS, and a staging copy. Practise one restore. Kubernetes is not needed. The dispatcher can stay off during a monitoring-only pilot.

### C8. One person can lock out a whole college
**P0 · S · Tested**

- **What happens:** After 100 failed sign-ins from one address in 15 minutes, [everyone at that address is refused](../apps/server/src/autopilot_server/throttle.py#L23), even with the correct password. A college usually has one public address. Behind a proxy, the server also [records the proxy's address](../apps/server/src/autopilot_server/api/deps.py#L63) unless uvicorn is told to trust that proxy. The development setup shows this today: its sessions carry the address of the web container.
- **Why it matters:** Any student on the campus network can do this. With a wrongly configured proxy, one attacker affects all colleges.
- **Impact:** Staff cannot sign in, and the audit log names the wrong address.
- **Do this:** Set the trusted proxies explicitly and test it. For shared addresses, slow down or add a challenge instead of refusing. Let browsers that signed in before keep their own allowance.

### C9. A re-imaged computer cannot return
**P0 · M · Tested**

- **What happens:** Labs reinstall computers from an image regularly. The hardware stays the same, so enrollment fails with ["This computer is already enrolled"](../apps/server/src/autopilot_server/api/agent.py#L229). An administrator must first retire each record, one at a time, and the computer's history then belongs to the old record.
- **Why it matters:** This is routine work in a college, not an edge case.
- **Impact:** Re-imaging 60 computers means 60 manual steps before anything reports again.
- **Do this:** Let an administrator create a re-enrollment token for a lab. It may replace the credential of computers already in that lab, keeps their history, and writes an audit entry. The present protection against stolen tokens stays for ordinary tokens.

### C10. Installation will not work across a real lab
**P0 · L · Tested in part, Known in part**

- **What happens:** Both installers need Python 3.12 on every computer and internet access to download packages. Ubuntu 22.04, which the plan promises to support, offers Python 3.10, so the Linux installer stops. The Windows installer has never been run. There is no uninstaller, and nothing is code-signed.
- **Why it matters:** Installation is the first step of every sale and the main cost of supporting a fleet.
- **Impact:** Technicians would have to visit each computer, and antivirus software may block the program.
- **Do this:** Build one self-contained package per system (MSI and deb) that includes its own Python. Support silent installation with Group Policy or Intune, upgrades, removal and signing. Before building it, try the current agent on one spare Windows computer with the college's antivirus. The steps are in the [Windows trial](WINDOWS_TRIAL.md).

---

## 2. Missing features

### M1. Notifications
**P0 after C4 and C6 · M · Read, Known**

- **Why it matters:** Alerts exist only in the web app. Technicians walk between labs and do not watch a dashboard, so the product's main promise is not kept.
- **Impact:** The largest gap in user value in the whole product.
- **Do this:** Start with email: critical alerts at once, grouped by lab, the rest in one morning summary. People choose their labs and quiet hours. Add one generic webhook later, which also covers Teams, Slack and ticket systems.

### M2. Work on a whole lab
**P1 · M · Read**

- **Why it matters:** Colleges think in labs of 30 to 60 computers. Moving, retiring and maintenance all work on one computer at a time.
- **Impact:** Tasks that should take one step take sixty.
- **Do this:** Add bulk move and retire. Later, one maintenance request for a lab with one approval that lists every computer, for low- and medium-risk actions only. The plan rejects bulk approval to avoid careless approvals. A single clear request is safer than sixty identical clicks.

### M3. Agent versions and upgrades
**P1 · M · Read, Known in part**

- **Why it matters:** The version appears only on each computer's own page. Nobody can ask which computers run an old or faulty agent.
- **Impact:** Security fixes cannot be tracked, and C2 cannot be managed.
- **Do this:** Add a version filter and count, a minimum supported version, and packages that existing deployment tools can upgrade. Self-update can wait: it adds a new way to run code on every computer.

### M4. Leaving, exporting and deleting
**P1 · M · Read, Known**

- **Why it matters:** An organization cannot export its data or be deleted, and a user account cannot be closed. Contracts and privacy law usually require this.
- **Impact:** It blocks signing agreements with colleges.
- **Do this:** Add an administrator's export, deletion after a waiting period, and account closure that keeps the audit log meaningful.

### M5. A few signals that explain real lab problems
**P1 for the clock, P2 for the rest · M · Read**

- **Why it matters:** The agent reports processor, memory, drive space and four services. These rarely explain "it is slow" or "it does not work".
- **Impact:** Better signals improve alerts, reports and AI together. No model can find a cause in data that is not collected.
- **Do this:** Add only these, each after a privacy review:
  - **Clock difference.** The agent [already calculates it](../apps/agent/src/autopilot_agent/runner.py#L158) and never reports it.
  - **Drive health** (SMART status).
  - **Restart pending**, and days since the last system update.

### M6. Sign-in with the college's own accounts
**P2, when a customer asks · M · Read, Known**

- **Why it matters:** Colleges already use Google Workspace or Microsoft 365. Departing staff should lose access automatically.
- **Impact:** Fewer passwords and simpler purchasing.
- **Do this:** OpenID Connect for those two. Add SAML only if a contract needs it.

---

## 3. Recommended improvements

### R1. "Synchronize time" cannot repair a wrong clock
**P1 · M · Tested**

- **Why it matters:** The executor refuses commands when the clock is [more than 60 seconds behind](../apps/executor/src/autopilot_executor/envelope.py#L13) or more than about 5 minutes ahead. Clocks that need this action are therefore refused. Two minutes behind already failed.
- **Impact:** The action works only when it is hardly needed, and every other action fails on the same computers.
- **Do this:** Prove freshness without the local clock. For example, the executor issues a random value that the signed command must contain. This changes a security boundary, so include it in the independent review. Until then, describe the limit in the app.

### R2. "Clear temporary files" fails on a full drive
**P1 · S · Tested**

- **Why it matters:** The executor records a command [before running it](../apps/executor/src/autopilot_executor/service.py#L125). On a full drive that write fails, the program ends, and the command is already gone from the inbox.
- **Impact:** The cleanup fails when it is needed most, and the request ends as "unknown". Linux often keeps a reserve for root, so Windows is more exposed.
- **Do this:** Reserve space for the journal at installation, and report `storage_full` instead of stopping. Keep the rule that nothing runs without being recorded.

### R3. Some Linux computers may be reported as copies
**P1 · S · Read**

- **Why it matters:** The Linux identity uses the [current address of every built-in network card](../apps/agent/src/autopilot_agent/identity.py#L67). Many systems randomise the Wi-Fi address, and adding a card also changes the result.
- **Impact:** A normal laptop would be refused as a "copied identity" and stop reporting.
- **Do this:** Use permanent wired addresses only, or a hardware ID read once by the installer as root. Test on a laptop with Wi-Fi.

### R4. Two systems judge the same computer
**P1 · M · Tested**

- **Why it matters:** Fixed findings and configurable alert rules are evaluated separately. In one test, a computer was "Critical" while both of its alerts said "Warning". Changing a rule does not change the health label.
- **Impact:** Users cannot tell which one to trust, and every change must be made twice.
- **Do this:** Make rules the single source. Health becomes the worst active alert, and the explanations and steps attach to the rule type.

### R5. Opening hours do not match a college calendar
**P1 for holidays, P2 for the rest · S · Read**

- **Why it matters:** There are no holidays or examination periods, and hours cannot pass midnight.
- **Impact:** Every holiday brings back the flood of C4.
- **Do this:** Add closed dates for the organization, and "mute this lab until…" with an audit entry.

### R6. Small faults in the web app
**P1 · S · Read**

| Fault | Effect | Fix |
|---|---|---|
| If the server is down when the page loads, [the sign-in page appears](../apps/web/src/components/SessionProvider.tsx#L58) | People think that they were signed out | Show "The server cannot be reached" |
| When a session ends on an open page, only an error appears | People reload without knowing why | Return to sign-in and then to the same page |
| "Create an account" is shown even when registration is closed | A dead end | Hide it |
| The long-term chart averages hourly averages without weights | Computers with few readings count too much | Weight by the number of readings |

### R7. Tests miss the conditions that fail in practice
**P0 for the first two rows, P1 for the rest · M · Read, Known in part**

The tests for permissions, isolation and approval are excellent. Every fault found in this review was in an area without a test:

| Missing test | Would have found |
|---|---|
| Full drive, killed process, damaged files | C1, R2 |
| Many simultaneous requests against the pool | C3 |
| Installation, upgrade and removal on clean Windows and Ubuntu machines | C10 |
| 72 hours of continuous running | Memory growth (still open in the plan) |
| Worker stopped, then restarted | C5 |

---

## 4. Architectural changes

**Keep the overall design.** One codebase with separate processes and database roles is right for this team and size. The changes below are small.

### A1. Separate the public and internal APIs
**P0 with C7 · S · Read**

- **Why it matters:** Web, agent, AI and [internal token routes](../apps/server/src/autopilot_server/api/internal.py) share one port and one connection pool. Only a shared secret protects the internal routes, and their safety depends on a proxy rule that does not exist yet.
- **Impact:** One wrong proxy rule exposes the routes that issue tokens. One busy client type slows all others.
- **Do this:** Start the same code in two ways: public (web and agents) and internal (AI and token routes). Give each its own port and pool.

### A2. Protect the evaluation of alerts from slower work
**P2, or sooner if evaluation falls behind · S · Tested**

- **Why it matters:** Health, alerts, hourly summaries and cleanup of all colleges [wait in one line](../apps/server/src/autopilot_server/worker/main.py#L27). A job that takes 50 seconds is stopped and repeated.
- **Impact:** Not a problem today: at 1,000 computers, health took 0.1 s, alerts 0.1 s and the summary about 2 s. Growth would first show as late alerts.
- **Do this:** Give summaries and cleanup their own queue, summarise only the hours that changed, and measure the delay (SEC4).

### A3. Change the signing key without visiting computers
**P1, before maintenance goes live · M · Read, Known in part**

- **Why it matters:** Each executor stores the dispatcher's public key at installation. It accepts several keys, but adding one needs an administrator on every computer.
- **Impact:** After a key leak, all computers would have to be visited.
- **Do this:** Along with the key service of decision S4, install a second offline recovery key from the start. It may sign only a change of key.

### A4. MCP: keep it, freeze it, prove its value

**Is it implemented correctly? Yes.** It is a thin adapter without database access. Tokens are narrow and short-lived, answers follow strict models, and no tool can approve or run anything. This is better than most MCP servers.

**Is it genuinely useful? Not yet.** There are two uses, and they need different answers.

| Use | Assessment | Recommendation |
|---|---|---|
| **Staff connect their own AI client** | Weak. Answers contain only IDs, so nobody can ask "why is PC-12 slow?". Tokens are pasted by hand and last 8 hours at most | Leave it off. Do not add tools. If a pilot college asks for it, add OAuth and an option to share computer and lab names with the college's own provider (decision S9) |
| **The built-in diagnosis** | Reasonable. The worker could read the database directly, so MCP adds steps and points of failure. In return, the AI gets one enforced boundary | Keep it. The boundary is worth the small cost, and it already works |

**The larger question is the AI itself (P1, M).** The model reads nearly the same data as the fixed-rule report, and [no request has ever been sent to Gemini](IMPLEMENTATION_PLAN.md#phase-4-saas-dashboard-and-ai-assistant).
- **Why it matters:** An answer that only rephrases the report adds cost, privacy work and risk.
- **Do this:** Run the planned 30 scenarios and compare the AI with the existing report, judged by technicians. Release it only if it is clearly better. Do not make AI the main selling point before then.
- **Remove or simplify:** the MCP resources that repeat tools, and the runbooks unless someone uses them.

---

## 5. Performance and security improvements

### Performance: better than expected

Measured on a laptop with 1,000 computers in one organization and 26 hours of readings (1.56 million rows):

| Operation | Time |
|---|---|
| Dashboard | 71 ms |
| 200 computers | 21 ms |
| 40 dashboards at once | All succeeded; the slowest took 1.7 s |
| 24-hour organization chart | **995 ms**, repeated every minute by each open dashboard |
| Storage | 258 bytes per reading, about 5 MB per computer for 14 days |

**P1 · S:** Draw the 24-hour chart from hourly summaries plus the current hour, or cache it for a minute. **Why:** it is the slowest page query and grows with every computer. **Impact:** faster dashboards and less load. A time-series database is not needed. These figures cover one college on local hardware, so repeat them on the real database.

### SEC1. Security headers and content policy
**P0 with C7 · S · Read**

- **Why it matters:** The web app sends no content security policy, no HSTS and no protection against being shown inside another page.
- **Impact:** A single script flaw could approve maintenance in an administrator's name.
- **Do this:** Set them in the proxy and check them in a test.

### SEC2. Require a second factor from everyone who approves
**P1, before maintenance goes live · S · Read**

- **Why it matters:** Only organization administrators and support staff must use it. Lab administrators can approve medium-risk actions, and technicians can approve their own low-risk ones, with a password alone.
- **Impact:** One stolen password is enough to restart services on lab computers.
- **Do this:** Require it for approving any action. Viewers can stay without it.

### SEC3. Limits that work with more than one server
**P1, before a second API process · S · Read**

- **Why it matters:** Request limits for agents and AI clients are [counted in memory](../apps/server/src/autopilot_server/api/agent.py#L54). C7 recommends two API containers.
- **Impact:** Each added server raises the real limit, and every restart resets it.
- **Do this:** Put a general limit in the proxy. Keep the in-memory one as a second layer, and document that it applies per process.

### SEC4. Know when the platform is unwell
**P0 · M · Read, Known**

- **Why it matters:** There are structured logs but no metrics, error reports or alerts about LabPilot itself. Failed jobs are only written to a log.
- **Impact:** Customers would find outages first. See C5.
- **Do this:** Start with five alerts: API errors, age of the oldest job, time since the last evaluation, share of agents that went silent, and database space. Add an error reporter that removes personal data.

### SEC5. Make the audit log prove something
**P1 · M · Read**

- **Why it matters:** Entries are chained, but the [check](../apps/server/migrations/versions/0002_identity.py#L244) runs only in tests, and it cannot notice that the newest entries were removed. Each AI read also adds an entry to the same chain.
- **Impact:** The app says "Entries cannot be changed". A database owner still could, and nobody would see it. Routine reads bury the important events.
- **Do this:** Check the chain daily, store its latest value outside the database, and move AI and support reads to a separate access log.

### SEC6. Delete what is no longer needed
**P1 · S · Read**

- **Why it matters:** [Cleanup](../apps/server/src/autopilot_server/worker/tasks.py#L69) covers readings, jobs and AI content. Old sessions with IP addresses, ended alerts, findings, retired computers and audit entries stay forever. The plan mentions 24 months for the audit log, but nothing enforces it.
- **Impact:** Growing privacy exposure and slower history queries.
- **Do this:** Set and publish a period for each kind of data, and enforce it in the cleanup job.

### SEC7. Smaller security points
**P2 · S each · Read**

| Point | Why it matters | Fix |
|---|---|---|
| Registration reveals whether an email has an account | Helps attackers choose targets. Registration is closed by default, so the impact is low | Same answer for both, once email works |
| 50 wrong passwords lock one account for everyone | An attacker can keep a named administrator out | Same fix as C8 |
| The `jobs` table has no row-level security | The only shared table with organization IDs and without the second layer | Narrow the API's rights to inserting |

---

## 6. Future enhancements

Consider these only after the pilot. Each needs evidence that someone wants it.

| Idea | Why it matters | Impact | Condition | Priority |
|---|---|---|---|---|
| "This drive will be full in about 9 days" | Prevents a fault instead of reporting it. Needs simple arithmetic, not AI | High | Enough history from the pilot | P2 |
| Monthly report for each lab | Helps IT justify budgets and replacements | Medium to high; reaches the people who pay | Two colleges ask for it | P2 |
| Planned maintenance at night | Restarts and cleanup should not disturb classes | Medium | Maintenance is live, and M2 exists | P2 |
| Link to a ticket system | Colleges may already track faults elsewhere | Medium | The M1 webhook is not enough | P2 |
| AI summary of a whole lab | A shared cause is more useful than one computer's report | Unknown | The A4 comparison succeeds | P2 |

### Do not build

| Idea | Reason |
|---|---|
| Free-form commands or scripts, even for administrators | Breaks the product's main promise |
| Remote desktop or screen view | A different product, with serious privacy problems |
| Automatic repair by AI | No evidence yet that its diagnoses are right |
| Microservices, Kafka, Kubernetes, a time-series database | The measurements show no need |
| A mobile app | The web app already works at phone width; email solves the real need |
| More MCP tools or a chat assistant | More surface without proven use |

---

## What makes it competitive

General tools already collect more metrics, so competing on quantity will not work. LabPilot can win on four points:

1. **Privacy a college can show to parents and auditors.** Already strong, and rare.
2. **Built around labs:** timetables, re-imaging, whole-lab outages, bulk work. Mostly missing (C4, C9, M2, R5).
3. **Safe maintenance:** a fixed list, approval and a complete history. Well designed, not yet proven.
4. **Quick start:** a lab of 40 computers reporting within an hour. Far away today (C10).

## Suggested order

| Step | Contents | Done when |
|---|---|---|
| **1. Make it trustworthy** | C1, C2, C3, C5, C8 and their tests | Each test that failed in this review passes |
| **2. Fit a real lab** | C4, C9, R3, first Windows trial, then C10 | A lab can be installed, re-imaged and closed for the night without a false alert |
| **3. Run it** | C6, C7, A1, SEC1, SEC4, then M1 | A restore was practised, and a stopped worker alerts the team |
| **4. Pilot: one lab, monitoring only** | 72-hour test first; the legal questions of decision S7 settled | Staff use it for four weeks without help |
| **5. Learn and widen** | Other P1 items, in the order the pilot suggests | A second college starts without a developer |
| **6. Maintenance, then AI** | SEC2, A3, R1, R2 and an independent review; the A4 comparison | Each passes its own release gate |

## Evidence

**Method.** I read the source of every component, the migrations, packaging, CI and plan. I tested the claims marked "Tested" with the real code and synthetic data in a temporary database, which has been deleted.

| Finding | Test | Result |
|---|---|---|
| C1 | Agent loop with SQLite limited to its current size | Ends with `database or disk is full` |
| C2 | One 401 or 426 reply with 120 stored readings | 0 readings left; next contact after 3,600 s |
| C3 | 10, 14, 20 and 40 simultaneous AI requests | 0, 0, 15 and 35 failures with error 500 |
| C4 | 30 silent computers in a lab with default settings | 30 critical alerts |
| C5 | High readings for over 20 minutes, no worker | "Healthy"; "Critical" after the worker ran |
| C8 | 101 failures with other emails, then a correct sign-in | 429, refused |
| C9 | Enrollment with the same hardware identity | 409, refused |
| C10 | Python version offered by Ubuntu 22.04 | 3.10.6; the installer needs 3.12 |
| R1 | Command checked with a shifted clock | 2 minutes behind and 6 minutes ahead refused |
| R2 | Executor with a full journal | Ends; the last command has no result |

**Limits of this review**

- C1 and R2 used a size limit in SQLite, not a drive that was really full.
- C3 ran inside one process, without a network.
- Nothing was tested on a real lab computer, in a cloud, with Gemini, or with the Windows installers.
- This is not a penetration test, and it does not replace the independent review of the dispatcher and executor.
