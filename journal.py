"""Durable, browser-owned organization receipts and write-ahead move records."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import sqlite3


class JournalError(Exception):
    """A fixed journal error suitable for the interface."""


UNAVAILABLE = "The local operation journal is unavailable. Check access to NeatNest's data folder. An interrupted operation can be reviewed after restarting the app."
MISSING = "This organization receipt is unavailable in this browser."
USED = "Undo is already running or was already attempted for this organization."


class OperationJournal:
    def __init__(self, path):
        self.path = Path(path)
        self.run_id = secrets.token_urlsafe(24)

    @contextmanager
    def _connection(self):
        connection = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, timeout=10)
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.execute("""CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL,
                created TEXT NOT NULL, payload TEXT NOT NULL)""")
            connection.execute("CREATE INDEX IF NOT EXISTS operations_owner ON operations(owner, created)")
            with connection:
                yield connection
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            raise JournalError(UNAVAILABLE) from None
        finally:
            if connection is not None:
                connection.close()

    def session_secret(self):
        with self._connection() as connection:
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('session_secret', ?)", (secrets.token_hex(32),))
            return connection.execute("SELECT value FROM settings WHERE key='session_secret'").fetchone()[0]

    def begin(self, plan, names, owner):
        available = {row['name']: row for row in plan['files']}
        if not owner or not names or len(set(names)) != len(names) or any(name not in available for name in names):
            raise JournalError("Select at least one file from the preview. No files were moved. Request suggestions again to retry.")
        token = secrets.token_urlsafe(32)
        selected = set(names)
        record = {
            'id': token, 'folder': plan['folder'], 'identity': plan['identity'],
            'created': datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC'),
            'state': 'organizing', 'run_id': self.run_id,
            'files': [{**row, 'state': 'pending', 'moved': False} for row in plan['files'] if row['name'] in selected],
        }
        with self._connection() as connection:
            connection.execute("INSERT INTO operations VALUES (?, ?, ?, ?)",
                               (token, owner, record['created'], json.dumps(record)))
        return token

    def _read(self, connection, token, owner=None):
        row = connection.execute("SELECT owner, payload FROM operations WHERE id=?", (token,)).fetchone()
        if row is None or (owner is not None and (not owner or row[0] != owner)):
            raise JournalError(MISSING)
        return json.loads(row[1])

    def _write(self, connection, record):
        connection.execute("UPDATE operations SET payload=? WHERE id=?", (json.dumps(record), record['id']))

    def checkpoint(self, token, name, state=None, reason=None, **metadata):
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            record = self._read(connection, token)
            row = next(row for row in record['files'] if row['name'] == name)
            if state is not None:
                row['state'] = state
            if state == 'moved':
                row['moved'] = True
            if reason is not None:
                row['reason'] = reason
            row.update(metadata)
            self._write(connection, record)

    def finish(self, token, error=None):
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            record = self._read(connection, token)
            record['state'] = 'completed'
            if error:
                record['error'] = error
                for row in record['files']:
                    if row['state'] == 'pending':
                        row.update(state='failed', reason=error)
            self._write(connection, record)

    def _can_undo(self, record):
        interrupted = record['run_id'] != self.run_id and record['state'] in ('organizing', 'undoing')
        if interrupted and record['state'] == 'undoing':
            return True
        return (record['state'] == 'completed' or interrupted) and any(
            row['state'] in ('moved', 'pending', 'restore_pending') for row in record['files'])

    def get_result(self, token, owner):
        if not owner:
            raise JournalError(MISSING)
        with self._connection() as connection:
            record = self._read(connection, token, owner)
        return self._report(record)

    def _report(self, record):
        files = record['files']
        return {
            **{key: record[key] for key in ('id', 'folder', 'created', 'state')},
            'selected_count': len(files), 'error': record.get('error'),
            'moved': [row for row in files if row['moved']],
            'failed': [row for row in files if row['state'] in ('failed', 'not_moved')],
            'pending': [row for row in files if row['state'] == 'pending'],
            'restored': [row for row in files if row['state'] == 'restored'],
            'undo_failed': [row for row in files if row['state'] == 'restore_failed'],
            'undo_attempted': record['state'] in ('undoing', 'undone'),
            'interrupted': record['run_id'] != self.run_id and record['state'] in ('organizing', 'undoing'),
            'can_undo': self._can_undo(record),
        }

    def recent(self, owner, limit=20):
        if not owner:
            return []
        with self._connection() as connection:
            rows = connection.execute("SELECT payload FROM operations WHERE owner=? ORDER BY created DESC, rowid DESC LIMIT ?", (owner, limit)).fetchall()
            return [self._report(json.loads(row[0])) for row in rows]

    def claim_undo(self, token, owner):
        if not owner:
            raise JournalError(MISSING)
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            record = self._read(connection, token, owner)
            if not self._can_undo(record):
                raise JournalError(USED)
            record.update(state='undoing', run_id=self.run_id)
            self._write(connection, record)
            return record

    def finish_undo(self, token):
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            record = self._read(connection, token)
            record['state'] = 'undone'
            self._write(connection, record)
