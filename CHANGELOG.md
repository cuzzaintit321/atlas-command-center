# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

### Security
- Replaced all dynamic SQL f-strings with static literal SQL query mappings and escaped `LIKE` wildcard queries.
- Eliminated `innerHTML` and inline `onclick` handlers in `app/static/app.js`, migrating UI rendering to direct DOM construction (`document.createElement` / `Text` nodes) and enforcing `Content-Security-Policy` headers.
- Added strict server-side input type, length, `due_date`, `project_id`, `asset.kind`, `asset.environment`, `condition_field`, and hex `color` validation (preventing CSS injection).
- Added CSV formula neutralization on `/api/meta/export?format=csv` to prevent spreadsheet formula injection.
- Hardened `local_client` loopback detection to reject requests carrying proxy forwarding headers (`X-Forwarded-For`, `X-Real-IP`, `Forwarded`, `Via`) and cross-origin `Origin` headers.
- Added fail-closed startup enforcement when `ATLAS_ENV=production` and `ATLAS_API_KEY` is unset, plus expanded placeholder key rejection.
- Added security response headers, `1 MiB` request body size limit (`413`), sliding-window per-IP rate limiting (`429`), WebSocket connection limits/message bounds, and sanitized `500` error handling.

### Reliability & Operations
- Replaced unclosed `sqlite3.connect` context usage with a dedicated `get_db()` context manager that commits/rolls back and always closes SQLite connections, with `PRAGMA busy_timeout=5000` and `PRAGMA synchronous=NORMAL`.
- Updated `/api/health` to actively probe SQLite (`SELECT 1`), return `503` on database failure, and remain exempt from API key auth for container healthchecks.
- Added graceful WebSocket shutdown cleanup in FastAPI `lifespan` and structured server logging.
- Hardened `Dockerfile` (non-root `atlas` user, `HEALTHCHECK`, `--no-server-header`), `.dockerignore`, and `compose.yaml` (`read_only: true`, `tmpfs`, `pids_limit`, `mem_limit`, explicit `healthcheck`).

### Testing, CI & Documentation
- Expanded `tests/test_app.py` to 12 automated unit, integration, and security regression tests.
- Added `pyproject.toml` and `requirements-dev.txt`; upgraded `.github/workflows/tests.yml` with `ruff`, `bandit`, `pip-audit`, `node --check`, `pytest`, and Docker Compose checks.
- Added `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `docs/ARCHITECTURE.md`, and refreshed `README.md` and `.env.example`.

## [1.0.0] - 2026-12-14

### Added
- Initial release of ATLAS Command Center with FastAPI backend, SQLite WAL persistence, WebSocket real-time refresh, and zero-build vanilla JavaScript SPA (`projects`, `tasks`, `incidents`, `assets`, `automations`, `activity`, `analytics`).
- JSON and zipped CSV export endpoints (`/api/meta/export`).
- Network authentication guard (`ATLAS_API_KEY` via `x-api-key` header and WebSocket first-frame auth using `sessionStorage`).
- Docker and hardened Compose setup (`cap_drop: ALL`, `no-new-privileges`, `init: true`, loopback binding) and GitHub Actions test/build workflow.
- MIT license with reservation notice for future proprietary releases.
