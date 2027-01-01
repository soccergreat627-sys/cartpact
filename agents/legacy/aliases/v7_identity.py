"""Deprecated agents.v7_identity. Use agents.core.identity.evidence."""
import sys
from agents.core.identity import evidence as _module

sys.modules[__name__] = _module
