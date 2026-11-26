from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

UserModel = get_user_model()


class EmailAuthenticationBackend(ModelBackend):
    """Authenticate primarily by normalized email address (case-insensitive)."""

    def authenticate(self, request, username=None, password=None, email=None, **kwargs):
        login_id = (email or username or "").strip()
        if not login_id or password is None:
            return None

        user = None
        if "@" in login_id:
            user = UserModel._default_manager.filter(email__iexact=login_id).first()
        else:
            # Prefer email match even if non-email wasn't passed; fallback to username only for legacy support
            user = UserModel._default_manager.filter(email__iexact=login_id).first()
            if user is None:
                user = UserModel._default_manager.filter(username__iexact=login_id).first()

        if user is None:
            # Mitigate timing-based user enumeration
            UserModel().set_password(password)
            return None

        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
