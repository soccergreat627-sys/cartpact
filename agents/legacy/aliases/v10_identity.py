"""Deprecated agents.v10_identity. Use agents.core.identity.lookup."""
import sys
from agents.core.identity import lookup as _module

sys.modules[__name__] = _module
