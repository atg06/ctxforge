"""Caching layer in front of the database."""
from mylib.cache.lru import LRUCache
from mylib.db.queries import run_query

_cache = LRUCache(256)


def cached_query(pool, sql):
    """Run a query, using the LRU cache."""
    hit = _cache.get(sql)
    if hit is not None:
        return hit
    rows = run_query(pool, sql)
    _cache.put(sql, rows)
    return rows
