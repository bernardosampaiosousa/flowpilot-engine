import httpx
import pytest

from flowpilot.providers import configured_provider
from flowpilot.store import Store
from flowpilot.worker import process_one


@pytest.mark.parametrize('name,url,headers,payload', [
    ('openai', 'https://api.openai.com/v1/chat/completions',
     {'Authorization': 'Bearer test-key'},
     {'choices': [{'message': {'content': '{"category":"billing","summary":"Refund"}'}}],
      'usage': {'prompt_tokens': 100, 'completion_tokens': 20}}),
    ('gemini', 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions',
     {'Authorization': 'Bearer test-key'},
     {'choices': [{'message': {'content': '{"category":"billing","summary":"Refund"}'}}],
      'usage': {'prompt_tokens': 100, 'completion_tokens': 20}}),
    ('claude', 'https://api.anthropic.com/v1/messages',
     {'x-api-key': 'test-key', 'anthropic-version': '2023-06-01'},
     {'content': [{'type': 'text', 'text': '{"category":"billing","summary":"Refund"}'}],
      'usage': {'input_tokens': 70, 'cache_read_input_tokens': 30, 'output_tokens': 20}}),
])
def test_provider_routing_and_usage(tmp_path, monkeypatch, name, url, headers, payload):
    monkeypatch.setenv('LLM_PROVIDER', name)
    monkeypatch.setenv('LLM_API_KEY', 'test-key')
    monkeypatch.setenv('LLM_MODEL', 'test-model')
    monkeypatch.delenv('LLM_BASE_URL', raising=False)
    monkeypatch.setenv('LLM_INPUT_USD_PER_MILLION', '0.50')
    monkeypatch.setenv('LLM_OUTPUT_USD_PER_MILLION', '2.00')
    calls = []

    def post(actual_url, **kwargs):
        calls.append(actual_url)
        assert actual_url == url
        assert kwargs['headers'] == headers
        assert kwargs['json']['model'] == 'test-model'
        assert kwargs['json']['messages'][-1]['content'] == 'refund'
        return httpx.Response(200, json=payload, request=httpx.Request('POST', url))

    monkeypatch.setattr(httpx, 'post', post)
    store = Store(str(tmp_path / 'test.db'))
    job = store.submit('ticket', {'text': 'refund'})
    assert process_one(store)
    result = store.get(job['id'])['result']
    assert result['queue'] == 'finance'
    assert result['provider'] == name
    assert store.usage_summary()['estimated_cost_nanos'] == 90000
    assert calls == [url]
    with store.connection() as db:
        assert db.execute('SELECT model FROM llm_usage').fetchone()[0] == name + ':test-model'


def test_rules_and_invalid_provider_config(monkeypatch):
    monkeypatch.setenv('LLM_API_KEY', 'test-key')
    monkeypatch.setenv('LLM_MODEL', 'test-model')
    monkeypatch.setenv('LLM_PROVIDER', 'rules')
    assert configured_provider() is None
    monkeypatch.setenv('LLM_PROVIDER', 'typo')
    with pytest.raises(ValueError):
        configured_provider()
    monkeypatch.setenv('LLM_PROVIDER', 'gemini')
    monkeypatch.setenv('LLM_BASE_URL', 'https://api.openai.com/v1')
    with pytest.raises(ValueError):
        configured_provider()
    monkeypatch.delenv('LLM_BASE_URL')
    monkeypatch.delenv('LLM_API_KEY')
    with pytest.raises(ValueError):
        configured_provider()


def test_custom_openai_base_remains_supported(monkeypatch):
    monkeypatch.setenv('LLM_PROVIDER', 'openai')
    monkeypatch.setenv('LLM_API_KEY', 'test-key')
    monkeypatch.setenv('LLM_MODEL', 'test-model')
    monkeypatch.setenv('LLM_BASE_URL', 'https://example.test/v1/')
    assert configured_provider().base == 'https://example.test/v1'
