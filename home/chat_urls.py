from django.urls import path

from . import chat_views


urlpatterns = [
    path("parties/<uuid:party_id>/chat/data/", chat_views.chat_data, name="party_chat_data"),
    path("parties/<uuid:party_id>/chat/action/", chat_views.chat_action, name="party_chat_action"),
    path("parties/<uuid:party_id>/chat/<uuid:conversation_id>/messages/", chat_views.chat_messages, name="party_chat_messages"),
    path("parties/<uuid:party_id>/chat/<uuid:conversation_id>/messages/<int:message_id>/", chat_views.chat_message, name="party_chat_message"),
]
