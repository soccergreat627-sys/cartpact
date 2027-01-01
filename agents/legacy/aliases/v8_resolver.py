"""Deprecated agents.v8_resolver. Use agents.core.planning.resolver."""
import sys
from agents.core.planning import resolver as _module

sys.modules[__name__] = _module
