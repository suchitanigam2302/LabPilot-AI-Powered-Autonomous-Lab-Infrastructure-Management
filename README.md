# AI Lab Autopilot

Monitors computers in college labs, diagnoses problems with AI, and runs approved maintenance actions.

**Status:** Phase 1. People can sign in and manage organizations, labs and roles. Monitoring comes next. See the [implementation plan](docs/IMPLEMENTATION_PLAN.md).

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

After updating the code, run `python scripts/setup_env.py` again. It adds new settings to `.env` and never changes existing ones.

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
npm run e2e                             # needs the containers running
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
| `apps/server` | API, worker and database migrations |
| `apps/mcp-server` | MCP server |
| `apps/agent` | Monitoring agent for lab computers |
| `packages/contracts` | Definitions shared by the agent and server |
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
| Agent readings look wrong in Docker | An agent in a container sees the container, not your computer. Run it directly instead |

## Rules for contributors

- Use synthetic data only. Never load real college data into a development environment.
- Never commit `.env` or any credential.
- A new AI tool, maintenance action or external data flow needs a security review first.
