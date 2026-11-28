import logging
import threading
from django.conf import settings
from django.core.management import call_command
from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from .views import HealthCheckView

logger = logging.getLogger(__name__)
_MIGRATION_LOCK = threading.Lock()
_MIGRATIONS_SYNCED = False


def ensure_vercel_migrations() -> None:
    """Apply pending Django migrations once per warm Vercel worker when connected to DB."""
    global _MIGRATIONS_SYNCED
    if _MIGRATIONS_SYNCED:
        return
    if not getattr(settings, "IS_VERCEL", False) or getattr(settings, "IS_VERCEL_BUILD", False):
        return

    from django.db.utils import DatabaseError, InterfaceError

    with _MIGRATION_LOCK:
        if _MIGRATIONS_SYNCED:
            return
        conn = connections["default"]
        try:
            executor = MigrationExecutor(conn)
            targets = executor.loader.graph.leaf_nodes()
            plan = executor.migration_plan(targets)
        except (DatabaseError, InterfaceError) as conn_err:
            logger.warning("Skipping auto-migrate check due to database connectivity/schema state: %s", conn_err)
            return

        if plan:
            logger.info("Detected %d pending migration(s) on Vercel runtime; applying automatically.", len(plan))
            try:
                call_command("migrate", verbosity=1, interactive=False)
            except Exception:
                # Re-check in case a concurrent serverless worker finished applying the same migration.
                conn.close()
                recheck = MigrationExecutor(conn)
                if recheck.migration_plan(recheck.loader.graph.leaf_nodes()):
                    logger.exception("Automatic Vercel runtime migration failed.")
                    raise
        _MIGRATIONS_SYNCED = True


class HealthzBypassMiddleware:
    """Serve /healthz/ directly before SecurityMiddleware and CommonMiddleware so probes bypass SSL redirect and Host checks."""

    def __init__(self, get_response):
        self.get_response = get_response
        self._health_view = HealthCheckView.as_view()

    def __call__(self, request):
        if request.path_info in ("/healthz", "/healthz/"):
            return self._health_view(request)
        return self.get_response(request)


class VercelAutoMigrateMiddleware:
    """Ensure Vercel serverless deployments apply pending schema migrations automatically on cold start."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, "IS_VERCEL", False) and not getattr(settings, "IS_VERCEL_BUILD", False):
            ensure_vercel_migrations()
        return self.get_response(request)
