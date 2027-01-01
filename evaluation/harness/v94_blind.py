"""Verify the sealed final32 artifacts or reproduce both fixed arms offline.

Default: verify the original report and two independent per-arm output files.
Use --from-git --out NEW.json to repeat the complete comparison in isolation.
No external model, benchmark data or existing result cache is used for a repeat.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import io
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from types import ModuleType


LAB = Path(__file__).resolve().parents[2]
FIXTURES = LAB / "evaluation/fixtures/v9_blind/final32"
REPORT = LAB / "reports/archive/plan-v94-blind.json"
COMMITS = {
    "v8": "841c7fd8f4086ed6afb9badc83f7af538f18c0e6",
    "v9": "fb4e39ed90115602b30757bc97aa3dff82e45e12",
}
PACKAGES = ("agents", "mcp_tools", "core", "memory", "monitor", "skills")
SEALS = {
    "seal.json": "ddd3bff121193d68f36ded8886c7dcdd56db4319d10f9e5f417a1d37a1675328",
    "windows-seal.json": "e67977d1e69e1f7f7b9128f127633a8bd2465e32439665d3bb1cd4ff2b0543e8",
}
# These hashes record outputs after the preregistered run. They do not select
# any case, determine a score or supply expected answers to the controller.
RAW = {
    "arm-v8.json": "c349738e0449277840c67a7661d29c5223caff84c09b3ad0e3696ba8cc1f9b66",
    "arm-v9.json": "443c1d7c066f959cd101a84fbdb462185e43754dc3fb6f4c70d8b5b99d85ff5f",
}
REPORT_SHA = "f75891012d7ac7cc25753548e655c9dda1c384f406a11fb5a28e836ab4914b9b"


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _checked(path, digest):
    _require(path.is_file() and not path.is_symlink(), f"Missing {path.name}")
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    _require(sha256(raw).hexdigest() == digest, f"Digest mismatch in {path.name}")
    return raw


def _materialize(source, destination):
    """Copy exactly the preregistered inputs. Never copy existing arm results."""
    destination.mkdir()
    for key, digest in SEALS.items():
        (destination / key).write_bytes(_checked(source / key, digest))
    seal, win = (json.loads((destination / key).read_bytes()) for key in SEALS)
    _require(win["sealed_sha256"] == SEALS["seal.json"] and win["original"] == seal["artifacts"]["frozen.py"],
             "Windows declaration does not match original seal")
    for key, digest in {**seal["artifacts"], "frozen_windows.py": win["windows"]}.items():
        (destination / key).write_bytes(_checked(source / key, digest))

    # The verifier must use the exact scoring code, even after future project edits.
    script = destination / "frozen_windows.py"
    frozen = ModuleType("sealed_final32")
    frozen.__file__ = str(script)
    exec(compile(script.read_bytes(), str(script), "exec"), frozen.__dict__)
    deck = frozen.checked_inputs(None)
    planned = [sum(s["consent"] for s in row["steps"]) for row in deck["cases"]]
    _require(len(planned) == len({r["id"] for r in deck["cases"]}) == seal["expected"]["cases"]
             and sum(n >= 2 for n in planned) == seal["expected"]["multi"]
             and sum(planned) == seal["expected"]["operations"], "Changed holdout size")
    return frozen


def _verify(source, report, frozen):
    sides = [json.loads(_checked(source / key, digest)) for key, digest in RAW.items()]
    original = json.loads(_checked(report, REPORT_SHA))
    _require(frozen.compare(*sides) == original, "Arm outputs disagree with published report")
    return original


def verify(source=FIXTURES, report=REPORT):
    with TemporaryDirectory(prefix="ow-seal-") as temp:
        return _verify(source, report, _materialize(source, Path(temp) / "protocol"))


def _checkout(revision, target):
    """Read local commit objects, preserving blob line endings and excluding caches."""
    _require(revision in COMMITS.values(), "Unknown application commit")
    target.mkdir()
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")
    cmd = ["git", "--no-replace-objects", "archive", "--format=tar", revision, "--", *PACKAGES]
    data = subprocess.run(cmd, env=env, cwd=LAB, check=True, stdout=subprocess.PIPE).stdout
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for member in archive:
            if not member.isfile():
                continue
            name = PurePosixPath(member.name)
            _require(not name.is_absolute() and ".." not in name.parts and "\\" not in member.name
                     and ":" not in member.name and name.parts[0] in PACKAGES, "Unexpected archive path")
            if name.suffix not in {".py", ".yaml", ".md"}:
                continue
            path = target.joinpath(*name.parts)
            path.parent.mkdir(exist_ok=True, parents=True)
            with archive.extractfile(member) as blob, path.open("xb") as out:
                out.write(blob.read())


def reproduce(out, roots=None):
    """Run both arms from scratch. Save an independent copy before checking parity."""
    out = out.resolve()
    _require(out.suffix.lower() == ".json" and not out.exists() and not out.is_relative_to(FIXTURES),
             "Choose a fresh .json outside the sealed fixture directory")
    with TemporaryDirectory(prefix="ow-repro-") as temp:
        work = Path(temp)
        protocol = work / "protocol"
        frozen = _materialize(FIXTURES, protocol)
        original = _verify(FIXTURES, REPORT, frozen)
        if roots is None:
            roots = {key: work / original["versions"][key] for key in COMMITS}
            for key, revision in COMMITS.items():
                _checkout(revision, roots[key])
        for key, root in roots.items():
            _require(not out.is_relative_to(root) and root.name == original["versions"][key]
                     and frozen.application_digest(root) == original["arms"][key]["application"],
                     "Snapshot does not match archived application")
        target = protocol / "replay.json"
        cmd = [sys.executable, "-I", "-B", str(protocol / "frozen_windows.py"),
               "--v8-root", str(roots["v8"]), "--v9-root", str(roots["v9"]), "--out", str(target)]
        subprocess.run(cmd, cwd=work, check=True)
        raw = target.read_bytes()
        with out.open("xb") as stream:
            stream.write(raw)
        _require(json.loads(raw) == original, "Replay differs; independent result retained")
        return original


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-git", action="store_true", help="Rebuild both pinned snapshots from local commits")
    parser.add_argument("--v8-root", type=Path, help="Existing locked82 snapshot, paired with --v94-root")
    parser.add_argument("--v94-root", type=Path, help="Existing locked94 snapshot")
    parser.add_argument("--out", type=Path, help="New JSON result path for a full replay")
    args = parser.parse_args(argv)
    if args.from_git and (args.v8_root or args.v94_root):
        parser.error("Choose local Git or a pair of locked roots")
    if bool(args.v8_root) != bool(args.v94_root) or bool(args.out) != bool(args.from_git or args.v8_root):
        parser.error("For a replay, supply --out and either --from-git or both roots")
    try:
        if not args.out:
            result = verify()
        elif args.from_git:
            result = reproduce(args.out)
        else:
            result = reproduce(args.out, {"v8": args.v8_root.resolve(), "v9": args.v94_root.resolve()})
    except (ValueError, OSError, KeyError, TypeError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    for key, version in result["versions"].items():
        stats = result["arms"][key]["summary"]
        print(version, stats["passed"], "/", stats["cases"], "verified writes",
              stats["verified_operations"], "/", stats["target_operations"])
    print("reproduced" if args.out else "verified archive", REPORT_SHA)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
