from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import time
import zipfile
from collections import OrderedDict, deque
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

logging.basicConfig(
    level=os.getenv('ATLAS_LOG_LEVEL', 'INFO').upper(),
    format='%(asctime)s %(levelname)s [%(name)s] %(message)s',
)
logger = logging.getLogger('atlas')

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv('ATLAS_DB', str(ROOT.parent / 'data' / 'atlas.db')))
API_KEY = os.getenv('ATLAS_API_KEY', '')
ATLAS_ENV = os.getenv('ATLAS_ENV', 'development').strip().lower()

PLACEHOLDER_KEYS = frozenset({
    'replace-me-with-a-long-random-secret',
    'changeme',
    'change-me',
    'secret',
    'your-secret-here',
})
if API_KEY in PLACEHOLDER_KEYS:
    raise RuntimeError('Replace the sample ATLAS_API_KEY before starting')


def _parse_positive_int(value: str, default: int) -> int:
    try:
        parsed = int(value)
        return parsed if parsed >= 0 else default
    except ValueError:
        return default


RATE_LIMIT_PER_MIN = _parse_positive_int(os.getenv('ATLAS_RATE_LIMIT_PER_MIN', '120'), 120)
AUTH_FAILURE_LIMIT_PER_MIN = 20
MAX_BODY_BYTES = 1_048_576
MAX_WS_CLIENTS = 100
MAX_WS_MESSAGE_BYTES = 4096

TABLES = ('projects', 'tasks', 'incidents', 'assets', 'automations', 'activity')
MUTABLE_TABLES = ('projects', 'tasks', 'incidents', 'assets', 'automations')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    status TEXT DEFAULT 'active',
    color TEXT DEFAULT '#6d7dff',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    status TEXT DEFAULT 'backlog',
    priority TEXT DEFAULT 'medium',
    assignee TEXT DEFAULT '',
    due_date TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    severity TEXT DEFAULT 'medium',
    status TEXT DEFAULT 'open',
    service TEXT DEFAULT '',
    resolution TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT DEFAULT 'server',
    host TEXT DEFAULT '',
    environment TEXT DEFAULT 'production',
    status TEXT DEFAULT 'healthy',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS automations (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    trigger_event TEXT NOT NULL,
    condition_field TEXT DEFAULT '',
    condition_value TEXT DEFAULT '',
    action TEXT NOT NULL,
    action_value TEXT DEFAULT '',
    enabled INTEGER DEFAULT 1,
    executions INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY,
    entity TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    event TEXT NOT NULL,
    details TEXT DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id);
