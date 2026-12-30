"""Fast final32 archive tests. Running both application snapshots is an explicit CLI action."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from evaluation.harness import v94_blind as holdout


def test_archive_recomputes_every_pair_and_denominator():
    result = holdout.verify()
    assert result["model_requests_online"] == 0 and result["trials"] == 1
    assert result["versions"] == {"v8": "locked82", "v9": "locked94"}
    ids = [case for subset in result["paired"].values() for case in subset]
    assert len(set(ids)) == len(ids) == 32
    for arm in result["arms"]:
        stats = result["arms"][arm]["summary"]
        assert stats["target_operations"] == 56 and stats["cases"] == 32
        assert result["splits"]["multi"][arm]["cases"] == 24
        assert sum(t[arm]["passed"] for t in result["groups"].values()) == stats["passed"]
        assert sum(t[arm]["verified_operations"] for t in result["splits"].values()) == stats["verified_operations"]


def test_generator_and_windows_addendum_preserve_original_scoring(tmp_path):
    target = tmp_path / "protocol"
    frozen = holdout._materialize(holdout.FIXTURES, target)
    assert not list(target.glob("arm-*.json"))
    original = (target / "frozen.py").read_bytes()
    windows = Path(frozen.__file__).read_bytes()
    start, end = b"        def offline(event, args):\n", b'            if event in {"socket.connect"'
    assert windows.split(start, 1)[0] == original.split(start, 1)[0]
    assert windows.split(end, 1)[1] == original.split(end, 1)[1]
    assert b"_fallback_socketpair" in windows.split(start, 1)[1].split(end, 1)[0]
    assert b"127.0.0.1" in windows.split(start, 1)[1].split(end, 1)[0]
    script = tmp_path / "generate.py"
    shutil.copyfile(target / "generate.py", script)
    subprocess.run([sys.executable, "-I", "-B", str(script)], cwd=tmp_path, check=True)
    assert (tmp_path / "deck.json").read_bytes() == (target / "deck.json").read_bytes()


@pytest.mark.parametrize("artifact", ["deck.json", "frozen_windows.py", "seal.json", "windows-seal.json",
                                     "arm-v8.json", "arm-v9.json"])
def test_any_frozen_input_or_outcome_change_rejected(tmp_path, artifact):
    folder = tmp_path / "sealed"
    folder.mkdir()
    for path in holdout.FIXTURES.iterdir():
        if path.is_file():
            shutil.copyfile(path, folder / path.name)
    with (folder / artifact).open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(ValueError, match="Digest mismatch"):
        holdout.verify(folder)


def test_disallow_filtered_report_or_reuse_of_first_run(tmp_path):
    data = json.loads(holdout.REPORT.read_bytes())
    data["arms"]["v9"]["cases"].pop()
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="Digest mismatch"):
        holdout.verify(report=changed)
    with pytest.raises(ValueError, match="fresh"):
        holdout.reproduce(holdout.REPORT)
    with pytest.raises(SystemExit):
        holdout.main(["--v8-root", "locked82", "--out", str(tmp_path / "new.json")])
