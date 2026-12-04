import os
import secrets
import sqlite3

from fastapi import Depends, FastAPI, Header, HTTPException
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
    app = FastAPI(title='FlowPilot', version='0.2.0')
    db = store or Store(os.getenv('DATABASE_PATH', 'flowpilot.db'))
    api_key = os.getenv('FLOWPILOT_API_KEY', '')
    if api_key and len(api_key) < 32:
        raise ValueError('FLOWPILOT_API_KEY must contain at least 32 characters')

    def authorize(x_api_key: str | None = Header(default=None)):
        if api_key and not secrets.compare_digest(
            (x_api_key or '').encode('utf-8'), api_key.encode('utf-8')
        ):
            raise HTTPException(status_code=401, detail='Invalid or missing API key')

    def public(job):
        return {key: job[key] for key in ('id', 'status', 'attempts', 'result', 'error')}

    @app.get('/health')
    def health():
        return {'status': 'ok'}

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

    return app
