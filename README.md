# FlowPilot

A small workflow engine for routing customer support tickets. I wanted to separate the HTTP request from the actual work so an unavailable model provider would not immediately lose a submitted ticket.

The API puts tickets in a SQLite queue. A separate worker claims jobs, classifies the text, and routes the result to a predefined team. Routing is a recorded decision, not an external message or ticketing integration. An optional OpenAI-compatible model can classify tickets; the default uses simple rules so the example runs without API credits.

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

The dashboard uses the protected `GET /v1/overview` endpoint, which accepts an optional status and a limit of 1–100. It is deliberately read-only, and requires no external frontend dependencies.

## Design choices

- Idempotency keys prevent accidental duplicate job submission; conflicting requests return HTTP 409.
- SQLite serializes short job claims. The worker releases the transaction before calling the model.
- A 90-second lease lets another worker recover an abandoned job. Attempts are bounded to three with exponential retry delays. The delivery semantics are at least once, not exactly once.
- Model output is validated before a fixed mapping selects the destination queue. The model cannot execute arbitrary tools.

Set `LLM_API_KEY` and `LLM_MODEL` in your local environment (or a private `.env` used by Compose) to enable model classification. The optional `LLM_BASE_URL` defaults to the OpenAI API. Never commit keys. The provider receives the ticket text, so use synthetic data for testing. The model integration has not been verified against a live provider yet.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

Tests cover the job lifecycle, duplicate submission, concurrent claims, retry limits, stale workers and API validation.

## Current limits

This is a local prototype, not a multi-tenant production service. There is optional shared-key authentication, but no per-user authorization, external tool calling or document processing yet. Before deploying publicly, require authentication, add tenant isolation, TLS, rate limits, retention controls and observability. PostgreSQL is a possible next step when concurrent write throughput becomes a concern.
