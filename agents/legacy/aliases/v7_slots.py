"""Deprecated agents.v7_slots. Use agents.core.planning.slots."""
import sys
from agents.core.planning import slots as _module

sys.modules[__name__] = _module
