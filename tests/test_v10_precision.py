import pytest
from evaluation.harness import v10_precision as precision


def sample():
    return dict(
        arms=["full102"],
        builds={"full102": {"amount_format": "cents"}},
        cases=[
            dict(task=1, group="multi", refs=2, full102=dict(matched=2, written=2, db="fail")),
            dict(task=2, group="one", refs=1, full102=dict(matched=1, written=2, db="fail")),
        ],
        summary={"full102": {"db_mismatch_despite_exact_actions": [1]}},
    )


def test_excludes_extra_writes_and_requires_matching_hash(monkeypatch, tmp_path):
    seed = tmp_path / "seed"
    seed.write_text("{}", encoding="utf8")
    monkeypatch.setattr(precision, "replay_amounts", lambda *_: "replay_disagrees")
    with pytest.raises(ValueError, match="reproduce"):
        precision.review([sample()], tmp_path, seed)
    monkeypatch.setattr(precision, "replay_amounts", lambda *_: "only_subcent")
    rows = precision.review([sample()], tmp_path, seed)["arms"]["full102"]
    assert rows == [dict(task=1, group="multi", status="only_subcent")]


def test_disallow_native(tmp_path):
    data = sample()
    data["builds"]["full102"]["amount_format"] = "tau2-float"
    seed = tmp_path / "seed"
    seed.write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="cents"):
        precision.review([data], tmp_path, seed)
