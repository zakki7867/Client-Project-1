from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as auth_login, logout as auth_logout
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import (
    LoginView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.contrib.sessions.models import Session
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db.utils import DatabaseError, InterfaceError
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import CreateView, FormView, ListView, TemplateView, UpdateView

from apps.audit.models import AuditLog
from apps.audit.services import log_audit
from apps.core.utils import get_client_ip
from .emails import send_verification_email
from .forms import (
    ForgotPasswordForm,
    LoginForm,
    RegisterForm,
    ResendVerificationForm,
    StaffUserCreateForm,
    StaffUserUpdateForm,
    StyledSetPasswordForm,
)
from .models import User
from .permissions import RoleRequiredMixin
from .tokens import generate_verification_nonce, load_email_verification_token

MAX_LOGIN_ATTEMPTS = 5
MAX_IDENTIFIER_LOGIN_ATTEMPTS = 10
LOGIN_LOCKOUT_SECONDS = 300
RESEND_COOLDOWN_SECONDS = 60
RESET_RATE_LIMIT = 5
RESET_RATE_SECONDS = 900


def _invalidate_user_sessions(user_id: int) -> None:
    """Terminate all persisted sessions belonging to user_id (best-effort across DB sessions)."""
    target_id = str(user_id)
    now = timezone.now()
    for session in Session.objects.filter(expire_date__gte=now).iterator():
        try:
            data = session.get_decoded()
        except Exception:
            continue
        if str(data.get("_auth_user_id", "")) == target_id:
            session.delete()


class UserLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def _cache_keys(self, request, identifier: str) -> tuple[str, str]:
        ip = get_client_ip(request) or "unknown"
        ident = identifier.strip().lower()
        return f"login_fail:{ip}:{ident}", f"login_fail_user:{ident}"

    def post(self, request, *args, **kwargs):
        identifier = request.POST.get("email") or request.POST.get("username") or ""
        ip_key, user_key = self._cache_keys(request, identifier)
        if cache.get(ip_key, 0) >= MAX_LOGIN_ATTEMPTS or cache.get(user_key, 0) >= MAX_IDENTIFIER_LOGIN_ATTEMPTS:
            form = self.get_form()
            form.add_error(
                None,
                _("Too many failed login attempts. Please wait 5 minutes and try again."),
            )
            return self.render_to_response(self.get_context_data(form=form), status=429)
        try:
            return super().post(request, *args, **kwargs)
        except (DatabaseError, InterfaceError):
            form = self.get_form()
            form.add_error(
                None,
                _(
                    "Database is unavailable or migrations are pending. "
                    "Verify DATABASE_URL and run manage.py migrate."
                ),
            )
            return self.render_to_response(self.get_context_data(form=form), status=503)

    def form_valid(self, form):
        user = form.get_user()
        ident = (self.request.POST.get("email") or user.email or user.username or "").strip().lower()
        ip_key, user_key = self._cache_keys(self.request, ident)
        # Also clear username-scoped keys if any existed from programmatic checks
        uname_ip_key, uname_key = self._cache_keys(self.request, user.username)
        cache.delete_many([ip_key, user_key, uname_ip_key, uname_key])

        auth_login(self.request, user)
        log_audit(
            user=user,
            action=AuditLog.Action.UPDATE,
            instance=user,
            changes={"event": "login", "remember_me": bool(form.cleaned_data.get("remember_me"))},
            request=self.request,
            notes="User signed in",
        )
        remember = form.cleaned_data.get("remember_me")
        if remember:
            self.request.session.set_expiry(getattr(settings, "REMEMBER_ME_COOKIE_AGE", 1209600))
        else:
            self.request.session.set_expiry(0)

        if not user.is_owner and not user.email_verified:
            self.request.session["pending_verification_email"] = user.email
            messages.warning(
                self.request,
                _("Please verify your email address before accessing business modules."),
            )
            return redirect("accounts:verification_pending")

        return redirect(self.get_success_url())

    def form_invalid(self, form):
        identifier = self.request.POST.get("email") or self.request.POST.get("username") or ""
        ip_key, user_key = self._cache_keys(self.request, identifier)
        cache.set(ip_key, cache.get(ip_key, 0) + 1, timeout=LOGIN_LOCKOUT_SECONDS)
        cache.set(user_key, cache.get(user_key, 0) + 1, timeout=LOGIN_LOCKOUT_SECONDS)
        return super().form_invalid(form)


class RegisterView(FormView):
    template_name = "accounts/register.html"
    form_class = RegisterForm
    success_url = reverse_lazy("accounts:verification_pending")

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            if not request.user.is_owner and not request.user.email_verified:
                return redirect("accounts:verification_pending")
            return redirect("dashboard:home")
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except (DatabaseError, InterfaceError):
            form = self.get_form()
            form.add_error(
                None,
                _(
                    "Database is unavailable or migrations are pending. "
                    "Verify DATABASE_URL and run manage.py migrate."
                ),
            )
            return self.render_to_response(self.get_context_data(form=form), status=503)

    def form_valid(self, form):
        user = form.save()
        sent = send_verification_email(user, request=self.request, rotate_nonce=False)
        log_audit(
            user=None,
            action=AuditLog.Action.CREATE,
            instance=user,
            changes={"role": user.role, "email": user.email, "email_verified": False},
            request=self.request,
            notes="Self-registered account awaiting email verification",
        )
        self.request.session["pending_verification_email"] = user.email
        if sent:
            messages.success(
                self.request,
                _("Account created! We sent a verification link to %(email)s.") % {"email": user.email},
            )
        else:
            messages.warning(
                self.request,
                _("Account created, but email delivery is currently unavailable. Please click Resend Verification below."),
            )
        return super().form_valid(form)


class VerificationPendingView(TemplateView):
    template_name = "accounts/verification_pending.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        initial_email = ""
        if self.request.user.is_authenticated and self.request.user.email:
            if self.request.user.email_verified:
                initial_email = self.request.user.email
            else:
                initial_email = self.request.user.email
        elif self.request.session.get("pending_verification_email"):
            initial_email = self.request.session.get("pending_verification_email")
        ctx["pending_email"] = initial_email
        ctx["resend_form"] = ResendVerificationForm(initial={"email": initial_email})
        ctx["status"] = "pending"
        return ctx


class VerifyEmailView(View):
    template_name = "accounts/verify_email.html"

    def get(self, request, token):
        context = {"status": "invalid", "resend_form": ResendVerificationForm()}
        try:
            payload = load_email_verification_token(token)
        except signing.SignatureExpired:
            context["status"] = "expired"
            return render(request, self.template_name, context, status=400)
        except signing.BadSignature:
            context["status"] = "invalid"
            return render(request, self.template_name, context, status=400)

        uid = payload.get("uid")
        email = (payload.get("email") or "").strip().lower()
        nonce = payload.get("nonce") or ""
        user = User.objects.filter(pk=uid, email__iexact=email).first()

        if user is None:
            context["status"] = "invalid"
            return render(request, self.template_name, context, status=400)

        if user.email_verified:
            context["status"] = "already_verified"
            return render(request, self.template_name, context, status=200)

        if not nonce or nonce != user.verification_token_nonce:
            context["status"] = "already_used"
            return render(request, self.template_name, context, status=400)

        user.email_verified = True
        user.email_verified_at = timezone.now()
        user.verification_token_nonce = generate_verification_nonce()
        user.save(update_fields=["email_verified", "email_verified_at", "verification_token_nonce"])
        request.session.pop("pending_verification_email", None)
        log_audit(
            user=user,
            action=AuditLog.Action.UPDATE,
            instance=user,
            changes={"email_verified": [False, True]},
            request=request,
            notes="Verified email address via signed token",
        )
        context["status"] = "success"
        context["verified_email"] = user.email
        return render(request, self.template_name, context, status=200)


class ResendVerificationView(View):
    def post(self, request):
        form = ResendVerificationForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("Please enter a valid email address."))
            return redirect("accounts:verification_pending")

        email = form.cleaned_data["email"].strip().lower()
        ip = get_client_ip(request) or "unknown"
        cooldown_key = f"resend_verify:{ip}:{email}"
        if cache.get(cooldown_key):
            messages.info(
                request,
                _("Please wait a minute before requesting another verification email."),
            )
            request.session["pending_verification_email"] = email
            return redirect("accounts:verification_pending")

        cache.set(cooldown_key, 1, timeout=RESEND_COOLDOWN_SECONDS)
        user = User.objects.filter(email__iexact=email, is_active=True, email_verified=False).first()
        if user is not None:
            send_verification_email(user, request=request, rotate_nonce=True)
        request.session["pending_verification_email"] = email
        messages.success(
            request,
            _("If an unverified account matches %(email)s, a fresh verification link has been sent.")
            % {"email": email},
        )
        return redirect("accounts:verification_pending")

    def get(self, request):
        return redirect("accounts:verification_pending")


