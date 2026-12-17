"""SQL query helpers."""
from mylib.db.connection import ConnectionPool


def run_query(pool, sql, params=()):
    """Execute a SQL query using a pooled connection."""
    conn = pool.acquire()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        pool.release(conn)


def find_user(pool, name):
    return run_query(pool, "select * from users where name = ?", (name,))
