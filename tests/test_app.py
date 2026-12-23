import csv
import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import main


@pytest.fixture(autouse=True)
def _reset_state(tmp_path, monkeypatch):
    main.rate_limiter.clear()
    main.clients.clear()
    monkeypatch.setattr(main, 'DB_PATH', tmp_path / 'test.db')
    monkeypatch.setattr(main, 'API_KEY', '')
    monkeypatch.setattr(main, 'ATLAS_ENV', 'development')
    monkeypatch.setattr(main, 'RATE_LIMIT_PER_MIN', 120)
    yield
    main.rate_limiter.clear()
    main.clients.clear()


def test_crud_and_automation():
    with TestClient(main.app, base_url='http://localhost', client=('127.0.0.1', 50000)) as client:
        r = client.get('/api/health')
        assert r.status_code == 200
        assert r.json()['database'] == 'ok'

        overview = client.get('/api/meta/overview').json()
        assert overview['counts']['projects'] >= 2

        proj = client.post('/api/projects', json={'data': {'name': 'Ops Upgrade', 'color': '#12abef'}})
        assert proj.status_code == 201
        project_id = proj.json()['id']

        r = client.post(
            '/api/tasks',
            json={'data': {'title': 'Automated test task', 'priority': 'low', 'project_id': project_id}},
        )
        assert r.status_code == 201, r.text
        task = r.json()
        assert task['status'] == 'backlog'

        patched = client.patch(f"/api/tasks/{task['id']}", json={'data': {'status': 'done'}})
        assert patched.status_code == 200
        assert patched.json()['status'] == 'done'
        assert client.get('/api/tasks?q=Automated').json()['total'] == 1

        rule = client.post(
            '/api/automations',
            json={
                'data': {
                    'name': 'Critical priority rule',
                    'trigger_event': 'tasks.created',
                    'condition_field': 'status',
                    'condition_value': 'todo',
                    'action': 'set_priority',
                    'action_value': 'critical',
                }
            },
        )
        assert rule.status_code == 201, rule.text

        status_rule = client.post(
            '/api/automations',
            json={
                'data': {
                    'name': 'Escalate critical incident',
                    'trigger_event': 'incidents.created',
                    'condition_field': 'severity',
                    'condition_value': 'critical',
                    'action': 'set_status',
                    'action_value': 'investigating',
                }
            },
        )
        assert status_rule.status_code == 201, status_rule.text

        result = client.post(
            '/api/tasks',
            json={'data': {'title': 'Trigger rule', 'status': 'todo', 'priority': 'low'}},
        )
        assert result.status_code == 201, result.text
        assert result.json()['priority'] == 'critical'

        inc = client.post(
            '/api/incidents',
            json={'data': {'title': 'DB failover', 'severity': 'critical', 'status': 'open'}},
        )
        assert inc.status_code == 201
        assert inc.json()['status'] == 'investigating'

        asset = client.post(
            '/api/assets',
            json={'data': {'name': 'Edge Node', 'kind': 'server', 'environment': 'production'}},
        )
        assert asset.status_code == 201

        assert client.get('/api/meta/export').json()['tasks']
        assert client.get('/api/meta/export?format=csv').headers['content-type'] == 'application/zip'
        assert client.delete(f"/api/tasks/{task['id']}").json()['deleted']
        assert client.patch('/api/tasks/999999', json={'data': {'status': 'done'}}).status_code == 404
        assert client.post('/api/tasks', json={'data': {'title': 'X', 'evil': 'oops'}}).status_code == 422


def test_live_auth(monkeypatch):
    with TestClient(main.app) as client:
        assert client.get('/api/tasks').status_code == 403
        monkeypatch.setattr(main, 'API_KEY', 'example')
        assert client.get('/api/tasks').status_code == 401
        assert client.get('/api/tasks', headers={'x-api-key': 'example'}).status_code == 200
        with client.websocket_connect('/ws') as ws:
            ws.send_text('example')
            ws.send_text('ping')
            assert ws.receive_text() == 'pong'
        with client.websocket_connect('/ws') as ws:
            ws.send_text('wrong')
            assert ws.receive()['code'] == 1008


