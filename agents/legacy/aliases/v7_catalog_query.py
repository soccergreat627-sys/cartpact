"""Deprecated agents.v7_catalog_query. Use agents.core.catalogue.filters."""
import sys
from agents.core.catalogue import filters as _module

sys.modules[__name__] = _module
