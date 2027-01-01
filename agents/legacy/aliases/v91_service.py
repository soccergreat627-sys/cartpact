"""Deprecated agents.v91_service. Use agents.core.reads.followup."""
import sys
from agents.core.reads import followup as _module

sys.modules[__name__] = _module
