"""Deprecated agents.v7_controller. Use agents.legacy.v7_controller."""
import sys
from agents.legacy import v7_controller as _module

sys.modules[__name__] = _module
