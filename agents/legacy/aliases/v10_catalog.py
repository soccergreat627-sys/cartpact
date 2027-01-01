"""Deprecated agents.v10_catalog. Use agents.core.catalogue.constraints."""
import sys
from agents.core.catalogue import constraints as _module

sys.modules[__name__] = _module
