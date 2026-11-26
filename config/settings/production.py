"""Production settings with strict secret validation, hardened security headers, and HTTPS enforcement."""

from urllib.parse import urlparse
from django.core.exceptions import ImproperlyConfigured
from .base import *  # noqa: F401,F403

DEBUG = env.bool("DEBUG", default=False)  # noqa: F405
if DEBUG:
    raise ImproperlyConfigured("DEBUG must be False when using config.settings.production.")

_SECRET = SECRET_KEY or ""  # noqa: F405
if "change-me" in _SECRET.lower() or len(_SECRET) < 50:
    raise ImproperlyConfigured(
        "Production SECRET_KEY must not be a placeholder and must be at least 50 characters long."
    )

_STATIC_MANIFEST_EXISTS = (STATIC_ROOT / "staticfiles.json").exists()  # noqa: F405
if not _STATIC_MANIFEST_EXISTS:
    WHITENOISE_USE_FINDERS = True
    STORAGES["staticfiles"] = {  # noqa: F405
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    }

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])  # noqa: F405
if SITE_URL:  # noqa: F405
    _parsed_site = urlparse(SITE_URL)  # noqa: F405
    if _parsed_site.scheme and _parsed_site.netloc:
        _site_origin = f"{_parsed_site.scheme}://{_parsed_site.netloc}"
        if _site_origin not in CSRF_TRUSTED_ORIGINS:
            CSRF_TRUSTED_ORIGINS.append(_site_origin)
    if _parsed_site.hostname and _parsed_site.hostname not in ALLOWED_HOSTS:  # noqa: F405
        ALLOWED_HOSTS = [*ALLOWED_HOSTS, _parsed_site.hostname]  # noqa: F405

SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=True)  # noqa: F405
SECURE_REDIRECT_EXEMPT = [r"^healthz/?$"]
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
X_FRAME_OPTIONS = "DENY"

DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)  # noqa: F405

SENTRY_DSN = env("SENTRY_DSN", default="").strip()  # noqa: F405
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[DjangoIntegration()],
        traces_sample_rate=env.float("SENTRY_TRACES_SAMPLE_RATE", default=0.0),  # noqa: F405
        send_default_pii=False,
        environment=env("SENTRY_ENVIRONMENT", default="production"),  # noqa: F405
    )
