from django.urls import path
from . import community_links_views, cosmetics_views, moderation_views as views, support_us_views

urlpatterns = [
    path("moderation/", views.dashboard, name="moderation_dashboard"),
    path("moderation/sanctions/", views.sanctions, name="moderation_sanctions"),
    path("moderation/users/<int:user_id>/", views.user_action, name="moderation_user"),
    path("moderation/actions/<int:action_id>/revoke/", views.revoke, name="moderation_revoke"),
    path("moderation/content/<str:kind>/<uuid:target_id>/", views.quarantine, name="moderation_quarantine"),
    path("moderation/parties/", views.parties, name="moderation_parties"),
    path("moderation/parties/<uuid:party_id>/<str:action>/", views.party_action, name="moderation_party"),
    path("moderation/cosmetics/", cosmetics_views.moderation_cosmetics, name="moderation_cosmetics"),
    path("moderation/cosmetics/users/<int:user_id>/", cosmetics_views.moderation_user_cosmetics, name="moderation_user_cosmetics"),
    path("moderation/cosmetics/art/", cosmetics_views.moderation_cosmetic_art, name="moderation_cosmetic_art"),
    path("moderation/cosmetics/art/<int:art_id>/", cosmetics_views.moderation_cosmetic_art_detail, name="moderation_cosmetic_art_detail"),
    path("moderation/support-us/", support_us_views.moderation_support_us, name="moderation_support_us"),
    path("moderation/community-links/", community_links_views.moderation_community_links, name="moderation_community_links"),
    path("moderation/statistics/", views.site_statistics, name="moderation_statistics"),
    path("accounts/moderation/", views.my_notices, name="moderation_notices"),
]
