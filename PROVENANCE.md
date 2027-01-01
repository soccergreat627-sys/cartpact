# CartPact 的代码来源与改动

CartPact 基于 zaughterCoding 的 [OrderWeave · f8437c73](https://github.com/zaughterCoding/OrderWeave/tree/f8437c73f624a3968f2ccb049db22f708edec397) 开发。本仓库以公开快照起步，首个提交已包含上游实现和本项目在开发阶段积累的改动。原项目的 [MIT 版权和许可](LICENSE) 随源码保留。涉及 τ² 工具语义的移植另见 [第三方声明](THIRD_PARTY_NOTICES.md)。

## 哪些能力来自哪里

| 部分 | 来源及变化 |
| --- | --- |
| 服务与编排 | 沿用上游的 FastAPI 服务、LangGraph 编排、工具循环、MCP 沙箱、SQLite 存储、记忆和监控基础。 |
| 订单写入 | 上游已有预览、确认和提交。本项目扩展了逐笔授权、改口后旧预览失效、跨轮任务状态和回执复核。见 [交易入口](agents/retail_agent.py) 和 [授权校验](agents/legacy/v10_consent.py)。 |
| 多任务处理 | 本项目增加了[增量规划](agents/core/planning/agenda.py)、[任务调度](agents/legacy/v10_controller.py)、[商品范围修正](agents/core/planning/revision.py)和[冲突约束](agents/core/planning/constraints.py)，处理跨多轮、多订单的需求。 |
| 评测 | 在原有零售评测基础上增加 GLM 适配、对照实验、[操作账本核对](evaluation/harness/v10_audit.py)、[固定输入消融](evaluation/harness/v10_ablation.py)和[逐题回放](demo.py)。 |
| 控制台 | 继续使用上游服务的事件流协议、快照和五份内置会话。重新实现了前端导航、订单处理步骤和状态表、逐轮证据面板和实时会话界面。新增四组 V9.4 / V10.2 案例、双订单授权与撤回分支、V10 取消订单实录。[在线演示](https://soccergreat627-sys.github.io/cartpact/console/)及[评测页](https://soccergreat627-sys.github.io/cartpact/history.html)均为静态页面。 |

## 新交易控制器

项目后续增加了 [semantic 控制器](agents/semantic_controller.py)、[结构化提案](agents/semantic_plan.py)、[参数编译](agents/semantic_compile.py)、[逐笔授权](agents/semantic_consent.py)和[配对评测](evaluation/harness/semantic_bench.py)。共享的事务边界、任务排序和回执对账从原有 V7 实验路径提取。下表是早期快照的对比，未计入这次重构。

## 如何核对

用上游提交和本仓库[改名前的公开快照](https://github.com/soccergreat627-sys/cartpact/tree/407ae3a28b5b88bab7cdf4b7bb57fde7e5ccd795)做逐路径比较。选择改名前的快照可以避免把名称和图标替换计入功能开发。下表只统计六个运行目录的 Python 文件，按 Git 文件内容标识比较，排除评测、测试、前端和文档。

| 目录 | 沿用原文件 | 修改已有文件 | 新增文件 |
| --- | ---: | ---: | ---: |
| agents | 7 | 11 | 84 |
| core | 5 | 2 | 3 |
| api | 1 | 1 | 1 |
| mcp_tools | 8 | 4 | 0 |
| memory | 5 | 0 | 1 |
| monitor | 3 | 0 | 0 |
| 合计 | 29 | 18 | 89 |

文件数只描述代码树的变化，无法据此计算原创比例。

## 实验记录与复现

V9.4 和 V10 各轮报告均在更名前生成。报告中的开发提交号、校验摘要、封存测试夹具和历史评测配置指向当时的运行环境。保留这些记录便于核对，旧名称也可能出现在历史回放、兼容环境变量及提交历史中。

公开版本可离线复核[每题执行轨迹](reports/archive/plan-v10-traces.json)和[汇总结果](reports/plan-v10.md)。改名时未重跑付费模型评测。当前服务提示词包含新项目名称，在线重跑的客户、模型响应和表现可能变化。
