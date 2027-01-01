"""Deprecated agents.v7_scope. Use agents.core.planning.conflicts."""
import sys
from agents.core.planning import conflicts as _module

sys.modules[__name__] = _module
