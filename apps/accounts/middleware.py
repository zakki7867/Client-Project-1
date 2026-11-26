from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse


class EmailVerificationMiddleware:
    """Block unverified non-super-admin accounts from accessing protected business operations."""

    EXEMPT_PREFIXES = (
        "/accounts/login/",
        "/accounts/logout/",
        "/accounts/register/",
        "/accounts/verify-email/",
        "/accounts/verification-pending/",
        "/accounts/resend-verification/",
        "/accounts/forgot-password/",
        "/accounts/reset/",
        "/i18n/",
        "/healthz/",
        "/static/",
        "/media/",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user and user.is_authenticated and not user.is_owner and not user.email_verified:
            path = request.path_info or "/"
            if not any(path.startswith(prefix) for prefix in self.EXEMPT_PREFIXES):
                if path.startswith("/api/"):
                    return JsonResponse(
                        {"detail": "Email verification required before accessing business operations."},
                        status=403,
                    )
                return redirect(reverse("accounts:verification_pending"))
        return self.get_response(request)
