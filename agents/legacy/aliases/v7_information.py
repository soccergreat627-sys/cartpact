"""Deprecated agents.v7_information. Use agents.core.reads.orders."""
import sys
from agents.core.reads import orders as _module

sys.modules[__name__] = _module
