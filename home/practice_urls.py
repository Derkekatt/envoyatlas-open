from django.urls import path

from . import play_api, practice_views as views

urlpatterns = [
    path("practice/", views.practice_home, name="practice_home"),
    path("practice/<uuid:party_id>/", views.practice_game, name="practice_game"),
    path("practice/<uuid:party_id>/data/", play_api.play_data, {"practice": True}, name="practice_data"),
    path("practice/<uuid:party_id>/map/", play_api.play_map, {"practice": True}, name="practice_map"),
    path("practice/<uuid:party_id>/action/", play_api.play_action, {"practice": True}, name="practice_action"),
]
