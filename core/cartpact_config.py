"""Resolve CartPact service settings without mutating the caller's environment."""
import os
from collections.abc import Mapping


def setting_key(suffix: str, environ: Mapping[str, str] | None = None) -> str:
    """Prefer an explicitly configured service value, including an empty value.

    Archived experiments set the historical keys at run time. Resolve the key
    on each call, including when a test changes the environment after import.
    """
    current = "CARTPACT_" + suffix
    if current in (os.environ if environ is None else environ):
        return current
    return "ORDERWEAVE_" + suffix
