import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from apps.core.models import StoreSettings

User = get_user_model()


@pytest.fixture
def store_settings(db):
    return StoreSettings.get_settings()


@pytest.fixture
def owner_user(db):
    return User.objects.create_user(
        username="owner",
        email="owner@marinashoes.kw",
        password="Password123!",
        role=User.Role.OWNER,
        email_verified=True,
    )


@pytest.fixture
def manager_user(db):
    return User.objects.create_user(
        username="manager",
        email="manager@marinashoes.kw",
        password="Password123!",
        role=User.Role.MANAGER,
        email_verified=True,
    )


@pytest.fixture
def billing_user(db):
    return User.objects.create_user(
        username="billing",
        email="billing@marinashoes.kw",
        password="Password123!",
        role=User.Role.BILLING_STAFF,
        email_verified=True,
    )


@pytest.fixture
def storekeeper_user(db):
    return User.objects.create_user(
        username="storekeeper",
        email="storekeeper@marinashoes.kw",
        password="Password123!",
        role=User.Role.STOREKEEPER,
        email_verified=True,
    )


@pytest.fixture
def api_client():
    return APIClient()
