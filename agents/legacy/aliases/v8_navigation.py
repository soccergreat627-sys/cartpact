"""Deprecated agents.v8_navigation. Use agents.core.planning.navigation."""
import sys
from agents.core.planning import navigation as _module

sys.modules[__name__] = _module
