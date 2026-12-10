import os
import secrets
import sqlite3
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from flowpilot.store import Store


class Ticket(BaseModel):
    text: str = Field(min_length=1, max_length=12000)

    @field_validator('text')
    @classmethod
    def nonblank(cls, text: str) -> str:
        if not text.strip():
            raise ValueError('Ticket text must not be blank')
        return text


def create_app(store: Store | None = None):
    app = FastAPI(title='FlowPilot', version='0.3.0')
    db = store or Store(os.getenv('DATABASE_PATH', 'flowpilot.db'))
    api_key = os.getenv('FLOWPILOT_API_KEY', '')
    if api_key and len(api_key) < 32:
        raise ValueError('FLOWPILOT_API_KEY must contain at least 32 characters')

    # Compare the shared key without leaking matching prefixes through timing.
    def authorize(x_api_key: str | None = Header(default=None)):
        if api_key and not secrets.compare_digest(
            (x_api_key or '').encode('utf-8'), api_key.encode('utf-8')
        ):
            raise HTTPException(status_code=401, detail='Invalid or missing API key')

    # Keep the original ticket and internal queue metadata out of job responses.
    def public(job):
        return {key: job[key] for key in ('id', 'status', 'attempts', 'result', 'error')}

    @app.get('/health')
    def health():
        return {'status': 'ok'}

    # Readiness checks SQLite; liveness only checks the HTTP process.
    @app.get('/ready')
    def ready():
        try:
            with db.connection() as conn:
                conn.execute('SELECT id FROM jobs LIMIT 1').fetchone()
        except sqlite3.Error as exc:
            raise HTTPException(status_code=503, detail='Database unavailable') from exc
        return {'status': 'ready'}

    @app.post('/jobs', status_code=202, dependencies=[Depends(authorize)])
    def submit(ticket: Ticket, idempotency_key: str = Header(min_length=1, max_length=200)):
        if not idempotency_key.strip():
            raise HTTPException(status_code=422, detail='Idempotency key must not be blank')
        try:
            return public(db.submit(idempotency_key, ticket.model_dump()))
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get('/jobs/{job_id}', dependencies=[Depends(authorize)])
    def get_job(job_id: str):
        job = db.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail='Job not found')
        return public(job)

    assets = Path(__file__).resolve().parent / 'dashboard'
    app.mount('/dashboard/assets', StaticFiles(directory=assets), name='dashboard-assets')

    # The dashboard shell is public; its data endpoint uses the configured shared key.
    @app.get('/dashboard', include_in_schema=False)
    def dashboard():
        return FileResponse(assets / 'index.html', headers={
            'Cache-Control': 'no-store',
            'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
        })

    @app.get('/v1/overview', dependencies=[Depends(authorize)])
    def overview(
        response: Response,
        status: Literal['queued', 'running', 'succeeded', 'failed'] | None = None,
        limit: int = Query(default=25, ge=1, le=100),
    ):
        response.headers['Cache-Control'] = 'no-store'
        return db.overview(status, limit)

    @app.get('/v1/usage', dependencies=[Depends(authorize)])
    def usage(response: Response):
        response.headers['Cache-Control'] = 'no-store'
        return db.usage_summary()

    return app
