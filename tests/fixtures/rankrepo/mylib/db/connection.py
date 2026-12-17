"""Database connection pool."""
import sqlite3


class ConnectionPool:
    """Holds reusable database connections."""

    def __init__(self, path, size=4):
        self.path = path
        self.size = size
        self.free = []

    def acquire(self):
        """Get a connection from the pool."""
        if self.free:
            return self.free.pop()
        return sqlite3.connect(self.path)

    def release(self, conn):
        self.free.append(conn)