class ForgotPasswordView(PasswordResetView):
    template_name = "accounts/forgot_password.html"
    form_class = ForgotPasswordForm
    email_template_name = "accounts/emails/password_reset_email.txt"
    html_email_template_name = "accounts/emails/password_reset_email.html"
    subject_template_name = "accounts/emails/password_reset_subject.txt"
    success_url = reverse_lazy("accounts:forgot_password_done")

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect("dashboard:home")
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["request"] = self.request
        return kwargs

    def post(self, request, *args, **kwargs):
        ip = get_client_ip(request) or "unknown"
        rate_key = f"pwd_reset_ip:{ip}"
        attempts = cache.get(rate_key, 0)
        if attempts >= RESET_RATE_LIMIT:
            messages.error(
                request,
                _("Too many password reset requests. Please try again shortly."),
            )
            return render(
                request,
                self.template_name,
                {"form": self.get_form()},
                status=429,
            )
        cache.set(rate_key, attempts + 1, timeout=RESET_RATE_SECONDS)
        return super().post(request, *args, **kwargs)


class ForgotPasswordDoneView(PasswordResetDoneView):
    template_name = "accounts/forgot_password_done.html"


class ResetPasswordConfirmView(PasswordResetConfirmView):
    template_name = "accounts/reset_password_confirm.html"
    form_class = StyledSetPasswordForm
    success_url = reverse_lazy("accounts:reset_password_complete")

    def form_valid(self, form):
        user = form.user
        response = super().form_valid(form)
        user.verification_token_nonce = generate_verification_nonce()
        user.save(update_fields=["verification_token_nonce"])
        _invalidate_user_sessions(user.pk)
        log_audit(
            user=user,
            action=AuditLog.Action.UPDATE,
            instance=user,
            changes={"password_reset": True},
            request=self.request,
            notes="Password reset completed and active sessions invalidated",
        )
        return response


