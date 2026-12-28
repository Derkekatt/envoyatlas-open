from django.urls import path

from . import discord_views

urlpatterns = [
    path("discord/interactions/", discord_views.interactions, name="discord_interactions"),
    path("discord/link/", discord_views.discord_link, name="discord_link"),
    path("discord/login/", discord_views.discord_login, name="discord_login"),
    path("discord/<str:purpose>/<str:code>/", discord_views.code_entry, name="discord_code"),
    path("accounts/discord/unlink/", discord_views.discord_unlink, name="discord_unlink"),
]
