import logging
from urllib.parse import urljoin
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse

from .tokens import generate_verification_nonce, make_email_verification_token

logger = logging.getLogger(__name__)


def build_absolute_app_url(path: str, request=None) -> str:
    """Build an absolute URL using SITE_URL when configured, otherwise falling back to request host."""
    base = (getattr(settings, "SITE_URL", "") or "").strip()
    if base:
        return urljoin(base.rstrip("/") + "/", path.lstrip("/"))
    if request is not None:
        return request.build_absolute_uri(path)
    return path


def send_verification_email(user, request=None, *, rotate_nonce: bool = True) -> bool:
    """Send branded HTML + plain-text email verification message with a single-use token."""
    if not user.email:
        return False

    if rotate_nonce or not user.verification_token_nonce:
        user.verification_token_nonce = generate_verification_nonce()
        user.save(update_fields=["verification_token_nonce"])

    token = make_email_verification_token(user)
    verify_path = reverse("accounts:verify_email", kwargs={"token": token})
    verify_url = build_absolute_app_url(verify_path, request=request)
    expiry_hours = max(int(getattr(settings, "EMAIL_VERIFICATION_TIMEOUT", 86400) // 3600), 1)

    ctx = {
        "user": user,
        "verify_url": verify_url,
        "expiry_hours": expiry_hours,
        "site_url": getattr(settings, "SITE_URL", ""),
    }
    subject = "Verify your email address — MARINA SHOES"
    text_body = render_to_string("accounts/emails/verify_email.txt", ctx)
    html_body = render_to_string("accounts/emails/verify_email.html", ctx)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
    )
    msg.attach_alternative(html_body, "text/html")
    try:
        msg.send(fail_silently=False)
        return True
    except Exception:
        logger.exception("Failed to dispatch verification email for user_id=%s", user.pk)
        return False
