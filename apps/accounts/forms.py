import re
import uuid
from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.forms import PasswordResetForm, SetPasswordForm, UserCreationForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .emails import build_absolute_app_url
from .models import User
from .tokens import generate_verification_nonce


def validate_strong_password(password: str, user=None) -> None:
    """Enforce Django validators plus uppercase, lowercase, and numeric complexity."""
    validate_password(password, user=user)
    if not re.search(r"[A-Z]", password):
        raise ValidationError(_("Password must contain at least one uppercase letter."))
    if not re.search(r"[a-z]", password):
        raise ValidationError(_("Password must contain at least one lowercase letter."))
    if not re.search(r"\d", password):
        raise ValidationError(_("Password must contain at least one number."))


class LoginForm(forms.Form):
    """Email-first authentication form supporting Remember Me and generic error messaging."""

    email = forms.EmailField(
        label=_("Email Address"),
        max_length=254,
        widget=forms.EmailInput(
            attrs={
                "placeholder": "name@marinashoes.com",
                "autocomplete": "email",
                "autofocus": True,
            }
        ),
    )
    password = forms.CharField(
        label=_("Password"),
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "placeholder": "••••••••",
                "autocomplete": "current-password",
            }
        ),
    )
    remember_me = forms.BooleanField(
        required=False,
        label=_("Remember me"),
    )

    error_messages = {
        "invalid_login": _("Invalid email address or password. Please try again."),
        "inactive": _("This account is inactive. Please contact an administrator."),
    }

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self.user_cache = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned_data = super().clean()
        email = (cleaned_data.get("email") or "").strip().lower()
        password = cleaned_data.get("password")

        if email and password:
            self.user_cache = authenticate(self.request, email=email, password=password)
            if self.user_cache is None:
                raise ValidationError(self.error_messages["invalid_login"], code="invalid_login")
            if not self.user_cache.is_active:
                raise ValidationError(self.error_messages["inactive"], code="inactive")
        return cleaned_data

    def get_user(self):
        return self.user_cache


class RegisterForm(forms.Form):
    """Public self-registration form strictly locked to lowest-privilege BILLING_STAFF role."""

    full_name = forms.CharField(
        label=_("Full Name"),
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "e.g. Tariq Al-Sabah", "autocomplete": "name"}),
    )
    email = forms.EmailField(
        label=_("Email Address"),
        max_length=254,
        widget=forms.EmailInput(attrs={"placeholder": "name@company.com", "autocomplete": "email"}),
    )
    password = forms.CharField(
        label=_("Password"),
        strip=False,
        widget=forms.PasswordInput(
            attrs={"placeholder": "Minimum 8 characters", "autocomplete": "new-password"}
        ),
    )
    confirm_password = forms.CharField(
        label=_("Confirm Password"),
        strip=False,
        widget=forms.PasswordInput(
            attrs={"placeholder": "Re-enter password", "autocomplete": "new-password"}
        ),
    )
    accept_terms = forms.BooleanField(
        required=True,
        label=_("I accept the Terms and Conditions and Privacy Policy."),
        error_messages={"required": _("You must accept the Terms and Conditions to create an account.")},
    )

    def clean_full_name(self):
        name = " ".join((self.cleaned_data.get("full_name") or "").split())
        if len(name) < 2:
            raise ValidationError(_("Please enter your full name."))
        return name

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError(_("An account with this email address already exists."))
        return email

    def clean_password(self):
        password = self.cleaned_data.get("password") or ""
        validate_strong_password(password)
        return password

    def clean(self):
        cleaned_data = super().clean()
        pw = cleaned_data.get("password")
        cpw = cleaned_data.get("confirm_password")
        if pw and cpw and pw != cpw:
            self.add_error("confirm_password", _("Passwords do not match."))
        return cleaned_data

    def _generate_unique_username(self, email: str) -> str:
        base = re.sub(r"[^a-zA-Z0-9_.-]+", "", email.split("@", 1)[0])[:24] or "user"
        candidate = base
        if not User.objects.filter(username__iexact=candidate).exists():
            return candidate
        for _attempt in range(8):
            candidate = f"{base[:18]}_{uuid.uuid4().hex[:6]}"
            if not User.objects.filter(username__iexact=candidate).exists():
                return candidate
        return f"user_{uuid.uuid4().hex[:10]}"

    def save(self) -> User:
        full_name = self.cleaned_data["full_name"]
        parts = full_name.split(" ", 1)
        first_name = parts[0]
        last_name = parts[1] if len(parts) > 1 else ""
        email = self.cleaned_data["email"]
        user = User(
            username=self._generate_unique_username(email),
            email=email,
            first_name=first_name,
            last_name=last_name,
            role=User.Role.BILLING_STAFF,
            assigned_modules=["dashboard"],
            is_staff=False,
            is_superuser=False,
            is_active=True,
            email_verified=False,
            accepted_terms_at=timezone.now(),
            verification_token_nonce=generate_verification_nonce(),
        )
        user.set_password(self.cleaned_data["password"])
        user.save()
        return user


class ResendVerificationForm(forms.Form):
    email = forms.EmailField(
        label=_("Email Address"),
        max_length=254,
        widget=forms.EmailInput(attrs={"placeholder": "name@company.com", "autocomplete": "email"}),
    )


