"""Do not expose raw cases or private chat evidence through Django admin.

The dedicated moderation views require home.review_report and audit reads.
Evidence and cases intentionally aren't registered with ModelAdmin.
"""
