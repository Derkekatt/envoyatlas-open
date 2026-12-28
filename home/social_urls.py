from django.urls import path
from . import social_views

urlpatterns = [
    path("friends/", social_views.friends, name="friends"),
    path("social/contact/", social_views.contact_action, name="contact_action"),
    path("social/invitations/<uuid:invitation_id>/", social_views.invitation_action, name="invitation_action"),
    path("social/presence/", social_views.presence, name="social_presence"),
    path("social/notifications/", social_views.notifications, name="social_notifications"),
]
