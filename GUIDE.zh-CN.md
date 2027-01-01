# CartPact 服务与控制台

[在线控制台](https://soccergreat627-sys.github.io/cartpact/console/#lab) · [本地实时对话与智谱配置](README.zh-CN.md#local-console) · [中文首页](README.zh-CN.md) · [直接回放第 30 题](https://soccergreat627-sys.github.io/cartpact/history.html#case-cents-30) · [V10 开关](reports/archive/plan-v10-guide.md) · [服务来源](PROVENANCE.md)

这份指南介绍基础运行时、工具、可选记忆服务和控制台。实时 Web 可选 [semantic 交易控制器](reports/semantic.md)，指定的智谱模型默认使用 V10。如需复现下文基础角色图，设置 `CARTPACT_PROFILE=classic`。历史 V10 使用 `CARTPACT_PROFILE=v10`。快速了解多任务调度可先执行 `python demo.py`，无需启动下文的在线服务。

[![CartPact 订单处理流程](assets/task-lab.png)](https://soccergreat627-sys.github.io/cartpact/console/#lab)

## 🏗️ 架构

```mermaid
flowchart TD
    Client[HTTP API / CLI] --> Service[共享零售服务]
    Service --> Graph[LangGraph 状态图<br/>SQLite checkpoint]
    Graph --> Route[规则＋结构化意图<br/>可选语义门控]
    Route --> Host[按需角色调度]
    Host --> General[General]
    Host --> Technical[Technical]
    Host --> Billing[Billing]
    Host --> Escalation[Escalation]
    General & Technical & Billing & Escalation --> Loop[钩子式 Agent 循环<br/>Skill · 请求清单 · 追踪 span]
    Loop --> Tools[stdio MCP 工具边界]
    Tools --> Store[(SQLite 业务库<br/>身份 · 待确认详情<br/>事务 · 事件)]
    Loop --> Guard[发布前校验<br/>回复守卫]
    Guard --> Service
    Tools -. 可选 .-> RAG[ChromaDB Dense + BM25<br/>RRF · Qwen 重排]
    Service -. 可选 .-> Memory[Redis 工作记忆<br/>ChromaDB 长期记忆]
```

状态图推进流程，业务库掌握授权。

### 一次写操作如何执行

```mermaid
sequenceDiagram
    autonumber
    actor C as 用户
    participant A as Agent（主执行角色）
    participant M as MCP 工具
    participant S as SQLite 业务库
    C->>A: 我想退一件已送达的商品
    A->>C: 请提供邮箱，或姓名＋邮编以核验身份
    C->>A: 身份信息
    A->>M: 查找用户／读取名下订单
    A->>M: return_delivered_order_items(...)
    M->>S: 生成待确认详情＋数据指纹
    S-->>A: 待确认详情（未执行）
    A->>C: 订单、商品、退款金额、退款去向——是否确认？
    Note over C,A: 本轮结束，checkpoint 已持久化（重启可恢复）
    C->>A: 确认，办理吧
    A->>A: 依据真实消息判定确认
    A->>M: 相同调用
    M->>S: 校验已展示 · 参数一致 · 指纹 · 一次性
    S-->>A: 已执行＋业务事件
    A->>C: 已申请退货（不声称款项已到账）
```

<details>
<summary><b>组件与边界</b></summary>

| 组件 | 实现 | 边界 |
| --- | --- | --- |
| 意图与路由 | 规则优先级、结构化 LLM 分类与多源融合；六类零售意图映射到四个角色 | 分类结果不能绑定身份或授权事务 |
| 可选语义门控 | Qwen3 向量＋岭回归线性头，按分数、间隔、参考相似度与任务状态门控 | 分数不是正确率概率；需要外部校准工件 |
| 混合检索 | ChromaDB Dense、BM25（k1=1.2，b=0.75）、等权 RRF（k=60），独立进程本地 Qwen3-Reranker | 知识只解释政策，不确立业务状态 |
| 事务 | 准备 → 展示不变详情 → 逐轮确认判定 → 相同调用执行；指纹、去重、事件、按轮 `WriteScope`/`verified_operations` 崩溃对账与写/恢复同步 checkpoint | 撤回待确认详情不等于取消订单；未知结果仅只读核对，绝不盲目重放 |
| 活锁与作用域守卫 | `agents/retail_livelock.py`（`O(W)` 指纹窗口、四级恢复、SQLite 持久化）与 `agents/retail_state_guard.py`（五分法支付作用域与写依赖提示） | 仅作建议性治理，永不替代 `op_id` 幂等键或用户确认 |
| 只读工具缓存 | `memory/read_cache.py`（`ScopedReadCache`：只读白名单、64 槽分域分段锁 Singleflight、防 ABA 单调下界有界 LRU/元数据、写后 `write_epoch`/跨进程 `revision` 与跨单礼品卡余额联动失效） | 进程内局部缓存；Singleflight 保障限于同步线程间或单事件循环内（跨模式不共享锁）；与模型上下文裁剪解耦（默认返回完整载荷）；严禁缓存写操作或授权判定 |
| 分阶段路由与账本 | `agents/retail_routing.py`（`plan`/`intent` 固定路由与单次主模型回退）与 `evaluation/retail_ledger.py`（SQLite 预留/结算与 `pricing_digest`） | 账本为客户端保守预算护栏，不等于供应商最终发票 |
| 上下文编译 | 按角色渲染完整消息日志；状态快照在末尾；`32K / 70%` 高低水位滞回安全阀；确定性 `compact_catalog`/`compact_prepare`；`tool_facts` 留存 | 历史只供模型参考；`RETAIL_CONTEXT_MODE=window` 保留旧的两轮窗口 |
| 按需 Skill | 政策按章节拆到 `skills/retail-*`，拼回即为原文 | Skill 只提供文本；`RETAIL_SKILL_MODE=inline` 将完整政策放入 Prompt |
| 请求清单 | 模型提议条目，代码校验逐字引用与订单号；进度来自业务事件 | 只驱动提醒与路由；用户坚持转人工仍会放行 |
| 回复守卫 | 核对名下订单事实、商品、金额与事件；核验失败时追问具体信息 | 谓词有限，不是对自由文本的完整语义审计 |
| Agent 循环钩子 | `pre_model`／`pre_tool`／`post_tool`／`on_tool_error`／`stop_response`；每次模型与工具调用都记为可重放的追踪 span | 钩子只检查不变量，不能授权写入 |
| 记忆 | 可选 Redis 工作记忆与摘要、ChromaDB 情景／画像记忆 | 默认关闭；永远不作为身份或确认依据 |

</details>

## 🚀 快速开始

### 环境要求

- Windows、Python 3.12 与 [uv](https://docs.astral.sh/uv/)（其他平台未经同等验证）
- 兼容 Anthropic Messages 接口的模型服务与你自己的 API Key

下面的轻量业务模式**不需要** Redis、ChromaDB 或本地模型。

### 1. 安装

```powershell
git clone https://github.com/soccergreat627-sys/cartpact.git
cd cartpact
uv sync --locked --group dev
Copy-Item .env.example .env
```

### 2. 准备沙箱资产

仓库不分发数据集、订单或模型权重。下面的命令从固定的 τ²-bench 提交获取虚构零售种子数据、政策与许可证，并校验 SHA-256（只有加 `--download` 才联网）：

```powershell
uv run python -m evaluation.prepare_assets --download
# 离线校验已有资产：
uv run python -m evaluation.prepare_assets
```

文件保存在 `data/retail-assets/`（已被 Git 忽略）。

### 3. 配置模型与预算

编辑 `.env`：

```dotenv
ANTHROPIC_API_KEY=your-own-key
ANTHROPIC_BASE_URL=your-compatible-endpoint
LLM_MODEL=your-provider-model-id
RETAIL_INPUT_CNY_PER_MTOK=current-input-price
RETAIL_OUTPUT_CNY_PER_MTOK=current-output-price
RETAIL_BUDGET_CNY=1
```

单价单位为“元／百万 token”，须与供应商一致；缺失或无效时启动即报错。内置账本按每次请求的上限预留、达到预算即停止，它不是供应商账单。

### 4. 运行

```powershell
# HTTP API，监听 127.0.0.1:8000（/docs 为接口调试页）
uv run python -m api.main

# 或交互式 CLI
uv run python -m api.main --cli
```

```powershell
$body = @{ message = "Hi, I want to return an item"; user_id = "demo"; conv_id = "demo-1" } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8000/chat -Method Post -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
```

多轮对话保持 `user_id` 与 `conv_id` 不变。沙箱身份信息从本地种子数据中获取；修改客户端标识并不能访问他人订单。

| 接口 | 用途 |
| --- | --- |
| `GET /health` | 当前模式、工具与预算状态 |
| `POST /chat` | 多轮客服对话 |
| `GET /trace/tool/{request_id}` | 单次请求的工具与控制轨迹 |
| `GET /skills` | 已加载的 Skill |
| `GET /monitor`、`GET /metrics` | 监控与 Prometheus 指标 |
| `POST /search` | 可选知识检索（轻量模式下关闭） |

## 🖥️ Web 控制台

[订单流程](https://soccergreat627-sys.github.io/cartpact/console/#lab)按步骤展示每笔请求的状态。切换版本、案例和轮次，可对照预览、改口、提交与最终判分。

- **确认与撤回**使用两次本地沙箱运行。第一笔已提交，第二笔可选择同意或撤回。通过原始对话和操作编号验证写入范围。
- **对话回放**提供 6 段录制。点击交易核对区的写入明细、数据快照和模型与工具，查看原始记录。T0 是初始状态，T1 起对应每一轮结束时的状态。
- **实时沙箱**支持英文消息。使用单笔或双订单示例填入草稿，检查后发送。点击已完成的轮次可核对授权、操作和数据变化。每个本地会话有独立的 SQLite 数据库，默认录制到 `data/web-sessions/<id>/events.jsonl`，请勿公开个人会话。

本地沙箱不需要 Redis 或 ChromaDB。单会话预算默认为 0.5 元，GLM 另设共享用量上限。启用 GLM 与 V10 的配置见[实时沙箱指南](README.zh-CN.md#local-console)。

```powershell
# 首次需要 Node.js 18+ 构建前端
cd web; npm ci; npm run build; cd ..

# 控制台：http://127.0.0.1:8010（回放无需 API Key）
uv run python -m api.web_console
```

前端开发时按上面启动后端，再在 `web/` 下运行 `npm run dev`（Vite 端口 5173，`/api` 自动代理）。

| 接口 | 用途 |
| --- | --- |
| `POST /api/web/sessions` | 新建沙箱会话（`mode`：`single` / `multi`） |
| `POST /api/web/sessions/{id}/turns` | 发送消息，本轮事件以 SSE 流式返回 |
| `GET /api/web/sessions/{id}/db?q=` | 相关实体，或搜索整个沙箱 |
| `GET /api/web/sessions/{id}/snapshots/{turn}` | 某轮结束后的数据库快照 |
| `GET /api/web/replays` | 内置与已录制的会话 |

## ⚙️ 配置

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `RETAIL_AGENT_MODE` | `multi` | `single` 为单 Agent（成本约低 30%，成功率略低） |
| `RETAIL_WORKFLOW_MODE` | `langgraph` | `legacy` 为回退实现 |
| `RETAIL_CONTEXT_MODE` | `compiled` | `window` 保留旧的两轮窗口用于对比 |
| `RETAIL_CONTEXT_BUDGET_TOKENS` | `32000` | 超出该估计值时压缩历史并持久化 |
| `RETAIL_SKILL_MODE` | `on_demand` | `inline` 将完整政策放入 Prompt |
| `RETAIL_PUBLISH_REVISION` | `true` | 发布前校验草稿并修订一次 |
| `RETAIL_REQUEST_PLAN` | `true` | 会话请求清单（需 `compiled`） |
| `RETAIL_TASK_FACTS` | `false` | 时序事实账本；无显著收益、成本约 +30% |
| `RETAIL_ENABLE_MEMORY` | `false` | 需要 Redis、ChromaDB 与本地 MiniLM 缓存 |
| `RETAIL_ENABLE_KNOWLEDGE` | `false` | 需要自行准备知识库 |
| `RETAIL_SEMANTIC_ROUTING` | `false` | 需要外部语义工件与 Qwen 编码器 |
| `RETAIL_RETRIEVAL_MODE` | `hybrid` | 可选 `dense` 或 `bm25` |

<details>
<summary><b>可选服务与本地模型</b></summary>

```powershell
# Redis 端口 6380，ChromaDB 端口 8002
# Set REDIS_PASSWORD to a unique value in .env first
docker compose up -d redis chromadb
docker compose stop
```

Qwen 推理使用独立环境，主依赖保持锁定：

```powershell
uv venv data/embedding-env --python 3.12
uv pip sync evaluation/embedding_requirements.lock --python data/embedding-env/Scripts/python.exe --extra-index-url https://download.pytorch.org/whl/cpu
```

自行下载 [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) 与 [Qwen3-Reranker-0.6B](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B) 到 `data/models/qwen3-embedding-0.6b` 和 `data/models/qwen3-reranker-0.6b`。模块中固定了 `REVISION` 与 `MODEL_FILES`，文件不匹配会校验失败；运行时不会下载模型，也不执行模型仓库代码。

```powershell
.\data\embedding-env\Scripts\python.exe -c "from huggingface_hub import snapshot_download; snapshot_download('Qwen/Qwen3-Embedding-0.6B', revision='97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3', local_dir='data/models/qwen3-embedding-0.6b', allow_patterns=['config.json','model.safetensors','tokenizer.json','tokenizer_config.json','README.md'])"
.\data\embedding-env\Scripts\python.exe -c "from huggingface_hub import snapshot_download; snapshot_download('Qwen/Qwen3-Reranker-0.6B', revision='e61197ed45024b0ed8a2d74b80b4d909f1255473', local_dir='data/models/qwen3-reranker-0.6b', allow_patterns=['config.json','model.safetensors','tokenizer.json','tokenizer_config.json','README.md'])"
```

</details>

## 🧪 复现评测

```powershell
# 离线测试：不需要数据集、真实模型或网络
uv run --locked python -m pytest tests -q
```

`evaluation/harness/` 用生产运行时构造被测系统，复用官方 τ² 用户模拟器与 DB／NL 评分。每个会话在独立子进程中运行，拥有独立业务库、checkpoint 与账本；重复执行同一 `run-id` 只补跑缺失的会话。

1. 创建独立 τ 环境：`uv venv .venv-tau --python 3.12`，再从 `git+https://github.com/sierra-research/tau2-bench@fc0055dc4e0a316c3f83133267fbd6faaa770992` 安装 `tau2`。
2. 用 `HARNESS_TAU_DATA` 指向包含 `tau2/domains/retail/{db.json,policy.md,tasks.json}` 的目录。
3. 在 `.env` 中配置模型凭证。

```powershell
# 能力内 14 题各 3 次，全局预算 5 元
uv run python -m evaluation.harness.run --suite tau-core --trials 3 --run-id my-run --budget-cny 5
```

真实模型调用会产生费用，务必设置预算并先跑小规模试点。评测集、配对比较、Judge 校准与离线汇总见[评测方法](evaluation/README.md)。

## 📂 目录结构

```text
api/          FastAPI 应用、CLI 入口与 SSE Web 控制台
agents/       角色、钩子循环、LangGraph 流程、确认、守卫、请求清单、路由、活锁与作用域守卫
core/         上下文引擎（32K/70% 滞回）、意图识别、语义路由、Skill 加载
mcp_tools/    stdio MCP 服务端／客户端、零售业务库与领域逻辑、载荷裁剪、检索、Qwen 适配
memory/       会话记忆、作用域化 tool_facts、写后失效 ScopedReadCache
monitor/      性能监控、实时追踪 span 与 Prometheus 指标
evaluation/   τ² 桥接、断点续跑 harness、配对 bootstrap 对比、失败归因、稳定性分析与 SQLite 账本
skills/       运行时业务 Skill（政策章节＋办理流程）
tests/        不依赖私有数据集与付费 API 的离线测试
web/          React Web 控制台与内置回放
```

## ⚠️ 适用范围与限制

- **本地研究沙箱**：不做真实支付、退款、邮件、物流面单或真人坐席接入，**未部署至真实生产环境**。
- **无生产级鉴权**：API 没有生产级认证／RBAC，CORS 面向本地使用，请勿直接暴露至公网。
- **已知前缀缓存边界**：多 Agent 在长对话中切换角色（`billing` ↔ `general`/`technical`）时，因工具集差异会重写历史工具块导致云端 Prefix Cache 跌落；当前不宣称上下文优化带来端到端整体费用下降。
- **进程内缓存范围**：`ScopedReadCache` 为进程内局部缓存（结合 SQLite 跨进程 `revision` 校验），多实例水平扩展需搭配会话粘性路由或外置版本存储。
- **守卫与样本边界**：回复守卫谓词与活锁恢复语义均为有限启发式规则；小规模配对实测（如 24 题）仅作工程诊断，不能用于证明全量基准准确率不变。

## 🤝 参与贡献

提交改动前请先运行离线测试。报告问题时提供最小化、脱敏后的输入、配置与报错；不要提交凭证、客户记录、运行时数据库、模型缓存或数据集。

## 🙏 致谢

- Sierra Research 的 [τ²-bench](https://github.com/sierra-research/tau2-bench)：retail 领域、用户模拟器与评分。
- [LangGraph](https://github.com/langchain-ai/langgraph)、[Model Context Protocol](https://modelcontextprotocol.io/)、[Qwen3](https://huggingface.co/Qwen)、[ChromaDB](https://www.trychroma.com/)。

## 📄 许可证

[MIT](LICENSE)。外部资源保留各自条款，见[第三方声明](THIRD_PARTY_NOTICES.md)。
