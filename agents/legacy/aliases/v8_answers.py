"""Deprecated agents.v8_answers. Use agents.core.reads.answers."""
import sys
from agents.core.reads import answers as _module

sys.modules[__name__] = _module
