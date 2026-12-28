from django.urls import path

from .theme_views import update_theme

urlpatterns = [path("appearance/", update_theme, name="account_theme")]
