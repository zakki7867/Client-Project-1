"""WSGI config for Marina Shoes BMS."""

import os
from django.core.exceptions import ImproperlyConfigured
from django.core.wsgi import get_wsgi_application

from .error_pages import build_configuration_error_html

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.production")


def _configuration_error_app(error_message: str):
    body = build_configuration_error_html(error_message)

    def _app(environ, start_response):
        start_response(
            "503 Service Unavailable",
            [
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
            ],
        )
        return [body]

    return _app


try:
    application = get_wsgi_application()
except ImproperlyConfigured as exc:
    application = _configuration_error_app(str(exc))

app = application
