# OrderWeave Lab · 多轮电商客服 Agent

[**在线交互报告**](https://soccergreat627-sys.github.io/orderweave-lab/)　·　[第 30 题源码走读](reports/plan-v10-guide.md)　·　[完整实验结果](reports/plan-v10.md)　·　[离线回放](demo.py)

[![Offline replay](https://github.com/soccergreat627-sys/orderweave-lab/actions/workflows/replay.yml/badge.svg)](https://github.com/soccergreat627-sys/orderweave-lab/actions/workflows/replay.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-346a99)
[![MIT](https://img.shields.io/badge/license-MIT-13775f)](LICENSE)

一次对话里，顾客想取消一笔订单、退一双鞋，还想把平板换成完全相同的版本。商城只允许换不同规格。**当第三件事卡住时，前两件事还能办完吗？**

项目基于 [OrderWeave](https://github.com/zaughterCoding/OrderWeave/tree/f8437c73f624a3968f2ccb049db22f708edec397)，重构了跨轮任务规划、参数收集和交易调度。模型提出用户意图，程序将它绑定到订单和商品，检查业务限制，逐笔展示预览，再根据用户授权提交。每笔提交都能追溯到本地 SQLite 账本。

[![第 30 题的两次实际运行。左侧反复澄清后转交，右侧分别在第 5、9、12 轮提交](assets/task-30.png)](https://soccergreat627-sys.github.io/orderweave-lab/#case-cents-30)

## 先跑一个例子

用 Python 3.12 标准库即可回放，无需 API Key、Docker 或下载数据集。

```bash
git clone https://github.com/soccergreat627-sys/orderweave-lab.git
cd orderweave-lab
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

上游提供 LangGraph 编排、MCP 工具、FastAPI 服务、订单预览和两阶段确认。这个实验分支聚焦**单个会话中多笔交易的串行调度**。实验控制器需要显式开启，启动原 Web 控制台默认仍走上游服务配置。

## 评测结果

在本地 τ² Retail 的 114 道题中，44 道至少有两笔参考操作。客户、客服和适用的语言裁判均使用 `glm-4-flashx-250414`。下表取同样按分记账、每题最多 24 轮的两次完整运行。

| 指标 | V9.4 | V10.2 |
| --- | ---: | ---: |
| 多任务整题通过 | 3/44 | **7/44** |
| 匹配的参考操作 | 33/116 | **60/116** |
| 额外或参数不匹配的提交 | 16 | **10** |
| 多任务客服模型调用 | 352 | **265** |
| 全量整题通过 | 27/114 | **28/114** |

多任务多通过 4 题，其他题净回退 3 题。按 τ² 原生浮点计算时，V9.4、V10.1 和 V10.2 分别通过 **28、37、35** 题，多任务分别通过 **4、11、10** 题。两种金额格式分组比较，不把最高单次成绩用作当前版成绩。

每批每题只跑一次，题目参与过开发。原始判分保留了参考操作异常的题，按异常全判失败时，V10.2 原生浮点为 31/114。另设 24 场封存脚本，真实服务模型从 6 场通过提升到 9 场，其中 6 场复杂依赖仍未通过。见 [结果与局限](reports/plan-v10.md)、[固定输入消融](reports/plan-v10-ablation.json) 和 [逐题需求披露分析](reports/plan-v10-disclosure.md)。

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

回归输出文件必须使用新名字。完整在线复评需要单独准备运行资产和模型凭据，会产生费用。详见 [运行条件与开关](reports/plan-v10-guide.md)、[服务与 Web 控制台](README.zh-CN.md)、[历史实验索引](README.lab.md) 和 [上游英文使用指南](README.en.md)。

## 来源与许可

本仓库是基于 OrderWeave 的独立开发快照。公开代码使用 [MIT 许可](LICENSE)，保留上游版权与 [第三方声明](THIRD_PARTY_NOTICES.md)。历史报告中的提交号来自原实验工作区。仅使用模拟零售环境，未接入真实支付、物流或邮件服务。