CREATE INDEX IF NOT EXISTS idx_activity_created ON activity(created_at);
'''

FIELDS: dict[str, set[str]] = {
    'projects': {'name', 'description', 'status', 'color'},
    'tasks': {'title', 'description', 'project_id', 'status', 'priority', 'assignee', 'due_date'},
    'incidents': {'title', 'description', 'severity', 'status', 'service', 'resolution'},
    'assets': {'name', 'kind', 'host', 'environment', 'status', 'notes'},
    'automations': {
        'name',
        'trigger_event',
        'condition_field',
        'condition_value',
        'action',
        'action_value',
        'enabled',
    },
}

MUTABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    'projects': ('name', 'description', 'status', 'color', 'updated_at'),
    'tasks': (
        'title',
        'description',
        'project_id',
        'status',
        'priority',
        'assignee',
        'due_date',
        'updated_at',
    ),
    'incidents': ('title', 'description', 'severity', 'status', 'service', 'resolution', 'updated_at'),
    'assets': ('name', 'kind', 'host', 'environment', 'status', 'notes', 'updated_at'),
    'automations': (
        'name',
        'trigger_event',
        'condition_field',
        'condition_value',
        'action',
        'action_value',
        'enabled',
        'updated_at',
    ),
}

INSERT_COLUMNS: dict[str, tuple[str, ...]] = {
    table: (*cols[:-1], 'created_at', 'updated_at') for table, cols in MUTABLE_COLUMNS.items()
}

REQUIRED = {
    'projects': 'name',
    'tasks': 'title',
    'incidents': 'title',
    'assets': 'name',
    'automations': 'name',
}

DEFAULTS: dict[str, dict[str, Any]] = {
    'projects': {'description': '', 'status': 'active', 'color': '#6d7dff'},
    'tasks': {
        'description': '',
        'project_id': None,
        'status': 'backlog',
        'priority': 'medium',
        'assignee': '',
        'due_date': '',
    },
    'incidents': {'description': '', 'severity': 'medium', 'status': 'open', 'service': '', 'resolution': ''},
    'assets': {'kind': 'server', 'host': '', 'environment': 'production', 'status': 'healthy', 'notes': ''},
    'automations': {'condition_field': '', 'condition_value': '', 'action_value': '', 'enabled': 1},
}

ALLOWED_STATUSES: dict[str, set[str]] = {
    'projects': {'active', 'paused', 'completed', 'archived'},
    'tasks': {'backlog', 'todo', 'in_progress', 'review', 'done'},
    'incidents': {'open', 'investigating', 'mitigated', 'resolved'},
    'assets': {'healthy', 'warning', 'critical', 'offline'},
}
ALLOWED_PRIORITIES = {'low', 'medium', 'high', 'critical'}
ALLOWED_SEVERITIES = {'low', 'medium', 'high', 'critical'}
ALLOWED_ASSET_KINDS = {'server', 'workstation', 'service', 'database', 'network', 'container', 'other'}
ALLOWED_ENVIRONMENTS = {'production', 'development', 'staging', 'testing'}
ALLOWED_TRIGGERS = {
    'tasks.created',
    'tasks.updated',
    'incidents.created',
    'incidents.updated',
    'assets.created',
    'assets.updated',
}
ALLOWED_ACTIONS = {'log', 'set_priority', 'set_status'}
LONG_TEXT_FIELDS = {'description', 'resolution', 'notes'}
HEX_COLOR_RE = re.compile(r'^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$')
CONDITION_FIELD_RE = re.compile(r'^[a-z_]{1,40}$')
DUE_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
CSV_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')

LIST_SQL = {
    'projects': 'SELECT * FROM projects ORDER BY id DESC LIMIT ? OFFSET ?',
    'tasks': 'SELECT * FROM tasks ORDER BY id DESC LIMIT ? OFFSET ?',
    'incidents': 'SELECT * FROM incidents ORDER BY id DESC LIMIT ? OFFSET ?',
    'assets': 'SELECT * FROM assets ORDER BY id DESC LIMIT ? OFFSET ?',
    'automations': 'SELECT * FROM automations ORDER BY id DESC LIMIT ? OFFSET ?',
    'activity': 'SELECT * FROM activity ORDER BY id DESC LIMIT ? OFFSET ?',
}
LIST_SEARCH_SQL = {
    'projects': "SELECT * FROM projects WHERE name LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ? OFFSET ?",
    'tasks': "SELECT * FROM tasks WHERE title LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ? OFFSET ?",
    'incidents': "SELECT * FROM incidents WHERE title LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ? OFFSET ?",
    'assets': "SELECT * FROM assets WHERE name LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ? OFFSET ?",
    'automations': "SELECT * FROM automations WHERE name LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ? OFFSET ?",
}
COUNT_SQL = {
    'projects': 'SELECT COUNT(*) FROM projects',
    'tasks': 'SELECT COUNT(*) FROM tasks',
    'incidents': 'SELECT COUNT(*) FROM incidents',
    'assets': 'SELECT COUNT(*) FROM assets',
    'automations': 'SELECT COUNT(*) FROM automations',
    'activity': 'SELECT COUNT(*) FROM activity',
}
COUNT_SEARCH_SQL = {
    'projects': "SELECT COUNT(*) FROM projects WHERE name LIKE ? ESCAPE '\\'",
    'tasks': "SELECT COUNT(*) FROM tasks WHERE title LIKE ? ESCAPE '\\'",
    'incidents': "SELECT COUNT(*) FROM incidents WHERE title LIKE ? ESCAPE '\\'",
    'assets': "SELECT COUNT(*) FROM assets WHERE name LIKE ? ESCAPE '\\'",
    'automations': "SELECT COUNT(*) FROM automations WHERE name LIKE ? ESCAPE '\\'",
}
SELECT_ONE_SQL = {
    'projects': 'SELECT * FROM projects WHERE id = ?',
    'tasks': 'SELECT * FROM tasks WHERE id = ?',
    'incidents': 'SELECT * FROM incidents WHERE id = ?',
    'assets': 'SELECT * FROM assets WHERE id = ?',
    'automations': 'SELECT * FROM automations WHERE id = ?',
}
INSERT_SQL = {
    'projects': (
        'INSERT INTO projects(name, description, status, color, created_at, updated_at) '
        'VALUES (?, ?, ?, ?, ?, ?)'
    ),
    'tasks': (
        'INSERT INTO tasks(title, description, project_id, status, priority, assignee, '
        'due_date, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)'
    ),
    'incidents': (
        'INSERT INTO incidents(title, description, severity, status, service, resolution, '
        'created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)'
    ),
    'assets': (
        'INSERT INTO assets(name, kind, host, environment, status, notes, created_at, updated_at) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)'
    ),
    'automations': (
        'INSERT INTO automations(name, trigger_event, condition_field, condition_value, '
        'action, action_value, enabled, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)'
    ),
}
UPDATE_SQL = {
    'projects': (
        'UPDATE projects SET name = ?, description = ?, status = ?, color = ?, updated_at = ? '
        'WHERE id = ?'
    ),
    'tasks': (
        'UPDATE tasks SET title = ?, description = ?, project_id = ?, status = ?, priority = ?, '
        'assignee = ?, due_date = ?, updated_at = ? WHERE id = ?'
    ),
    'incidents': (
        'UPDATE incidents SET title = ?, description = ?, severity = ?, status = ?, '
        'service = ?, resolution = ?, updated_at = ? WHERE id = ?'
    ),
    'assets': (
        'UPDATE assets SET name = ?, kind = ?, host = ?, environment = ?, status = ?, '
        'notes = ?, updated_at = ? WHERE id = ?'
    ),
    'automations': (
        'UPDATE automations SET name = ?, trigger_event = ?, condition_field = ?, '
        'condition_value = ?, action = ?, action_value = ?, enabled = ?, updated_at = ? WHERE id = ?'
    ),
}
DELETE_SQL = {
    'projects': 'DELETE FROM projects WHERE id = ?',
    'tasks': 'DELETE FROM tasks WHERE id = ?',
    'incidents': 'DELETE FROM incidents WHERE id = ?',
    'assets': 'DELETE FROM assets WHERE id = ?',
    'automations': 'DELETE FROM automations WHERE id = ?',
}
SET_STATUS_SQL = {
    'tasks': 'UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?',
    'incidents': 'UPDATE incidents SET status = ?, updated_at = ? WHERE id = ?',
    'assets': 'UPDATE assets SET status = ?, updated_at = ? WHERE id = ?',
}
OVERVIEW_GROUP_SQL = {
    'tasks_by_status': (
        'SELECT status AS label, COUNT(*) AS count FROM tasks GROUP BY status ORDER BY count DESC'
    ),
    'tasks_by_priority': (
        'SELECT priority AS label, COUNT(*) AS count FROM tasks GROUP BY priority ORDER BY count DESC'
    ),
    'incidents_by_severity': (
        'SELECT severity AS label, COUNT(*) AS count FROM incidents GROUP BY severity ORDER BY count DESC'
    ),
    'assets_by_status': (
        'SELECT status AS label, COUNT(*) AS count FROM assets GROUP BY status ORDER BY count DESC'
    ),
}
EXPORT_SQL = {
    'projects': 'SELECT * FROM projects ORDER BY id ASC',
    'tasks': 'SELECT * FROM tasks ORDER BY id ASC',
    'incidents': 'SELECT * FROM incidents ORDER BY id ASC',
    'assets': 'SELECT * FROM assets ORDER BY id ASC',
    'automations': 'SELECT * FROM automations ORDER BY id ASC',
    'activity': 'SELECT * FROM activity ORDER BY id ASC',
}

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: blob:; "
    "connect-src 'self' ws: wss:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


class RateLimiter:
    """Sliding-window in-memory rate limiter with bounded bucket storage."""

    def __init__(self, max_keys: int = 10_000) -> None:
        self._max_keys = max_keys
        self._events: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()

    def allow(self, key: tuple[str, str], limit: int, window_seconds: float = 60.0) -> bool:
        if limit <= 0:
            return True
        now_ts = time.monotonic()
        cutoff = now_ts - window_seconds
        bucket = self._events.get(key)
        if bucket is None:
            if len(self._events) >= self._max_keys:
                self._events.popitem(last=False)
            bucket = deque()
            self._events[key] = bucket
        else:
            self._events.move_to_end(key)
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now_ts)
        return True

    def clear(self) -> None:
        self._events.clear()


rate_limiter = RateLimiter()


def now() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA busy_timeout=5000')
    conn.execute('PRAGMA synchronous=NORMAL')
    return conn


@contextmanager
def get_db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize() -> None:
    with get_db() as c:
        c.executescript(SCHEMA)
        if not c.execute('SELECT COUNT(*) FROM projects').fetchone()[0]:
            stamp = now()
            c.execute(
                'INSERT INTO projects(name,description,status,color,created_at,updated_at) '
                'VALUES(?,?,?,?,?,?)',
                (
                    'Infrastructure Modernization',
                    'Servers, automation and deployment reliability',
                    'active',
                    '#7c8cff',
                    stamp,
                    stamp,
                ),
            )
            c.execute(
                'INSERT INTO projects(name,description,status,color,created_at,updated_at) '
                'VALUES(?,?,?,?,?,?)',
                (
                    'Product Launch',
                    'Plan, build, test and ship new products',
                    'active',
                    '#3cd6b7',
                    stamp,
                    stamp,
                ),
            )
            c.executemany(
                'INSERT INTO tasks(title,description,project_id,status,priority,assignee,due_date,'
                'created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                [
                    (
                        'Harden reverse proxy',
                        'Review TLS and security headers',
                        1,
                        'in_progress',
                        'high',
                        'Operations',
                        '',
                        stamp,
                        stamp,
                    ),
                    (
                        'Deploy monitoring agents',
                        'Track CPU, RAM and disk status',
                        1,
                        'review',
                        'medium',
                        'Engineering',
                        '',
                        stamp,
                        stamp,
                    ),
                    (
                        'Write release checklist',
                        'Document rollbacks and verification',
                        2,
                        'todo',
                        'medium',
                        'Product',
                        '',
                        stamp,
                        stamp,
                    ),
                    (
                        'Validate backups',
                        'Perform restore rehearsal',
                        1,
                        'done',
                        'critical',
                        'Operations',
                        '',
                        stamp,
                        stamp,
                    ),
                    (
                        'Plan launch milestones',
                        'Coordinate engineering and content',
                        2,
                        'backlog',
                        'low',
                        'Product',
                        '',
                        stamp,
                        stamp,
                    ),
                ],
            )
            c.executemany(
                'INSERT INTO assets(name,kind,host,environment,status,notes,created_at,updated_at) '
                'VALUES(?,?,?,?,?,?,?,?)',
                [
                    (
                        'Primary Linux Server',
                        'server',
                        'yeet',
                        'production',
                        'healthy',
                        'Ubuntu host',
                        stamp,
                        stamp,
                    ),
                    (
                        'Development Workstation',
                        'workstation',
                        'xps-8940',
                        'development',
                        'healthy',
                        'Fedora desktop',
                        stamp,
                        stamp,
                    ),
                    (
                        'Public Reverse Proxy',
                        'service',
                        'caddy',
                        'production',
                        'warning',
                        'Verify certificate renewals',
                        stamp,
                        stamp,
                    ),
                ],
            )
            c.execute(
                'INSERT INTO incidents(title,description,severity,status,service,created_at,updated_at) '
                'VALUES(?,?,?,?,?,?,?)',
                (
                    'Reverse proxy latency spike',
                    'Intermittent slow requests during peak traffic',
                    'medium',
                    'investigating',
                    'Caddy',
                    stamp,
                    stamp,
                ),
            )
            c.execute(
                'INSERT INTO automations(name,trigger_event,condition_field,condition_value,'
                'action,action_value,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                (
                    'Escalate critical incidents',
                    'incidents.created',
                    'severity',
                    'critical',
                    'set_priority',
                    '',
                    stamp,
                    stamp,
                ),
            )


class Payload(BaseModel):
    data: dict[str, Any] = Field(default_factory=dict)


clients: set[WebSocket] = set()


async def broadcast(payload: dict[str, Any]) -> None:
    dead: list[WebSocket] = []
    for ws in list(clients):
        try:
            await ws.send_json(payload)
        except (WebSocketDisconnect, RuntimeError, OSError):
            dead.append(ws)
    for ws in dead:
        clients.discard(ws)


def require_table(table: str) -> None:
    if table not in FIELDS:
        raise HTTPException(404, 'Unknown collection')


def _validate_field_types_and_lengths(table: str, cleaned: dict[str, Any]) -> None:
    for key, value in list(cleaned.items()):
        if table == 'tasks' and key == 'project_id':
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
                raise HTTPException(422, 'project_id must be a positive integer or null')
            continue
        if table == 'automations' and key == 'enabled':
            if isinstance(value, bool):
                cleaned[key] = int(value)
            elif isinstance(value, int) and value in (0, 1):
                cleaned[key] = value
            else:
                raise HTTPException(422, 'enabled must be 0 or 1')
            continue
        if not isinstance(value, str):
            raise HTTPException(422, f'{key} must be a string')
        max_len = 5000 if key in LONG_TEXT_FIELDS else 255
        if len(value) > max_len:
            raise HTTPException(422, f'{key} exceeds maximum length of {max_len}')


def validate(table: str, data: dict[str, Any], creation: bool = False) -> dict[str, Any]:
    require_table(table)
    if not isinstance(data, dict):
        raise HTTPException(422, 'data must be an object')
    invalid = set(data) - FIELDS[table]
    if invalid:
        raise HTTPException(422, f'Unknown fields: {", ".join(sorted(invalid))}')

    cleaned = dict(data)
    _validate_field_types_and_lengths(table, cleaned)

    req_field = REQUIRED[table]
    if (creation or req_field in cleaned) and not str(cleaned.get(req_field, '')).strip():
        raise HTTPException(422, f'{req_field} is required')

    if 'status' in cleaned and table in ALLOWED_STATUSES and cleaned['status'] not in ALLOWED_STATUSES[table]:
        raise HTTPException(422, 'Invalid status')
    if table == 'projects' and 'color' in cleaned:
        color = cleaned['color'].strip()
        if not color:
            cleaned['color'] = '#6d7dff'
        elif not HEX_COLOR_RE.match(color):
            raise HTTPException(422, 'Invalid color (expected hex format #rrggbb)')
        else:
            cleaned['color'] = color
    if table == 'tasks':
        if 'priority' in cleaned and cleaned['priority'] not in ALLOWED_PRIORITIES:
            raise HTTPException(422, 'Invalid priority')
        if cleaned.get('due_date'):
            if not DUE_DATE_RE.match(cleaned['due_date']):
                raise HTTPException(422, 'Invalid due_date (expected YYYY-MM-DD)')
            try:
                datetime.strptime(cleaned['due_date'], '%Y-%m-%d')
            except ValueError:
                raise HTTPException(422, 'Invalid due_date calendar date') from None
    if table == 'incidents' and 'severity' in cleaned and cleaned['severity'] not in ALLOWED_SEVERITIES:
        raise HTTPException(422, 'Invalid severity')
    if table == 'assets':
        if 'kind' in cleaned and cleaned['kind'] not in ALLOWED_ASSET_KINDS:
            raise HTTPException(422, 'Invalid asset kind')
        if 'environment' in cleaned and cleaned['environment'] not in ALLOWED_ENVIRONMENTS:
            raise HTTPException(422, 'Invalid environment')
    if table == 'automations':
        if creation and not cleaned.get('trigger_event'):
            raise HTTPException(422, 'trigger_event is required')
        if creation and not cleaned.get('action'):
            raise HTTPException(422, 'action is required')
        if 'trigger_event' in cleaned and cleaned['trigger_event'] not in ALLOWED_TRIGGERS:
            raise HTTPException(422, 'Invalid trigger')
        if 'action' in cleaned and cleaned['action'] not in ALLOWED_ACTIONS:
            raise HTTPException(422, 'Invalid action')
        if 'condition_field' in cleaned and cleaned['condition_field'] and not CONDITION_FIELD_RE.match(
            cleaned['condition_field']
        ):
            raise HTTPException(422, 'Invalid condition_field')
    return cleaned


def log(
    c: sqlite3.Connection,
    entity: str,
    entity_id: int,
    event: str,
    details: dict[str, Any] | None = None,
) -> None:
    c.execute(
        'INSERT INTO activity(entity,entity_id,event,details,created_at) VALUES(?,?,?,?,?)',
        (entity, entity_id, event, json.dumps(details or {}), now()),
    )


def automations_run(
    c: sqlite3.Connection,
    entity: str,
    event: str,
    row: dict[str, Any],
    depth: int = 0,
) -> list[dict[str, Any]]:
    if depth > 0:
        return []
    triggered: list[dict[str, Any]] = []
    rules = c.execute(
        'SELECT * FROM automations WHERE enabled = 1 AND trigger_event = ?',
        (f'{entity}.{event}',),
    ).fetchall()
    for rule in rules:
        r = dict(rule)
        if r['condition_field'] and str(row.get(r['condition_field'], '')) != r['condition_value']:
            continue
        effect: dict[str, Any] = {'rule': r['name'], 'action': r['action']}
        if r['action'] == 'set_priority' and entity == 'tasks':
            value = r['action_value'] if r['action_value'] in ALLOWED_PRIORITIES else 'critical'
            c.execute('UPDATE tasks SET priority = ?, updated_at = ? WHERE id = ?', (value, now(), row['id']))
            effect['value'] = value
        elif (
            r['action'] == 'set_status'
            and entity in SET_STATUS_SQL
            and r['action_value'] in ALLOWED_STATUSES.get(entity, set())
        ):
            c.execute(SET_STATUS_SQL[entity], (r['action_value'], now(), row['id']))
            effect['value'] = r['action_value']
        c.execute('UPDATE automations SET executions = executions + 1 WHERE id = ?', (r['id'],))
        log(c, entity, row['id'], 'automation', effect)
        triggered.append(effect)
    return triggered


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if API_KEY in PLACEHOLDER_KEYS:
        raise RuntimeError('Replace the sample ATLAS_API_KEY before starting')
    if ATLAS_ENV == 'production' and not API_KEY:
        raise RuntimeError('ATLAS_API_KEY must be set when ATLAS_ENV=production')
    initialize()
    logger.info('Atlas Command Center started (env=%s, auth_enabled=%s)', ATLAS_ENV, bool(API_KEY))
    try:
        yield
    finally:
        for ws in list(clients):
            with suppress(WebSocketDisconnect, RuntimeError, OSError):
                await ws.close(code=1001)
            clients.discard(ws)
        logger.info('Atlas Command Center shutdown complete')


app = FastAPI(title='Atlas Command Center', version='1.0.0', lifespan=lifespan)


def _same_origin_header(origin: str | None, host: str | None) -> bool:
    if not origin:
        return True
    if not host:
        return False
    parsed = urlsplit(origin)
    return parsed.scheme in ('http', 'https') and parsed.netloc.lower() == host.lower()


def local_client(connection: Request | WebSocket) -> bool:
    if not connection.client or connection.client.host not in ('127.0.0.1', '::1'):
        return False
    if connection.url.hostname not in ('localhost', '127.0.0.1', '::1'):
        return False
    for proxy_header in ('x-forwarded-for', 'x-real-ip', 'forwarded', 'via'):
        if proxy_header in connection.headers:
            return False
    if connection.headers.get('sec-fetch-site') in ('cross-site', 'same-site'):
        return False
    return _same_origin_header(connection.headers.get('origin'), connection.headers.get('host'))


def _apply_security_headers(response: Any, path: str) -> None:
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    if path not in ('/docs', '/redoc', '/openapi.json'):
        response.headers.setdefault('Content-Security-Policy', CSP_POLICY)
    if path.startswith('/api/'):
        response.headers.setdefault('Cache-Control', 'no-store')


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, _exc: Exception) -> JSONResponse:
    logger.exception('Unhandled exception for %s %s', request.method, request.url.path)
    resp = JSONResponse({'detail': 'Internal server error'}, status_code=500)
    _apply_security_headers(resp, request.url.path)
    return resp


@app.middleware('http')
async def security_middleware(request: Request, call_next):
    path = request.url.path
    client_ip = request.client.host if request.client else 'unknown'

    if request.method in ('POST', 'PATCH', 'PUT'):
        content_length = request.headers.get('content-length')
        if content_length is not None:
            try:
                if int(content_length) > MAX_BODY_BYTES:
                    resp = JSONResponse({'detail': 'Payload too large'}, status_code=413)
                    _apply_security_headers(resp, path)
                    return resp
            except ValueError:
                resp = JSONResponse({'detail': 'Invalid Content-Length header'}, status_code=400)
                _apply_security_headers(resp, path)
                return resp
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            resp = JSONResponse({'detail': 'Payload too large'}, status_code=413)
            _apply_security_headers(resp, path)
            return resp

    if path.startswith('/api/') and path != '/api/health':
        if not rate_limiter.allow((client_ip, 'api'), RATE_LIMIT_PER_MIN):
            resp = JSONResponse({'detail': 'Rate limit exceeded'}, status_code=429)
            _apply_security_headers(resp, path)
            return resp

        if not _same_origin_header(request.headers.get('origin'), request.headers.get('host')):
            resp = JSONResponse({'detail': 'Origin not allowed'}, status_code=403)
            _apply_security_headers(resp, path)
            return resp

        if not API_KEY and not local_client(request):
            resp = JSONResponse({'detail': 'Set ATLAS_API_KEY for network access'}, status_code=403)
            _apply_security_headers(resp, path)
            return resp

        if API_KEY:
            supplied_key = request.headers.get('x-api-key', '')
            if not secrets.compare_digest(supplied_key.encode(), API_KEY.encode()):
                if not rate_limiter.allow((client_ip, 'auth_fail'), AUTH_FAILURE_LIMIT_PER_MIN):
                    resp = JSONResponse({'detail': 'Too many authentication failures'}, status_code=429)
                else:
                    logger.warning('Rejected unauthorized API request from %s to %s', client_ip, path)
                    resp = JSONResponse({'detail': 'Unauthorized'}, status_code=401)
                _apply_security_headers(resp, path)
                return resp

    try:
        response = await call_next(request)
    except Exception:
        logger.exception('Unhandled middleware error for %s %s', request.method, path)
        response = JSONResponse({'detail': 'Internal server error'}, status_code=500)
    _apply_security_headers(response, path)
    return response


@app.get('/api/health')
def health() -> dict[str, str]:
    try:
        with get_db() as c:
            c.execute('SELECT 1').fetchone()
    except (sqlite3.Error, OSError):
        logger.exception('Healthcheck database probe failed')
        raise HTTPException(status_code=503, detail='Database unavailable') from None
    return {'status': 'ok', 'database': 'ok', 'version': '1.0.0', 'time': now()}


def _escape_like(value: str) -> str:
    return value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


@app.get('/api/{table}')
def listing(
    table: str,
    q: str = Query('', max_length=200),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    if table not in TABLES:
        raise HTTPException(404, 'Unknown collection')
    with get_db() as c:
        if table == 'activity' or not q:
            rows = c.execute(LIST_SQL[table], (limit, offset)).fetchall()
            total = c.execute(COUNT_SQL[table]).fetchone()[0]
        else:
            pattern = f'%{_escape_like(q)}%'
            rows = c.execute(LIST_SEARCH_SQL[table], (pattern, limit, offset)).fetchall()
            total = c.execute(COUNT_SEARCH_SQL[table], (pattern,)).fetchone()[0]
        return {'items': [dict(x) for x in rows], 'total': total}


@app.post('/api/{table}', status_code=201)
async def create(table: str, payload: Payload) -> dict[str, Any]:
    data = validate(table, payload.data, creation=True)
    merged = {**DEFAULTS[table], **data}
    stamp = now()
    merged['created_at'] = stamp
    merged['updated_at'] = stamp
    cols = INSERT_COLUMNS[table]
    with get_db() as c:
        try:
            cur = c.execute(INSERT_SQL[table], [merged[col] for col in cols])
        except sqlite3.IntegrityError:
            raise HTTPException(422, 'Invalid reference or constraint violation') from None
        row = dict(c.execute(SELECT_ONE_SQL[table], (cur.lastrowid,)).fetchone())
        log(c, table, row['id'], 'created', row)
        automations_run(c, table, 'created', row)
        row = dict(c.execute(SELECT_ONE_SQL[table], (row['id'],)).fetchone())
    await broadcast({'type': 'change', 'entity': table, 'event': 'created', 'id': row['id']})
    return row


@app.patch('/api/{table}/{record_id}')
async def update(table: str, record_id: int, payload: Payload) -> dict[str, Any]:
    data = validate(table, payload.data)
    if not data:
        raise HTTPException(422, 'No fields provided')
    data['updated_at'] = now()
    cols = MUTABLE_COLUMNS[table]
    with get_db() as c:
        existing = c.execute(SELECT_ONE_SQL[table], (record_id,)).fetchone()
        if not existing:
            raise HTTPException(404, 'Not found')
        merged = {**dict(existing), **data}
        try:
            c.execute(UPDATE_SQL[table], [merged[col] for col in cols] + [record_id])
        except sqlite3.IntegrityError:
            raise HTTPException(422, 'Invalid reference or constraint violation') from None
        row = dict(c.execute(SELECT_ONE_SQL[table], (record_id,)).fetchone())
        log(c, table, record_id, 'updated', data)
        automations_run(c, table, 'updated', row)
        row = dict(c.execute(SELECT_ONE_SQL[table], (record_id,)).fetchone())
    await broadcast({'type': 'change', 'entity': table, 'event': 'updated', 'id': record_id})
    return row


@app.delete('/api/{table}/{record_id}')
async def delete(table: str, record_id: int) -> dict[str, bool]:
    require_table(table)
    with get_db() as c:
        if not c.execute(SELECT_ONE_SQL[table], (record_id,)).fetchone():
            raise HTTPException(404, 'Not found')
        c.execute(DELETE_SQL[table], (record_id,))
        log(c, table, record_id, 'deleted')
    await broadcast({'type': 'change', 'entity': table, 'event': 'deleted', 'id': record_id})
    return {'deleted': True}


@app.get('/api/meta/overview')
def overview() -> dict[str, Any]:
    with get_db() as c:
        counts = {t: c.execute(COUNT_SQL[t]).fetchone()[0] for t in FIELDS}
        grouped = {
            key: [dict(x) for x in c.execute(sql).fetchall()]
            for key, sql in OVERVIEW_GROUP_SQL.items()
        }
        recent_activity = [
            dict(x) for x in c.execute('SELECT * FROM activity ORDER BY id DESC LIMIT 12').fetchall()
        ]
        completed_tasks = c.execute("SELECT COUNT(*) FROM tasks WHERE status = 'done'").fetchone()[0]
        open_incidents = c.execute("SELECT COUNT(*) FROM incidents WHERE status != 'resolved'").fetchone()[0]
        return {
            'counts': counts,
            **grouped,
            'recent_activity': recent_activity,
            'completed_tasks': completed_tasks,
            'open_incidents': open_incidents,
        }


def sanitize_csv_cell(value: Any) -> Any:
    if isinstance(value, str):
        stripped = value.lstrip(' ')
        if value.startswith(CSV_FORMULA_PREFIXES) or stripped.startswith(CSV_FORMULA_PREFIXES):
            return "'" + value
    return value


@app.get('/api/meta/export')
def export_data(format: str = 'json'):
    with get_db() as c:
        data = {t: [dict(x) for x in c.execute(EXPORT_SQL[t]).fetchall()] for t in TABLES}
    if format == 'json':
        return data
    if format == 'csv':
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as archive:
            for table, rows in data.items():
                out = io.StringIO()
                writer = csv.DictWriter(out, fieldnames=(list(rows[0]) if rows else ['id']))
                writer.writeheader()
                for row in rows:
                    writer.writerow({k: sanitize_csv_cell(v) for k, v in row.items()})
                archive.writestr(f'{table}.csv', out.getvalue())
        buf.seek(0)
        return StreamingResponse(
            buf,
            media_type='application/zip',
            headers={'Content-Disposition': 'attachment; filename=atlas-export.zip'},
        )
    raise HTTPException(422, 'Unsupported format')


@app.websocket('/ws')
async def websocket(ws: WebSocket) -> None:
    origin = ws.headers.get('origin')
    if not _same_origin_header(origin, ws.headers.get('host')):
        await ws.close(code=1008)
        return
    if not API_KEY and not local_client(ws):
        await ws.close(code=1008)
        return
    if len(clients) >= MAX_WS_CLIENTS:
        await ws.close(code=1013)
        return

    await ws.accept()
    if API_KEY:
        try:
            supplied = await asyncio.wait_for(ws.receive_text(), timeout=5)
            if len(supplied) > MAX_WS_MESSAGE_BYTES or not secrets.compare_digest(
                supplied.encode(), API_KEY.encode()
            ):
                await ws.close(code=1008)
                return
        except TimeoutError:
            await ws.close(code=1008)
            return
        except WebSocketDisconnect:
            return

    clients.add(ws)
    try:
        while True:
            data = await ws.receive_text()
            if len(data) <= MAX_WS_MESSAGE_BYTES and data == 'ping':
                await ws.send_text('pong')
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(ws)


app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')


@app.get('/')
def index() -> FileResponse:
    return FileResponse(ROOT / 'static' / 'index.html')
