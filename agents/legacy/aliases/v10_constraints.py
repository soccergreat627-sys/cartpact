"""Deprecated agents.v10_constraints. Use agents.core.planning.constraints."""
import sys
from agents.core.planning import constraints as _module

sys.modules[__name__] = _module
