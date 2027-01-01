"""Deprecated agents.v8_controller. Use agents.legacy.v8_controller."""
import sys
from agents.legacy import v8_controller as _module

sys.modules[__name__] = _module
