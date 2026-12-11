import json
import sqlite3
import time
from contextlib import contextmanager
from uuid import uuid4


class Store:
    def __init__(self, path: str):
        self.path = path
        with self.connection() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, key TEXT UNIQUE NOT NULL, body TEXT NOT NULL,
                status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                available_at REAL NOT NULL, lease_until REAL,
                result TEXT, error TEXT
            )''')

            # Partial indexes keep finished jobs out of the polling lookup.
            db.execute("""CREATE INDEX IF NOT EXISTS idx_jobs_queued
                ON jobs(available_at, id) WHERE status='queued' AND attempts < 3""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_jobs_running
                ON jobs(lease_until) WHERE status='running'""")

            db.execute('''CREATE TABLE IF NOT EXISTS llm_usage (
                job_id TEXT NOT NULL, attempt INTEGER NOT NULL, model TEXT NOT NULL,
                input_tokens INTEGER, output_tokens INTEGER, estimated_cost_nanos INTEGER,
                PRIMARY KEY (job_id, attempt)
            )''')

    def record_usage(self, job, model, input_tokens, output_tokens, cost):
        # Each attempt owns its usage record, even when a newer worker owns the job.
        with self.connection() as db:
            db.execute('''INSERT INTO llm_usage
                (job_id, attempt, model, input_tokens, output_tokens, estimated_cost_nanos)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, attempt) DO UPDATE SET
                input_tokens=excluded.input_tokens, output_tokens=excluded.output_tokens,
                estimated_cost_nanos=excluded.estimated_cost_nanos''',
                (job['id'], job['attempts'], model, input_tokens, output_tokens, cost))

    def usage_summary(self):
        with self.connection() as db:
            return dict(db.execute('''SELECT COUNT(*) AS attempts,
                COUNT(CASE WHEN input_tokens IS NOT NULL AND output_tokens IS NOT NULL
                           THEN 1 END) AS attempts_with_tokens,
                COUNT(estimated_cost_nanos) AS attempts_with_cost,
                SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,
                SUM(estimated_cost_nanos) AS estimated_cost_nanos
                FROM llm_usage''').fetchone())

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def decode(row):
        if row is None:
            return None
        job = dict(row)
        job['body'] = json.loads(job['body'])
        job['result'] = json.loads(job['result']) if job['result'] else None
        return job

    def submit(self, key, body):
        encoded = json.dumps(body, sort_keys=True, ensure_ascii=False)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM jobs WHERE key = ?', (key,)).fetchone()
            if row:
                if row['body'] != encoded:
                    raise ValueError('Idempotency key already used for a different request')
                return self.decode(row)
            job_id = str(uuid4())
            db.execute('INSERT INTO jobs (id, key, body, status, available_at) VALUES (?, ?, ?, ?, ?)',
                       (job_id, key, encoded, 'queued', time.time()))
            return self.decode(db.execute('SELECT * FROM jobs WHERE id = ?', (job_id,)).fetchone())

    def get(self, job_id):
        with self.connection() as db:
            return self.decode(db.execute('SELECT * FROM jobs WHERE id = ?', (job_id,)).fetchone())

    def overview(self, status: str | None = None, limit: int = 25):
        # Counts and rows share a read snapshot while the worker updates jobs.
        with self.connection() as db:
            db.execute('BEGIN')
            counts = dict.fromkeys(('queued', 'running', 'succeeded', 'failed'), 0)
            for row in db.execute('SELECT status, COUNT(*) AS total FROM jobs GROUP BY status'):
                counts[row['status']] = row['total']
            query = 'SELECT id, status, attempts, result FROM jobs'
            params = []
            if status is not None:
                query += ' WHERE status = ?'
                params.append(status)
            # rowid tracks insertion order for this local SQLite prototype.
            rows = db.execute(query + ' ORDER BY rowid DESC LIMIT ?', [*params, limit])
            jobs = []
            for row in rows:
                result = json.loads(row['result']) if row['result'] else {}
                jobs.append({
                    'id': row['id'],
                    'status': row['status'],
                    'attempts': row['attempts'],
                    'queue': result.get('queue'),
                    'mode': result.get('mode'),
                })
            return {'counts': counts, 'total': sum(counts.values()), 'jobs': jobs}

    def claim(self):
        # Serialize the claim, not the external API request.
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            now = time.time()
            db.execute("UPDATE jobs SET status='failed', error='Worker lease expired', lease_until=NULL WHERE status='running' AND lease_until <= ? AND attempts >= 3", (now,))
            row = db.execute("""SELECT id FROM jobs WHERE attempts < 3 AND
                ((status='queued' AND available_at <= ?) OR
                 (status='running' AND lease_until <= ?)) ORDER BY available_at, id LIMIT 1""", (now, now)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE jobs SET status='running', attempts=attempts+1, lease_until=?, error=NULL WHERE id=?", (now + 90, row['id']))
            return self.decode(db.execute('SELECT * FROM jobs WHERE id=?', (row['id'],)).fetchone())

    def finish(self, job, result=None, error=None, *, retryable=True):
        status = 'succeeded' if error is None else ('failed' if not retryable or job['attempts'] >= 3 else 'queued')
        delay = 2 ** job['attempts'] if status == 'queued' else 0
        with self.connection() as db:
            # A worker with an expired claim must not overwrite a newer attempt.
            db.execute("""UPDATE jobs SET status=?, result=?, error=?, available_at=?, lease_until=NULL
                WHERE id=? AND status='running' AND attempts=?""",
                (status, json.dumps(result) if error is None else None, error, time.time()+delay, job['id'], job['attempts']))
