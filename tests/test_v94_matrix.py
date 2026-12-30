"""Small, offline perturbations of final32. No live service or credentials."""

from copy import deepcopy
from contextlib import closing
import json
import sqlite3

import pytest

from evaluation.harness import v94_blind as blind, v94_matrix as audit


@pytest.fixture
def reports(tmp_path, monkeypatch):
    fixed = json.loads(blind.REPORT.read_bytes())
    deck = json.loads((blind.FIXTURES / "deck.json").read_bytes())
    engine = blind._materialize(blind.FIXTURES, tmp_path / "protocol")
    arms = deepcopy(fixed["arms"])
    # Use the exact scored protocol but invent one damaged service response.
    arms["v9"]["cases"][0]["status"] = "turn_error"
    arms["v9"]["summary"] = engine.aggregate(arms["v9"]["cases"])
    live = engine.compare(arms["v8"], arms["v9"])
    costs = {}
    for arm, side in arms.items():
        n = sum(sum(case["model_calls"].values()) for case in side["cases"])
        costs[arm] = dict(attempted=n, tokens=3 * n, ok=n)
    live.update(protocol="fixed_customer_script_live_service_glm", model=audit.MODEL,
                live_driver_sha256=audit.DRIVER, usage=costs,
                model_requests_online=sum(c["ok"] for c in costs.values()))
    live["limits"][0] = audit.LIMIT
    # Trust only this test's synthetic first trial for the mutation suite.
    monkeypatch.setattr(audit, "LIVE_SHA", audit.sha256(audit._blob(live)).hexdigest())
    monkeypatch.setattr(audit, "RECORD_SHA", {})
    return fixed, live, deck


def test_native_archive_and_coherent_replacement():
    """Use the actual published arms and fingerprints here, without patches."""
    fixed = json.loads(blind.REPORT.read_bytes())
    deck = json.loads((blind.FIXTURES / "deck.json").read_bytes())
    live = json.loads(blind.REPORT.with_name("plan-v94-live.json").read_bytes())
    result = audit.matrix(fixed, live, deck)
    pair = result["paired"]["live82_vs_live94"]
    assert (pair["gains"], pair["losses"], pair["p"]) == (10, 3, 0.09228515625)
    assert result["model_requests_online"] == 166
    # This preserves all per-case, cost, group and pair summaries, while
    # substituting a different role breakdown. Only the original digest catches it.
    roles = live["arms"]["v8"]["cases"][0]["model_calls"]
    roles["classifier"] -= 1
    roles["planner"] += 1
    with pytest.raises(ValueError, match="Different first-trial GLM report"):
        audit.matrix(fixed, live, deck)


def test_paired_cells_patterns_and_counts(reports):
    fixed, live, deck = reports
    result = audit.matrix(*reports)
    assert result["columns"] == ["fixed82", "fixed94", "live82", "live94"]
    assert len(result["rows"]) == 32
    assert len(result["patterns"]) == 16
    assert set().union(*map(set, result["patterns"].values())) == {row["id"] for row in deck["cases"]}
    assert sum(len(ids) for ids in result["patterns"].values()) == 32
    assert result["patterns"]["1110"] == [deck["cases"][0]["id"]]
    assert len(result["paired"]) == 4
    pair = result["paired"]["fixed82_vs_fixed94"]
    assert pair["gains"] == 7 and pair["losses"] == 4 and pair["delta_pp"] == 9.375
    assert pair["p"] == 2 * (1 + 11 + 55 + 165 + 330) / 2048
    assert pair["gain_ids"] == fixed["paired"]["gain_ids"]
    assert result["paired"]["fixed82_vs_live82"]["p"] == 1.0
    assert result["paired"]["fixed94_vs_live94"]["loss_ids"] == result["patterns"]["1110"]
    for name in result["columns"]:
        cell = result["cells"][name]
        assert cell["cases"] == len(cell["pass_ids"]) + len(cell["fail_ids"]) == 32
        assert cell["target_operations"] == 56
        for split in ("groups", "splits"):
            for key in ("passed", "cases", "target_operations", "verified_operations", "integrity_flags"):
                assert sum(part["cells"][name][key] for part in result[split].values()) == cell[key]
    assert result["cells"]["fixed82"]["usage"] == dict(attempted=0, ok=0, tokens=0)
    assert result["cells"]["live94"]["usage"] == live["usage"]["v9"]
    assert result["splits"]["multi"]["cells"]["live94"]["usage"]["tokens"] is None
    assert result["splits"]["multi"]["cells"]["live94"]["cases"] == 24
    assert "oracle" not in json.dumps(result)


