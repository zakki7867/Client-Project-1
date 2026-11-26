from django.urls import path
from .views import (
    ForgotPasswordDoneView,
    ForgotPasswordView,
    ProfileView,
    RegisterView,
    ResendVerificationView,
    ResetPasswordCompleteView,
    ResetPasswordConfirmView,
    UserCreateView,
    UserListView,
    UserLoginView,
    UserLogoutView,
    UserUpdateView,
    VerificationPendingView,
    VerifyEmailView,
)

app_name = "accounts"

urlpatterns = [
    path("login/", UserLoginView.as_view(), name="login"),
    path("register/", RegisterView.as_view(), name="register"),
    path("logout/", UserLogoutView.as_view(), name="logout"),
    path("verification-pending/", VerificationPendingView.as_view(), name="verification_pending"),
    path("verify-email/<str:token>/", VerifyEmailView.as_view(), name="verify_email"),
    path("resend-verification/", ResendVerificationView.as_view(), name="resend_verification"),
    path("forgot-password/", ForgotPasswordView.as_view(), name="forgot_password"),
    path("forgot-password/done/", ForgotPasswordDoneView.as_view(), name="forgot_password_done"),
    path("reset/<uidb64>/<token>/", ResetPasswordConfirmView.as_view(), name="reset_password_confirm"),
    path("reset/done/", ResetPasswordCompleteView.as_view(), name="reset_password_complete"),
    path("profile/", ProfileView.as_view(), name="profile"),
    path("users/", UserListView.as_view(), name="user_list"),
    path("users/new/", UserCreateView.as_view(), name="user_create"),
    path("users/<int:pk>/edit/", UserUpdateView.as_view(), name="user_edit"),
]
