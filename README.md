# AI Lab Autopilot

Monitors computers in college labs, diagnoses problems with AI, and runs approved maintenance actions.

**Status:** Phase 4. Colleges get a dashboard, alerts, monitoring history, an AI assistant and approved maintenance actions. The assistant has not been used with Gemini itself yet, and the executor is not released for real lab computers. See the [implementation plan](docs/IMPLEMENTATION_PLAN.md).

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

**Install it as a service.** Run `sh apps/agent/packaging/build.sh`, copy `dist/agent` to the computer, then run `install.sh` (Linux with systemd) or `install.ps1` (Windows) as an administrator. Both need Python 3.12.4 or later, and Windows needs it installed for all users.

> **Do not install it on real lab computers yet.** It is not code-signed (decision S5), students must first be told about monitoring (decision S7), and the Windows installer has not had a full test. To try it on one spare computer, follow the [Windows trial](docs/WINDOWS_TRIAL.md).

If you copy disk images, enroll each computer *after* copying. With software that restores the disk at every restart, exclude the agent's data folder: `C:\ProgramData\AILabAutopilot` or `/var/lib/autopilot-agent`.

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

**The real maintenance program** is a separate installer in `dist/executor`, created by the same `build.sh`. It needs the monitoring agent and this key:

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

## Operator commands

```sh
docker compose run --rm admin --help
docker compose run --rm admin create-organization --name "North College" --admin-email a@example.com
docker compose run --rm admin add-support person@example.com
docker compose run --rm admin reset-mfa person@example.com   # first verify who is asking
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
| `infra` | Docker and database setup |
| `docs` | Architecture, contracts and plan |

Folders containing only a README are reserved for a later phase.

## Common problems

| Problem | Fix |
|---|---|
| "Run python scripts/setup_env.py first" | Create `.env` using that command |
| A port is already in use | Change it in `.env`, then start again |
| Password authentication failed | The database keeps the passwords from its first start. If you replaced `.env`, run `docker compose down --volumes`. **This deletes your local database** |
| Lost your phone and recovery codes | Use the `reset-mfa` command above |
| The dispatcher is unhealthy after an update | Run `docker compose run --rm --build migrate`. The database is missing its newest tables |
| The AI assistant says it is not set up | See "Try the AI assistant" above |
| Agent readings look wrong in Docker | An agent in a container sees the container, not your computer. Run it directly instead |

## Rules for contributors

- Use synthetic data only. Never load real college data into a development environment.
- Never commit `.env` or any credential.
- A new AI tool, maintenance action or external data flow needs a security review first.
