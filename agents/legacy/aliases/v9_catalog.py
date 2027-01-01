"""Deprecated agents.v9_catalog. Use agents.core.catalogue.replacements."""
import sys
from agents.core.catalogue import replacements as _module

sys.modules[__name__] = _module