def test_health_exempt_and_db_failure_returns_503(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'API_KEY', 'strong-test-secret-key')
    with TestClient(main.app) as client:
        resp = client.get('/api/health')
        assert resp.status_code == 200
        assert resp.json()['database'] == 'ok'

        blocker = tmp_path / 'not_a_dir'
        blocker.write_text('x', encoding='utf-8')
        monkeypatch.setattr(main, 'DB_PATH', blocker / 'atlas.db')
        fail_resp = client.get('/api/health')
        assert fail_resp.status_code == 503
        assert fail_resp.json() == {'detail': 'Database unavailable'}


def test_production_fail_closed_without_api_key(monkeypatch):
    monkeypatch.setattr(main, 'ATLAS_ENV', 'production')
    monkeypatch.setattr(main, 'API_KEY', '')
    with pytest.raises(RuntimeError, match='ATLAS_API_KEY'), TestClient(main.app):
        pass


def test_proxy_headers_and_origin_csrf_rejected(monkeypatch):
    with TestClient(main.app, base_url='http://localhost', client=('127.0.0.1', 50000)) as client:
        r = client.get('/api/tasks', headers={'X-Forwarded-For': '198.51.100.25'})
        assert r.status_code == 403

        r2 = client.get('/api/tasks', headers={'Sec-Fetch-Site': 'cross-site'})
        assert r2.status_code == 403

        r3 = client.post(
            '/api/tasks',
            json={'data': {'title': 'CSRF attempt'}},
            headers={'Origin': 'https://evil.example'},
        )
        assert r3.status_code == 403

        monkeypatch.setattr(main, 'API_KEY', 'secret-token')
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect('/ws', headers={'Origin': 'https://evil.example'}),
        ):
            pass


def test_input_validation_and_css_injection_blocked():
    with TestClient(main.app, base_url='http://localhost', client=('127.0.0.1', 50000)) as client:
        # CSS injection blocked on project color
        r = client.post(
            '/api/projects',
            json={'data': {'name': 'Bad color', 'color': '#fff;background:url(https://evil.example)'}},
        )
        assert r.status_code == 422

        # Non-string / oversized / blank / invalid formats rejected cleanly
        assert client.post('/api/tasks', json={'data': {'title': {'nested': 1}}}).status_code == 422
        assert client.post('/api/tasks', json={'data': {'title': 'A' * 300}}).status_code == 422
        assert (
            client.post('/api/tasks', json={'data': {'title': 'Valid', 'due_date': '2026-02-30'}}).status_code
            == 422
        )
        assert client.post('/api/tasks', json={'data': {'title': 'Valid', 'project_id': -5}}).status_code == 422
        assert client.post('/api/tasks', json={'data': {'title': 'Valid', 'project_id': True}}).status_code == 422
        assert (
            client.post('/api/tasks', json={'data': {'title': 'Valid', 'project_id': 999999}}).status_code == 422
        )
        assert (
            client.post('/api/assets', json={'data': {'name': 'Box', 'kind': 'invalid_kind'}}).status_code == 422
        )
        assert (
            client.post(
                '/api/assets',
                json={'data': {'name': 'Box', 'environment': 'invalid_env'}},
            ).status_code
            == 422
        )
        assert client.post('/api/automations', json={'data': {'name': 'Missing fields'}}).status_code == 422
        assert (
            client.post(
                '/api/automations',
                json={
                    'data': {
                        'name': 'Bad cond',
                        'trigger_event': 'tasks.created',
                        'action': 'log',
                        'condition_field': 'status;DROP',
                    }
                },
            ).status_code
            == 422
        )

        created = client.post('/api/tasks', json={'data': {'title': 'Good task'}}).json()
        assert client.patch(f"/api/tasks/{created['id']}", json={'data': {'title': '   '}}).status_code == 422


