from django.urls import path
from . import setup_views

urlpatterns = [
    path("setups/", setup_views.setup_list, name="setup_list"),
    path("setups/new/", setup_views.setup_create, name="setup_create"),
    path("setups/<uuid:setup_id>/", setup_views.setup_editor, name="setup_editor"),
    path("setups/<uuid:setup_id>/save/", setup_views.setup_save, name="setup_save"),
    path("setups/<uuid:setup_id>/map-version/", setup_views.setup_rebase, name="setup_rebase"),
    path("setups/<uuid:setup_id>/copy/", setup_views.setup_copy, name="setup_copy"),
    path("setups/<uuid:setup_id>/export/", setup_views.setup_export, name="setup_export"),
    path("setups/<uuid:setup_id>/5d/", setup_views.setup_5d, name="setup_5d"),
    path("setups/<uuid:setup_id>/5d/download/", setup_views.setup_5d_download, name="setup_5d_download"),
    path("setups/<uuid:setup_id>/diplomacygm/", setup_views.setup_diplomacygm, name="setup_diplomacygm"),
    path("setups/<uuid:setup_id>/diplomacygm/download/", setup_views.setup_diplomacygm_download, name="setup_diplomacygm_download"),
    path("setups/<uuid:setup_id>/share/", setup_views.setup_share, name="setup_share"),
    path("setups/<uuid:setup_id>/remove/", setup_views.setup_remove, name="setup_remove"),
    path("setups/<uuid:setup_id>/restore/", setup_views.setup_restore, name="setup_restore"),
    path("setups/<uuid:setup_id>/party/", setup_views.setup_party, name="setup_party"),
]
