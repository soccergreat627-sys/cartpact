"""Deprecated agents.v7_bind. Use agents.core.planning.binding."""
import sys
from agents.core.planning import binding as _module

sys.modules[__name__] = _module
