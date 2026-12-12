"""DB-API bridge for direct libSQL cloud connections (no local replica)."""

import sqlite3


class NamedRow:
    """sqlite3.Row-compatible named and positional access for libSQL tuples."""

    def __init__(self, columns, values):
        self._columns = tuple(columns)
        self._values = tuple(values)

    def keys(self):
        return list(self._columns)

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._values[key]
        return self._values[self._columns.index(key)]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


def _call(method, *args):
    try:
        return method(*args)
    except Exception as exc:
        message = str(exc)
        error_type = sqlite3.IntegrityError if 'constraint' in message.lower() else sqlite3.OperationalError
        raise error_type(message) from exc


class RemoteCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    @property
    def rowcount(self):
        return self._cursor.rowcount

    @property
    def lastrowid(self):
        return self._cursor.lastrowid

    def _row(self, values):
        if values is None:
            return None
        return NamedRow([column[0] for column in self._cursor.description], values)

    def fetchone(self):
        return self._row(_call(self._cursor.fetchone))

    def fetchall(self):
        return [self._row(values) for values in _call(self._cursor.fetchall)]

    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None:
                break
            yield row


class RemoteConnection:
    """Preserve existing SQL and transaction behavior while using a cloud primary."""

    def __init__(self, connection):
        self._connection = connection

    def execute(self, sql, parameters=()):
        return RemoteCursor(_call(self._connection.execute, sql, parameters))

    def executemany(self, sql, parameters):
        return RemoteCursor(_call(self._connection.executemany, sql, list(parameters)))

    def executescript(self, script):
        # libsql does not implement executescript. Split only complete SQL statements.
        self.commit()
        statement = ''
        for character in script:
            statement += character
            if character == ';' and sqlite3.complete_statement(statement):
                self.execute(statement)
                statement = ''
        if statement.strip():
            self.execute(statement)
        self.commit()

    def commit(self):
        _call(self._connection.commit)

    def rollback(self):
        _call(self._connection.rollback)

    def close(self):
        self._connection.close()


def connect_remote(url, token):
    import libsql
    if not token:
        raise RuntimeError('Shared database requires TURSO_AUTH_TOKEN')
    if not url.startswith(('libsql://', 'https://')):
        raise RuntimeError('Shared database URL must use libsql:// or https://')
    raw = libsql.connect(database=url, auth_token=token, timeout=15.0)
    return RemoteConnection(raw)
