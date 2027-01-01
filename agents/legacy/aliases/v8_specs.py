"""Deprecated agents.v8_specs. Use agents.core.catalogue.specs."""
import sys
from agents.core.catalogue import specs as _module

sys.modules[__name__] = _module
