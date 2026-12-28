from django.urls import include, path

from . import views
from . import geometry_views
from . import editor_workflow
from . import connection_views
from .map_access import editor_access, map_copy, map_share, map_remove, map_restore
from . import map_completion
from . import map_job_views
from . import map_package_views
from . import desktop_version_views

urlpatterns = [
    path("", views.home, name="home"),
    path("workshop/", views.workshop, name="workshop"),
    path("maps/new/", views.create_map, name="map_create"),
    path("maps/import-package/", map_package_views.map_package_import, name="map_package_import"),
    path("maps/<uuid:map_id>/package/", map_package_views.map_package_export, name="map_package_export"),
    path("maps/<uuid:map_id>/jobs/<uuid:job_id>/", map_job_views.map_job_status, name="map_job_status"),
    path("maps/<uuid:map_id>/jobs/<uuid:job_id>/cancel/", map_job_views.map_job_cancel, name="map_job_cancel"),
    path("maps/<uuid:map_id>/copy/", map_copy, name="map_copy"),
    path("maps/<uuid:map_id>/share/", map_share, name="map_share"),
    path("maps/<uuid:map_id>/remove/", map_remove, name="map_remove"),
    path("maps/<uuid:map_id>/restore/", map_restore, name="map_restore"),
    path("maps/<uuid:map_id>/validation/", map_completion.map_validation, name="map_validation"),
    path("maps/<uuid:map_id>/complete/", map_completion.map_complete, name="map_complete"),
    path("maps/<uuid:map_id>/wizard/save/", editor_workflow.wizard_save, name="wizard_save"),
    path("maps/<uuid:map_id>/connections/", connection_views.map_connections, name="map_connections"),
    path("maps/<uuid:map_id>/export/godip/", connection_views.godip_export, name="godip_export"),
    path("maps/<uuid:map_id>/geometry/preview/", geometry_views.geometry_preview, name="geometry_preview"),
    path("maps/<uuid:map_id>/geometry/<uuid:draft_id>/", geometry_views.geometry_review, name="geometry_review"),
    path("maps/<uuid:map_id>/geometry/<uuid:draft_id>/update/", geometry_views.geometry_update, name="geometry_update"),
    path("maps/<uuid:map_id>/geometry/<uuid:draft_id>/accept/", geometry_views.geometry_accept, name="geometry_accept"),
    path("maps/<uuid:map_id>/geometry/<uuid:draft_id>/cancel/", geometry_views.geometry_cancel, name="geometry_cancel"),
    path("maps/<uuid:map_id>/import/preview/", views.image_import_preview, name="image_import_preview"),
    path("maps/<uuid:map_id>/import/preview/<uuid:draft_id>/", views.image_import_review, name="image_import_review"),
    path("maps/<uuid:map_id>/import/reanalyze/<uuid:draft_id>/", views.image_import_reanalyze, name="image_import_reanalyze"),
    path("maps/<uuid:map_id>/import/accept/<uuid:draft_id>/", views.accept_image_import, name="accept_image_import"),
    path("maps/<uuid:map_id>/import/cancel/<uuid:draft_id>/", views.cancel_image_import, name="cancel_image_import"),
    path("maps/<uuid:map_id>/rename/", views.map_rename, name="map_rename"),
    # Saved versions in the map workshop on the PC (16 December 2026); 404 on the website.
    path("maps/<uuid:map_id>/versions/", desktop_version_views.map_versions, name="map_versions"),
    path("maps/<uuid:map_id>/versions/new/", desktop_version_views.map_version_create, name="map_version_create"),
    path("maps/<uuid:map_id>/versions/<str:version_id>/restore/", desktop_version_views.map_version_restore, name="map_version_restore"),
    path("maps/<uuid:map_id>/", views.map_editor, name="map_editor"),
]

# Every existing editor route keeps its implementation and gets the same access rule.
for route in urlpatterns:
    if "<uuid:map_id>" in str(route.pattern) and route.name not in {"map_copy", "map_share", "map_remove", "map_restore"}:
        route.callback = editor_access(route.callback)

urlpatterns += [path("", include("home.setup_urls")), path("", include("home.party_urls"))]
urlpatterns += [path("", include("home.gameplay_urls"))]
urlpatterns += [path("", include("home.catalog_urls"))]

from .chat_integration import party_chat_page
urlpatterns += [path("parties/<uuid:party_id>/chat/", party_chat_page, name="party_chat")]