class ResetPasswordCompleteView(PasswordResetCompleteView):
    template_name = "accounts/reset_password_complete.html"


class UserLogoutView(View):
    template_name = "accounts/logout_confirm.html"

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect("accounts:login")
        return render(request, self.template_name)

    def post(self, request):
        actor = request.user if request.user.is_authenticated else None
        if actor is not None:
            log_audit(
                user=actor,
                action=AuditLog.Action.UPDATE,
                instance=actor,
                changes={"event": "logout"},
                request=request,
                notes="User signed out",
            )
        auth_logout(request)
        messages.success(request, _("You have been securely signed out."))
        return redirect("accounts:login")


class ProfileView(LoginRequiredMixin, TemplateView):
    template_name = "accounts/profile.html"


class UserListView(RoleRequiredMixin, ListView):
    allowed_roles = (User.Role.OWNER,)
    model = User
    template_name = "accounts/user_list.html"
    context_object_name = "users"
    paginate_by = 25

    def get_queryset(self):
        return super().get_queryset().select_related("assigned_location")


class UserCreateView(RoleRequiredMixin, CreateView):
    allowed_roles = (User.Role.OWNER,)
    model = User
    form_class = StaffUserCreateForm
    template_name = "accounts/user_form.html"
    success_url = reverse_lazy("accounts:user_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["actor"] = self.request.user
        return kwargs

    def form_valid(self, form):
        response = super().form_valid(form)
        log_audit(
            user=self.request.user,
            action=AuditLog.Action.CREATE,
            instance=self.object,
            changes={"role": self.object.role, "assigned_modules": self.object.assigned_modules},
            request=self.request,
            notes="Created user account",
        )
        messages.success(self.request, _("User '%(email)s' created.") % {"email": self.object.email or self.object.username})
        return response


class UserUpdateView(RoleRequiredMixin, UpdateView):
    allowed_roles = (User.Role.OWNER,)
    model = User
    form_class = StaffUserUpdateForm
    template_name = "accounts/user_form.html"
    success_url = reverse_lazy("accounts:user_list")

    def get_object(self, queryset=None):
        obj = super().get_object(queryset)
        if not self.request.user.is_owner:
            raise PermissionDenied("Only an Owner can manage user accounts.")
        return obj

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["actor"] = self.request.user
        return kwargs

    def form_valid(self, form):
        old_obj = self.get_object()
        old_role = old_obj.role
        old_modules = list(old_obj.assigned_modules or [])
        response = super().form_valid(form)
        log_audit(
            user=self.request.user,
            action=AuditLog.Action.UPDATE,
            instance=self.object,
            changes={
                "role": [old_role, self.object.role],
                "assigned_modules": [old_modules, self.object.assigned_modules],
                "is_active": self.object.is_active,
            },
            request=self.request,
            notes="Updated user account",
        )
        messages.success(self.request, _("User '%(email)s' updated.") % {"email": self.object.email or self.object.username})
        return response
