# CartPact 历史实验与回归归档

查看当前控制器请先读[语义规划对照](../semantic.md)和[多轮交易重构复测](../semantic-rebuild.md)。[V10 全量评测](../plan-v10.md)记录了另一版本的 114 题成绩。各阶段的模型、计价方式和对话输入有所不同，请以每份报告说明的实验条件为准。

## 按问题查阅

| 阶段 | 重点 | 阅读入口 | 数据与回放 |
| --- | --- | --- | --- |
| 语义规划 | 固定脚本和自由对话的差异 | [四轮对照](../semantic.md) | [固定脚本](semantic/route4.json) · [自由对话](semantic/cpsem4.json) · [全部数据](semantic/) |
| V10 | 跨轮任务、操作对账和计价精度 | [源码导读](plan-v10-guide.md) · [需求披露分析](plan-v10-disclosure.md) | [仪表盘](plan-v10.html) · [分阶段统计](plan-v10-progress.json) · [轨迹](plan-v10-traces.json) |
| V9 | 固定客户输入和授权撤回 | [评测](plan-v9.md) · [配对实验](plan-v94-matched.md) · [撤回机制](plan-v93-guide.md) | [仪表盘](plan-v9.html) · [实验矩阵](plan-v94-matrix.html) · [逐轮回放](plan-v93-replay.html) |
| V8 | 语义规划与工具执行 | [设计](plan-v8-design.md) · [评测](plan-v8.md) | [仪表盘](plan-v8.html) · [全量结果](plan-v8-full.json) |
| V7 | 从请求到交易回执 | [设计](plan-v7-design.md) · [评测](plan-v7.md) | [仪表盘](plan-v7.html) · [全量结果](plan-v7-full.json) |
| V6 | 多任务状态管理 | [设计](plan-state-design.md) · [评测](plan-state.md) | [仪表盘](plan-state.html) |
| V4–V5 | 任务执行与复测 | [设计](plan-flow-design.md) · [评测](plan-flow.md) | [仪表盘](plan-flow.html) |
| 早期规划 | 多任务拆解 | [设计](plan-design.md) · [评测](plan-results.md) | [仪表盘](plan-report.html) |
| 交易服务 | 订单取消和多笔回执 | [设计](service-design.md) · [流程回放](service-walkthrough.html) | [服务评测](service-report.html) · [零售评测](retail-report.html) |

在仓库根目录运行 `python demo.py --task 30` 可离线阅读对照案例。HTML 文件可下载到本地打开。更多复现实验见[实验索引](../../README.lab.md)。

[需求披露数据](plan-v10-disclosure.json)中的 `reports/plan-v94-live.json` 是封存当时的哈希表键。该键原样保留，归档后的文件见 [plan-v94-live.json](plan-v94-live.json)。

## V9.1–V9.3 固定提案回归

这些历史实验使用固定提案，在线模型请求数均为 0。文件名标识实验批次，对照组名称沿用各 JSON 的 `arms` 字段。

| 批次 | 多任务控制 | 对抗性授权 |
| --- | --- | --- |
| V9.1 | [控制回归](plan-v91-regression.json) | — |
| V9.2 | [多任务回归](plan-v92-multi-regression.json) | [授权回归](plan-v92-safety-regression.json) |
| V9.3 | [多任务回归](plan-v93-multi-regression.json) | [授权回归](plan-v93-safety-regression.json) |

[返回项目首页](../../README.md)
