from django.urls import path
from . import support_views as views

urlpatterns = [
    path("support/", views.support_home, name="support_home"),
    path("support/<uuid:case_id>/", views.support_case, name="support_case"),
    path("moderation/support/", views.support_admin, name="support_admin"),
    path("moderation/support/<uuid:case_id>/", views.support_admin_case, name="support_admin_case"),
    path("moderation/email/", views.site_email_settings, name="site_email_settings"),
]
