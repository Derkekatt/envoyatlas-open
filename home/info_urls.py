from django.urls import path

from . import info_views, trust_views

urlpatterns = [
    path("info/", info_views.info_home, name="info_home"),
    path("info/about/", trust_views.info_about, name="info_about"),
    path("info/privacy/", trust_views.info_privacy, name="info_privacy"),
    path("info/terms/", trust_views.info_terms, name="info_terms"),
    path("info/reporting/", info_views.info_reporting, name="info_reporting"),
    path("info/guide/", info_views.info_guide, name="info_guide"),
    path("info/getting-started/", info_views.info_getting_started, name="info_getting_started"),
    path("info/situations/", info_views.info_situations, name="info_situations"),
    path("info/situations/<slug:slug>/", info_views.info_situation, name="info_situation"),
    path("info/map-workshop/", info_views.info_workshop_guide, name="info_workshop_guide"),
    path("info/map-workshop/tools/", info_views.info_workshop_tools, name="info_workshop_tools"),
    path("info/map-workshop/tools/<slug:slug>/", info_views.info_workshop_tool, name="info_workshop_tool"),
    path("info/videos/", info_views.info_videos, name="info_videos"),
    path("info/videos/manage/", info_views.info_videos_manage, name="info_videos_manage"),
    path("info/videos/manage/new/", info_views.info_video_edit, name="info_video_create"),
    path("info/videos/manage/<uuid:video_id>/", info_views.info_video_edit, name="info_video_edit"),
    path("info/videos/manage/<uuid:video_id>/delete/", info_views.info_video_delete, name="info_video_delete"),
    path("info/videos/<uuid:video_id>/file/", info_views.info_video_file, name="info_video_file"),
    path("info/support/", info_views.info_donate, name="info_donate"),
    path("info/support/thanks-preview/", info_views.info_thanks_preview, name="info_thanks_preview"),
]
