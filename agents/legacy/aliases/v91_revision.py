"""Deprecated agents.v91_revision. Use agents.core.planning.corrections."""
import sys
from agents.core.planning import corrections as _module

sys.modules[__name__] = _module
