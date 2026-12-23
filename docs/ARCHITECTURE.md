# Architecture Overview

ATLAS Command Center is a local-first operations dashboard structured as a single-service FastAPI application backed by SQLite, WebSockets, and a vanilla JavaScript single-page frontend with no frontend build pipeline.

## System Topology

```text
Browser (SPA: index.html + app.js + style.css)
   │
   ├── HTTP REST (/api/*) ──► Security Middleware (Body Limit, Rate Limit, Origin, Auth, Headers)
   │                             └──► FastAPI Handlers ──► get_db() ──► SQLite (WAL)
   │                                                        │
   │                                                        └──► Automation Engine + Activity Log
   │
   └── WebSocket (/ws) ─────► Origin & Auth Handshake ──► Active Client Registry ◄── Broadcasts
```

## Backend (`app/main.py`)

### Configuration & Startup Lifecycle
- Environment variables (`ATLAS_ENV`, `ATLAS_API_KEY`, `ATLAS_DB`, `ATLAS_RATE_LIMIT_PER_MIN`, `ATLAS_LOG_LEVEL`) configure runtime mode, auth, database location, rate limits, and logging.
- FastAPI `lifespan` validates runtime configuration (failing closed if `ATLAS_ENV=production` without `ATLAS_API_KEY`, or if `ATLAS_API_KEY` matches a known placeholder), initializes the SQLite schema and initial seed data when empty, and closes active WebSocket connections cleanly on shutdown.

### Security Middleware & Auth Boundary
- Enforces a `1 MiB` request body cap (`413 Payload Too Large`) on mutating HTTP methods.
- Exempts `/api/health` from API key auth so container and load balancer probes can verify database connectivity without credentials.
- For all other `/api/*` endpoints:
  - Applies sliding-window per-IP rate limiting (`RATE_LIMIT_PER_MIN` + auth-failure throttling).
  - Validates same-origin `Origin` headers when present.
  - Requires `x-api-key` (`secrets.compare_digest`) when `ATLAS_API_KEY` is configured; otherwise restricts access to direct loopback clients (`127.0.0.1` / `::1`) without proxy forwarding headers (`X-Forwarded-For`, `X-Real-IP`, `Forwarded`, `Via`).
- Injects security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Content-Security-Policy`, and `Cache-Control: no-store` on `/api/*`).
- Sanitizes unexpected exceptions to a generic `500 Internal server error` JSON body while logging full diagnostics server-side.

### Database Layer & Schema
- Connections are managed through the `get_db()` context manager, configuring `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`, and `PRAGMA synchronous=NORMAL`, committing/rolling back transactions and explicitly closing every connection in `finally`.
- All queries use static literal SQL mappings (`LIST_SQL`, `LIST_SEARCH_SQL`, `COUNT_SQL`, `SELECT_ONE_SQL`, `INSERT_SQL`, `UPDATE_SQL`, `DELETE_SQL`, `OVERVIEW_GROUP_SQL`, `EXPORT_SQL`) with parameterized `?` placeholders.
- Core tables:
  - `projects`: Portfolio initiatives with status and validated hex accent color.
  - `tasks`: Kanban work items linked optionally via `project_id` (`ON DELETE SET NULL`), indexed on `status` and `project_id`.
  - `incidents`: Outages and investigations with severity, status, affected service, and resolution notes.
  - `assets`: Infrastructure inventory tracked by kind, host, environment, and health state.
  - `automations`: Event-driven workflow rules (`log`, `set_priority`, `set_status`) with optional exact field matching and execution counters.
  - `activity`: Append-only audit log of `created`, `updated`, `deleted`, and `automation` events, indexed on `created_at`.

### Automation Engine & Live Broadcasts
- `automations_run()` executes enabled rules matching `<entity>.<event>` inside the same SQLite transaction as the triggering `POST` or `PATCH`, with a recursion depth guard (`depth > 0`) to prevent cycles.
- After transaction commit, `broadcast()` notifies connected `/ws` clients (`{"type": "change", ...}`) so open browser tabs refresh immediately.

## Frontend (`app/static/`)

- `index.html`: Semantic dark dashboard shell (`sidebar`, `topbar`, `main`, modal dialog, live toast region).
- `style.css`: Responsive dark theme layout using CSS Grid/Flexbox and mobile breakpoints.
- `app.js`: Single-page state controller and safe DOM builder (`el()`) constructing all views (`overview`, `projects`, `tasks`, `incidents`, `assets`, `automations`, `activity`, `analytics`) via `document.createElement` and `Text` nodes with zero `innerHTML`. Stores optional API key in `sessionStorage` and authenticates WebSocket upgrades via the first frame.

## Container Deployment (`Dockerfile`, `compose.yaml`)

- Multi-layer slim Python 3.12 image running as non-root `atlas` user (`UID/GID 1000`) with `HEALTHCHECK` polling `/api/health`.
- Compose runs with `read_only: true` root filesystem, `/tmp` `tmpfs` mount (`noexec,nosuid,nodev`), `cap_drop: [ALL]`, `no-new-privileges:true`, `init: true`, resource limits (`mem_limit`, `pids_limit`), persistent `./data:/srv/atlas/data` bind mount, and host loopback port binding `127.0.0.1:8181:8000`.
