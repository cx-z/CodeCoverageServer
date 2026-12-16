"""Bounded in-process protocol sessions, independent from coverage snapshot identities."""
import secrets
import threading
import time


class MCPSessions:
    """Owns session state under one lock; no network/storage work occurs inside it."""

    def __init__(self):
        """Starts an empty bounded registry with one-hour idle expiry."""
        self._lock = threading.Lock()
        self._sessions = {}

    def create(self, owner, protocol):
        """Allocates a cryptographically random, token-bound session without evicting active clients."""
        with self._lock:
            now = time.monotonic()
            self._sessions = {k:v for k,v in self._sessions.items() if now-v[2] < 3600}
            if len(self._sessions) >= 1024:
                return None
            session = secrets.token_urlsafe(32)
            self._sessions[session] = (owner, protocol, now, False)
            return session

    def use(self, session, owner, *, initialized=False, delete=False):
        """Rechecks ownership/expiry and advances protocol initialization atomically."""
        with self._lock:
            item = self._sessions.get(session)
            if item is None or item[0] != owner or time.monotonic()-item[2] >= 3600:
                return None
            if delete:
                del self._sessions[session]
            else:
                self._sessions[session] = (*item[:2], time.monotonic(), item[3] or initialized)
            return item
