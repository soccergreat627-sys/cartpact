"""Deprecated agents.v8_identity. Use agents.core.identity.projection."""
import sys
from agents.core.identity import projection as _module

sys.modules[__name__] = _module
