[English](README.md) | [中文](README.zh-CN.md)

# CartPact · 多轮电商客服 Agent

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white) ![Tests: 4,065 passed](https://img.shields.io/badge/Tests-4%2C065%20passed-238636) [![GitHub Actions CI](https://img.shields.io/github/actions/workflow/status/soccergreat627-sys/cartpact/replay.yml?branch=main&label=CI&logo=githubactions)](https://github.com/soccergreat627-sys/cartpact/actions/workflows/replay.yml) [![Live Demo](https://img.shields.io/badge/Live-Demo-0969DA)](https://soccergreat627-sys.github.io/cartpact/?lang=zh) [![MIT License](https://img.shields.io/badge/License-MIT-555555)](LICENSE)

CartPact 把多轮对话中的订单请求拆成独立任务，处理改口、锁单冲突和逐笔确认。每次提交都可追溯到用户授权和数据库回执。

[v1.0.0 发布说明](https://github.com/soccergreat627-sys/cartpact/releases/tag/v1.0.0) · [在线执行图谱](https://soccergreat627-sys.github.io/cartpact/?lang=zh) · [确认与撤回](https://soccergreat627-sys.github.io/cartpact/console/#consent) · [本地实时沙箱](#local-console) · [历史评测](https://soccergreat627-sys.github.io/cartpact/history.html)

## τ² Retail 同场对照 · 三角色均用 GLM-4.7

客服、模拟用户与语言裁判均使用 `glm-4.7`。两组使用同一批 20 道多任务题，每题独立对话一次，最多 24 轮，按美分记账。

| 指标 | V10.2（JSON 修复版） | Semantic v1.0.0 |
| --- | ---: | ---: |
| 整题通过 | **6/20 (30%)** | **3/20 (15%)** |
| 匹配目标操作 | 33/51 | 18/51 |
| 其中，匹配目标取消 | 3/8 | 2/8 |
| 额外或错参提交 | 1 | 2 |
| 数据库终态一致 | 6/20 | 3/20 |
| 生成过预览 | 15/20 | 13/20 |
| 转人工 | 4/20 | 14/20 |

**这次 V10.2 多通过 3 题，多匹配 15 笔操作。** Semantic 调用客服模型 108 次，少于 V10.2 的 165 次，转人工的题目则多了 10 道。两组共 54 笔提交均有对应授权，其中 3 笔未匹配参考目标。

整题通过要求用户正常结束且奖励为 1。V10.2 第 99 题达到轮次上限，按失败计入 20 题。匹配数只统计实际提交。两组整题差异未达统计显著性（配对精确检验 p = 0.25），本次开发集结果不能外推到 114 题全量。

[逐题数据 CSV](https://github.com/soccergreat627-sys/cartpact/releases/download/v1.0.0/cartpact-glm47-retail20.csv) · [发布说明与安全审计](https://github.com/soccergreat627-sys/cartpact/releases/tag/v1.0.0) · [V10.2 修复](https://github.com/soccergreat627-sys/cartpact/commit/aa3f03aa6fdaa0deeb512aee811661e03b69a77a) · [Semantic 源码](https://github.com/soccergreat627-sys/cartpact/tree/v1.0.0)

## 核心工程亮点（Key Highlights）

- **锁单依赖**　第四轮固定脚本中，语义规划配合依赖调度，复杂依赖场景通过数从 **0/6 → 4/6**。
- **多任务执行**　τ² Retail 历史评测中，V9.4 → V10.2 按分记账，目标操作匹配数 **33/116 → 60/116**。
- **交易安全**　预览与提交隔离，逐笔授权并按操作号对账。[离线授权测试](evaluation/harness/consent_adversarial.py)拦截 **153/153** 条混合意图变体，放行 **17/17** 条明确确认。
- **工程验证**　本地回归测试通过 **4,065** 项，含历史确认档案回放和 4 项静态轨迹校验。可直接体验[执行图谱](https://soccergreat627-sys.github.io/cartpact/?lang=zh)或离线回放，无需 API Key。

[![混合意图触发授权拦截，Commit 保持锁定](assets/replay-workbench.png)](https://soccergreat627-sys.github.io/cartpact/?lang=zh#mixed)

## 多节点执行工作台

用 **← / →** 逐轮回放，点击节点查看输入、决策与输出。打开「数据库与账本」可核对字段变更和操作号。**DB Writes 只统计当轮提交的业务操作**，预览会留下待确认记录。

- [锁单依赖重排](https://soccergreat627-sys.github.io/cartpact/?lang=zh#dependency)　同一订单先改地址，再变更会锁单的商品。
- [混合意图拦截](https://soccergreat627-sys.github.io/cartpact/?lang=zh#mixed)　同轮确认又要求改另一单的支付方式，旧操作被拦截。
- [改口与旧 OP 失效](https://soccergreat627-sys.github.io/cartpact/?lang=zh#revision)　补充门牌号后，旧预览作废，新预览等待确认。
- [跨轮多任务提交](https://soccergreat627-sys.github.io/cartpact/?lang=zh#multi)　两笔订单与账户默认地址分三次授权，逐笔核对回执。

[导出脚本](scripts/export_web_traces.py)复用仓库里的四个离线回归用例，固定模型回复，实际运行 Semantic 控制器、工具和 SQLite 商店。七个节点按交易阶段归纳轨迹，操作号使用稳定别名。工作台默认显示英文。点击 **EN | 中文** 可切换语言，浏览器会记住选择。中英文气泡均为摘要，可逐轮查看原文。这些用例与上表的在线评测分开统计。

仓库已包含 [traces.json](docs/traces.json)。在根目录运行 `python -m http.server 8080 --directory docs`，打开 [localhost:8080](http://localhost:8080/) 即可使用，无需前端构建。安装仓库 Python 3.12 开发依赖后，可用 `python scripts/export_web_traces.py` 重新导出。

[历史案例 30](https://soccergreat627-sys.github.io/cartpact/console/#lab) · [确认与撤回](https://soccergreat627-sys.github.io/cartpact/console/#consent) · [旧版会话回放](https://soccergreat627-sys.github.io/cartpact/console/#replay) · [本地实时沙箱](#local-console)

## 命令行对照回放

用 Python 3.12 标准库即可回放，无需 API Key、Docker 或下载数据集。

```bash
git clone https://github.com/soccergreat627-sys/cartpact.git
cd cartpact
python demo.py --task 30
```

- 左侧 V9.4 连续三轮追问相同冲突，最后转交，零提交。
- 右侧 V10.2 为三项诉求分别建任务。第 5 轮先取消订单。顾客选择把无法原样换新的平板改为退货，系统随后分别确认退款方式，在第 9、12 轮申请两笔退货。
- `Preview` 只表示展示，`COMMIT` 表示沙箱已写入。回放使用两次独立生成的对话，只读已记录的结果，不调用模型。

把题号换成 0–113 的任意整数。加 `--pair native` 可查看原生浮点计价下的对照。也可在浏览器直接打开 [reports/archive/plan-v10.html](reports/archive/plan-v10.html) 的本地副本。

## 实时请求怎样变成交易

实时沙箱支持语义规划、V10 对照和基础服务。FlashX 默认使用 V10，这一选择沿用[历史 FlashX 实验](reports/semantic.md)的结果。工作台展示沙箱轨迹，CLI 回放历史评测会话。

```mermaid
flowchart TD
    U["用户输入"] --> P{"CARTPACT_PROFILE"}
    P -->|semantic| S["semantic_controller.py · 解析用户诉求"]
    P -->|v10| V["legacy/ · 规则基线"]
    P -->|classic| G["基础角色图与工具循环"]
    K["agents/core/ · 身份、订单、商品和候选查询"] --> S
    K --> V
    S --> W["跨轮 Worklist · 保留未完成任务"]
    W --> D["按锁单依赖调度 · 先地址与支付，后商品"]
    D -->|独立且明确| A
    D -->|缺字段或相互冲突| Q["追问缺失字段"]
    Q --> U
    V --> A
    subgraph TX["transaction_boundary.py · 交易边界"]
        A["Preview · 展示一笔操作"] --> B{"下一轮单独授权"}
        B -->|已授权| C{"核对用户、操作号、参数和版本"}
        C -->|一致| E["Commit · 提交一次"]
        E --> F["按操作号核对账本回执"]
    end
    B -->|改口或新增| U
    C -->|预览失效| U
    F -->|还有待办| U
    S -->|持续无进展| H["持久化转人工"]
    G --> T["基础零售工具 · 预览与确认"]
```

例如，用户要取消一笔已明确的订单，还要退一件没说清型号的商品。两项互不影响时，系统先展示取消预览，同时追问退货商品。用户若在确认时又修改参数，旧预览不能直接提交。

| 从哪里读代码 | 负责什么 |
| --- | --- |
| [agents/core/](agents/core/) | 新旧轨道共用的身份核验、订单读取、商品检索和候选规划。 |
| [semantic_controller.py](agents/semantic_controller.py) · [semantic_plan.py](agents/semantic_plan.py) | 管理跨轮任务。新信息、有效查询和任务推进计入进展，重复同一条信息不会一直重置停滞计数。 |
| [semantic_consent.py](agents/semantic_consent.py) · [transaction_boundary.py](agents/transaction_boundary.py) | 简短指令走快速通道。自然语言授权还要经过混合意图拦截、语义复核和预览字段比对。 |
| [agents/legacy/](agents/legacy/) | 保留 V7–V10 的旧控制器和兼容导入。语义内核可独立加载。 |
| [reports/](reports/) · [历史档案](reports/archive/README.md) | 顶层保留语义对照、重构复测和 V10 结论。过程报告、原始指标与历史页面按索引查阅。 |

| 核心机制 | 工程实现 |
| --- | --- |
| **两阶段写入隔离（Preview/Commit）** | 沿用上游预览与提交机制。[提交边界](agents/transaction_boundary.py)把单次授权绑定到一笔已展示的操作，按操作号核对回执。 |
| **双盲指代消解（Blind Disambiguation）** | [语义路径](agents/semantic_plan.py)缺少明确选单依据时，让同一模型再次解析，第二次看不到第一次选出的订单。结果不一致就询问订单号。 |
| **提交边界乐观版本校验与持久化转人工守卫** | [业务库](mcp_tools/retail_store.py)提交前复核预览时的数据版本和参数。语义路径读取已持久化的交接事件，重启后也不会重新办理已转交的会话。 |
| **分位记账与浮点精度隔离（Cents vs Float Reconciliation）** | 业务金额按分记账，评测单独保留 τ² 原生浮点口径。[精度复核](evaluation/harness/v10_currency.py)区分金额表示差异与交易参数错误。 |

实时交易在同一会话里串行执行，入口可接 LangGraph。基础服务仍提供角色图、MCP 和工具循环。下面的历史指标只衡量对应控制器，不用于推断多智能体并行的收益。

## 双轨评测与工程边界

<details>
<summary>历史对照 · FlashX 客服，模拟用户与裁判配置有变化</summary>

**v1.0.0 通过 3/20 题（15%），匹配 3/8 笔目标取消（37.5%）。** 15 笔实际提交都符合参考操作，仍有 36 笔目标操作未完成。FlashX 实时沙箱继续默认使用 V10。

| 指标 | V10.2 | cpsem8 | cpsem12 | v1.0.0 |
| --- | ---: | ---: | ---: | ---: |
| 整题通过 | 2/20 | 2/20 | 2/20 | **3/20** |
| 匹配目标取消 | 6/8 | 7/8 | 1/8 | **3/8** |
| 匹配目标操作（含取消） | 34/51 | 26/51 | 20/51 | **15/51** |
| 额外或错参提交 | 3 | 4 | 3 | 0 |
| 数据库终态一致 | 6/20 | 3/20 | 4/20 | 3/20 |
| 生成过预览 | 18/20 | 17/20 | 15/20 | 14/20 |
| 发生转人工 | 5/20 | 7/20 | 13/20 | 14/20 |
| 同参数重复预览次数 | 0 | 22 | 4 | 8 |
| 客服模型调用次数 | 134 | 197 | 119 | 143 |

四列使用同一组 20 道开发期多任务题，每题一次，最多 24 轮，按美分记账。客服均为 `glm-4-flashx-250414`。前三列的模拟用户和语言裁判也用 FlashX，**v1.0.0 将这两个角色换成了 GLM-4.7**。后面三列均使用 Semantic 控制器。

**取消匹配增加，整体任务覆盖下降。** 与 cpsem12 相比，取消匹配从 1 笔增至 3 笔，其他操作匹配从 19 笔降至 12 笔。代码和对话环境同时变化，无法单独估计修复的效果。[逐题结果与授权审计](reports/semantic-rebuild.md#release-v1) · [三角色 FlashX 历史对照](reports/semantic-rebuild.md#flashx-release)

</details>

### 其他实验

- **GLM-4.7 客服**　在[此前的两轮重构实验](reports/semantic-rebuild.md)中，模拟用户和裁判仍用 FlashX。改造前至第二轮，目标操作匹配从 **22/51 增至 29/51**，整题通过从 **2/20 增至 3/20**。整题差异未达到统计显著性。
- **固定脚本**　[第四轮对照](reports/semantic.md)中，V10 与当时的语义架构均通过 10/24 场。语义架构在复杂锁单依赖场景中通过 **4/6** 场，V10 为 0/6。固定脚本直接提供客户台词，单独检验任务调度。

<details>
<summary>查看第四轮 FlashX 历史数据</summary>

| 指标 | V10 对照组 | 第四轮 Semantic |
| --- | ---: | ---: |
| 固定脚本通过 | 10/24 | 10/24 |
| 其中复杂锁单依赖通过 | 0/6 | 4/6 |
| 固定脚本匹配目标操作 | 19/45 | 21/45 |
| 固定脚本追问次数 | 26 | 22 |
| 自由对话整题通过 | 2/20 | 0/20 |
| 自由对话匹配目标操作 | 34/51 | 2/51 |

</details>

### 历史全量基线

τ² Retail 共 114 题，其中 44 题至少有两笔参考操作。客户、客服和适用的语言裁判均用 `glm-4-flashx-250414`，按分记账，每题最多 24 轮。

| 指标 | V9.4 | V10.2 |
| --- | ---: | ---: |
| 多任务整题通过 | 3/44 | **7/44** |
| 匹配的参考操作 | 33/116 | **60/116** |
| 额外或参数不匹配的提交 | 16 | **10** |
| 多任务客服模型调用 | 352 | **265** |
| 全量整题通过 | 27/114 | **28/114** |

多任务多通过 4 题，其他题净回退 3 题。按 τ² 原生浮点计算时，V9.4、V10.1 和 V10.2 分别通过 **28、37、35** 题，多任务分别通过 **4、11、10** 题。两种金额格式分组比较，不把最高单次成绩用作当前版成绩。

每批每题只跑一次，题目参与过开发。原始判分保留了参考操作异常的题，按异常全判失败时，V10.2 原生浮点为 31/114。另设 24 场封存脚本，真实服务模型从 6 场通过提升到 9 场，其中 6 场复杂依赖仍未通过。见 [结果与局限](reports/plan-v10.md)、[固定输入消融](reports/archive/plan-v10-ablation.json) 和 [逐题需求披露分析](reports/archive/plan-v10-disclosure.md)。

<a id="local-console"></a>

## 启动本地控制台

在项目根目录使用 Python 3.12、uv 和 Node.js 20 或 22。仅查看内置回放可以跳过模型配置。Windows 若需从源码构建 `chroma-hnswlib`，请先安装带 C++ 工作负载的 Visual Studio Build Tools。

```bash
uv sync --frozen
cd web
npm ci
npm run build
cd ..
uv run python -m api.web_console
```

浏览器打开 [127.0.0.1:8010](http://127.0.0.1:8010/)。如需实时对话，先停止服务，执行 `uv run python -m evaluation.prepare_assets --download` 准备 τ² 沙箱。将以下字段写入根目录的本地 `.env`，保留密钥在自己机器上。也可使用[基础服务指南](GUIDE.zh-CN.md)中的 Anthropic 兼容配置。

```dotenv
LLM_MODEL=glm-4-flashx-250414
ZHIPU_API_KEY=
RETAIL_SEED_PATH=./data/retail-assets/db.json
RETAIL_POLICY_PATH=./data/retail-assets/policy.md
```

填好自己的智谱密钥后，重新运行 `uv run python -m api.web_console`。点「实时沙箱」→「一次取消两笔订单」。检查英文示例并发送。看到预览后，先「填入确认」并发送，等第二笔预览出现，再「填入撤回」并发送。模型回复可能因运行而异。控制台使用中文界面，实时场景使用英文。每次会话使用独立的 SQLite 沙箱，消息会发送给模型服务，调用会产生费用。GLM 在同一会话根目录共享 500 万 token 的用量上限，界面费用按实验费率估算。

试用新架构时，在首次发送前选择「语义规划（实验）」。已有会话请先处理待确认项，再点「新建会话」切换。要指定站点默认值，在本地 `.env` 中只需写一行 `CARTPACT_PROFILE=semantic`，也可用下表中的其他配置。

| `CARTPACT_PROFILE` | 用途 |
| --- | --- |
| `semantic` | 模型解析意图，程序生成预览和核对提交，无需开启旧实验开关。 |
| `v10` | `glm-4-flashx-250414` 的 Web 默认值。复跑 V10 的英文规则控制器。 |
| `classic` | 使用基础角色图或单 Agent 工具循环。 |

显式配置优先。未指定配置时，已有的旧实验开关仍然生效。可在每轮日志的 `response_guard.tx_audit.path` 检查交易控制器。旧日志字段 `response_guard.v7` 作为兼容别名保留。

**切换模型**　按 [.env.example](.env.example) 设置 `CARTPACT_PROVIDER=openai`、`OPENAI_BASE_URL`、`OPENAI_API_KEY` 和服务端返回的确切 `LLM_MODEL`。使用兼容 Chat Completions 的可信服务地址，地址末尾省略 `/chat/completions`。不支持 JSON 模式时设 `CARTPACT_JSON_MODE=off`。同一服务端可以为自由对话的三个角色指定不同部署。

### 为 τ² 自由对话选择模型

按[评测指南](evaluation/README.md)准备独立的 τ² Python 环境和数据。用进程环境变量指定 `HARNESS_TAU_PYTHON`、`HARNESS_TAU_DATA`。以下三个变量可写入本地 `.env`，也可在运行前临时设置，非空的进程变量优先。

| 角色 | 变量 | 留空时使用 |
| --- | --- | --- |
| 客服 | `HARNESS_AGENT_MODEL` | `LLM_MODEL` |
| 模拟用户 | `HARNESS_USER_MODEL` | 当前客服模型 |
| 语言裁判 | `HARNESS_JUDGE_MODEL` | 当前客服模型，仅有语言断言的题目会调用 |

多模型共用同一服务端和凭据。用 `HARNESS_PRICING_TABLE` 为所有部署设置实际人民币单价。例如每个模型条目按 `{"部署ID":{"input_cny_per_mtok":1,"output_cny_per_mtok":2}}` 的格式填写，示例数字仅说明每百万 token 的计价单位。不同角色或轨道组合使用新的 `--run-id`。

```bash
# 配置好本地数据、凭据和价格后，仅生成 plan.json，不调用模型
uv run python -m evaluation.harness.run --suite tau-base --profile plan-multi --only 28 --trials 1 --concurrency 1 --budget-cny 1 --run-id role-smoke-01 --plan-only
```

检查输出的三种模型和控制器。去掉 `--plan-only` 会启动付费运行。题 28 包含语言断言。每个会话另有 0.5 元预算限制，报告按角色记录模型，账本记录实际调用。固定脚本 `semantic_bench` 直接读取客户台词并按程序判分，无模拟用户或裁判调用。其在线客服按 `--service-model`、`HARNESS_AGENT_MODEL`、历史 FlashX 默认值依次选择，仍受已审核模型白名单限制。

[![确认与撤回的订单状态对照](assets/approval-trial.png)](https://soccergreat627-sys.github.io/cartpact/console/#consent)

## 复现与开发

[历史实验和回归归档](reports/archive/README.md)

历史控制台源码位于 `web/`。安装该目录依赖后可用 `npm run test:stories` 核对四组案例的 86 轮记录和两条授权分支。新版工作台独立运行，只读取 `docs/traces.json`。请保留历史控制台的[许可证汇总](docs/console/licenses.txt)和兼容入口。

```bash
# 标准库即可运行
python -m unittest discover -s tests -p test_demo.py
python -m evaluation.harness.v10_report

# 安装项目依赖后，在虚构订单上跑真实服务逻辑，使用固定模型回复
uv sync --frozen
uv run python -I -B evaluation/harness/v10_regress.py multi --root . --out replay-v10-multi.json
uv run python -m pytest -q tests/test_semantic_controller.py tests/test_semantic_consent.py tests/test_runtime_profile.py
uv run python -I -B evaluation/harness/semantic_bench.py offline --root . --panel full --out semantic-offline.json
```

回归输出文件必须使用新名字。完整在线复评需要单独准备运行资产和模型凭据，会产生费用。详见 [运行条件与开关](reports/archive/plan-v10-guide.md)、[服务与 Web 控制台](GUIDE.zh-CN.md)、[历史实验索引](README.lab.md) 和 [英文服务指南](README.en.md)。

## 项目来源与许可

CartPact 基于 [OrderWeave](https://github.com/zaughterCoding/OrderWeave/tree/f8437c73f624a3968f2ccb049db22f708edec397) 开发，沿用服务框架、工具与两阶段确认机制。此项目的扩展集中在跨轮任务管理、逐笔授权、执行调度和评测复核。详见 [来源与改动说明](PROVENANCE.md)、[MIT 许可](LICENSE) 和 [第三方声明](THIRD_PARTY_NOTICES.md)。
