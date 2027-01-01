[English](README.md) | [中文](README.zh-CN.md)

# CartPact · A transactional retail agent

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white) ![Tests: 4,065 passed](https://img.shields.io/badge/Tests-4%2C065%20passed-238636) [![GitHub Actions CI](https://img.shields.io/github/actions/workflow/status/soccergreat627-sys/cartpact/replay.yml?branch=main&label=CI&logo=githubactions)](https://github.com/soccergreat627-sys/cartpact/actions/workflows/replay.yml) [![Live Demo](https://img.shields.io/badge/Live-Demo-0969DA)](https://soccergreat627-sys.github.io/cartpact/?lang=en) [![MIT License](https://img.shields.io/badge/License-MIT-555555)](LICENSE)

A customer asks to swap an item and change the shipping address. The swap locks the order, so **CartPact schedules the address change first**. It previews each change, waits for separate approval, then checks the database receipt against the operation the customer approved.

[Open the workbench](https://soccergreat627-sys.github.io/cartpact/?lang=en) · [Replay a blocked request](https://soccergreat627-sys.github.io/cartpact/?lang=en#mixed) · [Developer guide](README.en.md) · [v1.0.0 release](https://github.com/soccergreat627-sys/cartpact/releases/tag/v1.0.0)

[![A customer confirms one order and changes the payment method on another. The consent gate blocks the commit.](assets/replay-workbench-en.png)](https://soccergreat627-sys.github.io/cartpact/?lang=en#mixed)

## Explore the transaction trace

Use **← / →** to step through a conversation. Select a node to inspect its inputs, decision and output. The database tab shows field changes and operation receipts. A preview creates a pending record. The write count includes only committed changes to orders and accounts.

- [Order dependencies](https://soccergreat627-sys.github.io/cartpact/?lang=en#dependency) — See why the scheduler reverses the requested order of operations.
- [Mixed intent](https://soccergreat627-sys.github.io/cartpact/?lang=en#mixed) — An approval and a new request arrive together. The original operation stays blocked.
- [Revised address](https://soccergreat627-sys.github.io/cartpact/?lang=en#revision) — Adding a flat number invalidates the first preview and creates a new operation ID.
- [Multiple orders](https://soccergreat627-sys.github.io/cartpact/?lang=en#multi) — Follow three approvals across two orders and the account’s default address.

The [exporter](scripts/export_web_traces.py) runs four offline tests against the Semantic controller, retail tools and SQLite store using scripted model replies. The seven nodes group events by transaction stage. Operation IDs use stable aliases. Switch between English and Chinese summaries or open the original messages.

## τ² Retail · GLM-4.7 in all three roles

The agent, customer simulator and language judge all used `glm-4.7`. Each controller ran one independent dialogue per task on the same 20 development tasks, with a 24-turn limit and amounts recorded in cents.

| Metric | V10.2 (JSON fix) | Semantic v1.0.0 |
| --- | ---: | ---: |
| Tasks passed | **6/20 (30%)** | **3/20 (15%)** |
| Reference actions matched | 33/51 | 18/51 |
| Cancellations matched (subset) | 3/8 | 2/8 |
| Extra or mismatched commits | 1 | 2 |
| Final database matches | 6/20 | 3/20 |
| Tasks with a preview | 15/20 | 13/20 |
| Tasks with a handoff | 4/20 | 14/20 |

**V10.2 passed three more tasks and matched 15 more actions.** Semantic made fewer agent model calls (108 vs. 165) but handed off ten more tasks. All 54 commits had corresponding approvals. Three commits differed from the reference actions.

A task passes when the simulated customer ends the conversation normally and the reward is 1. V10.2 reached the turn limit on task 99, which counted as a failure. Only committed actions count towards action matches. The paired difference in task passes was inconclusive (exact McNemar test, p = 0.25). This sample does not establish a pass rate for all 114 tasks.

[Task-level CSV](https://github.com/soccergreat627-sys/cartpact/releases/download/v1.0.0/cartpact-glm47-retail20.csv) · [Release and audit](https://github.com/soccergreat627-sys/cartpact/releases/tag/v1.0.0) · [V10.2 fix](https://github.com/soccergreat627-sys/cartpact/commit/aa3f03aa6fdaa0deeb512aee811661e03b69a77a) · [Semantic source](https://github.com/soccergreat627-sys/cartpact/tree/v1.0.0)

## How CartPact authorizes a write

The model proposes tasks. The controller tracks each task across turns, checks order ownership and decides which changes can proceed. For example, a reply that confirms a cancellation while requesting a payment change cannot authorize the cancellation on that turn.

```mermaid
flowchart TD
    U["Customer message"] --> P{"CARTPACT_PROFILE"}
    P -->|semantic| S["Structured task proposals"]
    P -->|v10| V["Rule-based controller"]
    P -->|classic| G["Role graph or agent loop"]
    G --> T["Retail tools with preview and confirmation"]
    S --> W["Persistent worklist"]
    W --> D{"Dependencies resolved?"}
    D -->|Missing or conflicting details| Q["Ask a targeted question"]
    Q --> U
    D -->|Ready| A
    V --> A
    subgraph TX["TransactionBoundary"]
        A["Preview one operation"] --> B{"Next customer turn"}
        B -->|Explicit approval| C{"Owner, operation ID, arguments and version match?"}
        C -->|Yes| E["Commit once"]
        E --> F["Reconcile receipt by operation ID"]
    end
    B -->|Revision or new request| U
    C -->|Stale preview| U
    F -->|More tasks| U
    S -->|No progress| H["Persist handoff"]
```

In a separate [offline consent test](evaluation/harness/consent_adversarial.py), a simulated model approved every request. The initial check and the commit guard each blocked **153/153** mixed-intent variants built from 17 replies and nine edits. All **17/17** clean confirmations passed.

## Code map

| Entry point | What to look for |
| --- | --- |
| [Shared domain logic](agents/core/) | Account verification, order lookup and product selection. |
| [Semantic controller](agents/semantic_controller.py) · [Worklist](agents/semantic_queue.py) | Task updates, unresolved fields and order-lock dependencies across turns. |
| [Consent](agents/semantic_consent.py) · [Transaction boundary](agents/transaction_boundary.py) | Approval scope, stale previews, commit checks and receipt reconciliation. |
| [Legacy controllers](agents/legacy/) | The V7–V10 rule-based controllers used in earlier experiments. |
| [Evaluation harness](evaluation/harness/) · [Reports](reports/) | Replay, scoring and audits of individual operations. |

## Run offline

From the repository root, compare recorded runs of V9.4 and V10.2 using only the Python 3.12 standard library. Task 30 covers a cancellation and two returns.

```bash
python demo.py --task 30
```

To serve the bilingual workbench with the [included traces](docs/traces.json), run `python -m http.server 8080 --directory docs` and open [localhost:8080](http://localhost:8080/). Both replays work without API keys, a frontend build or a dataset download.

<a id="local-console"></a>

For live model calls, see the [setup instructions](README.en.md#quick-start) and [local console](README.en.md#local-console). The sandbox uses fictional orders. Model calls can incur charges.

## Credits and license

CartPact builds on [OrderWeave](https://github.com/zaughterCoding/OrderWeave/tree/f8437c73f624a3968f2ccb049db22f708edec397), including its service framework, retail tools and preview/commit workflow. CartPact extends it with cross-turn planning, per-operation authorization, dependency scheduling and evaluation audits.

[Provenance](PROVENANCE.md) · [MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
