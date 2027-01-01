"""Deprecated agents.v10_controller. Use agents.legacy.v10_controller."""
import sys
from agents.legacy import v10_controller as _module

sys.modules[__name__] = _module
