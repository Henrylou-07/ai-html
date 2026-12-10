"""Durable local conversations and generation jobs for the single-user demo."""

import json
import errno
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


LEGACY_JOB_RECOVERY_GRACE = timedelta(minutes=15)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


class Storage:
    """Each operation uses a separate connection; compound mutations are atomic."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    data TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    status TEXT NOT NULL,
                    snapshot TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    result_html TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    owner_pid INTEGER
                );
                CREATE INDEX IF NOT EXISTS jobs_session_created
                    ON jobs(session_id, created_at);
            ''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(jobs)')}
            if 'status_text' not in columns:
                db.execute('ALTER TABLE jobs ADD COLUMN status_text TEXT')
            if 'owner_pid' not in columns:
                db.execute('ALTER TABLE jobs ADD COLUMN owner_pid INTEGER')

    def _connect(self):
        db = sqlite3.connect(str(self.path), timeout=30)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        return db

    @staticmethod
    def _job(row):
        if row is None:
            return None
        job = dict(row)
        job['snapshot'] = json.loads(job['snapshot'])
        job['operation'] = json.loads(job['operation'])
        return job

    def create_session(self, session_id, data):
        now = _now()
        with self._connect() as db:
            db.execute('INSERT INTO sessions VALUES (?, ?, ?, ?)',
                       (session_id, _json(data), now, now))

    def get_session(self, session_id):
        with self._connect() as db:
            row = db.execute('SELECT data FROM sessions WHERE id = ?', (session_id,)).fetchone()
            return json.loads(row['data']) if row else None

    def save_session(self, session_id, data):
        with self._connect() as db:
            result = db.execute('UPDATE sessions SET data = ?, updated_at = ? WHERE id = ?',
                                (_json(data), _now(), session_id))
            if result.rowcount != 1:
                raise ValueError('会话已失效。')

    def confirm_job(self, session_id, operation_id, snapshot=None):
        """Consume exactly one stored approval and save its immutable input snapshot.

        For retry approvals, the stored snapshot takes precedence and any supplied
        snapshot must match it. The caller validates first-time document versions.
        """
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT data FROM sessions WHERE id = ?', (session_id,)).fetchone()
            if row is None:
                raise ValueError('会话已失效。')
            state = json.loads(row['data'])
            operation = state.get('pending')
            if not operation or operation.get('id') != operation_id:
                raise ValueError('确认已失效或操作已执行。')
            saved_snapshot = operation.get('snapshot')
            if saved_snapshot is not None:
                if snapshot is not None and snapshot != saved_snapshot:
                    raise ValueError('任务输入快照不匹配。')
                snapshot = saved_snapshot
            if not isinstance(snapshot, dict):
                raise ValueError('任务输入快照缺失。')
            now = _now()
            job_id = str(uuid4())
            state['pending'] = None
            db.execute('UPDATE sessions SET data = ?, updated_at = ? WHERE id = ?',
                       (_json(state), now, session_id))
            db.execute('''INSERT INTO jobs (id, session_id, status, snapshot, operation,
                          result_html, error, created_at, updated_at, owner_pid)
                          VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)''',
                       (job_id, session_id, 'running', _json(snapshot), _json(operation), now, now,
                        os.getpid()))
            row = db.execute('SELECT * FROM jobs WHERE id = ?', (job_id,)).fetchone()
            return self._job(row)

    def get_job(self, job_id):
        with self._connect() as db:
            return self._job(db.execute('SELECT * FROM jobs WHERE id = ?', (job_id,)).fetchone())

    def list_jobs(self, session_id):
        with self._connect() as db:
            rows = db.execute('SELECT * FROM jobs WHERE session_id = ? ORDER BY created_at, id',
                              (session_id,)).fetchall()
            return [self._job(row) for row in rows]

    def update_progress(self, job_id, text):
        with self._connect() as db:
            db.execute("UPDATE jobs SET status_text = ?, updated_at = ? WHERE id = ? AND status = 'running'",
                       (text, _now(), job_id))

    def finish_job(self, job_id, status, result_html=None, error=None, snapshot_updates=None):
        if status not in {'succeeded', 'failed'}:
            raise ValueError('任务结束状态无效。')
        if status == 'succeeded' and not isinstance(result_html, str):
            raise ValueError('成功任务必须包含完整 HTML。')
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT snapshot FROM jobs WHERE id = ? AND status = \'running\'', (job_id,)).fetchone()
            if not row:
                raise ValueError('任务不存在或已结束。')
            snapshot = json.loads(row['snapshot'])
            snapshot.update(snapshot_updates or {})
            result = db.execute('''UPDATE jobs SET status = ?, snapshot = ?, result_html = ?, error = ?, updated_at = ?
                                   WHERE id = ? AND status = 'running' ''',
                                (status, _json(snapshot), result_html if status == 'succeeded' else None,
                                 error if status == 'failed' else None, _now(), job_id))
            if result.rowcount != 1:
                raise ValueError('任务不存在或已结束。')
        return self.get_job(job_id)

    def retry_job(self, job_id, operation_id, operation_updates=None, snapshot_updates=None):
        """Create a fresh pending approval for a failed job without executing it."""
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = self._job(db.execute('SELECT * FROM jobs WHERE id = ?', (job_id,)).fetchone())
            if not job or job['status'] != 'failed':
                raise ValueError('仅失败的任务可以重新生成。')
            row = db.execute('SELECT data FROM sessions WHERE id = ?', (job['session_id'],)).fetchone()
            if not row:
                raise ValueError('会话已失效。')
            state = json.loads(row['data'])
            operation = {**job['operation'], **(operation_updates or {}), 'id': operation_id,
                         'snapshot': {**job['snapshot'], **(snapshot_updates or {})}, 'retry_of': job_id}
            state['pending'] = operation
            db.execute('UPDATE sessions SET data = ?, updated_at = ? WHERE id = ?',
                       (_json(state), _now(), job['session_id']))
            return operation

    @staticmethod
    def _process_is_alive(pid):
        """Return whether a recorded job owner process still exists."""
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return False
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError as exc:
            # Windows reports ERROR_INVALID_PARAMETER for a PID that does not
            # exist; permission failures still mean the process is present.
            if getattr(exc, 'winerror', None) in {5, 1260}:
                return True
            if getattr(exc, 'winerror', None) in {87, 1168}:
                return False
            if exc.errno == errno.ESRCH:
                return False
            if exc.errno == errno.EPERM:
                return True
            # An unknown OS error is not sufficient evidence to interrupt work.
            return True

    @staticmethod
    def _legacy_job_is_stale(updated_at):
        try:
            last_update = datetime.fromisoformat(updated_at)
            if last_update.tzinfo is None:
                last_update = last_update.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return False
        return datetime.now(timezone.utc) - last_update >= LEGACY_JOB_RECOVERY_GRACE

    def recover_interrupted_jobs(self):
        """Recover jobs whose owner process is gone, preserving live work."""
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            running = db.execute('''SELECT id, session_id, owner_pid, updated_at FROM jobs
                                    WHERE status = 'running' ''').fetchall()
            interrupted = []
            for row in running:
                owner_pid = row['owner_pid']
                if owner_pid is None:
                    # Old databases did not record an owner. Let recent rows
                    # finish during rolling upgrades; recover only stale ones.
                    should_recover = self._legacy_job_is_stale(row['updated_at'])
                else:
                    should_recover = not self._process_is_alive(owner_pid)
                if should_recover:
                    interrupted.append(dict(row))
            session_ids = {row['session_id'] for row in interrupted}
            for row in interrupted:
                db.execute('''UPDATE jobs SET status = 'failed', error = ?, updated_at = ?
                              WHERE id = ? AND status = 'running' ''',
                           ('服务重启导致生成中断，请重新生成。', _now(), row['id']))
            for sid in session_ids:
                row = db.execute('SELECT data FROM sessions WHERE id = ?', (sid,)).fetchone()
                if row:
                    state = json.loads(row['data'])
                    if isinstance(state.get('agent'), dict):
                        state['agent'].update({'thread_id': str(uuid4()), 'fresh': True, 'pending': None})
                        db.execute('UPDATE sessions SET data = ?, updated_at = ? WHERE id = ?',
                                   (_json(state), _now(), sid))
            return len(interrupted)
