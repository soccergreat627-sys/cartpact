"""Offline integrity checks for both model contrasts and the HTML report."""
import json
from itertools import product
import pytest
from evaluation.harness.v7_report import render
from evaluation.harness.v7_experiments import matrix, pair_summary, MODELS, VIEWS


def fixture():
    arms = {}
    for model, view in product(MODELS,VIEWS["selection"]):
        success = view=="selection"
        rows = [dict(id=i,passed=success and i>2,status="ok",answer="PRIVATE") for i in range(1,25)]
        rows[0]["status"] = "http_429" if model==MODELS[0] else "ok"
        rows[1]["status"] = "invalid_prediction"
        arms[model+"/"+view] = dict(cases=rows,passed=sum(i["passed"] for i in rows))
    return dict(arms=arms,digest="fixture",attempts=96,tokens=400)


def test_paired_availability_is_not_a_format_filter():
    result = matrix(fixture(),"selection")
    assert result["common"]==23
    assert result["effects"][0]["common"]["gains"]==22
    assert result["effects"][1]["pair"]["n"]==24
    assert "PRIVATE" not in json.dumps(result)


def test_missing_or_unattempted_item_fails():
    f = fixture()
    rows = next(iter(f["arms"].values()))["cases"]
    rows[0]["status"]="not_run"
    with pytest.raises(ValueError):
        matrix(f,"selection")
    rows[0]["status"]="ok"
    rows[0]["id"]=2
    with pytest.raises(ValueError):
        matrix(f,"selection")


def test_scripts_use_task_pairs_across_batches():
    one = dict(success=True,completed=2,flagged=0,unexpected=0,turns=3)
    zero = dict(one,success=False,completed=1)
    result = pair_summary([dict(task=1,before=one,after=zero),dict(task=1,before=zero,after=one)])
    assert result["gains"]==result["losses"]==1
    assert result["after"]["completed"]==3 and result["p"]==1


def test_only_trusted_script_tags():
    html=render({"example":"</script><script>alert(1)</script>"})
    assert html.count("</script>")==2 and "@@PAYLOAD@@" not in html
