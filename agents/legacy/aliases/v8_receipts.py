"""Deprecated agents.v8_receipts. Use agents.core.reads.receipts."""
import sys
from agents.core.reads import receipts as _module

sys.modules[__name__] = _module
