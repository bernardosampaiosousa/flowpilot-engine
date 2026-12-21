import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from flowpilot.auth import SESSION_SECONDS, hash_password, session_token, token_hash, verify_password
from flowpilot.store import LOCAL_OWNER, Store


class Ticket(BaseModel):
    text: str = Field(min_length=1, max_length=12000)

    @field_validator('text')
    @classmethod
    def nonblank(cls, text: str) -> str:
        if not text.strip():
            raise ValueError('Ticket text must not be blank')
        return text


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    password: str = Field(min_length=12, max_length=128)

    @field_validator('email', mode='before')
    @classmethod
    def normalize_email(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


def create_app(store: Store | None = None):
    app = FastAPI(title='FlowPilot', version='0.4.0')
    mode = os.getenv('FLOWPILOT_AUTH_MODE', 'local')
    api_key = os.getenv('FLOWPILOT_API_KEY', '')
    registration_key = os.getenv('FLOWPILOT_REGISTRATION_KEY', '')
    if mode not in ('local', 'accounts'):
        raise ValueError('FLOWPILOT_AUTH_MODE must be local or accounts')
    if api_key and len(api_key) < 32:
        raise ValueError('FLOWPILOT_API_KEY must contain at least 32 characters')
    if mode == 'accounts' and api_key:
        raise ValueError('Shared API keys are not supported in accounts mode')
    if mode == 'accounts' and registration_key and len(registration_key) < 32:
        raise ValueError('FLOWPILOT_REGISTRATION_KEY must contain at least 32 characters')
    db = store or Store(os.getenv('DATABASE_PATH', 'flowpilot.db'))
    bearer = HTTPBearer(auto_error=False)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError):
        # Never echo passwords, headers, or ticket text in validation responses.
        detail = [{key: error[key] for key in ('loc', 'msg', 'type')} for error in exc.errors()]
        return JSONResponse({'detail': detail}, status_code=422, headers={'Cache-Control': 'no-store'})

    def unauthorized():
        return HTTPException(status_code=401, detail='Invalid or missing credentials',
                             headers={'Cache-Control': 'no-store', **(
                                 {'WWW-Authenticate': 'Bearer'} if mode == 'accounts' else {}
                             )})

    def bearer_hash(credentials):
        if credentials is None or len(credentials.credentials) > 128:
            raise unauthorized()
        return token_hash(credentials.credentials)

    def authorize(x_api_key: str | None = Header(default=None),
                  credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if mode == 'accounts':
            owner = db.session_owner(bearer_hash(credentials))
            if owner is None:
                raise unauthorized()
            return owner
        if api_key and not secrets.compare_digest(
            (x_api_key or '').encode('utf-8'), api_key.encode('utf-8')
        ):
            raise unauthorized()
        return LOCAL_OWNER

    @app.get('/v1/auth-mode')
    def auth_mode(response: Response):
        response.headers['Cache-Control'] = 'no-store'
        return {'mode': mode, 'sharedKeyRequired': bool(api_key)}

    if mode == 'accounts':
        @app.post('/auth/register', status_code=201)
        def register(credentials: Credentials, response: Response,
                     x_registration_key: str | None = Header(default=None)):
            response.headers['Cache-Control'] = 'no-store'
            if not registration_key or not secrets.compare_digest(
                (x_registration_key or '').encode('utf-8'), registration_key.encode('utf-8')
            ):
                raise HTTPException(status_code=403, detail='Registration disabled or key invalid')
            account = db.create_account(credentials.email, hash_password(credentials.password))
            if account is None:
                raise HTTPException(status_code=409, detail='Account already exists')
            return {'id': account}

        @app.post('/auth/login')
        def login(credentials: Credentials, response: Response):
            response.headers['Cache-Control'] = 'no-store'
            account = db.account_by_email(credentials.email)
            if not verify_password(credentials.password, account['password_hash'] if account else None):
                raise unauthorized()
            token = session_token()
            db.create_session(account['id'], token_hash(token), time.time() + SESSION_SECONDS)
            return {'access_token': token, 'token_type': 'bearer', 'expires_in': SESSION_SECONDS}

        @app.post('/auth/logout', status_code=204)
        def logout(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
            db.revoke_session(bearer_hash(credentials))
            return Response(status_code=204, headers={'Cache-Control': 'no-store'})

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

    @app.post('/jobs', status_code=202)
    def submit(ticket: Ticket, response: Response, idempotency_key: str = Header(min_length=1, max_length=200),
               owner_id: str = Depends(authorize)):
        response.headers['Cache-Control'] = 'no-store'
        if not idempotency_key.strip():
            raise HTTPException(status_code=422, detail='Idempotency key must not be blank')
        try:
            return public(db.submit(idempotency_key, ticket.model_dump(), owner_id))
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get('/jobs/{job_id}')
    def get_job(job_id: str, response: Response, owner_id: str = Depends(authorize)):
        response.headers['Cache-Control'] = 'no-store'
        job = db.get(job_id, owner_id)
        if job is None:
            raise HTTPException(status_code=404, detail='Job not found')
        return public(job)

    assets = Path(__file__).resolve().parent / 'dashboard'
    app.mount('/dashboard/assets', StaticFiles(directory=assets), name='dashboard-assets')

    # The dashboard shell is public; the API authorizes each data request.
    @app.get('/dashboard', include_in_schema=False)
    def dashboard():
        return FileResponse(assets / 'index.html', headers={
            'Cache-Control': 'no-store',
            'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
        })

    @app.get('/v1/overview')
    def overview(
        response: Response,
        status: Literal['queued', 'running', 'succeeded', 'failed'] | None = None,
        limit: int = Query(default=25, ge=1, le=100),
        owner_id: str = Depends(authorize),
    ):
        response.headers['Cache-Control'] = 'no-store'
        return db.overview(status, limit, owner_id)

    @app.get('/v1/usage')
    def usage(response: Response, owner_id: str = Depends(authorize)):
        response.headers['Cache-Control'] = 'no-store'
        return db.usage_summary(owner_id)

    return app
