import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from flowpilot.api import create_app
from flowpilot.auth import token_hash
from flowpilot.store import Store
from flowpilot.worker import process_one

REGISTRATION_KEY = 'synthetic-registration-key-for-tests'
PASSWORD = 'correct-horse-battery-staple'


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setenv('FLOWPILOT_AUTH_MODE', 'accounts')
    monkeypatch.setenv('FLOWPILOT_REGISTRATION_KEY', REGISTRATION_KEY)
    monkeypatch.delenv('FLOWPILOT_API_KEY', raising=False)
    monkeypatch.setenv('LLM_PROVIDER', 'rules')
    store = Store(str(tmp_path / 'queue.db'))
    with TestClient(create_app(store)) as client:
        yield client, store


def register(client, email):
    response = client.post('/auth/register', json={'email': email, 'password': PASSWORD},
                           headers={'X-Registration-Key': REGISTRATION_KEY})
    assert response.status_code == 201
    return response.json()['id']


def login(client, email):
    response = client.post('/auth/login', json={'email': email, 'password': PASSWORD})
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    return {'Authorization': 'Bearer ' + response.json()['access_token']}


def test_registration_and_session_lifecycle(accounts):
    client, store = accounts
    credentials = {'email': ' Alice@example.com ', 'password': PASSWORD}
    assert client.get('/v1/auth-mode').json()['mode'] == 'accounts'
    assert client.post('/auth/register', json=credentials).status_code == 403
    assert client.post('/auth/register', json=credentials, headers={'X-Registration-Key': 'wrong'}).status_code == 403
    owner = register(client, credentials['email'])
    assert client.post('/auth/register', json=credentials,
                       headers={'X-Registration-Key': REGISTRATION_KEY}).status_code == 409
    assert client.post('/auth/login', json={**credentials, 'password': 'wrong-password'}).status_code == 401
    assert client.post('/auth/login', json={**credentials, 'email': 'unknown@example.com'}).status_code == 401
    invalid = client.post('/auth/login', json={**credentials, 'password': 'abcXYZ12'})
    assert invalid.status_code == 422
    assert 'abcXYZ12' not in invalid.text

    first = login(client, 'alice@example.com')
    second = login(client, 'ALICE@example.com')
    token = first['Authorization'].split()[1]
    assert first != second
    assert client.get('/v1/overview', headers=first).status_code == 200
    with store.connection() as db:
        account = db.execute('SELECT * FROM accounts WHERE id=?', (owner,)).fetchone()
        assert account['email'] == 'alice@example.com'
        assert PASSWORD not in account['password_hash']
        session = db.execute('SELECT * FROM sessions WHERE token_hash=?', (token_hash(token),)).fetchone()
        assert session['token_hash'] != token
        assert 0 < session['expires_at'] - time.time() <= 8 * 3600
    assert client.post('/auth/logout', headers=first).status_code == 204
    assert client.get('/v1/overview', headers=first).status_code == 401
    assert client.get('/v1/overview', headers=second).status_code == 200
    with store.connection() as db:
        db.execute('UPDATE sessions SET expires_at=0')
    assert client.get('/v1/usage', headers=second).status_code == 401


def test_jobs_keys_counts_and_usage_are_isolated(accounts, monkeypatch):
    client, store = accounts
    register(client, 'alice@example.com')
    register(client, 'bob@example.com')
    alice = login(client, 'alice@example.com')
    bob = login(client, 'bob@example.com')

    def submit(headers, text):
        return client.post('/jobs', json={'text': text},
                           headers={**headers, 'Idempotency-Key': 'same-key'})

    assert submit({}, 'hello').status_code == 401
    assert submit({'X-API-Key': REGISTRATION_KEY}, 'hello').status_code == 401
    assert client.get('/v1/usage').status_code == 401
    a = submit(alice, 'refund').json()['id']
    b = submit(bob, 'login error').json()['id']
    assert a != b
    assert submit(alice, 'refund').json()['id'] == a
    assert submit(alice, 'different').status_code == 409
    assert client.get('/jobs/' + a, headers=bob).status_code == 404
    assert client.get('/jobs/' + b, headers=alice).status_code == 404

    for _ in range(2):
        job = store.claim()
        store.record_usage(job, 'mock', 10 if job['id'] == a else 99, 2, 100)
        store.finish(job, result={'queue': 'support'})
    assert client.get('/jobs/' + a, headers=alice).json()['status'] == 'succeeded'
    for auth, job_id, input_tokens in [(alice, a, 10), (bob, b, 99)]:
        overview = client.get('/v1/overview?status=succeeded', headers=auth).json()
        assert overview['total'] == 1
        assert [job['id'] for job in overview['jobs']] == [job_id]
        usage = client.get('/v1/usage', headers=auth).json()
        assert (usage['attempts'], usage['input_tokens']) == (1, input_tokens)

    # The local mode is not a back door into an account's data.
    monkeypatch.setenv('FLOWPILOT_AUTH_MODE', 'local')
    with TestClient(create_app(store)) as local:
        assert local.get('/jobs/' + a).status_code == 404
        assert local.get('/v1/overview').json()['total'] == 0
        assert local.get('/v1/usage').json()['attempts'] == 0
        assert local.post('/auth/login', json={'email': 'alice@example.com', 'password': PASSWORD}).status_code == 404


