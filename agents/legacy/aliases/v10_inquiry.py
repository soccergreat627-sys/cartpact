"""Deprecated agents.v10_inquiry. Use agents.core.reads.pricing."""
import sys
from agents.core.reads import pricing as _module

sys.modules[__name__] = _module
