[English](README.md) | [中文](README.zh-CN.md)

# CartPact developer guide

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white) ![Tests: 4,065 passed](https://img.shields.io/badge/Tests-4%2C065%20passed-238636) [![GitHub Actions CI](https://img.shields.io/github/actions/workflow/status/soccergreat627-sys/cartpact/replay.yml?branch=main&label=CI&logo=githubactions)](https://github.com/soccergreat627-sys/cartpact/actions/workflows/replay.yml) [![Live Demo](https://img.shields.io/badge/Live-Demo-0969DA)](https://soccergreat627-sys.github.io/cartpact/?lang=en) [![MIT License](https://img.shields.io/badge/License-MIT-555555)](LICENSE)

CartPact tracks requests across orders and turns, schedules changes before an order locks, and reconciles each authorized write with its receipt.

[v1.0.0 Release](https://github.com/soccergreat627-sys/cartpact/releases/tag/v1.0.0) · [Replay workbench](https://soccergreat627-sys.github.io/cartpact/?lang=en) · [Local live chat](#local-console) · [Historical evaluation](reports/plan-v10.md) · [Attribution](PROVENANCE.md)

## τ² Retail comparison with GLM-4.7 in all three roles

The agent, customer simulator and language judge all used `glm-4.7`. Each controller ran one independent dialogue per task on the same 20 multi-action tasks, with a 24-turn limit and cents accounting.

| Metric | V10.2 (JSON fix) | Semantic v1.0.0 |
| --- | ---: | ---: |
| Tasks passed | **6/20 (30%)** | **3/20 (15%)** |
| Reference actions matched | 33/51 | 18/51 |
| Cancellations matched (subset) | 3/8 | 2/8 |
| Extra or mismatched commits | 1 | 2 |
| Final database matches | 6/20 | 3/20 |
| Tasks with a preview | 15/20 | 13/20 |
| Tasks with a handoff | 4/20 | 14/20 |

**V10.2 passed three more tasks and matched 15 more actions in this run.** Semantic used fewer agent model calls (108 vs. 165) and handed off 14 tasks. All 54 commits across both runs had matching authorizations. Three did not match reference actions.

A pass requires a normal user stop and a reward of 1. V10.2 hit the turn limit on task 99, which counts as a failure in the 20-task denominator. Only commits count as matches. The task-level difference was not statistically significant (exact McNemar p = 0.25). These development cases do not estimate performance on all 114 tasks.

[Task-level CSV](https://github.com/soccergreat627-sys/cartpact/releases/download/v1.0.0/cartpact-glm47-retail20.csv) · [Release and audit](https://github.com/soccergreat627-sys/cartpact/releases/tag/v1.0.0) · [V10.2 fix](https://github.com/soccergreat627-sys/cartpact/commit/aa3f03aa6fdaa0deeb512aee811661e03b69a77a) · [Semantic source](https://github.com/soccergreat627-sys/cartpact/tree/v1.0.0)

## Key Highlights

- **Order dependencies** improved from **0/6 to 4/6** scripted cases with semantic planning and dependency scheduling.
- **Matched actions** rose from **33/116 to 60/116** on historical τ² Retail multi-action tasks, comparing V9.4 with V10.2 under cents accounting.
- **Transaction controls** bind each approval to a displayed preview and reconcile commits by operation ID. The [offline consent test](evaluation/harness/consent_adversarial.py) blocked **153/153** mixed-intent variants and accepted **17/17** positive controls.
- **4,065 local regression tests passed**, including the historical confirmation archive and four new trace checks. Explore the [execution graph](https://soccergreat627-sys.github.io/cartpact/?lang=en) or run `python demo.py --task 30` without an API key.

[![CartPact blocks mixed intent and keeps Commit locked](assets/replay-workbench-en.png)](https://soccergreat627-sys.github.io/cartpact/?lang=en#mixed)

[Explore the seven-node workbench](https://soccergreat627-sys.github.io/cartpact/?lang=en). The workbench opens in English and remembers your language choice. Use **EN | 中文** to switch languages. Step through four sandbox scenarios with ← and →. Select a node to inspect its inputs, decision and output. The database tab shows field changes and receipts. The [exporter](scripts/export_web_traces.py) runs the Semantic controller and SQLite store with scripted model replies. Run `python -m http.server 8080 --directory docs` and open [localhost:8080](http://localhost:8080/) to view the included traces without a build step.

## Historical comparisons

<details>
<summary>20 tasks with a FlashX agent and different simulator and judge settings</summary>

**v1.0.0 passed 3/20 tasks (15%) and matched 3/8 target cancellations (37.5%).** All 15 commits matched reference actions. The agent left 36 reference actions incomplete. The FlashX sandbox still defaults to V10.

| Metric | V10.2 | cpsem8 | cpsem12 | v1.0.0 |
| --- | ---: | ---: | ---: | ---: |
| Tasks passed | 2/20 | 2/20 | 2/20 | **3/20** |
| Target cancellations matched | 6/8 | 7/8 | 1/8 | **3/8** |
| Reference actions matched | 34/51 | 26/51 | 20/51 | **15/51** |
| Extra or mismatched commits | 3 | 4 | 3 | 0 |
| Final database matches | 6/20 | 3/20 | 4/20 | 3/20 |
| Tasks with a preview | 18/20 | 17/20 | 15/20 | 14/20 |
| Tasks with a handoff | 5/20 | 7/20 | 13/20 | 14/20 |
| Repeated previews with identical arguments | 0 | 22 | 4 | 8 |
| Agent model calls | 134 | 197 | 119 | 143 |

Each column covers the same 20 multi-action development tasks, one dialogue per task, with a 24-turn cap and cents accounting. All runs used `glm-4-flashx-250414` as the agent. The first three used FlashX for all roles. **v1.0.0 used GLM-4.7 for both the customer simulator and the language judge.** The last three columns use the Semantic controller.

**Cancellation matches increased while overall coverage fell.** Compared with cpsem12, cancellation matches rose from 1 to 3 and matches on other actions fell from 19 to 12. The code and dialogue environment changed together, so this comparison cannot isolate the fix. [Per-task results and consent audit](reports/semantic-rebuild.md#release-v1) · [All-FlashX comparison](reports/semantic-rebuild.md#flashx-release)

</details>

### Other experiments

- **GLM-4.7 agent.** An [earlier comparison](reports/semantic-rebuild.md) kept FlashX as simulator and judge. From the baseline to the second rebuild, matched actions rose from **22/51 to 29/51** and passes from **2/20 to 3/20**. The task-level difference was not statistically significant.
- **Scripted customers.** In [round four](reports/semantic.md), both versions passed 10/24 cases. Semantic planning and scheduling passed **4/6** complex order-lock cases, compared with 0/6 for V10.

<details>
<summary>Historical FlashX results from round four</summary>

| Metric | V10 | Semantic, round 4 |
| --- | ---: | ---: |
| Scripted cases passed | 10/24 | 10/24 |
| Complex dependencies passed | 0/6 | 4/6 |
| Scripted actions matched | 19/45 | 21/45 |
| Clarifications | 26 | 22 |
| Free-dialogue tasks passed | 2/20 | 0/20 |
| Free-dialogue actions matched | 34/51 | 2/51 |

</details>

## How a request reaches the store

```mermaid
flowchart TD
    Input[Customer turn] --> Service[Retail service]
    Service --> Profile{CARTPACT_PROFILE}
    Profile -->|semantic| Planner[Semantic controller and worklist]
    Profile -->|v10| Baseline[Legacy transaction controller]
    Profile -->|classic| Graph[Role graph or agent loop]
    Domain[agents/core<br/>Identity, catalogue and planning] --> Planner
    Domain --> Baseline
    Planner --> Schedule[Dependency checks and draft selection]
    Schedule --> Boundary[TransactionBoundary]
    Baseline --> Boundary
    Graph --> Tools[Retail tools]
    Tools --> Store
    Boundary --> Store[(SQLite store)]
    Store --> Preview[Display one preview]
    Preview --> Decision{Next customer turn}
    Decision -->|Correction or new request| Service
    Decision -->|Separate authorization| Verify[Check owner, operation ID, arguments and version]
    Verify --> Commit[Commit once and reconcile the receipt]
```

The [semantic controller](agents/semantic_controller.py) tracks progress through verified facts and the state of each request. A missing field on another order can trigger a targeted question alongside a ready preview. Conflicting changes to the same order still block execution. In particular, address and payment changes must be handled before an item change locks the order.

The [consent check](agents/semantic_consent.py) accepts explicit commands for one visible preview. Other replies require evidence that the customer agrees to the displayed terms. A correction, new request or condition cannot authorize that operation in the same turn. The [transaction boundary](agents/transaction_boundary.py) matches each write to a waiting task and checks its receipt. A persisted handoff stops further processing.

The `classic` profile uses the existing agent loop or graph. Its optional retrieval and memory components can inform a response. Only the retail store can commit a transaction.

<details>
<summary><b>Components and their boundaries</b></summary>

| Component | Implementation | Boundary |
| --- | --- | --- |
| Intent and routing | Rule priorities, structured LLM classification and multi-source fusion; six retail intents mapped to four roles | Classification never binds identity or authorizes a transaction |
| Optional semantic gate | Qwen3 embeddings + ridge-regression head, gated by score, margin, reference similarity and task state | Scores are not correctness probabilities; needs external calibrated artifacts |
| Hybrid retrieval | ChromaDB Dense, BM25 (k1=1.2, b=0.75), equal-weight RRF (k=60), local Qwen3-Reranker in a separate process | Knowledge explains policy; it never establishes business state |
| Transactions | prepare → display unchanged details → per-turn confirmation → identical call executes; fingerprint, dedup, events, turn-scoped `WriteScope`/`verified_operations` reconciliation & write-turn `sync` checkpoints | Withdrawing pending details is not cancelling an order; unknown results reconcile read-only and are never replayed blindly |
| Livelock & scope guard | `agents/retail_livelock.py` (`O(W)` fingerprint window, 4-stage recovery, SQLite state) & `agents/retail_state_guard.py` (5-way payment scope + write dependencies) | Advisory governance only; never replaces `op_id` idempotency or user confirmation |
| Read-only cache | `memory/read_cache.py` (`ScopedReadCache`: read-only allowlist, 64-stripe singleflight per lock domain, monotonic-floor bounded LRU/metadata, write-epoch/revision & gift-card invalidation) | Process-local; singleflight applies within sync threads or within one event loop (not cross-mode); decoupled from context pruning (full payload returned by default); never caches writes or authorization |
| Staged model routing & ledger | `agents/retail_routing.py` (`plan`/`intent` routing + single fallback) & `evaluation/retail_ledger.py` (SQLite reserve/settle + `pricing_digest`) | Budget ledger is a conservative client-side guard, not a provider invoice |
| Context compilation | Full message log per role; state snapshot last; `32K / 70%` hysteresis safety watermark; deterministic `compact_catalog`/`compact_prepare`; `tool_facts` retention | History informs the model only; `RETAIL_CONTEXT_MODE=window` keeps the old two-turn window |
| On-demand skills | Policy split by section into `skills/retail-*`; the split concatenates back to the original text | Skills provide text only; `RETAIL_SKILL_MODE=inline` keeps the whole policy in the prompt |
| Request checklist | Model-proposed items with verbatim quotes and order ids validated by code; progress from business events | Drives reminders and routing only; an insisting customer is still transferred |
| Response guard | Checks owned-order facts, items, amounts and events; asks specific questions when verification fails | Limited predicates, not a full semantic audit of free text |
| Agent loop hooks | `pre_model` / `pre_tool` / `post_tool` / `on_tool_error` / `stop_response`; every model and tool call is a replayable trace span | Hooks check invariants; they cannot authorize writes |
| Memory | Optional Redis working memory and summaries, ChromaDB episodic/profile memory | Off by default; never a source of identity or confirmation |

</details>

## Quick start

Run a recorded case in a checkout with Python 3.12. This command uses the standard library and needs no API key.

```powershell
python demo.py --task 30
```

The following steps set up live chat.

### Requirements

- Windows, Python 3.12 and [uv](https://docs.astral.sh/uv/) (other platforms have not been validated equally)
- An Anthropic Messages or OpenAI Chat Completions compatible endpoint and your own API key

The lightweight business mode below needs **no** Redis, ChromaDB or local models.

### 1. Install

```powershell
git clone https://github.com/soccergreat627-sys/cartpact.git
cd cartpact
uv sync --locked --group dev
Copy-Item .env.example .env
```

### 2. Prepare the sandbox assets

The repository ships no datasets, orders or model weights. This fetches the fictional retail seed, policy and license from the pinned τ²-bench commit and verifies SHA-256 hashes (network is used only with `--download`):

```powershell
uv run python -m evaluation.prepare_assets --download
# Verify existing local assets offline:
uv run python -m evaluation.prepare_assets
```

Files go to `data/retail-assets/` (ignored by Git).

### 3. Configure the model and budget

For Anthropic Messages, edit `.env` as shown below.

```dotenv
ANTHROPIC_API_KEY=your-own-key
ANTHROPIC_BASE_URL=your-compatible-endpoint
LLM_MODEL=your-provider-model-id
RETAIL_INPUT_CNY_PER_MTOK=current-input-price
RETAIL_OUTPUT_CNY_PER_MTOK=current-output-price
RETAIL_BUDGET_CNY=1
```

Enter the provider rates in CNY per million tokens. The ledger reserves an upper bound per request and stops at the budget. Use the provider invoice for actual charges.

For Chat Completions, use `CARTPACT_PROVIDER=openai`, `OPENAI_API_KEY` and a trusted `OPENAI_BASE_URL` without the `/chat/completions` suffix. Keep `LLM_MODEL` and the budget settings. Set `CARTPACT_JSON_MODE=off` for endpoints without JSON mode. See [.env.example](.env.example).

### 4. Run

```powershell
# HTTP API on 127.0.0.1:8000 (explorer at /docs)
uv run python -m api.main

# Or an interactive CLI
uv run python -m api.main --cli
```

```powershell
$body = @{ message = "Hi, I want to return an item"; user_id = "demo"; conv_id = "demo-1" } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8000/chat -Method Post -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
```

Keep `user_id` and `conv_id` unchanged across turns. Take sandbox identities from your local seed; changing client identifiers does not grant access to anyone else's orders.

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Active mode, tools and budget state |
| `POST /chat` | Multi-turn support conversation |
| `GET /trace/tool/{request_id}` | Tool and control traces of one request |
| `GET /skills` | Loaded skills |
| `GET /monitor`, `GET /metrics` | Monitoring and Prometheus metrics |
| `POST /search` | Optional knowledge retrieval (off in lightweight mode) |

<a id="local-console"></a>

## 🖥️ Web console

The [historical console](https://soccergreat627-sys.github.io/cartpact/console/#lab) and the local live service remain separate from the [static workbench](https://soccergreat627-sys.github.io/cartpact/?lang=en). The workbench supports English and Chinese. The historical console and the local service use a Chinese interface with English retail conversations.

- **Order workflow** compares four pairs of recorded V9.4 and V10.2 runs. Select a turn or version to inspect each order and its final score.
- **Confirm or withdraw** lets you choose between two recorded outcomes. Compare order IDs, authorization and sandbox refunds after a cancellation is approved or withdrawn.
- **Replay** includes one V10 session and five upstream recordings. Select a turn to inspect transaction changes, snapshots, model calls and tool events.
- **Live sandbox** runs locally with a separate SQLite database per session. Edit a suggested English request and send it. Recordings default to `data/web-sessions/<id>/events.jsonl`. Keep personal sessions private.

See the [model configuration](#3-configure-the-model-and-budget) and [profile settings](#free-dialogue-runs-with-separate-models) for live runs. Live sessions have a default CNY 0.5 budget. GLM sessions also share a usage cap.

```powershell
# Requires Node.js 18+ once, to build the frontend
cd web; npm ci; npm run build; cd ..

# Console on http://127.0.0.1:8010 (replay works without an API key)
uv run python -m api.web_console
```

For frontend development, run the backend as above and `npm run dev` in `web/` (Vite on port 5173, proxying `/api`).

| Endpoint | Purpose |
| --- | --- |
| `POST /api/web/sessions` | New sandbox session (`mode`: `single` / `multi`) |
| `POST /api/web/sessions/{id}/turns` | Send a message; the turn streams back as server-sent events |
| `GET /api/web/sessions/{id}/db?q=` | Related entities, or search the whole sandbox |
| `GET /api/web/sessions/{id}/snapshots/{turn}` | Database snapshot after a turn |
| `GET /api/web/replays` | Built-in and recorded sessions |

## ⚙️ Configuration

| Setting | Default | Notes |
| --- | --- | --- |
| `RETAIL_AGENT_MODE` | `multi` | `single` runs one agent (≈30% cheaper, slightly lower success) |
| `RETAIL_WORKFLOW_MODE` | `langgraph` | `legacy` is a fallback |
| `RETAIL_CONTEXT_MODE` | `compiled` | `window` keeps the old two-turn window for comparison |
| `RETAIL_CONTEXT_BUDGET_TOKENS` | `32000` | Above this estimate, history is compacted and persisted |
| `RETAIL_SKILL_MODE` | `on_demand` | `inline` keeps the whole policy in the prompt |
| `RETAIL_PUBLISH_REVISION` | `true` | Check the draft before publishing and revise once |
| `RETAIL_REQUEST_PLAN` | `true` | Session request checklist (needs `compiled`) |
| `RETAIL_TASK_FACTS` | `false` | Temporal fact ledger; no significant gain, ≈30% more cost |
| `RETAIL_ENABLE_MEMORY` | `false` | Needs Redis, ChromaDB and a local MiniLM cache |
| `RETAIL_ENABLE_KNOWLEDGE` | `false` | Needs your own knowledge collection |
| `RETAIL_SEMANTIC_ROUTING` | `false` | Needs external semantic artifacts and a Qwen encoder |
| `RETAIL_RETRIEVAL_MODE` | `hybrid` | `dense` or `bm25` |

<details>
<summary><b>Optional services and local models</b></summary>

```powershell
# Redis on 6380, ChromaDB on 8002
# Set REDIS_PASSWORD to a unique value in .env first
docker compose up -d redis chromadb
docker compose stop
```

Qwen inference runs in a separate environment so the main dependencies stay locked:

```powershell
uv venv data/embedding-env --python 3.12
uv pip sync evaluation/embedding_requirements.lock --python data/embedding-env/Scripts/python.exe --extra-index-url https://download.pytorch.org/whl/cpu
```

Download [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) and [Qwen3-Reranker-0.6B](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B) yourself into `data/models/qwen3-embedding-0.6b` and `data/models/qwen3-reranker-0.6b`. The modules pin `REVISION` and `MODEL_FILES`; mismatched files fail validation, and runtime never downloads models or runs model-repository code.

```powershell
.\data\embedding-env\Scripts\python.exe -c "from huggingface_hub import snapshot_download; snapshot_download('Qwen/Qwen3-Embedding-0.6B', revision='97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3', local_dir='data/models/qwen3-embedding-0.6b', allow_patterns=['config.json','model.safetensors','tokenizer.json','tokenizer_config.json','README.md'])"
.\data\embedding-env\Scripts\python.exe -c "from huggingface_hub import snapshot_download; snapshot_download('Qwen/Qwen3-Reranker-0.6B', revision='e61197ed45024b0ed8a2d74b80b4d909f1255473', local_dir='data/models/qwen3-reranker-0.6b', allow_patterns=['config.json','model.safetensors','tokenizer.json','tokenizer_config.json','README.md'])"
```

</details>

## Reproducing the evaluation

The [v1.0.0 FlashX agent audit](reports/semantic-rebuild.md#release-v1) covers 197 turns and 36 consent decisions. All 15 writes had verified consent and matched reference actions. The [historical archive](reports/archive/README.md) contains earlier results and replay data.

### Offline checks

```powershell
uv run --locked python -m pytest tests -q
python demo.py --task 30
```

Some integration tests require local τ² assets or optional browser fixtures. The [fixed-script benchmark](evaluation/harness/semantic_bench.py) supplies the customer turns and checks outcomes programmatically. It never calls a simulator or language judge. For its online arms, `--service-model` takes precedence over `HARNESS_AGENT_MODEL`, which falls back to the historical FlashX model. The benchmark only accepts supported model IDs.

### Free-dialogue runs with separate models

The [τ² harness](evaluation/harness/run.py) starts a separate process, database, checkpoint and usage ledger for each session. Install the [pinned τ² version](https://github.com/sierra-research/tau2-bench/tree/fc0055dc4e0a316c3f83133267fbd6faaa770992) in a dedicated environment. In the shell, set `HARNESS_TAU_PYTHON` to its Python executable and `HARNESS_TAU_DATA` to the directory containing `tau2/domains/retail/{db.json,policy.md,tasks.json}`. The live sandbox download alone does not supply the task suite.

| Role | Setting | Fallback |
| --- | --- | --- |
| Retail agent | `HARNESS_AGENT_MODEL` | `LLM_MODEL` |
| Simulated customer | `HARNESS_USER_MODEL` | Selected agent |
| Language judge | `HARNESS_JUDGE_MODEL` | Selected agent |

All three roles share the same provider endpoint and credentials. Shell values for these three model settings override their entries in `.env`. When using multiple models, include every distinct deployment ID in `HARNESS_PRICING_TABLE`. Replace the example names and rates below with your own provider's IDs and prices in CNY per million tokens.

```dotenv
CARTPACT_PROFILE=semantic
HARNESS_AGENT_MODEL=agent-id
HARNESS_USER_MODEL=user-id
HARNESS_JUDGE_MODEL=judge-id
HARNESS_PRICING_TABLE='{"agent-id":{"input_cny_per_mtok":2,"output_cny_per_mtok":8},"user-id":{"input_cny_per_mtok":1,"output_cny_per_mtok":4},"judge-id":{"input_cny_per_mtok":2,"output_cny_per_mtok":8}}'
```

Use `CARTPACT_PROFILE` to select `semantic`, `v10` or `classic`. The CLI option `--profile plan-multi` selects the harness setup. Check the active transaction controller in `response_guard.tx_audit.path`.

Validate the plan first in the activated project environment. This step requires the dataset, model credentials and price configuration. It writes a plan without calling a model.

```powershell
python -m evaluation.harness.run --suite tau-base --profile plan-multi --only 30 --trials 1 --concurrency 1 --budget-cny 1 --run-id role-smoke-01 --plan-only
```

Remove `--plan-only` to run the case. This command uses paid model calls.

```powershell
python -m evaluation.harness.run --suite tau-base --profile plan-multi --only 30 --trials 1 --concurrency 1 --budget-cny 1 --run-id role-smoke-01
```

Task 30 has no natural-language assertions. To exercise the judge, choose `--only 28` and a fresh `--run-id`. Reusing a run ID resumes missing sessions. Choose a new ID whenever the models, controller or task list change. See the [evaluation guide](evaluation/README.md) for more suites and the offline aggregator.

## 📂 Project layout

```text
api/          FastAPI app, CLI entry and SSE web console
agents/
  core/       Shared identity checks, catalogue, references, read operations and planning
  semantic_*  Structured proposals, worklist, customer evidence, progress and consent
  transaction_queue.py      Task dependencies and conflict checks
  transaction_boundary.py   Preview, commit, receipt checks and handoff
  retail_*    Service entry points, intent routing, guards and tool dispatch
  legacy/     Historical controllers and import aliases for earlier experiments
core/         Context engine (32K/70% hysteresis), intent recognition, semantic routing, skill loader
mcp_tools/    stdio MCP server/client, retail store/domain, payload compaction, retrieval, Qwen adapters
memory/       Conversation memory, scoped tool_facts, write-invalidated ScopedReadCache
monitor/      Performance monitoring, live event spans and Prometheus metrics
evaluation/   τ² bridge, resumable harness, paired bootstrap compare, failure diagnosis, stability, SQLite ledger
reports/      Semantic planning, rebuild comparison and historical V10 findings
  archive/    Earlier reports, JSON evidence and HTML replays
skills/       Runtime business skills (policy sections + procedures)
tests/        Offline tests without private datasets or paid API calls
docs/         Static bilingual workbench and exported traces
web/          React web console and built-in replays
```

## ⚠️ Scope and limitations

- **Local research sandbox only**: No real payments, refunds, email, shipping labels or live agents; not deployed to production.
- **No production auth/RBAC**: The API and CORS settings target local use; do not expose to the public internet.
- **Known cost & prefix-cache boundary**: Multi-agent role switches (`billing` ↔ `general`/`technical`) rewrite historical tool-use blocks when tool scopes differ, causing provider prefix-cache drops on long sessions; end-to-end context cost reduction is not claimed.
- **Process-local cache scope**: `ScopedReadCache` is process-local (with SQLite revision checks across instances); horizontal scaling requires sticky session routing or an external version store.
- **Evaluation & heuristic bounds**: Guard predicates and livelock recovery cues are bounded heuristics rather than full semantic verification; small paired runs (e.g. 24 tasks) are diagnostic only and cannot prove full-benchmark accuracy parity.

## 🤝 Contributing

Run the offline tests before proposing changes. When reporting issues, share minimal sanitized inputs, configuration and errors — never credentials, customer records, runtime databases, model caches or datasets.

## 🙏 Acknowledgements

- [τ²-bench](https://github.com/sierra-research/tau2-bench) by Sierra Research for the retail domain, user simulator and scoring.
- [LangGraph](https://github.com/langchain-ai/langgraph), [Model Context Protocol](https://modelcontextprotocol.io/), [Qwen3](https://huggingface.co/Qwen) and [ChromaDB](https://www.trychroma.com/).

## 📄 License

[MIT](LICENSE). External resources keep their own terms; see [third-party notices](THIRD_PARTY_NOTICES.md).
