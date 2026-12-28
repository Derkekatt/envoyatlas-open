from django.urls import include, path
from django.contrib.auth import views as auth_views

from . import account_views, cosmetics_views, google_login_views, notification_views


urlpatterns = [
    path("delete/", account_views.account_delete, name="account_delete"),
    path("cosmetics/", cosmetics_views.account_cosmetics, name="account_cosmetics"),
    path("notifications/", notification_views.account_notifications, name="account_notifications"),
    path("notifications/push/", notification_views.push_subscribe, name="push_subscribe"),
    path("notifications/push/remove/", notification_views.push_remove, name="push_remove"),
    path("notifications/push/test/", notification_views.push_test, name="push_test"),
    path("google/start/", google_login_views.google_start, name="google_login_start"),
    path("google/callback/", google_login_views.google_callback, name="google_login_callback"),
    path("google/finish/", google_login_views.google_finish, name="google_login_finish"),
    path("google/link/", google_login_views.google_link, name="google_login_link"),
    path("google/unlink/", google_login_views.google_unlink, name="google_login_unlink"),
    path("", include("home.theme_urls")),
    path("", include("home.email_factor_urls")),
    path("", include("home.two_factor_urls")),
    path("register/", account_views.register, name="register"),
    path("login/", account_views.login, name="login"),
    path("logout/", account_views.logout, name="logout"),
    path("email/", account_views.email_settings, name="account_email"),
    path("email/confirm/<str:token>/", account_views.confirm_email, name="account_confirm_email"),
    path("password/reset/", account_views.AccountPasswordResetView.as_view(), name="password_reset"),
    path("password/reset/sent/", auth_views.PasswordResetDoneView.as_view(template_name="home/account_password_reset_done.html"), name="password_reset_done"),
    path("password/reset/<uidb64>/<token>/", auth_views.PasswordResetConfirmView.as_view(template_name="home/account_password_reset_confirm.html"), name="password_reset_confirm"),
    path("password/reset/complete/", auth_views.PasswordResetCompleteView.as_view(template_name="home/account_password_reset_complete.html"), name="password_reset_complete"),
    path("", account_views.account, name="account"),
]
