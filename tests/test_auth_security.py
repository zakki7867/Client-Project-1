from datetime import timedelta
import re
import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode


User = get_user_model()


@pytest.mark.django_db
def test_email_login_success_remember_me_and_authenticated_redirect(client, owner_user):
    cache.clear()
    # Login page renders email field, password toggle, remember me, forgot password & register link
    page = client.get(reverse("accounts:login"))
    assert page.status_code == 200
    html = page.content.decode()
    assert 'name="email"' in html
    assert 'name="remember_me"' in html
    assert reverse("accounts:forgot_password") in html
    assert reverse("accounts:register") in html

    # Invalid password and unknown email produce generic non-enumerating error
    bad_pw = client.post(
        reverse("accounts:login"),
        {"email": owner_user.email, "password": "WrongPassword99!"},
    )
    assert bad_pw.status_code == 200
    assert "Invalid email address or password" in bad_pw.content.decode()

    unknown = client.post(
        reverse("accounts:login"),
        {"email": "nonexistent@marinashoes.kw", "password": "WrongPassword99!"},
    )
    assert unknown.status_code == 200
    assert "Invalid email address or password" in unknown.content.decode()

    # Login without Remember Me sets browser-close expiry (0 -> get_expire_at_browser_close() True)
    cache.clear()
    ok_session = client.post(
        reverse("accounts:login"),
        {"email": owner_user.email.upper(), "password": "Password123!"},
    )
    assert ok_session.status_code == 302
    assert ok_session["Location"] == reverse("dashboard:home")
    assert client.session.get_expire_at_browser_close() is True

    # Authenticated user is redirected away from login & register pages
    assert client.get(reverse("accounts:login")).status_code == 302
    assert client.get(reverse("accounts:register")).status_code == 302

    # Logout invalidates session and redirects to login
    logout_confirm = client.get(reverse("accounts:logout"))
    assert logout_confirm.status_code == 200
    old_session_key = client.session.session_key
    logout_resp = client.post(reverse("accounts:logout"))
    assert logout_resp.status_code == 302
    assert logout_resp["Location"] == reverse("accounts:login")
    assert not Session.objects.filter(session_key=old_session_key).exists()
    assert client.get(reverse("dashboard:home")).status_code == 302

    # Remember Me persists session for REMEMBER_ME_COOKIE_AGE
    cache.clear()
    ok_remember = client.post(
        reverse("accounts:login"),
        {"email": owner_user.email, "password": "Password123!", "remember_me": "on"},
    )
    assert ok_remember.status_code == 302
    assert client.session.get_expire_at_browser_close() is False
    assert client.session.get_expiry_age() > 86400


@pytest.mark.django_db
def test_registration_validation_duplicate_password_strength_and_lowest_privilege(client):
    mail.outbox.clear()

    # Invalid email format
    bad_email = client.post(
        reverse("accounts:register"),
        {
            "full_name": "Ali Hassan",
            "email": "not-an-email",
            "password": "StrongPass123!",
            "confirm_password": "StrongPass123!",
            "accept_terms": "on",
        },
    )
    assert bad_email.status_code == 200
    assert "Enter a valid email address" in bad_email.content.decode()

    # Password mismatch & missing uppercase
    mismatch = client.post(
        reverse("accounts:register"),
        {
            "full_name": "Ali Hassan",
            "email": "ali@marinashoes.kw",
            "password": "StrongPass123!",
            "confirm_password": "DifferentPass123!",
            "accept_terms": "on",
        },
    )
    assert mismatch.status_code == 200
    assert "Passwords do not match" in mismatch.content.decode()

    weak = client.post(
        reverse("accounts:register"),
        {
            "full_name": "Ali Hassan",
            "email": "ali@marinashoes.kw",
            "password": "lowercaseonly1",
            "confirm_password": "lowercaseonly1",
            "accept_terms": "on",
        },
    )
    assert weak.status_code == 200
    assert "uppercase" in weak.content.decode().lower()

    # Successful registration ignores any forged role/privilege params
    ok = client.post(
        reverse("accounts:register"),
        {
            "full_name": "Nadia Al-Mutairi",
            "email": "Nadia.Staff@MarinaShoes.kw",
            "password": "StrongPass123!",
            "confirm_password": "StrongPass123!",
            "accept_terms": "on",
            "role": "OWNER",
            "is_superuser": "True",
        },
    )
    assert ok.status_code == 302
    assert ok["Location"] == reverse("accounts:verification_pending")

    user = User.objects.get(email="nadia.staff@marinashoes.kw")
    assert user.role == User.Role.BILLING_STAFF
    assert user.is_superuser is False
    assert user.is_staff is False
    assert user.assigned_modules == ["dashboard"]
    assert user.email_verified is False
    assert user.check_password("StrongPass123!")
    assert not user.password.startswith("StrongPass123!")
    assert len(mail.outbox) == 1
    assert "Verify your email address" in mail.outbox[0].subject

    # Duplicate email registration blocked (case-insensitive)
    dup = client.post(
        reverse("accounts:register"),
        {
            "full_name": "Duplicate User",
            "email": "NADIA.STAFF@marinashoes.kw",
            "password": "StrongPass123!",
            "confirm_password": "StrongPass123!",
            "accept_terms": "on",
        },
    )
    assert dup.status_code == 200
    assert "already exists" in dup.content.decode()


