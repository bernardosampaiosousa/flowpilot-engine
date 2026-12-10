import logging
import os
import time
from flowpilot.store import Store
from flowpilot.workflow import run_workflow

log = logging.getLogger(__name__)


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
    except Exception as exc:
        # Avoid recording customer content or provider credentials in logs.
        log.warning('Job %s attempt %s failed (%s)', job['id'], job['attempts'], type(exc).__name__)
        store.finish(job, error='Workflow execution failed')
    else:
        store.finish(job, result=result)
    return True


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    store = Store(os.getenv('DATABASE_PATH', 'flowpilot.db'))
    while True:
        if not process_one(store):
            time.sleep(1)
