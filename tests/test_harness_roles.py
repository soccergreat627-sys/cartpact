"""Offline model isolation, including plan-only and resumed runs."""
import json
import sys
from types import SimpleNamespace

import pytest

from evaluation.harness import config, report, run, semantic_bench, session


@pytest.fixture
def roles(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "config.env")
    monkeypatch.setattr(config, "RUNS", tmp_path)
    for name in (*config.ROLE_ENV.values(), "HARNESS_PRICING_TABLE", "HARNESS_AUX_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_MODEL", "default")
    monkeypatch.setenv("CARTPACT_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "offline-only")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://invalid.example/v1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "offline-only")
    return {"model": "agent", "user_model": "shopper", "judge_model": "referee"}


def prices(models):
    return json.dumps({m: dict(input_cny_per_mtok=1, output_cny_per_mtok=2) for m in models})


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_resolved_agent_defaults_and_role_prices(roles, provider, monkeypatch):
    monkeypatch.setenv("CARTPACT_PROVIDER", provider)
    assert {config.model_settings()[k] for k in roles} == {"default"}
    monkeypatch.setenv("HARNESS_AGENT_MODEL", " agent ")
    assert {config.model_settings()[k] for k in roles} == {"agent"}
    monkeypatch.setenv("HARNESS_USER_MODEL", "shopper")
    monkeypatch.setenv("HARNESS_PRICING_TABLE", prices(["agent", "shopper"]))
    assert config.model_settings()["judge_model"] == "agent"
    monkeypatch.setenv("HARNESS_JUDGE_MODEL", "referee")
    with pytest.raises(ValueError, match="HARNESS_PRICING_TABLE"):
        config.model_settings()
    monkeypatch.setenv("HARNESS_PRICING_TABLE", prices(roles.values()))
    assert {k: config.model_settings()[k] for k in roles} == roles


def test_only_role_pins_override_dotenv(roles, monkeypatch):
    import dotenv.main

    # conftest disables dotenv globally. Only read this test's temporary file.
    def read_fixture(path, **kwargs):
        assert path == config.ENV_FILE and path.name == "config.env"
        return dotenv.main.load_dotenv(path, **kwargs)

    monkeypatch.setattr(dotenv, "load_dotenv", read_fixture)
    # Track both keys so pytest restores them after dotenv writes to os.environ.
    monkeypatch.setenv("HARNESS_AGENT_MODEL", "agent")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "unused")
    config.ENV_FILE.write_text("HARNESS_AGENT_MODEL=previous\nOPENAI_API_KEY=local\n", encoding="utf8")
    config.load_env()
    assert config.model_settings()["model"] == "agent"
    assert config.os.environ["OPENAI_API_KEY"] == "local"


def test_worker_cannot_switch_model(roles):
    event = {"request": {"model": "shopper", "max_tokens": 50,
                         "messages": [{"role": "user", "content": "hello"}]}}
    assert session.role_request(event, "shopper")["model"] == "shopper"
    with pytest.raises(ValueError, match="different model"):
        session.role_request(event, "referee")


def test_fixed_customer_does_not_silently_switch_protocol(roles, monkeypatch):
    assert semantic_bench.service_model() == semantic_bench.live.MODEL
    monkeypatch.setenv("HARNESS_AGENT_MODEL", "other")
    with pytest.raises(ValueError, match="Unauthorized"):
        semantic_bench.service_model()
    assert semantic_bench.service_model(semantic_bench.live.MODEL) == semantic_bench.live.MODEL


def test_plan_only_and_mixed_role_refusal(roles, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("CARTPACT_PROFILE", "semantic")
    for key, value in roles.items():
        monkeypatch.setenv(config.ROLE_ENV[key], value)
    monkeypatch.setenv("HARNESS_PRICING_TABLE", prices([*roles.values(), "other"]))
    monkeypatch.setattr(run, "load_suite", lambda _: SimpleNamespace(
        tasks_path=tmp_path / "tasks.json", digest=lambda: "fixed", task_ids=["28"]))
    monkeypatch.setattr(run, "execute", lambda *a: pytest.fail("no workers"))
    monkeypatch.setattr(sys, "argv", ["run", "--suite", "tau-base", "--profile", "plan-multi",
                                     "--only", "28", "--trials", "1", "--run-id", "pilot", "--plan-only"])
    assert run.main() == 0
    plan = json.loads(capsys.readouterr().out)
    assert {k: plan[k] for k in roles} == roles
    root = tmp_path / "pilot"
    assert not (root / "sessions").exists()
    case = root / "sessions/28/trial-1"
    case.mkdir(parents=True)
    session.write_json(case / "result.json", dict(roles, judge_model="other", task_id="28",
                       trial=1, suite="tau-base", valid=True, success=True))
    summary = report.write_report(root)
    assert summary["identity_errors"] and not summary["valid"]
    assert {k: summary[k] for k in roles} == roles
    monkeypatch.setenv("HARNESS_JUDGE_MODEL", "other")
    with pytest.raises(SystemExit, match="run-id"):
        run.main()