class ForgotPasswordForm(PasswordResetForm):
    """Case-insensitive email password reset form using SITE_URL links and HTML emails."""

    def __init__(self, *args, request=None, **kwargs):
        self.request = request
        super().__init__(*args, **kwargs)
        self.fields["email"].widget.attrs.update(
            {"placeholder": "name@company.com", "autocomplete": "email"}
        )

    def get_users(self, email):
        normalized = (email or "").strip().lower()
        return User.objects.filter(email__iexact=normalized, is_active=True).iterator()

    def send_mail(
        self,
        subject_template_name,
        email_template_name,
        context,
        from_email,
        to_email,
        html_email_template_name=None,
    ):
        reset_path = f"/accounts/reset/{context['uid']}/{context['token']}/"
        context["reset_url"] = build_absolute_app_url(reset_path, request=self.request)
        return super().send_mail(
            subject_template_name,
            email_template_name,
            context,
            from_email,
            to_email,
            html_email_template_name=html_email_template_name,
        )


class StyledSetPasswordForm(SetPasswordForm):
    """Password reset confirmation form enforcing strong passwords."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["new_password1"].widget.attrs.update(
            {"placeholder": "Enter new strong password", "autocomplete": "new-password"}
        )
        self.fields["new_password2"].widget.attrs.update(
            {"placeholder": "Confirm new password", "autocomplete": "new-password"}
        )

    def clean_new_password1(self):
        pw = self.cleaned_data.get("new_password1") or ""
        validate_strong_password(pw, user=self.user)
        return pw


class _StaffPermissionFormMixin:
    """Shared role scoping, duplicate email validation, and module assignment logic."""

    def _configure_role_and_module_fields(self, actor: User | None, instance: User | None = None):
        all_choices = list(User.Role.choices)
        if actor and not actor.is_owner:
            self.fields["role"].choices = [c for c in all_choices if c[0] != User.Role.OWNER]
        else:
            self.fields["role"].choices = all_choices

        if "assigned_modules" in self.fields:
            self.fields["assigned_modules"].choices = User.MODULE_CHOICES
            if instance and instance.pk:
                self.fields["assigned_modules"].initial = instance.assigned_modules or []

        if actor and instance and instance.pk == actor.pk:
            self.fields["role"].disabled = True
            if "assigned_modules" in self.fields:
                self.fields["assigned_modules"].disabled = True
            if "is_active" in self.fields:
                self.fields["is_active"].disabled = True

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if email:
            qs = User.objects.filter(email__iexact=email)
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise ValidationError(_("Another account is already using this email address."))
        return email

    def clean_role(self):
        role = self.cleaned_data.get("role")
        if self.actor and not self.actor.is_owner and role == User.Role.OWNER:
            raise ValidationError(_("Only an Owner can assign the Owner role."))
        return role

    def clean_assigned_modules(self):
        modules = self.cleaned_data.get("assigned_modules") or []
        valid_keys = set(User.MODULE_KEYS)
        return [m for m in modules if m in valid_keys]


class StaffUserCreateForm(_StaffPermissionFormMixin, UserCreationForm):
    assigned_modules = forms.MultipleChoiceField(
        required=False,
        label=_("Assigned Modules (optional staff restriction)"),
        choices=User.MODULE_CHOICES,
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = User
        fields = [
            "username",
            "first_name",
            "last_name",
            "email",
            "phone",
            "role",
            "assigned_location",
            "assigned_modules",
            "email_verified",
            "is_active",
        ]

    def __init__(self, *args, actor=None, **kwargs):
        self.actor = actor
        super().__init__(*args, **kwargs)
        self.fields["email"].required = True
        self._configure_role_and_module_fields(actor)

    def save(self, commit=True):
        user = super().save(commit=False)
        user.assigned_modules = self.cleaned_data.get("assigned_modules", [])
        if commit:
            user.save()
        return user


class StaffUserUpdateForm(_StaffPermissionFormMixin, forms.ModelForm):
    assigned_modules = forms.MultipleChoiceField(
        required=False,
        label=_("Assigned Modules (optional staff restriction)"),
        choices=User.MODULE_CHOICES,
        widget=forms.CheckboxSelectMultiple,
    )
    new_password = forms.CharField(
        required=False,
        label=_("New Password"),
        widget=forms.PasswordInput(attrs={"placeholder": "Leave blank to keep current password"}),
        help_text=_("Optional: set a new strong password for this user."),
    )

    class Meta:
        model = User
        fields = [
            "username",
            "first_name",
            "last_name",
            "email",
            "phone",
            "role",
            "assigned_location",
            "assigned_modules",
            "email_verified",
            "is_active",
        ]

    def __init__(self, *args, actor=None, **kwargs):
        self.actor = actor
        super().__init__(*args, **kwargs)
        self._configure_role_and_module_fields(actor, instance=self.instance)

    def clean_new_password(self):
        pw = self.cleaned_data.get("new_password")
        if pw:
            validate_strong_password(pw, user=self.instance)
        return pw

    def save(self, commit=True):
        user = super().save(commit=False)
        if not self.fields["assigned_modules"].disabled:
            user.assigned_modules = self.cleaned_data.get("assigned_modules", [])
        password = self.cleaned_data.get("new_password")
        if password:
            user.set_password(password)
        if commit:
            user.save()
        return user