@pytest.mark.django_db
def test_email_verification_gate_resend_expiration_and_no_token_reuse(client, api_client):
    cache.clear()
    mail.outbox.clear()

    client.post(
        reverse("accounts:register"),
        {
            "full_name": "Faisal Kuwait",
            "email": "faisal@marinashoes.kw",
            "password": "StrongPass123!",
            "confirm_password": "StrongPass123!",
            "accept_terms": "on",
        },
    )
    user = User.objects.get(email="faisal@marinashoes.kw")
    first_token = re.search(r"/accounts/verify-email/([^/\s\"']+)/", mail.outbox[0].body).group(1)

    # Even if authenticated before verification, protected operations redirect or return 403
    client.force_login(user)
    assert client.get(reverse("dashboard:home")).status_code == 302
    assert client.get(reverse("dashboard:home"))["Location"] == reverse("accounts:verification_pending")
    api_client.force_authenticate(user=user)
    assert api_client.get("/api/v1/inventory/products/").status_code == 403

    # Expired token returns 400 and shows expired state
    with override_settings(EMAIL_VERIFICATION_TIMEOUT=-10):
        expired_resp = client.get(reverse("accounts:verify_email", kwargs={"token": first_token}))
        assert expired_resp.status_code == 400
        assert "expired" in expired_resp.content.decode().lower()

    # Resend verification rotates nonce so old token can no longer be reused
    resend_resp = client.post(
        reverse("accounts:resend_verification"),
        {"email": user.email},
    )
    assert resend_resp.status_code == 302
    assert len(mail.outbox) == 2
    second_token = re.search(r"/accounts/verify-email/([^/\s\"']+)/", mail.outbox[1].body).group(1)
    assert first_token != second_token

    stale_resp = client.get(reverse("accounts:verify_email", kwargs={"token": first_token}))
    assert stale_resp.status_code == 400

    # Valid token verifies user and rejects reuse afterward
    valid_resp = client.get(reverse("accounts:verify_email", kwargs={"token": second_token}))
    assert valid_resp.status_code == 200
    user.refresh_from_db()
    assert user.email_verified is True
    assert client.get(reverse("dashboard:home")).status_code == 200

    reuse_resp = client.get(reverse("accounts:verify_email", kwargs={"token": second_token}))
    assert "already verified" in reuse_resp.content.decode().lower()


@pytest.mark.django_db
def test_forgot_password_reset_anti_enumeration_and_session_invalidation(client, owner_user):
    cache.clear()
    mail.outbox.clear()

    # Log in an active session for owner_user in a second client
    other_client = Client()
    other_client.post(
        reverse("accounts:login"),
        {"email": owner_user.email, "password": "Password123!"},
    )
    assert other_client.get(reverse("dashboard:home")).status_code == 200

    # Unknown email gives exact same generic confirmation without sending email
    unknown_resp = client.post(
        reverse("accounts:forgot_password"),
        {"email": "nobody@marinashoes.kw"},
        follow=True,
    )
    assert unknown_resp.status_code == 200
    assert "If an active account exists" in unknown_resp.content.decode()
    assert len(mail.outbox) == 0

    # Registered email sends HTML+TXT reset link with uid and token
    ok_resp = client.post(
        reverse("accounts:forgot_password"),
        {"email": owner_user.email},
        follow=True,
    )
    assert ok_resp.status_code == 200
    assert "If an active account exists" in ok_resp.content.decode()
    assert len(mail.outbox) == 1

    match = re.search(r"/accounts/reset/([^/\s\"']+)/([^/\s\"']+)/", mail.outbox[0].body)
    assert match is not None
    uidb64, token = match.groups()

    # Follow Django reset confirm redirect to set-password session token
    confirm_get = client.get(reverse("accounts:reset_password_confirm", kwargs={"uidb64": uidb64, "token": token}), follow=True)
    assert confirm_get.status_code == 200

    reset_url = confirm_get.request["PATH_INFO"]
    reset_post = client.post(
        reset_url,
        {"new_password1": "NewStrongPass99!", "new_password2": "NewStrongPass99!"},
        follow=True,
    )
    assert reset_post.status_code == 200
    assert "Password reset successful" in reset_post.content.decode()

    owner_user.refresh_from_db()
    assert owner_user.check_password("NewStrongPass99!")

    # Old session in other_client was invalidated
    assert other_client.get(reverse("dashboard:home")).status_code == 302

    # Reset token cannot be reused
    uid = urlsafe_base64_encode(force_bytes(owner_user.pk))
    reuse_get = client.get(reverse("accounts:reset_password_confirm", kwargs={"uidb64": uid, "token": token}))
    assert reuse_get.status_code == 200
    assert "invalid or has expired" in reuse_get.content.decode().lower()


