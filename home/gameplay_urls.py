from django.urls import path
from . import gameplay_views as views
from . import play_api
from . import stored_layout_queue

urlpatterns = [
    path("parties/<uuid:party_id>/play/data/", play_api.play_data, name="play_data"),
    path("parties/<uuid:party_id>/play/map/", play_api.play_map, name="play_map"),
    path("test-games/<uuid:party_id>/map/", play_api.play_map, {"is_test": True}, name="test_play_map"),
    path("parties/<uuid:party_id>/play/action/", play_api.play_action, name="play_action"),
    path("test-games/<uuid:party_id>/data/", play_api.play_data, {"is_test": True}, name="test_play_data"),
    path("test-games/<uuid:party_id>/action/", play_api.play_action, {"is_test": True}, name="test_play_action"),
    path("parties/<uuid:party_id>/play/", views.party_play, name="party_play"),
    path("test-games/", views.test_games, name="test_games"),
    path("map-layout/<str:fingerprint>/<str:language>/", stored_layout_queue.map_layout_status, name="map_layout_status"),
    path("test-games/<uuid:party_id>/", views.test_game, name="test_game"),
]
