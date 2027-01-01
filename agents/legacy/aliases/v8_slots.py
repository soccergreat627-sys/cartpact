"""Deprecated agents.v8_slots. Use agents.core.planning.compiler."""
import sys
from agents.core.planning import compiler as _module

sys.modules[__name__] = _module
