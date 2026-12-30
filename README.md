<img src="assets/logo.svg" width="64" height="64" alt="CartPact">

# CartPact · 多轮电商客服 Agent

[**▶ 在线体验控制台**](https://soccergreat627-sys.github.io/cartpact/console/)　·　[**本地实时对话**](#local-console)　·　[**在线评测报告**](https://soccergreat627-sys.github.io/cartpact/)　·　[**直接看第 30 题**](https://soccergreat627-sys.github.io/cartpact/#case-cents-30)　·　[架构与源码](reports/plan-v10-guide.md)　·　[实验结果](reports/plan-v10.md)　·　[English](README.en.md)

[![Offline replay](https://github.com/soccergreat627-sys/cartpact/actions/workflows/replay.yml/badge.svg)](https://github.com/soccergreat627-sys/cartpact/actions/workflows/replay.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-346a99)
[![MIT](https://img.shields.io/badge/license-MIT-13775f)](LICENSE)

[![进入 CartPact 控制台，查看顾客对话、订单快照和执行链路](assets/console-v10.png)](https://soccergreat627-sys.github.io/cartpact/console/)

**试一次取消订单**　打开[在线控制台](https://soccergreat627-sys.github.io/cartpact/console/)，左边是顾客与 Agent 的对话，中间是数据库，右边是执行链路。先看第一轮的订单 `#W8770097`，再点「下一轮」。对比 T1 和 T2，订单状态从 `pending` 变为 `cancelled`。展开右侧节点可以检查每轮模型收到了什么。

在线版提供 6 段沙箱录制，支持暂停、逐轮查看和切换快照。首段是 CartPact V10 的真实模型运行，其余 5 段是基础服务的示例。回放不调用模型。想输入自己的消息，请启动[本地实时对话](#local-console)。

## 多项请求怎样分别处理

一次对话里，顾客想取消一笔订单、退一双鞋，还想把平板换成完全相同的版本。商城只允许换不同规格。**当第三件事卡住时，前两件事还能办完吗？**

CartPact 让模型理解顾客的多项诉求，由程序校验对应的订单、商品、库存和支付方式。每笔交易单独展示预览，顾客确认后才能提交，提交结果可以按操作 ID 回查。

[![第 30 题的两次实际运行。左侧反复澄清后转交，右侧分别在第 5、9、12 轮提交](assets/task-30.png)](https://soccergreat627-sys.github.io/cartpact/#case-cents-30)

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

把题号换成 0–113 的任意整数。加 `--pair native` 可查看原生浮点计价下的对照。也可在浏览器直接打开 [reports/plan-v10.html](reports/plan-v10.html) 的本地副本。

## 哪里发生了变化

| 设计问题 | 实现与代码 |
| --- | --- |
| 用户隔几轮才说完，还会中途改口 | [增量规划](agents/v10_plan.py) 保存原话出处、未完成主题和追问焦点。[范围修正](agents/v10_revision.py) 区分补充一件商品的规格和撤回其他商品。 |
| 一句话涉及多个订单，退款方式容易串单 | [分句绑定](agents/v10_intake.py) 和 [竞争意图校验](agents/v10_constraints.py) 按订单、商品和动作归属约束模型候选。 |
| 改商品后会锁单，地址修改可能被堵住 | [交易调度](agents/v10_controller.py) 在可能锁单前处理同单地址修正。互斥动作交还用户选择，独立任务可先推进。 |
| 用户确认时复述了地址，或顺便换了地址 | [授权检查](agents/v10_consent.py) 核对当前账户、待办、订单和完整地址，旧批准不能代替新交易的确认。 |
| 模型回复成功，数据库里到底改了什么 | [审计器](evaluation/harness/v10_audit.py) 核对提案、审批、事件、操作账本和提交参数。[终态复核](evaluation/harness/retail_outcomes.py) 独立重建参考数据库。 |

系统使用 Python、FastAPI、LangGraph、MCP 和 SQLite。实验控制器在同一会话里维护多个待办，逐笔调度交易。V10 路径需要[显式开启](reports/plan-v10-guide.md)，Web 控制台默认使用基础服务配置。

## 评测结果

下面列出更名前记录的两次完整运行。τ² Retail 共 114 题，其中 44 题至少有两笔参考操作。客户、客服和适用的语言裁判均用 `glm-4-flashx-250414`，按分记账，每题最多 24 轮。

| 指标 | V9.4 | V10.2 |
| --- | ---: | ---: |
| 多任务整题通过 | 3/44 | **7/44** |
| 匹配的参考操作 | 33/116 | **60/116** |
| 额外或参数不匹配的提交 | 16 | **10** |
| 多任务客服模型调用 | 352 | **265** |
| 全量整题通过 | 27/114 | **28/114** |

多任务多通过 4 题，其他题净回退 3 题。按 τ² 原生浮点计算时，V9.4、V10.1 和 V10.2 分别通过 **28、37、35** 题，多任务分别通过 **4、11、10** 题。两种金额格式分组比较，不把最高单次成绩用作当前版成绩。

每批每题只跑一次，题目参与过开发。原始判分保留了参考操作异常的题，按异常全判失败时，V10.2 原生浮点为 31/114。另设 24 场封存脚本，真实服务模型从 6 场通过提升到 9 场，其中 6 场复杂依赖仍未通过。见 [结果与局限](reports/plan-v10.md)、[固定输入消融](reports/plan-v10-ablation.json) 和 [逐题需求披露分析](reports/plan-v10-disclosure.md)。

<a id="local-console"></a>

## 启动本地控制台

在项目根目录使用 Python 3.12、uv 和 Node.js 20 或 22。仅查看内置回放可以跳过模型配置。

```bash
uv sync --frozen
cd web
npm ci
npm run build
cd ..
uv run python -m api.web_console
```

浏览器打开 [127.0.0.1:8010](http://127.0.0.1:8010/)。如需实时对话，先停止服务，执行 `uv run python -m evaluation.prepare_assets --download` 准备 τ² 沙箱。将以下字段写入根目录的本地 `.env`，保留密钥在自己机器上。也可使用[基础服务指南](README.zh-CN.md)中的 Anthropic 兼容配置。

```dotenv
LLM_MODEL=glm-4-flashx-250414
ZHIPU_API_KEY=
RETAIL_SEED_PATH=./data/retail-assets/db.json
RETAIL_POLICY_PATH=./data/retail-assets/policy.md
```

填好自己的智谱密钥后，重新运行 `uv run python -m api.web_console`。点「实时对话」→「取消待发货订单」，点击第一条英文示例发送。看到预览后可以确认，也可以改口。界面提供中英文切换，实时场景使用英文。每次会话使用独立的 SQLite 沙箱，消息会发送给模型服务，调用会产生费用。GLM 在同一会话根目录共享 500 万 token 的用量上限，界面费用按实验费率估算。

要复现首段的 **V10** 路径，启动前还需在 `.env` 中加入以下开关。可在第二轮的 `response_guard.v7.path` 中核对 `v10`。

```dotenv
CARTPACT_GUIDED_TOOLS=1
CARTPACT_SERVICE_V2=1
CARTPACT_TASKS_V3=1
CARTPACT_FLOW_V4=1
CARTPACT_COMPOSE_V5=1
CARTPACT_STATE_V6=1
CARTPACT_SEQUENCE_V62=1
CARTPACT_V7=1
CARTPACT_V8=1
CARTPACT_V9=1
CARTPACT_V10=1
```

## 复现与开发

```bash
# 标准库即可运行
python -m unittest discover -s tests -p test_demo.py
python -m evaluation.harness.v10_report

# 安装项目依赖后，在虚构订单上跑真实服务逻辑，使用固定模型回复
uv sync --frozen
uv run python -I -B evaluation/harness/v10_regress.py multi --root . --out replay-v10-multi.json
uv run python -m pytest -q tests/test_v10_flows.py tests/test_v10_catalog.py
```

回归输出文件必须使用新名字。完整在线复评需要单独准备运行资产和模型凭据，会产生费用。详见 [运行条件与开关](reports/plan-v10-guide.md)、[服务与 Web 控制台](README.zh-CN.md)、[历史实验索引](README.lab.md) 和 [英文服务指南](README.en.md)。

## 项目来源与许可

CartPact 基于 [OrderWeave](https://github.com/zaughterCoding/OrderWeave/tree/f8437c73f624a3968f2ccb049db22f708edec397) 开发，沿用服务框架、工具与两阶段确认机制。此项目的扩展集中在跨轮任务管理、逐笔授权、执行调度和评测复核。详见 [来源与改动说明](PROVENANCE.md)、[MIT 许可](LICENSE) 和 [第三方声明](THIRD_PARTY_NOTICES.md)。