@pytest.mark.parametrize("change", [
    lambda f, l, d: d["cases"][0]["steps"][0].update(text="other request"),
    lambda f, l, d: f["arms"]["v9"]["cases"][0].update(status="turn_error"),
    lambda f, l, d: l["arms"]["v9"]["cases"][0].update(id="other"),
    lambda f, l, d: l["arms"]["v9"]["cases"][0].update(group="other"),
    lambda f, l, d: l["arms"]["v9"]["cases"][0].update(planned=0),
    lambda f, l, d: l["arms"]["v9"]["cases"][0].update(status="unknown"),
    lambda f, l, d: l["arms"]["v9"]["cases"][0].update(verified=0),
    lambda f, l, d: l["arms"]["v9"]["cases"][0].update(steps=True),
    lambda f, l, d: l["arms"]["v9"]["cases"][0].update(model_calls={"other": 3}),
    lambda f, l, d: l["arms"]["v8"]["cases"].pop(),
    lambda f, l, d: l["arms"]["v9"]["summary"].update(cases=32.0),
    lambda f, l, d: l["arms"]["v9"].update(application=l["arms"]["v8"]["application"]),
    lambda f, l, d: l["paired"]["gain_ids"].clear(),
    lambda f, l, d: l["splits"]["multi"]["v9"].update(verified_operations=99),
    lambda f, l, d: l.update(model="planner"),
    lambda f, l, d: l.update(live_driver_sha256="old alias"),
    lambda f, l, d: l.update(model_requests_online=0),
    lambda f, l, d: l["usage"]["v8"].update(attempted=1),
    lambda f, l, d: l["usage"]["v8"].update(tokens=1),
    lambda f, l, d: l["usage"]["v9"].update(ok=0, tokens=0),
])
def test_reject_changed_case_or_accounting(reports, change):
    change(*reports)
    with pytest.raises(ValueError):
        audit.matrix(*reports)


def _records(root, live):
    with closing(sqlite3.connect(root / "usage.sqlite")) as db, db:
        db.executescript("""
            CREATE TABLE settings (id, cap);
            INSERT INTO settings VALUES (1, 26000000);
            CREATE TABLE usage (label, started, done, status, input, output, reserved);
            INSERT INTO usage VALUES ('live94-v8/0/1', 1, 2, '400', 0, 0, 150000);
        """)
        for arm, side in live["arms"].items():
            folder = root / ("native94-" + arm)
            folder.mkdir()
            records = []
            for i, row in enumerate(side["cases"]):
                n = sum(row["model_calls"].values())
                usage = dict(ok=dict(requests=n, inputs=n * 2, outputs=n)) if n else {}
                record = dict(row=row, usage=usage)
                db.executemany("INSERT INTO usage VALUES (?, 1, 2, 'ok', 2, 1, 3)",
                               [(f"{folder.name}/{i}/1",)] * n)
                (folder / f"{i}.json").write_text(json.dumps(record))
                records.append(record)
            audit.RECORD_SHA[arm] = audit.sha256(audit._blob(records)).hexdigest()


def test_verify_native_records_and_reject_replacement(reports, tmp_path):
    _, live, _ = reports
    _records(tmp_path, live)
    checked = audit.verify_records(live, tmp_path)
    assert checked["verified"] and checked["records"] == 64
    assert checked["usage"] == live["usage"]
    path = tmp_path / "native94-v9/0.json"
    record = json.loads(path.read_bytes())
    record["row"]["status"] = "identity"
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="First trial"):
        audit.verify_records(live, tmp_path)


def test_reject_glm_record_replacement_even_if_sql_also_changed(reports, tmp_path):
    _, live, _ = reports
    _records(tmp_path, live)
    path = tmp_path / "native94-v9/0.json"
    record = json.loads(path.read_bytes())
    n = record["usage"]["ok"]["requests"]
    record["usage"]["ok"].update(inputs=n, outputs=2 * n)
    path.write_text(json.dumps(record))
    with closing(sqlite3.connect(tmp_path / "usage.sqlite")) as db, db:
        db.execute("UPDATE usage SET input=1, output=2 WHERE label='native94-v9/0/1'")
    with pytest.raises(ValueError, match="Different first-trial GLM records"):
        audit.verify_records(live, tmp_path)


@pytest.mark.parametrize("sql", [
    "UPDATE usage SET reserved=4 WHERE label='native94-v9/0/1'",
    "UPDATE usage SET output=3, reserved=5 WHERE label='native94-v9/0/1'",
    "UPDATE usage SET label='native94-v9/0/2' WHERE label='native94-v9/0/1'",
    "DELETE FROM usage WHERE label='native94-v9/0/1'",
])
def test_reject_changed_meter(reports, tmp_path, sql):
    _, live, _ = reports
    _records(tmp_path, live)
    with closing(sqlite3.connect(tmp_path / "usage.sqlite")) as db, db:
        db.execute(sql)
    with pytest.raises(ValueError):
        audit.verify_records(live, tmp_path)
