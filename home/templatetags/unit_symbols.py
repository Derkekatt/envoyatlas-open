"""``{% unit_symbol region.unit_type region.unit_color %}``: see home/unit_symbols.py."""
from django import template

from ..unit_symbols import unit_symbol

register = template.Library()
register.simple_tag(unit_symbol, name="unit_symbol")
