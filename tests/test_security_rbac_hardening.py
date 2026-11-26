import os
import subprocess
import sys
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings


@pytest.mark.parametrize(
    "env_overrides",
    [
        {"SECRET_KEY": "change-me-to-a-long-random-secret-key-in-production-here"},
        {"SECRET_KEY": "short-key-under-50"},
        {"SECRET_KEY": "v9x#K2mP!8qLz4@Rn7sTf0^Wp3&Yh6*Jc1+Gd5_Vb9=Xw2zQ4!extra", "DEBUG": "True"},
    ],
)
def test_production_settings_raise_improperly_configured(env_overrides):
    code = (
        "import environ; environ.Env.read_env = lambda *a, **k: None; "
        "import importlib; importlib.import_module('config.settings.production')"
    )
    env = {k: v for k, v in os.environ.items() if k not in ("SECRET_KEY", "DEBUG", "DJANGO_SETTINGS_MODULE")}
    env.update(env_overrides)
    res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert res.returncode != 0
    assert "ImproperlyConfigured" in res.stderr


@pytest.mark.django_db
def test_seed_data_refuses_when_debug_false():
    with override_settings(DEBUG=False):
        with pytest.raises(CommandError, match="DEBUG=False"):
            call_command("seed_data")


@pytest.mark.django_db
def test_healthz_exempt_from_ssl_redirect_and_host_checks(client):
    with override_settings(SECURE_SSL_REDIRECT=True, ALLOWED_HOSTS=["erp.marinashoes.kw"]):
        resp = client.get(
            "/healthz/",
            HTTP_HOST="10.20.30.40:8000",
            secure=False,
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role_fixture, method, path, headers, expected_status",
    [
        # User management, Store Settings, Locations, Audit: OWNER only
        ("manager_user", "GET", "/accounts/users/", {}, 403),
        ("billing_user", "GET", "/accounts/users/", {}, 403),
        ("storekeeper_user", "GET", "/accounts/users/", {}, 403),
        ("manager_user", "GET", "/core/settings/", {}, 403),
        ("billing_user", "GET", "/core/settings/", {}, 403),
        ("storekeeper_user", "GET", "/core/settings/", {}, 403),
        ("manager_user", "GET", "/core/locations/", {}, 403),
        ("billing_user", "GET", "/audit/", {}, 403),
        ("storekeeper_user", "GET", "/audit/", {}, 403),
        # Finance & Expenses: OWNER / MANAGER only
        ("billing_user", "GET", "/finance/", {}, 403),
        ("storekeeper_user", "GET", "/finance/", {}, 403),
        ("billing_user", "GET", "/expenses/", {}, 403),
        ("storekeeper_user", "GET", "/expenses/", {}, 403),
        ("billing_user", "GET", "/payments/aging/", {}, 403),
        ("storekeeper_user", "GET", "/payments/aging/", {}, 403),
        # Purchases & Inventory write: OWNER / MANAGER / STOREKEEPER only
        ("billing_user", "GET", "/purchases/orders/", {}, 403),
        ("billing_user", "GET", "/inventory/stock-movements/", {}, 403),
        ("billing_user", "GET", "/inventory/transfers/", {}, 403),
        ("billing_user", "GET", "/inventory/counts/", {}, 403),
        ("billing_user", "GET", "/reports/", {}, 403),
        # Sales, POS, Customers, Invoicing, Payments & POS HTMX partial: blocked for STOREKEEPER
        ("storekeeper_user", "GET", "/sales/pos/", {}, 403),
        ("storekeeper_user", "GET", "/sales/pos/search/?q=shoe", {"HTTP_HX_REQUEST": "true"}, 403),
        ("storekeeper_user", "GET", "/sales/orders/", {}, 403),
        ("storekeeper_user", "GET", "/customers/", {}, 403),
        ("storekeeper_user", "GET", "/invoicing/", {}, 403),
        ("storekeeper_user", "GET", "/payments/", {}, 403),
        # HTMX Inventory product table search allowed for BILLING_STAFF (200)
        ("billing_user", "GET", "/inventory/?q=shoe", {"HTTP_HX_REQUEST": "true"}, 200),
        # DRF API forbidden endpoints per role
        ("manager_user", "GET", "/api/v1/accounts/users/", {}, 403),
        ("manager_user", "GET", "/api/v1/audit/", {}, 403),
        ("billing_user", "GET", "/api/v1/finance/summary/", {}, 403),
        ("storekeeper_user", "GET", "/api/v1/finance/summary/", {}, 403),
        ("storekeeper_user", "GET", "/api/v1/customers/", {}, 403),
        ("storekeeper_user", "GET", "/api/v1/invoicing/invoices/", {}, 403),
        ("storekeeper_user", "GET", "/api/v1/payments/", {}, 403),
        ("billing_user", "GET", "/api/v1/purchases/orders/", {}, 403),
        ("billing_user", "POST", "/api/v1/inventory/products/", {}, 403),
        ("manager_user", "DELETE", "/api/v1/expenses/", {}, 403),
    ],
)
def test_parametrized_role_403_enforcement_views_api_and_htmx(
    client, api_client, request, role_fixture, method, path, headers, expected_status
):
    user = request.getfixturevalue(role_fixture)
    if path.startswith("/api/"):
        api_client.force_authenticate(user=user)
        resp = getattr(api_client, method.lower())(path, {}, format="json")
    else:
        client.force_login(user)
        resp = getattr(client, method.lower())(path, **headers)
    assert resp.status_code == expected_status, f"{role_fixture} {method} {path} expected {expected_status}, got {resp.status_code}"
