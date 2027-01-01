"""Deprecated agents.v8_inquiries. Use agents.core.reads.inquiries."""
import sys
from agents.core.reads import inquiries as _module

sys.modules[__name__] = _module
