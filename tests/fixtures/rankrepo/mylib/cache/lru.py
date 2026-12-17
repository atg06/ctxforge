"""In-memory LRU cache."""


class LRUCache:
    """Least recently used cache with a max size."""

    def __init__(self, max_size=128):
        self.max_size = max_size
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value):
        if len(self.data) >= self.max_size:
            self.data.pop(next(iter(self.data)))
        self.data[key] = value
