import os
from pathlib import Path
import subprocess
import sys
import pytest
from django.test import override_settings
from django.urls import reverse

BASE_DIR = Path(__file__).resolve().parent.parent


def test_docker_and_vercel_zero_config_layout():
    assert not (BASE_DIR / "vercel.json").exists()
    assert not (BASE_DIR / "pyproject.toml").exists()
    assert (BASE_DIR / "ruff.toml").exists()
    assert (BASE_DIR / ".coveragerc").exists()

    dockerfile = (BASE_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "collectstatic" in dockerfile
    assert "build-essential" not in dockerfile
    assert "libpq-dev" not in dockerfile
    assert "libgdk-pixbuf-2.0-0" in dockerfile
    assert "libpango-1.0-0" in dockerfile
    assert "libpangoft2-1.0-0" in dockerfile
    cmd_line = [ln for ln in dockerfile.splitlines() if ln.startswith("CMD ")][0]
    assert "migrate" not in cmd_line
    assert "gunicorn" in cmd_line

    compose = (BASE_DIR / "docker-compose.yml").read_text(encoding="utf-8")
    assert "postgres:" in compose
    assert "/app/media" in compose
    assert "/app/backups" in compose
    assert "migrate" in compose

    reqs = (BASE_DIR / "requirements.txt").read_text(encoding="utf-8")
    reqs_dev = (BASE_DIR / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "pytest" not in reqs
    assert "weasyprint>=61.0,<71.0" in reqs
    assert "sentry-sdk" in reqs
    assert "pytest-cov" in reqs_dev
    assert "ruff" in reqs_dev
    assert (BASE_DIR / "requirements.lock").exists()


def test_vercel_build_detection_without_env_file_or_secrets():
    code = (
        "import environ; environ.Env.read_env = lambda *a, **k: None; "
        "import config.wsgi, config.asgi; "
        "assert hasattr(config.wsgi, 'app'); assert hasattr(config.asgi, 'app'); "
        "from django.conf import settings; assert settings.WSGI_APPLICATION == 'config.wsgi.application'; "
        "assert '.vercel.app' in settings.ALLOWED_HOSTS"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("SECRET_KEY", "DEBUG", "DATABASE_URL", "ALLOWED_HOSTS", "DJANGO_SETTINGS_MODULE")
    }
    env.update({"VERCEL": "1", "CI": "1", "DATABASE_URL": ""})
    res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_wsgi_graceful_503_when_runtime_secret_key_missing_or_session_db_down():
    # Missing SECRET_KEY at WSGI/ASGI runtime returns actionable 503 instead of unhandled Lambda crash
    code = (
        "import io, environ; environ.Env.read_env = lambda *a, **k: None; "
        "import config.wsgi; st = {}; "
        "body = b''.join(config.wsgi.app({'REQUEST_METHOD':'GET','PATH_INFO':'/'}, lambda s, h, e=None: st.setdefault('s', s))); "
        "print(st['s'], 'SECRET_KEY' in body.decode())"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("SECRET_KEY", "DEBUG", "DATABASE_URL", "DJANGO_SETTINGS_MODULE", "CI", "NOW_BUILDER")
    }
    env.update({"VERCEL": "1"})
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "503 Service Unavailable True" in r.stdout

    asgi_code = (
        "import environ\n"
        "environ.Env.read_env = lambda *a, **k: None\n"
        "import config.asgi\n"
        "msgs = []\n"
        "async def run():\n"
        "  async def recv(): return {'type': 'http.request', 'body': b''}\n"
        "  async def send(m): msgs.append(m)\n"
        "  await config.asgi.app({'type': 'http', 'method': 'GET', 'path': '/'}, recv, send)\n"
        "coro = run()\n"
        "try:\n"
        "  while True: coro.send(None)\n"
        "except StopIteration: pass\n"
        "print(msgs[0]['status'], 'SECRET_KEY' in msgs[1]['body'].decode())\n"
    )
    r_asgi = subprocess.run([sys.executable, "-c", asgi_code], env=env, capture_output=True, text=True)
    assert r_asgi.returncode == 0, r_asgi.stderr
    assert "503 True" in r_asgi.stdout

    # Stale sessionid cookie with unreachable Postgres does NOT return 500 on / or /accounts/login/
    code_cookie = (
        "import io, environ\n"
        "environ.Env.read_env = lambda *a, **k: None\n"
        "import config.wsgi\n"
        "for path in ['/', '/accounts/login/']:\n"
        "  st = {}\n"
        "  env = {'REQUEST_METHOD':'GET','PATH_INFO':path,'QUERY_STRING':'','SERVER_NAME':'app.vercel.app','SERVER_PORT':'443','HTTP_HOST':'app.vercel.app','HTTP_X_FORWARDED_PROTO':'https','HTTP_COOKIE':'sessionid=stale','wsgi.url_scheme':'https','wsgi.input':io.BytesIO(b'')}\n"
        "  b''.join(config.wsgi.app(env, lambda s, h, e=None: st.setdefault('s', s)))\n"
        "  print(path, st['s'])\n"
    )
    env_pg = {
        **env,
        "SECRET_KEY": "x" * 55,
        "DATABASE_URL": "postgres://u:p@127.0.0.1:59999/db",
    }
    r2 = subprocess.run([sys.executable, "-c", code_cookie], env=env_pg, capture_output=True, text=True)
    assert r2.returncode == 0, r2.stderr
    assert "/ 302 Found" in r2.stdout
    assert "/accounts/login/ 200 OK" in r2.stdout


@pytest.mark.django_db
def test_favicon_and_custom_error_pages(client):
    fav = client.get("/favicon.ico")
    assert fav.status_code == 200
    assert fav["Content-Type"].startswith("image/svg+xml")

    assert client.get(reverse("accounts:login")).status_code == 200

    with override_settings(DEBUG=False):
        r404 = client.get("/definitely-missing-marina-route/")
        assert r404.status_code == 404
        assert b"Page not found" in r404.content
        assert b"Page not found (404)" not in r404.content


def test_optional_sentry_sdk_initialization():
    code = (
        "import environ, sentry_sdk; environ.Env.read_env = lambda *a, **k: None; "
        "calls = []; sentry_sdk.init = lambda **kw: calls.append(kw); "
        "import importlib; importlib.import_module('config.settings.production'); "
        "print('SENTRY_CALLS:', len(calls), calls[0]['environment'] if calls else None)"
    )
    base_env = {k: v for k, v in os.environ.items() if k not in ("SENTRY_DSN", "DEBUG", "SECRET_KEY")}
    base_env["SECRET_KEY"] = "v9x#K2mP!8qLz4@Rn7sTf0^Wp3&Yh6*Jc1+Gd5_Vb9=Xw2zQ4!extra"

    r_off = subprocess.run([sys.executable, "-c", code], env={**base_env, "SENTRY_DSN": ""}, capture_output=True, text=True)
    assert r_off.returncode == 0
    assert "SENTRY_CALLS: 0" in r_off.stdout

    r_on = subprocess.run(
        [sys.executable, "-c", code],
        env={**base_env, "SENTRY_DSN": "https://public@example.ingest.sentry.io/1", "SENTRY_ENVIRONMENT": "staging"},
        capture_output=True,
        text=True,
    )
    assert r_on.returncode == 0
    assert "SENTRY_CALLS: 1 staging" in r_on.stdout


def test_postgres_url_fallback_and_supabase_query_sanitization():
    code = (
        "import environ; environ.Env.read_env = lambda *a, **k: None; "
        "from django.conf import settings; "
        "db = settings.DATABASES['default']; "
        "print(db['ENGINE'], db['NAME'], db.get('OPTIONS', {}))"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_URL_NON_POOLING", "DJANGO_SETTINGS_MODULE")
    }
    env.update(
        {
            "DJANGO_SETTINGS_MODULE": "config.settings.base",
            "POSTGRES_URL": "postgres://user:pass@aws-0-us-east-1.pooler.supabase.com:6543/postgres?sslmode=require&supa=base-pooler.x",
        }
    )
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "django.db.backends.postgresql" in r.stdout
    assert "supa" not in r.stdout
    assert "sslmode" in r.stdout


def test_vercel_runtime_auto_migrates_pre_wholesale_database(tmp_path):
    """Vercel runtime automatically applies pending migrations on cold start without returning HTTP 500."""
    tmp_db = tmp_path / "vercel_pre_wholesale.sqlite3"
    base_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_URL_NON_POOLING", "DJANGO_SETTINGS_MODULE", "CI", "NOW_BUILDER", "DEBUG")
    }
    base_env.update(
        {
            "DJANGO_SETTINGS_MODULE": "config.settings.production",
            "VERCEL": "1",
            "DEBUG": "False",
            "SECURE_SSL_REDIRECT": "True",
            "ALLOWED_HOSTS": "*",
            "SECRET_KEY": "x" * 55,
            "DATABASE_URL": f"sqlite:///{tmp_db}",
        }
    )

    # 1. Initialize database at the pre-9ed490c migration state (core 0005, customers 0003, inventory 0003, invoicing 0004)
    init_code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "from apps.accounts.models import User; "
        "call_command('migrate', 'contenttypes', verbosity=0); "
        "call_command('migrate', 'auth', verbosity=0); "
        "call_command('migrate', 'core', '0005', verbosity=0); "
        "call_command('migrate', 'accounts', verbosity=0); "
        "call_command('migrate', 'sessions', verbosity=0); "
        "call_command('migrate', 'audit', verbosity=0); "
        "call_command('migrate', 'customers', '0003', verbosity=0); "
        "call_command('migrate', 'inventory', '0003', verbosity=0); "
        "call_command('migrate', 'purchases', '0003', verbosity=0); "
        "call_command('migrate', 'sales', '0003', verbosity=0); "
        "call_command('migrate', 'invoicing', '0004', verbosity=0); "
        "call_command('migrate', 'payments', verbosity=0); "
        "call_command('migrate', 'expenses', verbosity=0); "
        "User.objects.create_user(username='vowner', email='v@kw.test', password='Password123!', role='OWNER', email_verified=True)"
    )
    r_init = subprocess.run([sys.executable, "-c", init_code], env=base_env, capture_output=True, text=True)
    assert r_init.returncode == 0, r_init.stderr

    # 2. Simulate first Vercel HTTP requests hitting WSGI: login + dashboard must auto-migrate and return 200 OK
    req_code = (
        "import django; django.setup(); "
        "from django.test import Client; "
        "c = Client(raise_request_exception=True); "
        "hdr = {'HTTP_HOST': 'app.vercel.app', 'HTTP_X_FORWARDED_PROTO': 'https', 'HTTP_X_FORWARDED_FOR': '198.51.100.10:54321'}; "
        "r_post = c.post('/accounts/login/', {'email': 'v@kw.test', 'password': 'Password123!'}, **hdr); "
        "r_dash = c.get('/', **hdr); "
        "print('STATUSES:', r_post.status_code, r_dash.status_code)"
    )
    r_req = subprocess.run([sys.executable, "-c", req_code], env=base_env, capture_output=True, text=True)
    assert r_req.returncode == 0, r_req.stderr
    assert "STATUSES: 302 200" in r_req.stdout
