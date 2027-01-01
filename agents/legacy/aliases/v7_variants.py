"""Deprecated agents.v7_variants. Use agents.core.catalogue.variants."""
import sys
from agents.core.catalogue import variants as _module

sys.modules[__name__] = _module
