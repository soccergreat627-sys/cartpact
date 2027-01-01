"""Deprecated agents.v8_aftercare. Use agents.core.reads.aftercare."""
import sys
from agents.core.reads import aftercare as _module

sys.modules[__name__] = _module
