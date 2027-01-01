"""Deprecated agents.v7_frames. Use agents.core.planning.frames."""
import sys
from agents.core.planning import frames as _module

sys.modules[__name__] = _module
