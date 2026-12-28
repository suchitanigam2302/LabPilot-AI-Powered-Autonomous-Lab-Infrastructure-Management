# AI Lab Autopilot

Monitors computers in college labs, diagnoses problems with AI, and runs approved maintenance actions.

**Status:** Phase 4. Colleges get a dashboard, alerts with email, monitoring history, an AI assistant and approved maintenance actions. The assistant has not been used with Gemini itself yet, and the executor is not released for real lab computers. See the [implementation plan](docs/IMPLEMENTATION_PLAN.md).

## Start

You need [Docker](https://docs.docker.com/get-started/get-docker/) with Compose, and Python 3.

```sh
python scripts/setup_env.py             # creates .env with random local passwords
docker compose up --build --watch       # starts everything and reloads on changes
```

On Linux, the first command may need `python3`.

| Service | Address |
|---|---|
| Web app | http://localhost:5173 |
| API documentation | http://localhost:8000/docs |
| API health | http://localhost:8000/healthz (running) and http://localhost:8000/readyz (running, with database) |
| MCP server | http://localhost:8100/mcp, health at http://localhost:8100/healthz |
| Mailbox with every email that the platform sends | http://localhost:8025 |
| PostgreSQL | `localhost:5432`, database `autopilot` |

Then create an account in the web app, turn on two-step verification under your name, and create an organization.

After updating the code, run `python scripts/setup_env.py` again. It adds new settings to `.env` and never changes existing ones. Then start with `--build` as above.

## Monitor computers

On the Computers page, create an enrollment token for a lab. If the lab was reinstalled from an image, also choose "Also accept reinstalled computers". Then either:

**Simulate computers** with invented data, including typical faults:

```sh
uv run autopilot-simulator --count 6 --seconds 600      # asks for the token
```

**Run the real agent on your own computer.** It collects only CPU, memory and drive use, plus any [system processes](docs/PROCESS_CATALOG.md) you selected in Settings.

```sh
uv run autopilot-agent show               # prints what could be sent, sends nothing
uv run autopilot-agent --data-dir ../agent-data enroll --server http://127.0.0.1:8000
uv run autopilot-agent --data-dir ../agent-data run
```

The first readings appear within about two minutes.

**Install it.** Each package contains its own Python and needs no internet access, only your server. Build the one for your system; it appears in `dist/installers`:

```sh
uv run python apps/agent/packaging/build.py
```

Building on Windows also needs the .NET SDK and WiX: `dotnet tool install --global wix --version 5.0.2`.

| | Windows 10 and 11, 64-bit | Ubuntu 22.04 and 24.04, 64-bit |
|---|---|---|
| Install | `msiexec /i autopilot-agent-0.1.0-x64.msi` | `sudo apt install ./autopilot-agent_0.1.0_amd64.deb` |
| Connect to a lab | `& "$env:ProgramFiles\AILabAutopilot\autopilot-agent.cmd" setup --server https://lab.example.com` | `sudo autopilot-agent setup --server https://lab.example.com` |
| Many computers | Add `/qn SERVER=https://lab.example.com TOKEN=<token>` to the first command | Set `AUTOPILOT_ENROLLMENT_TOKEN` for the second |
| Upgrade | Install the newer package | The same |
| Remove everything | `msiexec /x autopilot-agent-0.1.0-x64.msi` | `sudo apt purge autopilot-agent` |
| Log | `C:\Program Files\AILabAutopilot\data\agent.log` | `journalctl -u autopilot-agent` |

Run them as an administrator. The agent joins by itself as soon as it reaches the server, then deletes the token. If the token is refused, it says so in the log and waits for a new `setup`. After removing it, also retire the computer in the web app.

> **Protect the token.** Every user of a college can usually read Group Policy scripts and shared folders. Use Intune or another tool that keeps the command private, or a token that is valid for a few hours and only for the number of computers you install.

> **Do not install it on real lab computers yet.** It is not code-signed (decision S5), students must first be told about monitoring (decision S7), and the packages have not been tried on a real lab computer. To try it on one spare computer, follow the [Windows trial](docs/WINDOWS_TRIAL.md).

If you copy disk images, install the agent in the image *without* a token, and run `setup` on each computer after copying. With software that restores the disk at every restart, exclude the agent's data folder: `C:\Program Files\AILabAutopilot\data` or `/var/lib/autopilot-agent`.

## Try maintenance

An action runs only after a person approves it in the web app. [All six actions](docs/ACTION_CATALOG.md) are fixed in code.

1. In the web app, open **Maintenance**, then **Maintenance settings**. Turn maintenance on and allow an action. Two-step verification must be on.
2. Start a simulated computer with a new enrollment token. It answers commands without doing anything:

   ```sh
   uv run autopilot-simulator --count 1 --prefix DEMO --seconds 600 --executor
   ```

3. Open the computer, request the action, and approve it. The result appears within a few seconds.

`restart_computer` needs a second organization administrator, unless you turn that rule off.

**Connect an AI client.** On the **AI access** page, turn AI clients on and create a token. Give your client the server address `http://localhost:8100/mcp` and the header `Authorization: Bearer <token>`. It must support MCP over Streamable HTTP. Readings then go to the AI provider that your client uses.

**The real maintenance program** is a separate installer in `dist/executor`, created by `sh apps/executor/packaging/build.sh`. It still needs Python 3.12 on the computer. It needs the monitoring agent and this key:

```sh
docker compose exec dispatcher python -m autopilot_server.dispatcher --public-key
```

> **Use it only on a disposable virtual machine.** It has root or SYSTEM rights, is not code-signed, and the Windows installer has never been run. See the [release gate](docs/IMPLEMENTATION_PLAN.md#phase-3-secure-mcp-operations).

## Try the AI assistant

Without an AI provider, the assistant says that it is not set up. In development, a test model can stand in. It follows fixed rules, but uses the real MCP server, privacy checks and approvals, and sends nothing to anyone.

1. Set `AI_PROVIDER=fake` in `.env` and run `docker compose up -d` again.
2. In the web app, open **AI assistant**, then **AI settings**, and turn AI diagnosis on.
3. Choose a computer and a symptom. The report links every cause to its evidence. An administrator can also see exactly what was sent.

To use Gemini, set `AI_PROVIDER=gemini` and `GEMINI_API_KEY`. This has never been tried with a real key.

> **Use synthetic data only.** Google may use data from the free tier to improve its products. Which paid service may receive real college data is an [open decision](docs/IMPLEMENTATION_PLAN.md#62-open-security-decisions) (S3).

## Run it for real

[OPERATIONS.md](docs/OPERATIONS.md) explains how to install, update, back up and recover a server. To try the whole production setup on your own computer, including a backup and a restore:

```sh
uv run python scripts/check_production.py --browser
```

It takes about three minutes, uses its own project name and passwords, and removes everything afterwards except its images (tagged `check`).

## Operator commands

```sh
docker compose run --rm admin --help
docker compose run --rm admin create-organization --name "North College" --admin-email a@example.com
docker compose run --rm admin status                               # is the platform well?
docker compose run --rm admin add-support person@example.com
docker compose run --rm admin reset-mfa person@example.com        # first verify who is asking
docker compose run --rm admin reset-password person@example.com   # the same; prints a link
```

## Develop

For checks and tests you also need [uv](https://docs.astral.sh/uv/getting-started/installation/) and Node.js 22.13 or later.

```sh
uv sync --all-packages
uv run ruff check .
uv run ruff format .
uv run mypy
uv run lint-imports                     # checks architecture boundaries
uv run pytest -m "not db"               # no database needed
uv run pytest -m db                     # needs the containers; uses its own test database
uv run autopilot-agent check            # can the agent run on this computer?
```

```sh
cd apps/web
npm ci
npm run lint
npm test
npm run build
npx playwright install chromium         # once
npm run e2e                             # needs the containers running with AI_PROVIDER=fake
```

After changing the API, update the web app's types:

```sh
uv run python -m autopilot_server.cli openapi > apps/web/openapi.json
npm run --prefix apps/web api:types
```

In Windows PowerShell 5, run the first command in Git Bash. PowerShell's `>` changes the file encoding.

Create a migration by adding a file to `apps/server/migrations/versions`, then apply it with `docker compose run --rm --build migrate`.

## Layout

| Path | Contents |
|---|---|
| `apps/web` | React web app |
| `apps/server` | API, worker, dispatcher and database migrations |
| `apps/mcp-server` | MCP server and runbooks |
| `apps/agent` | Monitoring agent for lab computers. Changes nothing |
| `apps/executor` | Optional maintenance program for lab computers |
| `packages/contracts` | Messages between the agent, server, executor and MCP server |
| `packages/action-catalog` | Maintenance actions that exist |
| `packages/process-catalog` | System processes that can be monitored |
| `tools/agent-simulator` | Simulated computers for development and load tests |
| `infra` | Docker, proxy, backup and database setup |
| `docs` | Architecture, contracts and plan |

Folders containing only a README are reserved for a later phase.

## Common problems

| Problem | Fix |
|---|---|
| "Run python scripts/setup_env.py first" | Create `.env` using that command |
| A port is already in use | Change it in `.env`, then start again |
| Password authentication failed | The database keeps the passwords from its first start. If you replaced `.env`, run `docker compose down --volumes`. **This deletes your local database** |
| Forgot your password | Use the link on the sign-in page. In development, the email is in the local mailbox |
| An operator command is missing after an update | Run it with `--build` once: `docker compose run --rm --build admin --help` |
| Lost your phone and recovery codes | Use the `reset-mfa` command above |
| The dispatcher is unhealthy after an update | Run `docker compose run --rm --build migrate`. The database is missing its newest tables |
| The AI assistant says it is not set up | See "Try the AI assistant" above |
| Agent readings look wrong in Docker | An agent in a container sees the container, not your computer. Run it directly instead |

## Rules for contributors

- Use synthetic data only. Never load real college data into a development environment.
- Never commit `.env` or any credential.
- A new AI tool, maintenance action or external data flow needs a security review first.
