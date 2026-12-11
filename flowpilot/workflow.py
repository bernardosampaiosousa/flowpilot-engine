from pydantic import BaseModel, Field
from flowpilot.usage import configured_rates
from flowpilot.providers import configured_provider


class WorkflowConfigurationError(ValueError):
    pass


class TriageResult(BaseModel):
    category: str = Field(pattern='^(billing|technical|general)$')
    summary: str = Field(min_length=1, max_length=500)


def classify_locally(text: str) -> TriageResult:
    # Deterministic fallback makes the demo usable without a paid API key.
    words = text.lower()
    category = 'general'
    if any(word in words for word in ('invoice', 'payment', 'refund', 'billing')):
        category = 'billing'
    elif any(word in words for word in ('error', 'crash', 'login', 'bug')):
        category = 'technical'
    return TriageResult(category=category, summary=' '.join(text.split())[:500])


def classify_with_model(text: str, provider, record_usage=None) -> TriageResult:
    try:
        rates = configured_rates()
    except ValueError as exc:
        raise WorkflowConfigurationError('Invalid model pricing configuration') from exc
    if record_usage is not None:
        record_usage(provider.model_label, None, None, None)
    response = provider.request(text)
    response.raise_for_status()
    payload = response.json()
    # A provider can bill a response even if its classification is unusable.
    if record_usage is not None:
        record_usage(provider.model_label, *provider.usage(payload, rates))
    return TriageResult.model_validate_json(provider.content(payload))


def run_workflow(body: dict, record_usage=None) -> dict:
    try:
        provider = configured_provider()
    except ValueError as exc:
        raise WorkflowConfigurationError('Invalid provider configuration') from exc
    result = (classify_with_model(body['text'], provider, record_usage)
              if provider else classify_locally(body['text']))
    # The model cannot choose arbitrary functions or execute commands.
    queue = {'billing': 'finance', 'technical': 'engineering', 'general': 'support'}[result.category]
    output = {**result.model_dump(), 'queue': queue, 'mode': 'llm' if provider else 'rules'}
    if provider:
        output['provider'] = provider.name
    return output
