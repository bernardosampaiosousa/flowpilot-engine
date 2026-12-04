import os
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from flowpilot.store import Store


class Ticket(BaseModel):
    text: str = Field(min_length=1, max_length=12000)


def create_app(store: Store | None = None):
    app = FastAPI(title='FlowPilot', version='0.1.0')
    db = store or Store(os.getenv('DATABASE_PATH', 'flowpilot.db'))

    def public(job):
        return {key: job[key] for key in ('id', 'status', 'attempts', 'result', 'error')}

    @app.get('/health')
    def health():
        return {'status': 'ok'}

    @app.post('/jobs', status_code=202)
    def submit(ticket: Ticket, idempotency_key: str = Header(min_length=1, max_length=200)):
        try:
            return public(db.submit(idempotency_key, ticket.model_dump()))
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get('/jobs/{job_id}')
    def get_job(job_id: str):
        job = db.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail='Job not found')
        return public(job)

    return app
