"""Deprecated agents.v92_consent. Use agents.core.planning.veto."""
import sys
from agents.core.planning import veto as _module

sys.modules[__name__] = _module
