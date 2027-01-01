"""Deprecated agents.v9_addresses. Use agents.core.planning.addresses."""
import sys
from agents.core.planning import addresses as _module

sys.modules[__name__] = _module
