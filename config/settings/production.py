"""Production settings with strict secret validation, Vercel serverless support, and HTTPS enforcement."""

import os
from urllib.parse import urlparse
from django.core.exceptions import ImproperlyConfigured
from .base import *  # noqa: F401,F403

DEBUG = env.bool("DEBUG", default=False)  # noqa: F405
if DEBUG:
    raise ImproperlyConfigured("DEBUG must be False when using config.settings.production.")

IS_VERCEL = any(
    os.environ.get(var)
    for var in (
        "VERCEL",
        "VERCEL_ENV",
        "VERCEL_URL",
        "VERCEL_PROJECT_PRODUCTION_URL",
        "VERCEL_REGION",
        "NOW_REGION",
    )
)
IS_VERCEL_BUILD = bool(
    os.environ.get("NOW_BUILDER")
    or (os.environ.get("VERCEL") and os.environ.get("CI"))
)

_SECRET = SECRET_KEY or ""  # noqa: F405
if not IS_VERCEL_BUILD and ("change-me" in _SECRET.lower() or len(_SECRET) < 50):
    raise ImproperlyConfigured(
        "Production SECRET_KEY must not be a placeholder and must be at least 50 characters long."
    )

_STATIC_MANIFEST_EXISTS = (STATIC_ROOT / "staticfiles.json").exists()  # noqa: F405
if IS_VERCEL or not _STATIC_MANIFEST_EXISTS:
    WHITENOISE_USE_FINDERS = True
    STORAGES["staticfiles"] = {  # noqa: F405
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    }

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])  # noqa: F405

if IS_VERCEL:
    if ".vercel.app" not in ALLOWED_HOSTS:  # noqa: F405
        ALLOWED_HOSTS = [*ALLOWED_HOSTS, ".vercel.app"]  # noqa: F405
    for _host_var in ("VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL"):
        _host_val = os.environ.get(_host_var, "").strip()
        if _host_val:
            if _host_val not in ALLOWED_HOSTS:  # noqa: F405
                ALLOWED_HOSTS.append(_host_val)  # noqa: F405
            _origin = f"https://{_host_val}"
            if _origin not in CSRF_TRUSTED_ORIGINS:
                CSRF_TRUSTED_ORIGINS.append(_origin)
    if "https://*.vercel.app" not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append("https://*.vercel.app")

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

DATABASES["default"]["CONN_MAX_AGE"] = env.int(  # noqa: F405
    "DB_CONN_MAX_AGE",
    default=0 if IS_VERCEL else 60,
)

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
