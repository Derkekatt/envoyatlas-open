from django.urls import path
from . import catalog_views

urlpatterns = [
    path("catalog/<str:kind>/<uuid:target_id>/", catalog_views.catalog_detail, name="catalog_detail"),
    path("catalog/<str:kind>/<uuid:target_id>/reaction/", catalog_views.catalog_reaction, name="catalog_reaction"),
    path("catalog/<str:kind>/<uuid:target_id>/remove/", catalog_views.catalog_remove, name="catalog_remove"),
    path("catalog/<str:kind>/<uuid:target_id>/official/", catalog_views.catalog_official, name="catalog_official"),
]
