"""Deprecated agents.v91_identity. Use agents.core.identity.challenge."""
import sys
from agents.core.identity import challenge as _module

sys.modules[__name__] = _module
