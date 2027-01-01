"""Deprecated agents.v10_scope. Use agents.core.planning.scope."""
import sys
from agents.core.planning import scope as _module

sys.modules[__name__] = _module
