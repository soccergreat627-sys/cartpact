"""Deprecated agents.v8_catalog. Use agents.core.catalogue.inventory."""
import sys
from agents.core.catalogue import inventory as _module

sys.modules[__name__] = _module
