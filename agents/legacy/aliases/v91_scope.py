"""Deprecated agents.v91_scope. Use agents.core.planning.selection."""
import sys
from agents.core.planning import selection as _module

sys.modules[__name__] = _module
