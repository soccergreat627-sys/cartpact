"""Credential-free offline checks. Never run an application or contact a model."""
import asyncio
from contextlib import closing
from hashlib import sha256
import json
import shutil
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from evaluation.harness import v10_live as live


APP = "a" * 64


@pytest.fixture
def runs(tmp_path):
    with closing(sqlite3.connect(tmp_path / "usage.sqlite")) as db, db:
        db.executescript("""
            CREATE TABLE settings (id, cap);
            INSERT INTO settings VALUES (1, 26000000);
            CREATE TABLE usage (label, status, input, output, reserved, done);
            INSERT INTO usage VALUES ('unrelated/0/1', 'ok', 20, 1, 21, 1);
        """)
    return tmp_path


def sql(runs, query, *args):
    with closing(sqlite3.connect(runs / "usage.sqlite")) as db, db:
        db.execute(query, args)


def sample(case):
    # Artificial first-turn failure. No deck text or expected action in the row.
    text = case["lead"] or case["phases"][0]["text"]
    point = dict(event="lead" if case["lead"] else "ask", phase=0 if case["lead"] else 1,
                 text_sha256=sha256(text.encode()).hexdigest(), verified=0, restart=False)
    return dict(id=case["id"], group=case["group"], planned=case["planned"], steps=1,
                verified=0, status="identity", model_calls={"planner": 1},
                trace=[point], cold_starts=0, clarifications=0)


def charge(runs, label):
    sql(runs, "INSERT INTO usage VALUES (?, 'ok', 8, 2, 10, 1)", label)


def synthetic_arm(runs, arm):
    engine, data = live.protocol()
    meta = live.manifest(engine, arm, APP if arm == "v10" else live.V94)
    dest = live.target(runs, meta, create=True)
    for i, case in enumerate(data["cases"]):
        folder = dest / str(i)
        folder.mkdir()
        label = f"{meta['label']}/{i}/1"
        header = dict(label=label, manifest_sha256=live.digest(meta), case_id=case["id"], previous=None)
        live.publish(folder / "1.start.json", header)
        charge(runs, label)
        live.receipt(folder, 1, header, {"ok": dict(requests=1, inputs=8, outputs=2)}, row=sample(case))


def test_offline_protocol_and_rejected_seal(tmp_path):
    engine, deck = live.protocol()
    assert engine.PATHS == {"v94": "v9", "v10": "v10"}
    assert len(deck["cases"]) == 24
    for name in ("glm_batch.py", "glm_meter.py", "v94_live.py"):
        assert live.helper(name)
    dest = tmp_path / "copy"
    shutil.copytree(live.SEALED, dest)
    with (dest / "frozen.py").open("ab") as stream:
        stream.write(b"\nraise RuntimeError('must not execute')\n")
    with pytest.raises(ValueError, match="Different driver"):
        live.protocol(dest)


def test_case_sensitive_version_and_shared_cap(runs):
    engine, _ = live.protocol()
    for arm, value in (("v94", APP), ("v10", live.V94), ("v10", None), ("other", APP)):
        with pytest.raises(ValueError):
            live.manifest(engine, arm, value)
    old = live.manifest(engine, "v94", live.V94)
    new = live.manifest(engine, "v10", APP)
    assert "ORDERWEAVE_V10" not in old["flags"] and new["flags"] == dict(old["flags"], ORDERWEAVE_V10="1")
    live.target(runs, new, create=True)
    with pytest.raises(ValueError, match="configuration"):
        live.target(runs, dict(new, application="b" * 64))
    sql(runs, "UPDATE settings SET cap=1")
    with pytest.raises(ValueError, match="token limit"):
        live.meter(runs, new["label"])


def test_pair_uses_every_trial_including_failures(runs):
    synthetic_arm(runs, "v94")
    synthetic_arm(runs, "v10")
    result = live.paired(runs, APP)
    assert result["model_requests_online"] == 48
    for arm in live.ARMS:
        assert result["arms"][arm]["summary"]["failed"] == 24
        assert result["usage"][arm] == {"ok": 24, "tokens": 240, "attempted": 24}
        assert result["evidence"][arm]["interrupted_or_failed"] == 0
    assert len(result["paired"]["both_fail"]) == 24
    assert all(word not in json.dumps(result) for word in ("@fixtures.", '"seed"', '"oracle"', '"phases"'))
    output = runs / "report.json"
    live.publish(output, result)
    with pytest.raises(FileExistsError):
        live.publish(output, {})
    assert live.read(output) == result


