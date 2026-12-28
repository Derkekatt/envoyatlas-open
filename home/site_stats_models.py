"""Page views per day: two sums, nothing about who looked at what (16 December 2026)."""
from django.db import models


class DailyPageViews(models.Model):
	"""Totals for one day in Norwegian time. No IP address, cookie, page or user."""

	day = models.DateField(primary_key=True)
	pages = models.PositiveIntegerField(default=0)
	signed_in = models.PositiveIntegerField(default=0)

	class Meta:
		ordering = ["-day"]

	def __str__(self):
		return f"{self.day}: {self.pages}"
