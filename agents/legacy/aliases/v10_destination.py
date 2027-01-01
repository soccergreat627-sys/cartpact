"""Deprecated agents.v10_destination. Use agents.core.planning.address_source."""
import sys
from agents.core.planning import address_source as _module

sys.modules[__name__] = _module
