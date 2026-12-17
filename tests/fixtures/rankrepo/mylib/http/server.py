"""Tiny HTTP request handling."""
from mylib.auth.tokens import SessionManager
from mylib.cache.cached_query import cached_query


class Request:
    def __init__(self, path, headers):
        self.path = path
        self.headers = headers


def handle_request(request, sessions, pool):
    """Route an HTTP request."""
    if request.path == "/login":
        return "login page"
    return cached_query(pool, "select 1")


def make_app(store):
    return SessionManager(store)
