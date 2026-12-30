<img src="assets/logo.svg" width="64" height="64" alt="CartPact">

# CartPact · 多轮电商客服 Agent

[**在线体验任务推演**](https://soccergreat627-sys.github.io/cartpact/console/)　·　[**试一次中途撤回**](https://soccergreat627-sys.github.io/cartpact/console/#consent)　·　[本地实时沙箱](#local-console)　·　[评测报告](https://soccergreat627-sys.github.io/cartpact/)　·　[架构与源码](reports/plan-v10-guide.md)　·　[English](README.en.md)

[![Offline replay](https://github.com/soccergreat627-sys/cartpact/actions/workflows/replay.yml/badge.svg)](https://github.com/soccergreat627-sys/cartpact/actions/workflows/replay.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-346a99)
[![MIT](https://img.shields.io/badge/license-MIT-13775f)](LICENSE)

顾客想取消一笔订单、退回运动鞋，还想把平板换成完全相同的规格。最后一项不符合换货规则。**这时，前两项能不能继续？顾客改口后，哪一笔需要重新确认？**

[![CartPact 多任务时间线，比较第 30 题两次运行的提交结果](assets/task-lab.png)](https://soccergreat627-sys.github.io/cartpact/console/)

### 三个可以动手验证的问题

| 想验证什么 | 在控制台试一下 |
| --- | --- |
| 一个冲突会拖住其他任务吗？ | [任务推演](https://soccergreat627-sys.github.io/cartpact/console/)默认停在第 30 题第 6 轮。点第 5、6、9、12 轮，分别查看取消、改口和两次退货提交。切到 V9.4，对照另一场运行。 |
| 确认一笔会连带取消另一笔吗？ | [授权实验](https://soccergreat627-sys.github.io/cartpact/console/#consent)中，第一笔已经取消。选择保留或取消办公椅，用两次真实沙箱运行的操作编号和退款记录核对差异。 |
| 怎样核实客服的答复？ | [对话回放](https://soccergreat627-sys.github.io/cartpact/console/#replay)中，点「下一轮」再看「写入明细」。同一笔订单从 `pending` 变为 `cancelled`。模型输入输出和守卫事件可在「模型与工具」中展开。 |

在线版读取实验记录，支持 4 组版本对照、2 条授权分支和 6 段会话回放，无需密钥。前两项使用 CartPact 本地实验。6 段会话中 1 段来自 V10，另 5 段来自上游基础服务。要输入新请求，请使用[本地实时沙箱](#local-console)。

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

填好自己的智谱密钥后，重新运行 `uv run python -m api.web_console`。点「实时沙箱」→「一次取消两笔订单」。检查英文示例并发送。看到预览后，先「填入确认」并发送，等第二笔预览出现，再「填入撤回」并发送。模型回复可能因运行而异。控制台使用中文界面，实时场景使用英文。每次会话使用独立的 SQLite 沙箱，消息会发送给模型服务，调用会产生费用。GLM 在同一会话根目录共享 500 万 token 的用量上限，界面费用按实验费率估算。

要复现多任务示例的 **V10** 路径，启动前还需在 `.env` 中加入以下开关。可在第二轮的 `response_guard.v7.path` 中核对 `v10`。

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

[![两笔订单的确认与撤回实验](assets/approval-trial.png)](https://soccergreat627-sys.github.io/cartpact/console/#consent)

## 复现与开发

前端目录 `web/` 安装依赖后，运行 `npm run test:stories` 核对四组案例的 86 轮记录以及确认与撤回的两条分支。运行 `npm run build:pages` 生成只读演示，输出位于 `web/dist-pages/`。发布到 `docs/console/` 时请保留 [许可证汇总](docs/console/licenses.txt)。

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
