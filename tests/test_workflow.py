from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from flowpilot.api import create_app
from flowpilot.store import Store
from flowpilot.worker import process_one


def test_job_lifecycle(tmp_path, monkeypatch):
    monkeypatch.delenv('LLM_API_KEY', raising=False)
    store = Store(str(tmp_path / 'test.db'))
    client = TestClient(create_app(store))
    headers = {'Idempotency-Key': 'ticket-1'}
    first = client.post('/jobs', json={'text': 'I need a refund'}, headers=headers)
    assert first.status_code == 202
    job_id = first.json()['id']
    assert client.post('/jobs', json={'text': 'I need a refund'}, headers=headers).json()['id'] == job_id
    assert client.post('/jobs', json={'text': 'different'}, headers=headers).status_code == 409
    assert process_one(store)
    job = client.get('/jobs/' + job_id).json()
    assert job['status'] == 'succeeded'
    assert job['result']['queue'] == 'finance'
    assert not process_one(store)


def test_concurrent_claim(tmp_path):
    store = Store(str(tmp_path / 'test.db'))
    store.submit('one', {'text': 'login error'})
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: store.claim(), range(2)))
    assert sum(job is not None for job in claims) == 1


def test_retry_limit(tmp_path):
    store = Store(str(tmp_path / 'test.db'))
    job = store.submit('one', {'text': 'hello'})
    def fail(_):
        raise RuntimeError('provider failure')
    for attempt in range(1, 4):
        assert process_one(store, execute=fail)
        current = store.get(job['id'])
        assert current['attempts'] == attempt
        assert current['status'] == ('failed' if attempt == 3 else 'queued')
        with store.connection() as db:
            db.execute('UPDATE jobs SET available_at=0')
    assert not process_one(store)


def test_expired_claim_cannot_overwrite(tmp_path):
    store = Store(str(tmp_path / 'test.db'))
    job = store.submit('one', {'text': 'hello'})
    first = store.claim()
    with store.connection() as db:
        db.execute('UPDATE jobs SET lease_until=0')
    second = store.claim()
    store.finish(second, result={'version': 2})
    store.finish(first, result={'version': 1})
    assert store.get(job['id'])['result'] == {'version': 2}


def test_validation_and_missing_job(tmp_path):
    client = TestClient(create_app(Store(str(tmp_path / 'test.db'))))
    assert client.post('/jobs', json={'text': ''}, headers={'Idempotency-Key': 'one'}).status_code == 422
    assert client.get('/jobs/missing').status_code == 404
