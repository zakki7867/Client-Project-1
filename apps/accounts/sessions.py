import logging
from django.contrib.sessions.backends.db import SessionStore as DbSessionStore
from django.db.utils import DatabaseError, InterfaceError

logger = logging.getLogger(__name__)


class SessionStore(DbSessionStore):
    """Database session store that degrades gracefully on anonymous requests when DB is unavailable."""

    def load(self):
        try:
            return super().load()
        except (DatabaseError, InterfaceError):
            logger.warning("Session database unavailable while loading session; falling back to anonymous session.")
            self._session_key = None
            self._session_cache = {}
            self.modified = False
            return {}

    def save(self, must_create=False):
        try:
            return super().save(must_create=must_create)
        except (DatabaseError, InterfaceError):
            if self.is_empty():
                logger.warning("Skipping anonymous session save because session database is unavailable.")
                return None
            raise
