"""ASGI config for Marina Shoes BMS."""

import os
from django.core.asgi import get_asgi_application
from django.core.exceptions import ImproperlyConfigured

from .error_pages import build_configuration_error_html

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.production")


def _configuration_error_app(error_message: str):
    body = build_configuration_error_html(error_message)

    async def _app(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return

        await send(
            {
                "type": "http.response.start",
                "status": 503,
                "headers": [
                    (b"content-type", b"text/html; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    return _app


try:
    application = get_asgi_application()
except ImproperlyConfigured as exc:
    application = _configuration_error_app(str(exc))

app = application
