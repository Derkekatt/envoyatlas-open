from django.urls import path

from . import email_factor_views

urlpatterns = [
    path("email-2fa/", email_factor_views.settings_view, name="account_email_two_factor"),
    path("email-2fa/verify/", email_factor_views.challenge, name="account_email_two_factor_verify"),
]
