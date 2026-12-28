from django.urls import path, re_path

from .cosmetics_views import cosmetic_art_image
from .media_views import protected_media

urlpatterns = [path("media/<path:path>", protected_media, name="protected_media"),
               re_path(r"^cosmetic-art/(?P<digest>[0-9a-f]{32})\.png$", cosmetic_art_image, name="cosmetic_art_image")]
