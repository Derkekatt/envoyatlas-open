from django.urls import path

from . import party_views as views


urlpatterns = [
    path("parties/", views.party_menu, name="party_menu"),
    path("parties/mine/", views.party_mine, name="party_mine"),
    path("parties/find/", views.party_find, name="party_find"),
    path("parties/examples/", views.party_examples, name="party_examples"),
    path("parties/new/", views.party_create, name="party_create"),
    path("parties/new/", views.party_create, name="party_new"),
    path("parties/drafts/<uuid:draft_id>/", views.party_wizard, name="party_wizard"),
    path("parties/<uuid:party_id>/", views.party_lobby, name="party_lobby"),
    path("parties/<uuid:party_id>/join/", views.party_join, name="party_join"),
    path("parties/<uuid:party_id>/substitute/", views.party_substitute, name="party_substitute"),
    path("parties/<uuid:party_id>/invite/<str:token>/", views.party_invite, name="party_invite"),
    path("parties/<uuid:party_id>/leave/", views.party_leave, name="party_leave"),
    path("parties/<uuid:party_id>/settings/", views.party_settings, name="party_settings"),
    path("parties/<uuid:party_id>/spectators/", views.party_spectators, name="party_spectators"),
    path("parties/<uuid:party_id>/start/", views.party_start, name="party_start"),
    path("parties/<uuid:party_id>/cancel/", views.party_cancel, name="party_cancel"),
    path("parties/<uuid:party_id>/adapt/", views.party_adapt, name="party_adapt"),
    path("parties/<uuid:party_id>/start-units/", views.party_start_units, name="party_start_units"),
    path("parties/<uuid:party_id>/surrender/", views.party_surrender, name="party_surrender"),
    path("parties/<uuid:party_id>/game-master/<str:action>/", views.party_game_master, name="party_game_master"),
]
