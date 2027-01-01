"""Deprecated agents.v8_settlement. Use agents.core.reads.settlement."""
import sys
from agents.core.reads import settlement as _module

sys.modules[__name__] = _module
