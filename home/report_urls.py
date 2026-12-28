from django.urls import path

from . import report_views


urlpatterns = [
    path("players/<int:user_id>/", report_views.player_profile, name="player_profile"),
    path("report/<str:kind>/<str:target_id>/", report_views.report_create, name="report_create"),
    path("reports/<uuid:case_id>/received/", report_views.report_received, name="report_received"),
    path("moderation/reports/", report_views.moderation_reports, name="moderation_reports"),
    path("moderation/reports/<uuid:case_id>/", report_views.moderation_report, name="moderation_report"),
    path("moderation/reports/<uuid:case_id>/evidence/", report_views.moderation_report_evidence, name="moderation_report_evidence"),
    path("moderation/reports/<uuid:case_id>/delete/", report_views.moderation_report_delete, name="moderation_report_delete"),
]
