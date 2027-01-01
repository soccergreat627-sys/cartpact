"""Deprecated agents.v7_dialogue. Use agents.core.planning.turns."""
import sys
from agents.core.planning import turns as _module

sys.modules[__name__] = _module
