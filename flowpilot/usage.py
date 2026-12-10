import os
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def configured_rates():
    """Rates are USD per million tokens for the configured model."""
    def read(name):
        raw = os.getenv(name, '').strip()
        if not raw:
            return None
        try:
            rate = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError(f'Invalid {name}') from exc
        if not rate.is_finite() or not 0 <= rate <= 10000:
            raise ValueError(f'Invalid {name}')
        return rate

    return read('LLM_INPUT_USD_PER_MILLION'), read('LLM_OUTPUT_USD_PER_MILLION')


def read_usage(payload, rates):
    usage = payload.get('usage') if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return None, None, None

    def tokens(name):
        value = usage.get(name)
        return value if type(value) is int and 0 <= value <= 10**9 else None

    input_tokens = tokens('prompt_tokens')
    output_tokens = tokens('completion_tokens')
    input_rate, output_rate = rates
    cost = None
    if None not in (input_tokens, output_tokens, input_rate, output_rate):
        # One nanodollar is USD 0.000000001; avoid floating-point money totals.
        cost = int(((input_tokens * input_rate + output_tokens * output_rate)
                    * 1000).to_integral_value(rounding=ROUND_HALF_UP))
    return input_tokens, output_tokens, cost
