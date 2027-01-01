"""Deprecated agents.v7_planner. Use agents.core.planning.tasks."""
import sys
from agents.core.planning import tasks as _module

sys.modules[__name__] = _module
