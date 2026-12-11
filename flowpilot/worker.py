import logging
import os
import sqlite3
import time

import httpx

from flowpilot.store import Store
from flowpilot.workflow import WorkflowConfigurationError, run_workflow

log = logging.getLogger(__name__)


def retryable_failure(exc):
    if isinstance(exc, WorkflowConfigurationError):
        return False
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status in (408, 409, 425, 429) or 500 <= status < 600
    # Invalid model output and transport failures can improve on another attempt.
    return True


def process_one(store, execute=None):
    job = store.claim()
    if job is None:
        return False
    try:
        if execute is None:
            result = run_workflow(
                job['body'], lambda *usage: store.record_usage(job, *usage)
            )
        else:
            result = execute(job['body'])
    except sqlite3.Error:
        # A persistence failure is not a model failure. Let the lease expire.
        raise
    except Exception as exc:
        retryable = retryable_failure(exc)
        # Avoid recording customer content or provider credentials in logs.
        log.warning('Job %s attempt %s failed (%s)', job['id'], job['attempts'], type(exc).__name__)
        store.finish(job, error='Workflow execution failed', retryable=retryable)
    else:
        store.finish(job, result=result)
    return True


def poll_once(store, sleep=time.sleep):
    try:
        worked = process_one(store)
    except sqlite3.OperationalError as exc:
        # Extended SQLite result codes retain the primary code in the low byte.
        code = getattr(exc, 'sqlite_errorcode', None)
        if code is None or code & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        log.warning('Queue database temporarily busy; polling will resume')
        sleep(2)
        return
    if not worked:
        sleep(1)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    store = Store(os.getenv('DATABASE_PATH', 'flowpilot.db'))
    while True:
        poll_once(store)
