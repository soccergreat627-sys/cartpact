"""Deprecated agents.v10_plan. Use agents.core.planning.agenda."""
import sys
from agents.core.planning import agenda as _module

sys.modules[__name__] = _module
