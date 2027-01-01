"""``{% local_time party.phase_deadline %}``: see home/local_time.py."""
from django import template

from ..local_time import time_tag

register = template.Library()
register.simple_tag(time_tag, name="local_time")