def test_csv_formula_injection_sanitized():
    with TestClient(main.app, base_url='http://localhost', client=('127.0.0.1', 50000)) as client:
        payloads = [
            '=cmd|"/C calc"!A0',
            '  +SUM(1,2)',
            '@HYPERLINK("https://evil.example")',
            '-1+1',
            '\t=1',
        ]
        for idx, val in enumerate(payloads):
            res = client.post(
                '/api/tasks',
                json={'data': {'title': val, 'description': f'desc {idx}'}},
            )
            assert res.status_code == 201

        json_export = client.get('/api/meta/export?format=json').json()
        exported_titles = [t['title'] for t in json_export['tasks']]
        for val in payloads:
            assert val in exported_titles

        csv_resp = client.get('/api/meta/export?format=csv')
        assert csv_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(csv_resp.content)) as zf:
            text = zf.read('tasks.csv').decode('utf-8')
        rows = list(csv.DictReader(io.StringIO(text)))
        sanitized_titles = [row['title'] for row in rows if 'desc ' in row['description']]
        assert len(sanitized_titles) == len(payloads)
        for title in sanitized_titles:
            assert title.startswith("'")


def test_like_wildcard_escaping():
    with TestClient(main.app, base_url='http://localhost', client=('127.0.0.1', 50000)) as client:
        assert client.post('/api/tasks', json={'data': {'title': '100% done'}}).status_code == 201
        assert client.post('/api/tasks', json={'data': {'title': '1000 done'}}).status_code == 201
        res = client.get('/api/tasks', params={'q': '100%'}).json()
        assert res['total'] == 1
        assert res['items'][0]['title'] == '100% done'


def test_security_headers_and_body_size_limit():
    with TestClient(main.app, base_url='http://localhost', client=('127.0.0.1', 50000)) as client:
        page = client.get('/')
        assert page.status_code == 200
        assert page.headers['x-content-type-options'] == 'nosniff'
        assert page.headers['x-frame-options'] == 'DENY'
        assert "script-src 'self'" in page.headers['content-security-policy']

        api_resp = client.get('/api/tasks')
        assert api_resp.status_code == 200
        assert api_resp.headers['cache-control'] == 'no-store'

        oversized = '{"data":{"title":"' + ('x' * (main.MAX_BODY_BYTES + 100)) + '"}}'
        too_big = client.post('/api/tasks', content=oversized, headers={'Content-Type': 'application/json'})
        assert too_big.status_code == 413


def test_rate_limiting(monkeypatch):
    monkeypatch.setattr(main, 'RATE_LIMIT_PER_MIN', 5)
    with TestClient(main.app, base_url='http://localhost', client=('127.0.0.1', 50000)) as client:
        for _ in range(5):
            assert client.get('/api/tasks').status_code == 200
        limited = client.get('/api/tasks')
        assert limited.status_code == 429
        assert limited.json()['detail'] == 'Rate limit exceeded'


def test_unhandled_error_sanitized(monkeypatch):
    with TestClient(
        main.app,
        base_url='http://localhost',
        client=('127.0.0.1', 50000),
        raise_server_exceptions=False,
    ) as client:
        def boom():
            raise RuntimeError('secret internal path /var/lib/atlas/secret.db')

        monkeypatch.setattr(main, 'get_db', boom)
        resp = client.get('/api/tasks')
        assert resp.status_code == 500
        assert resp.json() == {'detail': 'Internal server error'}
        assert 'secret.db' not in resp.text


def test_static_frontend_xss_safety():
    static_dir = Path(__file__).resolve().parent.parent / 'app' / 'static'
    app_js = (static_dir / 'app.js').read_text(encoding='utf-8')
    index_html = (static_dir / 'index.html').read_text(encoding='utf-8')
    assert 'innerHTML' not in app_js
    assert 'localStorage' not in app_js
    assert 'onclick=' not in index_html
