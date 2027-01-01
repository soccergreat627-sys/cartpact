"""Deprecated agents.v10_consent. Use agents.legacy.v10_consent."""
import sys
from agents.legacy import v10_consent as _module

sys.modules[__name__] = _module
