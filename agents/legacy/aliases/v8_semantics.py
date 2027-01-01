"""Deprecated agents.v8_semantics. Use agents.core.planning.world."""
import sys
from agents.core.planning import world as _module

sys.modules[__name__] = _module
