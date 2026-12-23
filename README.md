# ◈ ATLAS — Operations Intelligence Command Center

[![Tests](https://github.com/cuzzaintit321/atlas-command-center/actions/workflows/tests.yml/badge.svg)](https://github.com/cuzzaintit321/atlas-command-center/actions/workflows/tests.yml)

![ATLAS Command Center Cover](assets/atlas-cover.png)

A full-stack, responsive, local-first operations dashboard. Built with **FastAPI, SQLite, WebSockets, and vanilla JavaScript**, without a frontend build step.

## Engineering overview

A local-first operations control plane that brings project, infrastructure and incident records together behind REST and WebSocket interfaces. Its zero-build browser frontend and SQLite persistence make the system straightforward to operate without a separate frontend toolchain.

**Source map**

- [`app`](app) — API, persistence and frontend.
- [`compose.yaml`](compose.yaml) — Container topology.
- [`docs`](docs) — Architecture and operating notes.
- [`tests`](tests) — Regression coverage.

## Features

- Executive command dashboard with live KPIs and operational breakdowns
- Project portfolio with per-project task completion metrics
- Drag-and-drop Kanban board: `backlog` → `to do` → `in progress` → `review` → `done`
- Incident management with severity, investigation status, and resolution notes
- Infrastructure inventory with kind, environment, and health tracking
- Event-based automation rules, conditional execution, and execution counters
- Append-only audit activity log and real-time WebSocket refresh across tabs
- Analytics studio for task priority, asset health, and incident exposure
- Full CRUD JSON REST API, OpenAPI explorer (`/docs`), JSON backups, and sanitized CSV ZIP export
- Responsive dark interface with search, accessible modal editor, and `Ctrl+K` / `Cmd+K` shortcut
- SQLite WAL mode with foreign keys, static parameterized SQL queries, and strict field validation
- API key guard (`x-api-key` + first-frame WebSocket auth), fail-closed production mode, rate limiting, and CSP/security headers

## Quickstart (Local Python)

```bash
git clone https://github.com/cuzzaintit321/atlas-command-center.git
cd atlas-command-center
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
ATLAS_ENV=development uvicorn app.main:app --host 127.0.0.1 --port 8181
```

Visit **http://127.0.0.1:8181**. Interactive API docs: **http://127.0.0.1:8181/docs**.

## Quickstart (Docker Compose)

```bash
cp .env.example .env
# Generate a strong ATLAS_API_KEY and save it in .env:
python3 -c "import secrets; print('ATLAS_API_KEY=' + secrets.token_urlsafe(32))"
# Ensure ./data is writable by UID 1000 (the non-root container user)
docker compose up -d --build
```

`compose.yaml` defaults to `ATLAS_ENV=production` (fail-closed if `ATLAS_API_KEY` is missing or a placeholder), mounts `./data` for persistence, runs with a read-only root filesystem as non-root user `atlas`, and binds to `127.0.0.1:8181` on the Docker host.

When connecting from a browser with `ATLAS_API_KEY` enabled, enter the key in the connection prompt (stored in `sessionStorage` for the current tab). To access from another device on a private network, use an SSH tunnel (`ssh -L 8181:127.0.0.1:8181 user@server`) or a TLS-terminating reverse proxy with strong access controls. **Do not expose this service directly to the public internet without TLS and upstream authentication.**

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `ATLAS_ENV` | `development` (`production` in Compose) | Set `production` to fail closed if `ATLAS_API_KEY` is unset |
| `ATLAS_API_KEY` | `""` | Shared secret required for `/api/*` (except `/api/health`) and `/ws` |
| `ATLAS_DB` | `./data/atlas.db` | Path to SQLite database file |
| `ATLAS_RATE_LIMIT_PER_MIN` | `120` | Sliding-window API request limit per client IP (`0` disables) |
| `ATLAS_LOG_LEVEL` | `INFO` | Python logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |

See [.env.example](.env.example) for a template. Never commit `.env`.

## API & CLI Examples

| Endpoint | Purpose |
| --- | --- |
| `GET /api/health` | Liveness & SQLite database probe (`200` ok / `503` degraded; unauthenticated for healthchecks) |
| `GET /api/{collection}` | List/search `projects`, `tasks`, `incidents`, `assets`, `automations`, or `activity` (`?q=&limit=&offset=`) |
| `POST /api/{collection}` | Create record (`{"data": {...}}`) |
| `PATCH /api/{collection}/{id}` | Partial update (`{"data": {...}}`) |
| `DELETE /api/{collection}/{id}` | Delete record |
| `GET /api/meta/overview` | Dashboard counts, grouped metrics, and recent activity |
| `GET /api/meta/export?format=json\|csv` | Download full JSON backup or sanitized CSV ZIP archive |
| `WS /ws` | Real-time change notifications and `ping`/`pong` heartbeat |

```bash
curl http://127.0.0.1:8181/api/health
curl http://127.0.0.1:8181/api/meta/overview
curl -X POST http://127.0.0.1:8181/api/tasks \
  -H 'Content-Type: application/json' \
  -d '{"data":{"title":"Verify offsite backups","priority":"critical","status":"todo"}}'
curl 'http://127.0.0.1:8181/api/meta/export?format=json' -o backup.json
curl 'http://127.0.0.1:8181/api/meta/export?format=csv' -o backup.zip
```

Include `-H 'x-api-key: YOUR_KEY'` on API calls (other than `/api/health`) when `ATLAS_API_KEY` is configured.

### Automations

Rules listen for `tasks.created`, `tasks.updated`, `incidents.created`, `incidents.updated`, `assets.created`, and `assets.updated`. Optional conditions match an exact record field and value. Supported actions are `log`, `set_priority` (tasks), and `set_status` (tasks/incidents/assets). Rules run inside the triggering database transaction with recursion prevented.

## Database, Backup & Recovery

`data/atlas.db` is created automatically and seeded with starter sample records on first launch. Back up SQLite consistently using `sqlite3 data/atlas.db ".backup 'backup.db'"` (or stop the container before copying `data/atlas.db*`), and supplement with `/api/meta/export?format=json` exports. `/api/meta/export` provides export only and **does not implement automated restore/import**; to restore a file backup, stop the service, replace `data/atlas.db` (removing stale `-wal`/`-shm` sidecars if restoring a cold file), and restart.

## Architecture & Security

- [Architecture Overview](docs/ARCHITECTURE.md)
- [Security Policy](SECURITY.md)
- [Contributing Guide](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)

This is a self-hosted single-operator workspace, not a multi-tenant SaaS. It does not implement user accounts, RBAC, built-in TLS termination, email alerts, or host monitoring agents; asset health states are tracked manually. Only optional Google Fonts require external browser connectivity.

## Verification & Tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
ruff check .
bandit -r app
pip-audit -r requirements.txt
node --check app/static/app.js
pytest -v
docker compose config --quiet
```

CI runs these automated checks on every push and pull request via [tests.yml](.github/workflows/tests.yml).

## License

MIT. See [LICENSE](LICENSE).

## Commercial Licensing

Existing MIT-licensed material remains available under the MIT license, including commercial use. Separately designated original proprietary material requires prior written authorization and agreed licensing fees for commercial use, redistribution, resale, or white-label licensing, except as permitted by law or GitHub terms.

For pricing and licensing inquiries, visit [jasonpauledwards.com](https://jasonpauledwards.com/). See [LICENSE](LICENSE) for applicable terms.
