from fastapi.testclient import TestClient

from flowpilot.api import create_app
from flowpilot.store import Store
from flowpilot.worker import process_one


def test_overview_and_filter(tmp_path, monkeypatch):
    monkeypatch.delenv('FLOWPILOT_API_KEY', raising=False)
    monkeypatch.delenv('LLM_API_KEY', raising=False)
    store = Store(str(tmp_path / 'queue.db'))
    first = store.submit('first', {'text': 'refund: private ticket'})
    assert process_one(store)
    second = store.submit('second', {'text': 'another private ticket'})
    client = TestClient(create_app(store))
    response = client.get('/v1/overview')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    data = response.json()
    assert data['total'] == 2
    assert data['counts'] == {
        'queued': 1, 'running': 0, 'succeeded': 1, 'failed': 0,
    }
    assert [job['id'] for job in data['jobs']] == [second['id'], first['id']]
    assert data['jobs'][1]['queue'] == 'finance'
    assert 'private ticket' not in response.text
    assert 'summary' not in data['jobs'][1]
    filtered = client.get('/v1/overview?status=succeeded&limit=1').json()
    assert filtered['total'] == 2
    assert len(filtered['jobs']) == 1
    assert filtered['jobs'][0]['id'] == first['id']
    assert client.get('/v1/overview?limit=101').status_code == 422
    assert client.get('/v1/overview?status=unknown').status_code == 422


def test_dashboard_assets_and_auth(tmp_path, monkeypatch):
    key = 'x' * 32
    monkeypatch.setenv('FLOWPILOT_API_KEY', key)
    client = TestClient(create_app(Store(str(tmp_path / 'queue.db'))))
    page = client.get('/dashboard')
    assert page.status_code == 200
    assert 'Workflow operations' in page.text
    assert "script-src 'self'" in page.headers['content-security-policy']
    assert key not in page.text
    assert client.get('/dashboard/assets/app.js').status_code == 200
    assert client.get('/dashboard/assets/style.css').status_code == 200
    assert client.get('/v1/overview').status_code == 401
    assert client.get('/v1/overview', headers={'X-API-Key': 'wrong'}).status_code == 401
    response = client.get('/v1/overview', headers={'X-API-Key': key})
    assert response.status_code == 200
    assert response.json()['total'] == 0


def test_usage_dashboard_values(tmp_path, monkeypatch):
    monkeypatch.setenv('FLOWPILOT_API_KEY', 'x' * 32)
    store = Store(str(tmp_path / 'queue.db'))
    job = store.submit('first', {'text': 'private ticket'})
    claimed = store.claim()
    store.record_usage(claimed, 'openai:test', 120, 40, 100000)
    client = TestClient(create_app(store))
    page = client.get('/dashboard')
    for field in ('attempts', 'input', 'output', 'cost', 'coverage'):
        assert f'id="usage-{field}"' in page.text
    headers = {'X-API-Key': 'x' * 32}
    assert client.get('/v1/usage').status_code == 401
    response = client.get('/v1/usage', headers=headers)
    assert response.json() == {
        'attempts': 1, 'attempts_with_tokens': 1, 'attempts_with_cost': 1,
        'input_tokens': 120, 'output_tokens': 40, 'estimated_cost_nanos': 100000,
    }
    assert 'private ticket' not in response.text
    assert job['id'] not in response.text
