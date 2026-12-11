import sqlite3
from unittest.mock import Mock

import httpx
import pytest

from flowpilot.store import Store
from flowpilot.worker import poll_once, process_one


@pytest.mark.parametrize('status,expected', [
    (400, 'failed'), (401, 'failed'), (403, 'failed'), (404, 'failed'),
    (408, 'queued'), (409, 'queued'), (425, 'queued'), (429, 'queued'),
    (500, 'queued'), (503, 'queued'),
])
def test_provider_http_failure_policy(tmp_path, monkeypatch, status, expected):
    monkeypatch.setenv('LLM_PROVIDER', 'openai')
    monkeypatch.setenv('LLM_API_KEY', 'synthetic-key')
    monkeypatch.setenv('LLM_MODEL', 'test-model')
    monkeypatch.delenv('LLM_BASE_URL', raising=False)
    monkeypatch.delenv('LLM_INPUT_USD_PER_MILLION', raising=False)
    monkeypatch.delenv('LLM_OUTPUT_USD_PER_MILLION', raising=False)
    post = Mock(return_value=httpx.Response(
        status, request=httpx.Request('POST', 'https://example.test')))
    monkeypatch.setattr(httpx, 'post', post)
    store = Store(str(tmp_path / 'queue.db'))
    job = store.submit('one', {'text': 'synthetic ticket'})
    assert process_one(store)
    current = store.get(job['id'])
    assert current['status'] == expected
    assert current['attempts'] == 1
    assert current['error'] == 'Workflow execution failed'
    assert store.usage_summary()['attempts'] == 1
    if expected == 'failed':
        assert not process_one(store)
        post.assert_called_once()


def test_invalid_configuration_fails_without_retry(tmp_path, monkeypatch):
    monkeypatch.setenv('LLM_PROVIDER', 'invalid')
    store = Store(str(tmp_path / 'queue.db'))
    job = store.submit('one', {'text': 'hello'})
    assert process_one(store)
    assert store.get(job['id'])['status'] == 'failed'
    assert not process_one(store)


def test_busy_poll_recovers_and_processes_next_job(tmp_path, monkeypatch):
    monkeypatch.setenv('LLM_PROVIDER', 'rules')
    store = Store(str(tmp_path / 'queue.db'))
    job = store.submit('one', {'text': 'hello'})
    real_claim = store.claim
    error = sqlite3.OperationalError('database is locked')
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    claim = Mock(side_effect=error)
    monkeypatch.setattr(store, 'claim', claim)
    sleep = Mock()
    poll_once(store, sleep)
    sleep.assert_called_once_with(2)
    assert store.get(job['id'])['status'] == 'queued'
    claim.side_effect = real_claim
    poll_once(store, sleep)
    assert store.get(job['id'])['status'] == 'succeeded'
    sleep.assert_called_once()


def test_nontransient_database_error_is_not_hidden():
    store = Mock()
    error = sqlite3.OperationalError('no such table')
    error.sqlite_errorcode = sqlite3.SQLITE_ERROR
    store.claim.side_effect = error
    sleep = Mock()
    with pytest.raises(sqlite3.OperationalError):
        poll_once(store, sleep)
    sleep.assert_not_called()


def test_persistence_failure_leaves_claim_for_recovery(tmp_path):
    store = Store(str(tmp_path / 'queue.db'))
    job = store.submit('one', {'text': 'hello'})

    def fail(_):
        raise sqlite3.OperationalError('database is locked')

    with pytest.raises(sqlite3.OperationalError):
        process_one(store, execute=fail)
    assert store.get(job['id'])['status'] == 'running'
    with store.connection() as db:
        db.execute('UPDATE jobs SET lease_until=0')
    assert process_one(store, execute=lambda _: {'queue': 'support'})
    current = store.get(job['id'])
    assert current['status'] == 'succeeded'
    assert current['attempts'] == 2


def test_indexes_added_to_existing_queue(tmp_path):
    path = str(tmp_path / 'queue.db')
    store = Store(path)
    job = store.submit('one', {'text': 'hello'})
    with store.connection() as db:
        db.execute('DROP INDEX idx_jobs_queued')
        db.execute('DROP INDEX idx_jobs_running')
    reopened = Store(path)
    with reopened.connection() as db:
        names = {row['name'] for row in db.execute("PRAGMA index_list('jobs')")}
    assert {'idx_jobs_queued', 'idx_jobs_running'} <= names
    assert reopened.get(job['id'])['status'] == 'queued'
