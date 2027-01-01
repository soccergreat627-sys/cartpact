# 从两笔退货读懂多任务执行

[交互复盘](plan-state.html) · [评测结论](plan-state.md) · [实验分支首页](../../README.lab.md)

本轮在上游原有的角色路由、工具调用、确认流程和业务数据库之上改造。示例是便于读源码的虚构对话。真实测评可在交互报告第 02 页按题号查询。

## 先看任务、草稿、预览、写入这四样东西

顾客说“退掉甲单的键盘和乙单的椅子”。甲乙是占位符，实际目标以验证过的订单和商品行为准。

| 顾客或工具提供的事件 | 代码应记录什么 | 仍不能做什么 |
| --- | --- | --- |
| 两笔退货请求 | 两个目标，各自关联订单、商品、原话和缺失字段 | 不能因为用了同一个动词就合成一笔 |
| 系统追问两笔退款渠道 | 保存问题涉及的目标、商品和版本 | 不能把追问当作已展示的交易预览 |
| 用户说“两笔都退回原卡” | 在问题范围内分别核实支付流水，补齐草稿 | 不能把渠道选择当成提交授权 |
| 工具成功产生两份预览 | 记录不同操作 ID，展示范围和金额 | 不能只凭任务表状态执行 |
| 用户说“只同意甲单，乙单先别动” | 限定这一次授权的操作范围，若指代仍有歧义则追问 | 不能顺手提交乙单 |
| 甲单成功写入 | 按回执更新甲单，只在核对现状后再处理其他目标 | 不能根据文本回复推断乙单已经办理 |

任务清单用于安排下一步。实际写入还需要当前身份、原始订单、业务条件、展示事实、操作 ID 和授权等独立校验。测试只覆盖其中可枚举的一部分表达。

## 按链路读代码

1. **拆分本轮请求。** [retail_turns.py](../../agents/retail_turns.py) 的 `clauses`、`reconcile_input` 从本轮文字核对动作和范围。[retail_focus.py](../../agents/retail_focus.py) 的 `deduplicate` 处理重复提出同一件事，避免不断添加新目标。核对 [重复提问和改口测试](../../tests/test_retail_focus.py)。
2. **恢复仍有效的目标。** [retail_lifecycle.py](../../agents/retail_lifecycle.py) 的 `ground`、`project`、`retire` 结合已验证的订单、操作记录与所属轮次，区分重新提出、参数变更和撤回。旧预览的结果不能直接覆盖新目标。[状态测试](../../tests/test_retail_lifecycle.py)
3. **决定下一步能做什么。** [retail_coordinator.py](../../agents/retail_coordinator.py) 的 `blocked`、`ready_rows`、`ask_conflict` 在准备预览前检查依赖和冲突。例如同一订单同时要求取消和修改，应先确认要保留哪个意图。不同订单分开检查。[retail_variant_plan.py](../../agents/retail_variant_plan.py) 从已核实商品中筛选规格。[冲突测试](../../tests/test_retail_coordinator.py)
4. **把短回答接回正确的问题。** [retail_draft_group.py](../../agents/retail_draft_group.py) 保存多笔退货草稿，通过当前订单重建问题。[retail_answer_scope.py](../../agents/retail_answer_scope.py) 将“都用原卡”和“同意两笔”分别交给参数补充与确认范围判断。展示后改口还要重新核对。[跨轮测试](../../tests/test_retail_answers.py)
5. **在提交前复核语义范围。** [retail_partial_cancel.py](../../agents/retail_partial_cancel.py) 和 [retail_followthrough.py](../../agents/retail_followthrough.py) 检查“只取消某一件”与“取消整单”的差别。无法直接满足时先澄清。[范围测试](../../tests/test_retail_partial_cancel.py)
6. **根据真实回执续办。** [retail_task_receipt.py](../../agents/retail_task_receipt.py) 和 [retail_sequence.py](../../agents/retail_sequence.py) 处理前一项完成后的后续请求，重查收货地址来源和当前条件。默认地址与单笔订单地址分开处理。[续办测试](../../tests/test_retail_sequence.py)
7. **明确字段再组装下一份预览。** [retail_method_slots.py](../../agents/retail_method_slots.py) 核对更换付款方式后的流水。[retail_forms.py](../../agents/retail_forms.py) 按单收集本轮已明确的字段，字段或目标不唯一时保留原校验路径。[付款测试](../../tests/test_method_slots.py) · [多单测试](../../tests/test_retail_forms.py)

## 哪些开关对应哪个版本

以下开关均带 `ORDERWEAVE_` 前缀，值为 `1` 时开启，沿表向下累加。准确复现应使用对应提交，最新提交上关掉某个开关未必能还原旧版所有代码。

| 版本 | 本地 Git 提交 | 额外启用 | 已有真机评测 |
| --- | --- | --- | --- |
| V5.3 | `fd314bf` | `GUIDED_TOOLS`、`SERVICE_V2`、`TASKS_V3`、`FLOW_V4`、`COMPOSE_V5` | 全量以及四组新题对照 |
| V6 | `eefaa8e` | `STATE_V6` | 全量 |
| V6.1 | `091f86d` | 沿用 V6 开关，增加多笔草稿与范围复核 | 全量、第一组新题 |
| V6.2 | `4482bf9` | `SEQUENCE_V62` | 全部多笔题、第二组新题 |
| V6.3 | `7f45220` | `EXPLICIT_V63` | 第三组新题及前两组回归 |
| V6.4 | `d1c6a60` | `FRAMES_V64` | 第四组新题 |

后续提交 `e93b11e` 在启用 `STATE_V6` 时延后无关任务提醒。待确认期间继续展示原始操作详情，不再追加询问顾客是否还要继续其他任务的通用话术。尚未处理的目标仍保留在计划内。对照测试采用 V6.2 冻结代码，仅套用 [retail_agent.py](../../agents/retail_agent.py) 和 [retail_plan.py](../../agents/retail_plan.py) 的提醒补丁。可运行 [隔离测试](../../tests/test_retail_reminder_scope.py) 检查不同语言、待展示、已展示和恢复提醒。

## 验证路径

在已配置 Python 环境的实验仓库根目录，以下操作不调用模型。

```shell
python -m evaluation.harness.state_report --reports reports
python -m pytest -q tests/test_state_report.py tests/test_retail_coordinator.py tests/test_retail_lifecycle.py tests/test_retail_focus.py tests/test_retail_sequence.py tests/test_retail_forms.py
```

[评测入口](../../evaluation/harness/glm_batch.py) 处理实跑，使用独立运行目录、相同顺序、单次试验、`plan-multi`、最多 24 轮、并发 5、金额模式 `cents`。模型调用会计费。全量的题号顺序与数据指纹见[运行清单](plan-state-run.json)。复现需要本地 τ² Retail 的数据、评测环境和凭据。原始对话、业务数据库、脚本题的原始账户和密钥均不随源码包发布。

[执行核对](../../evaluation/harness/state_compare.py) 读取运行后的操作记录，按订单、动作、参数、次数核对参考目标，再分别按两种金额格式离线重放。[多笔题核对](../../evaluation/harness/state_focus_eval.py) 保留全部 44 题。[专项评分](../../evaluation/harness/plan_challenge.py) 使用独立业务环境核对终态。[回归复跑](../../evaluation/harness/state_recheck.py) 对比冻结的对照证据。参考结果仅用于评测，避免进入在线决策。
