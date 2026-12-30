"""One isolated GLM τ² case. Can also import an unmodified control checkout."""
import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from collections import deque

HERE = Path(__file__).resolve().parent
LAB = HERE.parents[1]


def simulator_cycle(recent):
    """Require at least six exact, activity-free exchanges and three full repeats."""
    pairs = list(recent)[-12:]
    for period in (1, 2, 3, 4):
        size = max(6, 3 * period)
        window = pairs[-size:]
        if (len(window) == size
                and all(not activity and user and reply for user, reply, activity in window)
                and window[period:] == window[:-period]):
            return True
    return False


def exchange(row):
    activity = bool(row["tools_used"] or row.get("store_events") or row.get("display_appended")
                    or row.get("pending_before") != row.get("pending_after"))
    return row["user_message"], row["assistant_message"], activity


def module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=LAB)
    parser.add_argument("--tau", type=Path, required=True)
    parser.add_argument("--tau-python", type=Path, required=True)
    parser.add_argument("--tau-site", type=Path)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--task", type=int, required=True)
    parser.add_argument("--trial", type=int, default=1)
    parser.add_argument("--token-cap", type=int, required=True)
    parser.add_argument("--key-dpapi", type=Path)
    parser.add_argument("--profile", default="plan-multi")
    parser.add_argument("--judge-only", action="store_true")
    opt = parser.parse_args()
    if Path(opt.run_id).name != opt.run_id or opt.run_id in ("", ".", ".."):
        parser.error("Use a single directory name for run-id")
    key = os.environ.pop("ZHIPU_API_KEY", "")
    if opt.key_dpapi is not None:
        import win32crypt
        key = win32crypt.CryptUnprotectData(opt.key_dpapi.read_bytes(), None, None, None, 1)[1].decode()
    if not key:
        parser.error("Provide ZHIPU_API_KEY or --key-dpapi")
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ORDERWEAVE_DUMP_REQUESTS", "CARTPACT_DUMP_REQUESTS"):
        os.environ.pop(name, None)
    root, tau, runs = opt.root.resolve(), opt.tau.resolve(), opt.runs.resolve()
    os.environ.update(HARNESS_TAU_DATA=str(tau / "data"), HARNESS_TAU_PYTHON=str(opt.tau_python.resolve()),
                      OW_TAU_ROOT=str(tau), OW_PROJECT_ROOT=str(root), PYTHON_DOTENV_DISABLED="1",
                      PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", LITELLM_LOCAL_MODEL_COST_MAP="True")
    if opt.tau_site:
        os.environ["OW_TAU_SITE"] = str(opt.tau_site.resolve())
    sys.path.insert(0, str(root))
    os.chdir(root)
    from evaluation.harness import config as cfg, session
    from evaluation.retail_ledger import ModelPricing
    from evaluation.tau_eval_bridge import EvalBridge
    from evaluation.tau_bridge import to_anthropic_kwargs, UserSimulatorBridge, BridgeError
    from core.llm_utils import extract_text_content

    if Path(session.__file__).resolve().parents[2] != root:
        raise RuntimeError("Loaded wrong checkout")
    if opt.tau_site:
        cfg.USER_WORKER = cfg.EVAL_WORKER = HERE / "local_tau.py"
    for path in [cfg.TAU_PYTHON, cfg.TAU_TASKS, cfg.SEED_PATH, cfg.POLICY_PATH, cfg.USER_WORKER, cfg.EVAL_WORKER]:
        if not path.is_file():
            raise FileNotFoundError(path)
    glm = module(LAB / "core" / "glm_chat.py")
    Meter = module(HERE / "glm_meter.py").Meter
    case = runs / opt.run_id / str(opt.task) / f"trial-{opt.trial}"
    if not opt.judge_only and case.exists():
        raise FileExistsError(case)
    audit_file = case / ("judge-recheck.json" if opt.judge_only else "judge.json")
    if audit_file.exists():
        raise FileExistsError(audit_file)
    runs.mkdir(exist_ok=True, parents=True)
    meter = Meter(runs / "usage.sqlite", f"{opt.run_id}/{opt.task}/{opt.trial}", token_cap=opt.token_cap)
    model = glm.MODEL
    settings = dict(model=model, user_model=model, judge_model=model, aux_model="",
                    pricing_table={model: ModelPricing(model, 0.1, 0.1)}, base_url=glm.BASE,
                    settlement_policy="legacy")
    args = SimpleNamespace(case_dir=case, task_id=str(opt.task), trial=opt.trial, suite="tau-base",
                           tasks=str(cfg.TAU_TASKS), profile=opt.profile, run_id=opt.run_id)
    class CycleAwareUser(UserSimulatorBridge):
        async def send_agent_message(self, content):
            events = case / "events.jsonl"
            if events.is_file():
                with events.open(encoding="utf-8") as lines:
                    window = [json.loads(line) for line in deque(lines, maxlen=12)]
                    recent = [exchange(row) for row in window]
                if simulator_cycle(recent):
                    raise BridgeError("simulator_cycle: repeated dialogue without tool or store activity")
                limit = int(os.getenv("ORDERWEAVE_EVAL_MAX_TURNS", "0"))
                if limit > 0 and window and window[-1].get("turn", 0) >= limit:
                    raise BridgeError("dialogue_limit: exhausted paired evaluation turn budget")
            return await super().send_agent_message(content)

    class StrictJudge(EvalBridge):
        async def run(self):
            original = self.judge_handler
            audit = {}

            async def handle(event):
                token = glm.JSON_OUTPUT.set(True)
                try:
                    reply = await original(event)
                    audit["raw"] = reply["content"]
                    return reply
                finally:
                    glm.JSON_OUTPUT.reset(token)

            self.judge_handler = handle
            try:
                return await super().run()
            finally:
                audit["nl"] = self.nl_result
                audit["db"] = self.db_result
                session.write_json(audit_file, audit)

    async def run():
        client = glm.GLMChatClient(key, meter=meter)
        try:
            if opt.judge_only:
                async def call(event):
                    response = await client.create(**to_anthropic_kwargs(event["request"]))
                    return dict(content=extract_text_content(response.content),
                                usage=session._usage(response), raw_data=session._raw(response))

                bridge = StrictJudge(python_exe=cfg.TAU_PYTHON, worker_path=cfg.EVAL_WORKER, data_dir=cfg.TAU_DATA,
                                     tasks_path=args.tasks, task_id=args.task_id,
                                     snapshot_path=case / "snapshot-after.json", trajectory_path=case / "trajectory.json",
                                     judge_model=model, judge_max_tokens=cfg.JUDGE_MAX_TOKENS, judge_seed=cfg.SEED,
                                     stderr_path=case / "recheck.log", timeout_s=cfg.EVAL_TIMEOUT_S,
                                     judge_handler=call, skip_nl=False)
                return (await bridge.run())["nl"]
            return await session.run_session(args, inner_client=client, settings=settings,
                                             eval_factory=StrictJudge, user_factory=CycleAwareUser)
        finally:
            await client.close()
    result = asyncio.run(run())
    if opt.judge_only:
        print(str(result)[:450])
        return
    print(json.dumps({k: result[k] for k in ("task_id", "valid", "success", "db_reward", "nl_reward",
                                             "turns", "termination", "termination_detail", "eval_error")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
