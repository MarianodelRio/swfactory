"""Display names shared by modules that must not import each other for them."""

from swfactory.adapters.agents import PROVIDERS

NAMES = {p.name: p.label for p in PROVIDERS}  # agent providers
