"""Deprecated agents.v91_quotes. Use agents.core.catalogue.offers."""
import sys
from agents.core.catalogue import offers as _module

sys.modules[__name__] = _module
