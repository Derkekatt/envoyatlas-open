from django.urls import path

from . import spectator_views

urlpatterns = [
    path("watch/", spectator_views.spectator_list, name="spectator_list"),
    path("watch/<uuid:party_id>/", spectator_views.spectator_detail, name="spectator_detail"),
    path("watch/<uuid:party_id>/data/", spectator_views.spectator_json, name="spectator_data"),
]
