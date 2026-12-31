"""Short-lived display data. Never used as proof of identity or persisted."""

from hashlib import sha256
from threading import Lock
from time import monotonic

from backend.security.sessions import ABSOLUTE_LIFETIME


class SessionProfiles:
    def __init__(self) -> None:
        self._entries: dict[bytes, tuple[float, dict[str, str]]] = {}
        self._lock = Lock()

    def put(self, token: str, name: str, email: str) -> None:
        key = sha256(token.encode()).digest()
        with self._lock:
            now = monotonic()
            while self._entries:
                first = next(iter(self._entries))
                if self._entries[first][0] > now and len(self._entries) < 1024:
                    break
                del self._entries[first]
            self._entries[key] = (
                now + ABSOLUTE_LIFETIME.total_seconds(),
                {"name": name, "email": email},
            )

    def get(self, token: str) -> dict[str, str]:
        key = sha256(token.encode()).digest()
        with self._lock:
            entry = self._entries.get(key)
            if entry and entry[0] > monotonic():
                return entry[1].copy()
            self._entries.pop(key, None)
            return {}

    def purge_expired(self) -> None:
        with self._lock:
            now = monotonic()
            for key, (expiry, _) in list(self._entries.items()):
                if expiry <= now:
                    del self._entries[key]

    def remove(self, token: str) -> None:
        with self._lock:
            self._entries.pop(sha256(token.encode()).digest(), None)