@pytest.mark.parametrize("damage", ["extra", "unbilled", "token_split", "body", "route", "revision"])
def test_reject_changed_trial_or_ledger(runs, damage):
    synthetic_arm(runs, "v94")
    dest = runs / "held10-v94"
    if damage == "extra":
        charge(runs, "held10-v94/0/2")
    elif damage == "unbilled":
        sql(runs, "DELETE FROM usage WHERE label='held10-v94/0/1'")
    elif damage == "token_split":
        sql(runs, "UPDATE usage SET input=7,output=3 WHERE label='held10-v94/0/1'")
    elif damage == "route":
        manifest = live.read(dest / "manifest.json")
        manifest["path"] = "v10"
        (dest / "manifest.json").write_text(json.dumps(manifest))
    else:
        path = dest / "0/1.end.json"
        record = live.read(path)
        row = record["result"]["row"]
        if damage == "body":
            row["status"] = "no_preview"
        else:
            row["trace"][0]["text_sha256"] = "a" * 64
            record["sha256"] = live.digest(record["result"])
        path.write_text(json.dumps(record))
    with pytest.raises(ValueError):
        live.paired(runs, APP)


@pytest.fixture
def worker(runs, monkeypatch):
    engine, data = live.protocol()
    meta = live.manifest(engine, "v10", APP)
    live.target(runs, meta, create=True)
    monkeypatch.setattr(live, "sys", SimpleNamespace(flags=SimpleNamespace(isolated=True),
                                                     platform=sys.platform, dont_write_bytecode=True))
    monkeypatch.setattr(live, "application", lambda *a: APP)
    args = SimpleNamespace(arm="v10", index=0, retries=1, application=APP, root=runs, runs=runs)
    return args, engine, data, meta


@pytest.mark.parametrize("failure", ["interrupted", "transient"])
def test_preserve_infrastructure_attempt_and_skip_scored_failure(worker, monkeypatch, failure):
    args, engine, data, meta = worker
    runs = args.runs
    calls = []

    def fake(args, engine, data, meta, label):
        calls.append(label)
        charge(args.runs, label)
        if label.endswith("/1"):
            if failure == "interrupted":
                raise KeyboardInterrupt()
            raise TimeoutError()
        return sample(data["cases"][0])

    monkeypatch.setattr(live, "run_one", fake)
    if failure == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            live.worker(args)
    else:
        assert live.worker(args) == live.TRANSIENT
    assert live.worker(args) == 0
    assert live.worker(args) == 0
    assert calls == ["held10-v10/0/1", "held10-v10/0/2"]
    ledger = live.meter(runs, "held10-v10")
    records = live.history(engine, data["cases"][0], meta, 0, runs / "held10-v10/0", ledger)
    assert records[0]["error"] == failure
    assert records[1]["row"]["status"] == "identity"
    assert live.bill(ledger.values())["tokens"] == 20


def test_fatal_does_not_retry_or_write_sensitive_errors(worker, monkeypatch):
    args, _, _, _ = worker

    def fail(*_):
        raise ValueError("private diagnostic")

    monkeypatch.setattr(live, "run_one", fail)
    assert live.worker(args) == 1
    with pytest.raises(ValueError, match="not retryable"):
        live.worker(args)
    path = args.runs / "held10-v10/0/1.end.json"
    assert "private diagnostic" not in path.read_text()


def test_launcher_uses_isolated_subprocess_without_ambient_flags(monkeypatch, tmp_path):
    calls = []

    def fake(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=live.TRANSIENT if len(calls) == 1 else 0)

    monkeypatch.setattr(live.subprocess, "run", fake)
    monkeypatch.setenv("ORDERWEAVE_V10", "1")
    monkeypatch.setenv("ZHIPU_API_KEY", "sensitive-placeholder")
    args = SimpleNamespace(mode="v94", application=live.V94, retries=2, runs=tmp_path, root=tmp_path,
                           key_dpapi=tmp_path / "opaque.file")
    assert live.launch(args, 0)
    assert len(calls) == 2
    cmd, kwargs = calls[0]
    assert cmd[1:3] == ["-I", "-B"]
    assert "ORDERWEAVE_V10" not in kwargs["env"] and "ZHIPU_API_KEY" not in kwargs["env"]
    assert "sensitive-placeholder" not in " ".join(cmd)


def test_actual_model_on_each_restart_and_only_service_payload(tmp_path):
    messages = [{"role": "user", "content": '{"current":"ordinary user request"}'}]

    class Fake:
        def __init__(self, folder, seed, oracle, arm):
            self.restart()

        def restart(self):
            self.service = SimpleNamespace(confirmation_model="classifier", plan_model="planner")

        async def run(self, case):
            for _ in range(2):
                assert self.service.confirmation_model == self.service.plan_model == live.MODEL
                await self.model.create(model=self.service.plan_model, messages=messages)
                self.restart()
            return dict(model_calls={"planner": 2})

    seen = []

    class Client:
        async def create(self, **kw):
            seen.append(kw)

    data = dict(seed={}, oracle={"private": True}, cases=[{"private": True}])
    result = asyncio.run(live.trial(SimpleNamespace(Check=Fake), data, 0, "v10", tmp_path, Client(),
                                   live.helper("v94_live.py")))
    assert result["model_calls"]["planner"] == 2
    assert seen == [dict(model=live.MODEL, messages=messages)] * 2
