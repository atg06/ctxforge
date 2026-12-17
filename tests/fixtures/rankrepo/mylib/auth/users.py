"""User records."""
from mylib.auth.tokens import hash_password


class User:
    def __init__(self, name, password):
        self.name = name
        self.salt = "s" + name
        self.pw_hash = hash_password(password, self.salt)


def create_user(name, password):
    """Create a new user."""
    return User(name, password)
