# CartPact · Multi-turn retail agent

[中文](README.md) | [English](README.en.md)

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white) ![Tests: 3,923 passed](https://img.shields.io/badge/Tests-3%2C923%20passed-238636) [![GitHub Actions CI](https://img.shields.io/github/actions/workflow/status/soccergreat627-sys/cartpact/replay.yml?branch=main&label=CI&logo=githubactions)](https://github.com/soccergreat627-sys/cartpact/actions/workflows/replay.yml) [![Live Demo](https://img.shields.io/badge/Live-Demo-0969DA)](https://soccergreat627-sys.github.io/cartpact/console/) [![MIT License](https://img.shields.io/badge/License-MIT-555555)](LICENSE)

CartPact tracks requests across orders and turns, schedules changes before an order locks, and reconciles each authorized write with its receipt.

[Local live chat](README.md#local-console) · [Architecture and results](reports/semantic.md) · [Rebuild evaluation](reports/semantic-rebuild.md) · [Historical evaluation](reports/plan-v10.md) · [Attribution](PROVENANCE.md)

## Key Highlights

- **Order dependencies** improved from **0/6 to 4/6** scripted cases with semantic planning and dependency scheduling.
- **Matched actions** rose from **33/116 to 60/116** on historical τ² Retail multi-action tasks, comparing V9.4 with V10.2 under cents accounting.
- **Transaction controls** separate preview and commit, verify each authorization, reconcile receipts and persist handoffs.
- **3,923 local regression tests passed.** One test was skipped because the legacy confirmation archive was unavailable. Run `python demo.py --task 30` offline or explore the [interactive replay](https://soccergreat627-sys.github.io/cartpact/console/) without an API key.

[![CartPact multi-order case comparison](assets/task-lab.png)](https://soccergreat627-sys.github.io/cartpact/console/)

## V10 and semantic planning

| Metric | V10 | Semantic, round 4 |
| --- | ---: | ---: |
| Scripted cases passed | 10/24 | 10/24 |
| Complex dependencies passed | 0/6 | 4/6 |
| Scripted actions matched | 19/45 | 21/45 |
| Clarifications | 26 | 22 |
| Free-dialogue tasks passed | 2/20 | 0/20 |
| Free-dialogue actions matched | 34/51 | 2/51 |

**Engineering takeaway**

The worklist and scheduler helped with order dependencies, but strict schemas and literal confirmation commands may amplify variability in GLM-4-FlashX responses. V10.2 matched more actions on the same 20 historical free-dialogue tasks, so the pinned GLM defaults to V10 and `CARTPACT_PROFILE=semantic` remains experimental.

## Base runtime architecture

```mermaid
flowchart TD
    Client[HTTP API / CLI] --> Service[Shared retail service]
    Service --> Graph[LangGraph state graph<br/>SQLite checkpoints]
    Graph --> Route[Rules + structured intent<br/>optional semantic gate]
    Route --> Host[On-demand role dispatch]
    Host --> General[General]
    Host --> Technical[Technical]
    Host --> Billing[Billing]
    Host --> Escalation[Escalation]
    General & Technical & Billing & Escalation --> Loop[Hook-based agent loop<br/>skills · checklist · trace spans]
    Loop --> Tools[stdio MCP tool boundary]
    Tools --> Store[(SQLite store<br/>identity · pending details<br/>transactions · events)]
    Loop --> Guard[Pre-publish check<br/>response guard]
    Guard --> Service
    Tools -. optional .-> RAG[ChromaDB Dense + BM25<br/>RRF · Qwen reranker]
    Service -. optional .-> Memory[Redis working memory<br/>ChromaDB long-term memory]
```

The graph advances the workflow; the store owns business authorization.

### How a write is carried out

```mermaid
sequenceDiagram
    autonumber
    actor C as Customer
    participant A as Agent (primary role)
    participant M as MCP tools
    participant S as SQLite store
    C->>A: I want to return a delivered item
    A->>C: Please verify: email, or name + zip code
    C->>A: Identity details
    A->>M: find user / read owned orders
    A->>M: return_delivered_order_items(...)
    M->>S: prepare pending details + fingerprint
    S-->>A: pending details (not executed)
    A->>C: Order, items, refund amount, destination — confirm?
    Note over C,A: Turn ends, checkpoint persisted (survives restart)
    C->>A: Yes, go ahead
    A->>A: classify confirmation on the real message
    A->>M: identical call
    M->>S: check shown · same args · fingerprint · single use
    S-->>A: executed + business event
    A->>C: Return requested (no claim that money has arrived)
```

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

## 🚀 Quick start

### Requirements

- Windows, Python 3.12 and [uv](https://docs.astral.sh/uv/) (other platforms have not been validated equally)
- An Anthropic Messages-compatible model endpoint and your own API key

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

Edit `.env`:

```dotenv
ANTHROPIC_API_KEY=your-own-key
ANTHROPIC_BASE_URL=your-compatible-endpoint
LLM_MODEL=your-provider-model-id
RETAIL_INPUT_CNY_PER_MTOK=current-input-price
RETAIL_OUTPUT_CNY_PER_MTOK=current-output-price
RETAIL_BUDGET_CNY=1
```

Prices are CNY per million tokens and must match your provider; startup rejects missing or invalid rates. The built-in ledger reserves an upper bound per request and stops at the budget — it is not a provider invoice.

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

## 🖥️ Web console

[Open the interactive workspace](https://soccergreat627-sys.github.io/cartpact/console/). The interface is in Chinese. Live sessions and recorded retail messages use English.

- **Order workflow** compares four pairs of recorded V9.4 and V10.2 runs. Select a turn or version to inspect each order and its final score.
- **Confirm or withdraw** lets you choose between two recorded outcomes. Compare order IDs, authorization and sandbox refunds after a cancellation is approved or withdrawn.
- **Replay** includes one V10 session and five upstream recordings. Select a turn to inspect transaction changes, snapshots, model calls and tool events.
- **Live sandbox** runs locally with a separate SQLite database per session. Edit a suggested English request and send it. Recordings default to `data/web-sessions/<id>/events.jsonl`. Keep personal sessions private.

See [local configuration](README.md#local-console) for the optional GLM adapter and profile selection. Live sessions have a default CNY 0.5 budget. GLM sessions also share a usage cap.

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

## 🧪 Reproducing the evaluation

[Archived V9.1–V9.3 regression reports](reports/archive/README.md)

The table above records round four with FlashX. The [follow-up evaluation](reports/semantic-rebuild.md) compared both builds on the same 20 tasks with GLM-4.7 as the agent and FlashX as the user and judge. Task passes rose from **2/20** to **3/20**, and matched actions from **22/51** to **29/51**. The task-level difference was not statistically significant. Read the controller from `response_guard.tx_audit.path`. The deprecated `v7` alias remains available.

For Chat Completions, set `CARTPACT_PROVIDER=openai`, `OPENAI_BASE_URL`, `OPENAI_API_KEY` and an exact deployment ID in `LLM_MODEL` as shown in [.env.example](.env.example). Use a trusted API root without `/chat/completions`. Set `CARTPACT_JSON_MODE=off` if the endpoint lacks JSON mode. Run `python -m evaluation.harness.run --profile plan-multi --suite <suite> --run-id <new-id>` with a distinct run ID per model and controller. Configure actual rates in `HARNESS_PRICING_TABLE`.

```powershell
# Offline tests: no datasets, no real models, no network
uv run --locked python -m pytest tests -q
```

The harness in `evaluation/harness/` builds the system under test from the production runtime and reuses the official τ² user simulator and DB/NL scoring. Each session runs in its own subprocess with its own database, checkpoint and ledger; re-running a `run-id` only fills in missing sessions.

1. Create a separate τ environment: `uv venv .venv-tau --python 3.12`, then install `tau2` from `git+https://github.com/sierra-research/tau2-bench@fc0055dc4e0a316c3f83133267fbd6faaa770992`.
2. Point `HARNESS_TAU_DATA` at a directory containing `tau2/domains/retail/{db.json,policy.md,tasks.json}`.
3. Put model credentials in `.env`.

```powershell
# 14 in-scope tasks × 3 trials, global budget CNY 5
uv run python -m evaluation.harness.run --suite tau-core --trials 3 --run-id my-run --budget-cny 5
```

Real model calls cost money — always set a budget and run a small pilot first. See the [evaluation guide (Chinese)](evaluation/README.md) for suites, paired comparison, judge calibration and the offline aggregator.

## 📂 Project layout

```text
api/          FastAPI app, CLI entry and SSE web console
agents/       Roles, hook loop, LangGraph workflow, confirmation, guard, checklist, routing, livelock & scope guards
core/         Context engine (32K/70% hysteresis), intent recognition, semantic routing, skill loader
mcp_tools/    stdio MCP server/client, retail store/domain, payload compaction, retrieval, Qwen adapters
memory/       Conversation memory, scoped tool_facts, write-invalidated ScopedReadCache
monitor/      Performance monitoring, live event spans and Prometheus metrics
evaluation/   τ² bridge, resumable harness, paired bootstrap compare, failure diagnosis, stability, SQLite ledger
skills/       Runtime business skills (policy sections + procedures)
tests/        Offline tests without private datasets or paid API calls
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
