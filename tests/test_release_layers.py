"""Keep the public historical imports without loading legacy controllers on the live path."""
import ast
from importlib import import_module
from pathlib import Path
import re
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "agents"
ALIASES = sorted(p.stem for p in (AGENTS / "legacy" / "aliases").glob("v*.py"))


@pytest.mark.parametrize("name", ALIASES)
def test_historical_import_resolves_to_canonical_module(name):
    old = import_module("agents." + name)
    assert old.__name__.startswith(("agents.core.", "agents.legacy."))
    assert import_module(old.__name__) is old


def test_transaction_and_planning_layers_are_legacy_free():
    modules = [*AGENTS.glob("semantic_*.py"), *AGENTS.glob("transaction_*.py"),
               *(AGENTS / "core").rglob("*.py")]
    for path in modules:
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                assert not re.search(r"\b(?:legacy|v(?:7|8|9\d*|10)_\w+)\b",
                                     ast.unparse(node).split(" as ")[0]), path
    script = """
import sys
from agents.semantic_controller import SemanticController
from agents.semantic_candidates import CandidatePlanner
from agents.transaction_boundary import TransactionBoundary
assert issubclass(SemanticController, TransactionBoundary)
assert not issubclass(CandidatePlanner, TransactionBoundary)
assert not [m for m in sys.modules if m.startswith(('agents.legacy', 'agents.v'))]
"""
    subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT, check=True)