def test_legacy_queue_migration_preserves_jobs_and_usage(tmp_path, monkeypatch):
    path = str(tmp_path / 'legacy.db')
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE jobs (id TEXT PRIMARY KEY, key TEXT UNIQUE NOT NULL, body TEXT NOT NULL,
                status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL,
                lease_until REAL, result TEXT, error TEXT);
            CREATE TABLE llm_usage (job_id TEXT NOT NULL, attempt INTEGER NOT NULL, model TEXT NOT NULL,
                input_tokens INTEGER, output_tokens INTEGER, estimated_cost_nanos INTEGER,
                PRIMARY KEY(job_id, attempt));
            INSERT INTO jobs VALUES ('legacy-id', 'same-key', '{"text": "hello"}', 'succeeded',
                1, 0, NULL, '{"queue":"support"}', NULL);
            INSERT INTO llm_usage VALUES ('legacy-id', 1, 'mock', 16, 4, 1200);
        """)
    store = Store(path)
    assert store.get('legacy-id')['result'] == {'queue': 'support'}
    assert store.submit('same-key', {'text': 'hello'})['id'] == 'legacy-id'
    assert store.usage_summary()['input_tokens'] == 16
    monkeypatch.setenv('FLOWPILOT_AUTH_MODE', 'accounts')
    monkeypatch.setenv('FLOWPILOT_REGISTRATION_KEY', REGISTRATION_KEY)
    monkeypatch.delenv('FLOWPILOT_API_KEY', raising=False)
    with TestClient(create_app(store)) as client:
        register(client, 'alice@example.com')
        auth = login(client, 'alice@example.com')
        assert client.get('/jobs/legacy-id', headers=auth).status_code == 404
        assert client.get('/v1/usage', headers=auth).json()['attempts'] == 0
        job = client.post('/jobs', json={'text': 'hello'},
                          headers={**auth, 'Idempotency-Key': 'same-key'}).json()['id']
        assert job != 'legacy-id'
        assert process_one(store, execute=lambda _: {'queue': 'support'})
        assert client.get('/jobs/' + job, headers=auth).json()['status'] == 'succeeded'
    reopened = Store(path)
    assert reopened.get('legacy-id')['status'] == 'succeeded'
    assert reopened.usage_summary()['input_tokens'] == 16


def test_registration_can_be_disabled(accounts, monkeypatch):
    client, store = accounts
    register(client, 'alice@example.com')
    monkeypatch.delenv('FLOWPILOT_REGISTRATION_KEY')
    with TestClient(create_app(store)) as closed:
        assert closed.post('/auth/register', json={'email': 'bob@example.com', 'password': PASSWORD},
                           headers={'X-Registration-Key': REGISTRATION_KEY}).status_code == 403
        assert closed.get('/v1/overview', headers=login(closed, 'alice@example.com')).status_code == 200


def test_account_mode_rejects_conflicting_configuration(accounts, monkeypatch):
    _, store = accounts
    monkeypatch.setenv('FLOWPILOT_API_KEY', 'x' * 32)
    with pytest.raises(ValueError, match='not supported'):
        create_app(store)
    monkeypatch.delenv('FLOWPILOT_API_KEY')
    monkeypatch.setenv('FLOWPILOT_REGISTRATION_KEY', 'short')
    with pytest.raises(ValueError, match='at least 32'):
        create_app(store)
