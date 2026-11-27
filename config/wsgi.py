"""WSGI config for Marina Shoes BMS."""

import html
import os
from django.core.exceptions import ImproperlyConfigured
from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.production")


def _configuration_error_app(error_message: str):
    safe_msg = html.escape(error_message)
    body = (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>MARINA SHOES — Configuration Required</title>"
        "<style>body{font-family:system-ui,-apple-system,sans-serif;background:#f1f5f9;color:#0f172a;"
        "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:16px}"
        ".card{max-width:560px;background:#fff;border:1px solid #e2e8f0;border-radius:16px;padding:28px;"
        "box-shadow:0 10px 25px rgba(15,23,42,.08)}h1{margin:0 0 8px;font-size:20px}"
        "p{color:#475569;line-height:1.6;font-size:14px}code{background:#f1f5f9;padding:2px 6px;"
        "border-radius:6px;font-size:12px}</style></head><body><div class='card'>"
        "<h1>MARINA SHOES — Setup Required</h1>"
        f"<p><strong>Configuration notice:</strong> {safe_msg}</p>"
        "<p>Set required environment variables in your hosting dashboard: "
        "<code>SECRET_KEY</code> (50+ random characters), <code>DEBUG=False</code>, and "
        "<code>DATABASE_URL</code> (PostgreSQL connection URI), then redeploy.</p>"
        "</div></body></html>"
    ).encode("utf-8")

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
