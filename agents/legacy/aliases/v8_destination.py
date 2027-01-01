"""Deprecated agents.v8_destination. Use agents.core.planning.destinations."""
import sys
from agents.core.planning import destinations as _module

sys.modules[__name__] = _module