@pytest.mark.django_db
def test_role_based_module_scoping_and_anti_privilege_escalation(
    client, api_client, owner_user, manager_user, billing_user, storekeeper_user
):
    # Billing staff restricted to explicit assigned_modules=["dashboard", "inventory"]
    billing_user.assigned_modules = ["dashboard", "inventory"]
    billing_user.save(update_fields=["assigned_modules"])

    client.force_login(billing_user)
    assert client.get(reverse("dashboard:home")).status_code == 200
    assert client.get(reverse("inventory:product_list")).status_code == 200
    assert client.get(reverse("sales:pos")).status_code == 403
    assert client.get(reverse("purchases:po_list")).status_code == 403
    assert client.get(reverse("accounts:user_list")).status_code == 403
    assert client.get(reverse("core:store_settings")).status_code == 403

    api_client.force_authenticate(user=billing_user)
    assert api_client.get("/api/v1/inventory/products/").status_code == 200
    assert api_client.get("/api/v1/sales/orders/").status_code == 403
    assert api_client.get("/api/v1/accounts/users/").status_code == 403

    # Manager cannot manage users, store settings, audit log, or elevate role via API
    client.force_login(manager_user)
    assert client.get(reverse("inventory:product_list")).status_code == 200
    assert client.get(reverse("reports:index")).status_code == 200
    assert client.get(reverse("accounts:user_list")).status_code == 403
    assert client.get(reverse("core:store_settings")).status_code == 403
    assert client.get(reverse("audit:audit_list")).status_code == 403
    assert client.get(reverse("accounts:user_edit", kwargs={"pk": owner_user.pk})).status_code == 403

    api_client.force_authenticate(user=manager_user)
    assert api_client.patch(f"/api/v1/accounts/users/{billing_user.pk}/", {"role": "OWNER"}, format="json").status_code == 403
    assert api_client.patch(f"/api/v1/accounts/users/{owner_user.pk}/", {"is_active": False}, format="json").status_code == 403

    # Owner cannot accidentally demote self, but can edit billing_user modules cleanly
    api_client.force_authenticate(user=owner_user)
    assert api_client.patch(f"/api/v1/accounts/users/{owner_user.pk}/", {"role": "MANAGER"}, format="json").status_code == 400

    client.force_login(owner_user)
    update_resp = client.post(
        reverse("accounts:user_edit", kwargs={"pk": billing_user.pk}),
        {
            "username": billing_user.username,
            "email": billing_user.email,
            "first_name": "Updated",
            "last_name": "Billing",
            "phone": "+96590001234",
            "role": User.Role.BILLING_STAFF,
            "assigned_modules": ["dashboard", "sales"],
            "email_verified": "on",
            "is_active": "on",
        },
    )
    assert update_resp.status_code == 302
    billing_user.refresh_from_db()
    assert billing_user.assigned_modules == ["dashboard", "sales"]

    client.force_login(billing_user)
    assert client.get(reverse("sales:pos")).status_code == 200
    assert client.get(reverse("inventory:product_list")).status_code == 403


@pytest.mark.django_db
def test_csrf_bruteforce_and_session_expiration(owner_user):
    cache.clear()
    csrf_client = Client(enforce_csrf_checks=True)
    # Missing CSRF token fails with 403
    no_csrf = csrf_client.post(
        reverse("accounts:login"),
        {"email": owner_user.email, "password": "Password123!"},
    )
    assert no_csrf.status_code == 403

    # Brute-force protection locks after 5 attempts per IP + email
    std_client = Client()
    for _ in range(5):
        r = std_client.post(
            reverse("accounts:login"),
            {"email": owner_user.email, "password": "BadPassword!"},
        )
        assert r.status_code == 200
    locked = std_client.post(
        reverse("accounts:login"),
        {"email": owner_user.email, "password": "Password123!"},
    )
    assert locked.status_code == 429

    # Session expiration enforces re-authentication
    cache.clear()
    std_client.post(
        reverse("accounts:login"),
        {"email": owner_user.email, "password": "Password123!"},
    )
    assert std_client.get(reverse("dashboard:home")).status_code == 200
    Session.objects.filter(session_key=std_client.session.session_key).update(
        expire_date=timezone.now() - timedelta(hours=1)
    )
    expired = std_client.get(reverse("dashboard:home"))
    assert expired.status_code == 302
