import os
from pathlib import Path
import subprocess
import sys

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
        "import environ, importlib; environ.Env.read_env = lambda *a, **k: None; "
        "import config.wsgi; assert hasattr(config.wsgi, 'app'); "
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
