"""Authentication session handling."""
import hashlib


def hash_password(password, salt):
    """Hash a password with the given salt."""
    return hashlib.sha256((salt + password).encode()).hexdigest()


class SessionManager:
    """Creates and validates login sessions."""

    def __init__(self, store):
        self.store = store

    def login(self, user, password):
        """Check credentials and open a session."""
        if hash_password(password, user.salt) != user.pw_hash:
            raise PermissionError("bad credentials")
        return self.store.put(user.name)

    def logout(self, session_id):
        self.store.delete(session_id)
