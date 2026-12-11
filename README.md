# FlowPilot

A small workflow engine for routing customer support tickets. I wanted to separate the HTTP request from the actual work so an unavailable model provider would not immediately lose a submitted ticket.

The API puts tickets in a SQLite queue. A separate worker claims jobs, classifies the text, and routes the result to a predefined team. Routing is a recorded decision, not an external message or ticketing integration. An optional OpenAI, Gemini, or Claude model can classify tickets; the default uses simple rules so the example runs without API credits.

## Run locally

The API listens on localhost in Compose. For optional single-user authentication, set `FLOWPILOT_API_KEY` to a random secret of at least 32 characters and send it as the `X-API-Key` header on job requests. Without it, the API is an unauthenticated local demo. This is not tenant isolation or a public deployment configuration.

`GET /health` checks process liveness; `GET /ready` checks database access.

```bash
docker compose up --build
```

Open http://localhost:8000/docs to explore the API. Submit a job:

```bash
curl -X POST http://localhost:8000/jobs \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: ticket-001' \
  -d '{"text":"My payment went through twice. Can I get a refund?"}'
```

Copy the returned `id` into `GET /jobs/{id}`. Poll until the status is `succeeded` or `failed`.

To run without Docker, install `requirements-dev.txt`, then start `uvicorn flowpilot.api:create_app --factory` and `python -m flowpilot.worker` in separate terminals from this directory.

## Operations dashboard

Open http://localhost:8000/dashboard to see queue counts and the latest submitted jobs. Filter by status or refresh manually; the page also polls every five seconds. Counts represent all jobs, not just the selected filter. The panel never returns ticket bodies, summaries, or raw provider errors. If shared-key authentication is configured, enter your key in the page; it is kept only in memory until the page is closed or reloaded.

The dashboard uses the protected `GET /v1/overview` endpoint, which accepts an optional status and a limit of 1–100, and `GET /v1/usage` for lifetime model usage. It displays recorded attempts, known input/output token totals, estimated USD cost and coverage counts. The status filter affects jobs only. Unknown totals are shown as a dash rather than zero; the estimate is not a provider invoice. Both views are read-only and require no external frontend dependencies.

## Design choices

- Idempotency keys prevent accidental duplicate job submission; conflicting requests return HTTP 409.
- SQLite serializes short job claims. The worker releases the transaction before calling the model.
- A 90-second lease lets another worker recover an abandoned job. Attempts are bounded to three with exponential retry delays. The delivery semantics are at least once, not exactly once.
- Queue indexes exclude completed jobs from the queued lookup; existing databases receive the indexes on startup. Claim timestamps are read after acquiring the writer lock.
- Temporary SQLite busy/locked errors during polling pause the worker for two seconds instead of stopping it. Other database errors remain visible; unfinished claims are recovered after their lease expires.
- Provider configuration errors and non-retryable HTTP responses (such as 400, 401, 403 and 404) fail the job immediately. HTTP 408, 409, 425, 429 and 5xx, transport errors and invalid model output still use bounded retries. This policy is generic, not a provider-specific billing guarantee.
- Model output is validated before a fixed mapping selects the destination queue. The model cannot execute arbitrary tools.

## Model providers

Set these variables in a private local environment (or an untracked `.env` for Compose) and restart the worker. Choose one provider at a time.

| LLM_PROVIDER | API |
| --- | --- |
| `rules` | Local classification; no network request |
| `openai` (default) | OpenAI Chat Completions; optional `LLM_BASE_URL` for a trusted compatible service |
| `gemini` | [Gemini Developer API, OpenAI-compatible endpoint](https://ai.google.dev/gemini-api/docs/openai) |
| `claude` | [Anthropic Messages API](https://platform.claude.com/docs/en/api/messages/create) |

Set `LLM_API_KEY` to a key issued by the selected provider and `LLM_MODEL` to an available model ID. With the default provider and no key, the original rules demo still works. Explicit Gemini or Claude configuration requires both values. Leave `LLM_BASE_URL` unset for Gemini and Claude to prevent accidental routing to another host. A custom OpenAI-compatible URL is trusted configuration and receives the key and ticket.

All adapters validate the same classification schema; routing remains deterministic. No automatic cross-provider fallback is performed, so a failed call does not silently send ticket text to another company or incur a second provider's charge. The usage table records new model labels as `provider:model`; older labels are unchanged. Claude cached input counts are included in the total at the configured flat rate, not at cache-specific prices.

Never commit keys. Use synthetic tickets and check provider pricing before enabling a live API. Provider tests mock HTTP responses; live credentials and model-specific compatibility have not been verified.

## Model usage

The worker records each attempted model call by job ID and attempt number in SQLite. The protected `GET /v1/usage` endpoint returns lifetime totals for recorded attempts, reported input/output tokens and estimated cost. Local rule-based jobs do not create model usage records.

Set `LLM_INPUT_USD_PER_MILLION` and `LLM_OUTPUT_USD_PER_MILLION` to the rates for your configured model, in USD per million tokens. Both are optional; without both rates, cost is unknown. Compose passes these variables to the worker. Costs are stored as integer nanodollars (divide by 1,000,000,000 for USD). For example, with illustrative rates of 0.50 and 2.00, a response using 100 input and 20 output tokens costs an estimated USD 0.00009.

A retry is a separate attempt. Failed classifications can still report usage, so the worker saves it before validating the model's output. Unknown usage stays null, not zero. Totals sum only known values; the counts indicate coverage. A timeout, crash, or persistence failure can leave the actual provider charge unknown. Estimates do not account for cache discounts, extra charges or billing adjustments and are not a spending cap or invoice. Existing jobs are not backfilled.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

Tests cover the job lifecycle, duplicate submission, concurrent claims, retry limits, stale workers and API validation.

## Current limits

This is a local prototype, not a multi-tenant production service. There is optional shared-key authentication, but no per-user authorization, external tool calling or document processing yet. Before deploying publicly, require authentication, add tenant isolation, TLS, rate limits, retention controls and observability. PostgreSQL is a possible next step when concurrent write throughput becomes a concern.
