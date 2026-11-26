from functools import wraps
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from rest_framework.permissions import BasePermission

from .models import User

# Modules restricted strictly to Owner / Superuser
PRIVILEGED_MODULES = {"core", "audit", "users", "accounts"}


def _resolve_module_key(request, view=None) -> str:
    explicit = getattr(view, "module_key", None)
    if explicit:
        return explicit
    match = getattr(request, "resolver_match", None)
    if match and match.app_name:
        return match.app_name
    path = (getattr(request, "path_info", "") or "").strip("/")
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] == "api" and parts[1] == "v1":
        return parts[2]
    return parts[0] if parts else ""


def _custom_module_override_allows(user: User, request, allowed_roles: tuple[str, ...], view=None) -> bool | None:
    """When assigned_modules is explicitly configured for non-owner users, restrict access strictly to it."""
    if user.is_owner or not user.assigned_modules:
        return None
    module_key = _resolve_module_key(request, view=view)
    if not module_key or module_key in PRIVILEGED_MODULES:
        return False
    if allowed_roles == (User.Role.OWNER,):
        return False
    if getattr(request, "method", "GET") == "DELETE":
        return False
    return module_key in user.assigned_modules


class RoleRequiredMixin(LoginRequiredMixin):
    """Enforce authentication, verified email, 4-role RBAC, and optional module assignment."""

    allowed_roles: tuple[str, ...] = ()

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path(), self.get_login_url(), self.get_redirect_field_name())
        if not request.user.is_owner and not request.user.email_verified:
            return redirect("accounts:verification_pending")
        if self.allowed_roles:
            override = _custom_module_override_allows(request.user, request, self.allowed_roles, view=self)
            permitted = override if override is not None else request.user.has_any_role(*self.allowed_roles)
            if not permitted:
                raise PermissionDenied("You do not have permission to access this module.")
        return super().dispatch(request, *args, **kwargs)


def role_required(*roles: str):
    """Enforce authentication, verified email, and role membership on FBVs."""

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not request.user.is_owner and not request.user.email_verified:
                return redirect("accounts:verification_pending")
            if roles:
                override = _custom_module_override_allows(request.user, request, roles)
                permitted = override if override is not None else request.user.has_any_role(*roles)
                if not permitted:
                    raise PermissionDenied("You do not have permission to access this module.")
            return view_func(request, *args, **kwargs)

        return _wrapped_view

    return decorator


class HasRolePermission(BasePermission):
    """DRF permission enforcing verified email and 4-role RBAC permissions."""

    message = "Your role does not permit this action."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not user.is_owner and not user.email_verified:
            self.message = "Verify your email address before accessing this API."
            return False
        if user.is_owner:
            return True

        method_roles = getattr(view, "allowed_roles_by_method", None)
        if method_roles and request.method in method_roles:
            req_roles = tuple(method_roles[request.method])
            override = _custom_module_override_allows(user, request, req_roles, view=view)
            return override if override is not None else user.has_any_role(*req_roles)

        allowed_roles = getattr(view, "allowed_roles", None)
        if allowed_roles is None:
            return True
        req_roles = tuple(allowed_roles)
        override = _custom_module_override_allows(user, request, req_roles, view=view)
        return override if override is not None else user.has_any_role(*req_roles)
