import secrets
from django.conf import settings
from django.core import signing

VERIFY_SALT = "marina-shoes-email-verification-v1"


def generate_verification_nonce() -> str:
    return secrets.token_urlsafe(24)


def make_email_verification_token(user) -> str:
    """Create a signed, time-limited, single-use verification token bound to uid, email, and nonce."""
    if not user.verification_token_nonce:
        user.verification_token_nonce = generate_verification_nonce()
        user.save(update_fields=["verification_token_nonce"])
    payload = {
        "uid": user.pk,
        "email": (user.email or "").strip().lower(),
        "nonce": user.verification_token_nonce,
    }
    return signing.dumps(payload, salt=VERIFY_SALT)


def load_email_verification_token(token: str) -> dict:
    """Validate and decode verification token, enforcing EMAIL_VERIFICATION_TIMEOUT."""
    max_age = getattr(settings, "EMAIL_VERIFICATION_TIMEOUT", 86400)
    return signing.loads(token, salt=VERIFY_SALT, max_age=max_age)
