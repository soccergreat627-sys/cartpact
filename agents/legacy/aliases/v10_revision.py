"""Deprecated agents.v10_revision. Use agents.core.planning.revision."""
import sys
from agents.core.planning import revision as _module

sys.modules[__name__] = _module
