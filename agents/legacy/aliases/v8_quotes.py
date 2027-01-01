"""Deprecated agents.v8_quotes. Use agents.core.catalogue.comparison."""
import sys
from agents.core.catalogue import comparison as _module

sys.modules[__name__] = _module
