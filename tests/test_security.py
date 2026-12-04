import json
import sqlite3
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from flowpilot.api import create_app
from flowpilot.store import Store
from flowpilot.workflow import run_workflow


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / 'test.db'))


def test_blank_ticket(store, monkeypatch):
    monkeypatch.delenv('FLOWPILOT_API_KEY', raising=False)
    client = TestClient(create_app(store))
    response = client.post('/jobs', json={'text': '   \n '},
                           headers={'Idempotency-Key': 'blank'})
    assert response.status_code == 422
    assert store.claim() is None


def test_shared_api_key(store, monkeypatch):
    key = 'a' * 32
    monkeypatch.setenv('FLOWPILOT_API_KEY', key)
    client = TestClient(create_app(store))
    headers = {'Idempotency-Key': 'auth-test'}
    assert client.post('/jobs', json={'text': 'hello'}, headers=headers).status_code == 401
    assert client.post('/jobs', json={'text': 'hello'}, headers={
        **headers, 'X-API-Key': 'wrong'
    }).status_code == 401
    job = client.post('/jobs', json={'text': 'hello'}, headers={
        **headers, 'X-API-Key': key
    })
    assert job.status_code == 202
    path = '/jobs/' + job.json()['id']
    assert client.get(path).status_code == 401
    assert client.get(path, headers={'X-API-Key': key}).status_code == 200


def test_weak_key_rejected(store, monkeypatch):
    monkeypatch.setenv('FLOWPILOT_API_KEY', 'short')
    with pytest.raises(ValueError, match='at least 32'):
        create_app(store)


def test_database_readiness(store, monkeypatch):
    client = TestClient(create_app(store))
    assert client.get('/ready').status_code == 200

    @contextmanager
    def unavailable():
        raise sqlite3.OperationalError('database unavailable')
        yield

    monkeypatch.setattr(store, 'connection', unavailable)
    assert client.get('/ready').status_code == 503
    assert client.get('/health').status_code == 200


@pytest.mark.parametrize('category', ['technical', 'unrecognized'])
def test_model_output_is_validated(monkeypatch, category):
    monkeypatch.setenv('LLM_API_KEY', 'test-only-key')
    monkeypatch.setenv('LLM_MODEL', 'test-model')
    monkeypatch.setenv('LLM_BASE_URL', 'https://model.example/v1')

    def fake_post(url, **kwargs):
        assert url == 'https://model.example/v1/chat/completions'
        assert kwargs['json']['model'] == 'test-model'
        assert kwargs['json']['messages'][-1]['content'] == 'login error'
        return httpx.Response(
            200,
            request=httpx.Request('POST', url),
            json={'choices': [{'message': {'content': json.dumps({
                'category': category, 'summary': 'Cannot sign in'
            })}}]},
        )

    monkeypatch.setattr(httpx, 'post', fake_post)
    if category == 'unrecognized':
        with pytest.raises(ValidationError):
            run_workflow({'text': 'login error'})
    else:
        result = run_workflow({'text': 'login error'})
        assert result['queue'] == 'engineering'
        assert result['mode'] == 'llm'
