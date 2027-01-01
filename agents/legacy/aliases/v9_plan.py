"""Deprecated agents.v9_plan. Use agents.core.planning.ledger."""
import sys
from agents.core.planning import ledger as _module

sys.modules[__name__] = _module
