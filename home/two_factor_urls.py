from django.urls import path

from . import two_factor_views


urlpatterns = [
    path("2fa/", two_factor_views.setup, name="account_two_factor"),
    path("2fa/verify/", two_factor_views.challenge, name="account_two_factor_verify"),
    path("2fa/recovery/", two_factor_views.recovery, name="account_two_factor_recovery"),
]
