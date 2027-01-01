"""Deprecated agents.v10_intake. Use agents.core.planning.intake."""
import sys
from agents.core.planning import intake as _module

sys.modules[__name__] = _module
