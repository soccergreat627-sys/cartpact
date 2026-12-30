# 第三方资源

CartPact 代码使用[MIT许可证](LICENSE)。依赖库、独立下载的模型和数据保留各自的许可证，根许可证不替代它们。

| 资源 | 用途 | 获取与许可证 |
| --- | --- | --- |
| τ²-bench retail | 可选的外部虚构订单种子、政策及基准环境 | [固定上游提交](https://github.com/sierra-research/tau2-bench/tree/fc0055dc4e0a316c3f83133267fbd6faaa770992)，MIT；准备工具会同时下载上游LICENSE |
| τ²-bench retail工具语义 | `mcp_tools/retail_domain.py`移植官方retail写工具的业务规则，使数据库状态与官方评分一致 | 同上固定提交`src/tau2/domains/retail/tools.py`，MIT，Copyright (c) 2025 Sierra Research |
| Qwen3-Embedding-0.6B | 可选本地向量编码 | [官方模型卡](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B)，Apache-2.0 |
| Qwen3-Reranker-0.6B | 可选本地相关性重排 | [官方模型卡](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B)，Apache-2.0 |
| Python依赖 | API、工作图、MCP、存储及监控 | 依赖与版本见pyproject.toml和uv.lock，许可见各依赖发行包 |
| OrderWeave | 基础代码、控制台、演示与测试 | [zaughterCoding/OrderWeave · f8437c73](https://github.com/zaughterCoding/OrderWeave/tree/f8437c73f624a3968f2ccb049db22f708edec397)，[原 MIT 许可](LICENSE)，Copyright (c) 2026 zaughterCoding |
| Web 依赖 | React、Vite、字体及其他组件 | [依赖清单](web/package.json) 和 [版本锁定](web/package-lock.json)，各包按其自身许可分发 |

移植的 τ² Retail 工具逻辑保留 [Sierra Research MIT 许可全文](LICENSES/Sierra-Research-MIT.txt)。

## 数据范围

仓库包含上游的五份虚构商城控制台演示记录（`web/replays/`）、合成回归用例（`evaluation/fixtures/`）和基于本地运行生成的统计与脱敏轨迹（`reports/`）。未附带完整 τ² 题库、原始模型对话、评测运行数据库、模型权重或本机凭据。外部运行资产按各自许可获取。本项目仅用于模拟电商环境，不连接真实支付与履约系统。
