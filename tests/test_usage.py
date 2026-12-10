import httpx
import pytest
from fastapi.testclient import TestClient

from flowpilot.api import create_app
from flowpilot.store import Store
from flowpilot.usage import configured_rates, read_usage
from flowpilot.worker import process_one


def configure(monkeypatch):
    monkeypatch.setenv('LLM_PROVIDER', 'openai')
    monkeypatch.delenv('LLM_BASE_URL', raising=False)
    monkeypatch.setenv('LLM_API_KEY', 'test-key')
    monkeypatch.setenv('LLM_MODEL', 'test-model')
    monkeypatch.setenv('LLM_INPUT_USD_PER_MILLION', '0.50')
    monkeypatch.setenv('LLM_OUTPUT_USD_PER_MILLION', '2.00')


def mock_response(monkeypatch, content, usage=None):
    payload = {'choices': [{'message': {'content': content}}]}
    if usage is not None:
        payload['usage'] = usage
    monkeypatch.setattr(httpx, 'post', lambda *a, **kw: httpx.Response(
        200, json=payload, request=httpx.Request('POST', 'https://example.test')))


def test_usage_includes_failed_output_and_retry(tmp_path, monkeypatch):
    configure(monkeypatch)
    store = Store(str(tmp_path / 'test.db'))
    job = store.submit('ticket', {'text': 'refund'})
    mock_response(monkeypatch, 'invalid JSON', {'prompt_tokens': 100, 'completion_tokens': 20})
    assert process_one(store)
    assert store.get(job['id'])['status'] == 'queued'
    with store.connection() as db:
        db.execute('UPDATE jobs SET available_at=0')
    mock_response(monkeypatch, '{"category":"billing","summary":"Refund"}',
                  {'prompt_tokens': 200, 'completion_tokens': 40})
    assert process_one(store)
    assert store.get(job['id'])['status'] == 'succeeded'
    assert store.usage_summary() == {
        'attempts': 2, 'attempts_with_tokens': 2, 'attempts_with_cost': 2,
        'input_tokens': 300, 'output_tokens': 60, 'estimated_cost_nanos': 270000,
    }


def test_missing_usage_and_transport_error(tmp_path, monkeypatch):
    configure(monkeypatch)
    store = Store(str(tmp_path / 'test.db'))
    store.submit('ticket', {'text': 'hello'})

    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout('timeout')

    monkeypatch.setattr(httpx, 'post', timeout)
    assert process_one(store)
    with store.connection() as db:
        db.execute('UPDATE jobs SET available_at=0')
    mock_response(monkeypatch, '{"category":"general","summary":"Hello"}')
    assert process_one(store)
    summary = store.usage_summary()
    assert summary['attempts'] == 2
    assert summary['attempts_with_tokens'] == 0
    assert summary['attempts_with_cost'] == 0
    assert summary['estimated_cost_nanos'] is None


def test_local_rules_do_not_record_model_calls(tmp_path, monkeypatch):
    monkeypatch.setenv('LLM_PROVIDER', 'rules')
    monkeypatch.delenv('LLM_API_KEY', raising=False)
    store = Store(str(tmp_path / 'test.db'))
    store.submit('ticket', {'text': 'hello'})
    assert process_one(store)
    assert store.usage_summary()['attempts'] == 0


def test_usage_endpoint_authentication(tmp_path, monkeypatch):
    monkeypatch.setenv('FLOWPILOT_API_KEY', 'a' * 32)
    client = TestClient(create_app(Store(str(tmp_path / 'test.db'))))
    assert client.get('/v1/usage').status_code == 401
    response = client.get('/v1/usage', headers={'X-API-Key': 'a' * 32})
    assert response.status_code == 200
    assert response.json()['attempts'] == 0
    assert response.headers['cache-control'] == 'no-store'


def test_unknown_rates_and_invalid_tokens(monkeypatch):
    monkeypatch.delenv('LLM_INPUT_USD_PER_MILLION', raising=False)
    monkeypatch.delenv('LLM_OUTPUT_USD_PER_MILLION', raising=False)
    assert read_usage({'usage': {'prompt_tokens': 4, 'completion_tokens': 2}},
                      configured_rates()) == (4, 2, None)
    assert read_usage({'usage': {'prompt_tokens': True, 'completion_tokens': -2}},
                      (None, None)) == (None, None, None)
    monkeypatch.setenv('LLM_INPUT_USD_PER_MILLION', 'NaN')
    with pytest.raises(ValueError):
        configured_rates()
