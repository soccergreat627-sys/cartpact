"""Deprecated agents.v9_controller. Use agents.legacy.v9_controller."""
import sys
from agents.legacy import v9_controller as _module

sys.modules[__name__] = _module
