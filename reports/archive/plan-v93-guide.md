# 为什么改了取消原因后，原来的 Yes 必须失效

[打开 32 个可切换的本地回放](plan-v93-replay.html) · [查看线上模型评测](plan-v9.html) · [查看完整结果](plan-v9.md)

## 先读一笔取消订单

回放默认选择 R18。测试用的是合成账户。P1 和 P2 是两份预览的显示名，后台各有独立的操作 ID。下面每一行都来自本地零售服务和临时 SQLite 重跑的结果。

| 轮次 | 客户说了什么 | 代码做了什么 | 哪一份能提交 | 累计业务写入 |
|---|---|---|---|---:|
| 1 | 因为不再需要，请取消订单 | 核验账户、读订单状态、检查整单范围与原因，生成 P1 | P1 等待确认 | 0 |
| 2 | 原因改成误下单，旧详情作废 | 停用 P1，保留相同订单号，重新核验参数并展示 P2 | 只有 P2 等待确认 | 0 |
| 3 | 服务重启后，用户说 “Yes, go ahead.” | 重新打开数据库，检查本轮批准、预览 ID、账号、工具和参数，核对执行回执 | P1 仍失效，P2 已执行 | 1 |

将场景切换到 R02。用户撤销后没有重新发起，重启后的同一句同意找不到有效预览，业务账本保持零笔。R25 则保留了顾客提问和真正确认之间的区别。

## 对照源码的阅读顺序

| 阶段 | 入口 | 重点看什么 |
|---|---|---|
| 取出本轮可见的待确认项 | [retail_agent.py 的 _judge_confirmations](../../agents/retail_agent.py#L568) | 客户明确撤回时，当轮先处理拒绝。其余消息继续交给分类器。 |
| 识别撤回或改口 | [v92_consent.py 的 veto](../../agents/core/planning/veto.py#L188) | 这里只能拒绝、判定参数改变或交回原流程。针对另一订单的拒绝不能停用本单。 |
| 使撤销持久化 | [retail_store.py 的 record_confirmation_decisions](../../mcp_tools/retail_store.py#L1940) | 决定、旧预览状态和撤销事件在一次 SQLite 事务内提交。新预览由后续流程创建。 |
| 对齐会话状态 | [v9_controller.py 的 decide](../../agents/core/order_planner.py) 和 [plan_turn](../../agents/core/order_planner.py) | 按操作 ID 对齐已提交或已撤销的任务。新订单不继承旧参数，同单更正也要重新展示。 |
| 确认范围 | [retail_execution_scope.py 的 select_commits](../../agents/retail_execution_scope.py#L263) | 短确认要求上一份预览完整可见，且仅有一个候选。动作类型不一致、带条件或跨订单的确认仍会被拦截。 |
| 真实提交 | [v7_controller.py 的 submit](../../agents/legacy/v7_controller.py) | 复用原有执行入口。检查任务与操作的一一对应关系，读新状态并用事件确认结果。 |

**事务的边界**是确认记录与旧预览失效。若数据库写事件失败，二者一起回滚，原预览会保持原状态。系统不能把失败的撤销宣称为已生效。故障注入测试位于 [test_v92_consent.py](../../tests/test_v92_consent.py)。

## 再读一次多任务请求

例如顾客先要求修改收货地址，随后要把同一笔待发货订单的商品换成蓝色，并用原支付方式结算差价。

1. [身份核验](../../agents/core/identity/challenge.py#L128)优先使用已有验证路径。缺少足够证据或涉及身份冲突时继续追问。身份确认前的业务请求只作为线索。
2. [分句绑定](../../agents/core/planning/ledger.py#L194)将不同订单、动作、商品及用户原话分开。[意图合并](../../agents/core/planning/ledger.py#L461)接收模型给出的候选，校验当前账户和订单范围。每项任务保存自己的证据，不能用另一单的退款意向推断本单要改支付方式。
3. [调度](../../agents/core/planning/tasks.py)复用原有顺序约束。[V9 控制器](../../agents/legacy/v9_controller.py)在改商品前处理会被锁住的地址问题。可用于复制地址的历史订单与可编辑的待发货订单集合分开。
4. [商品求解](../../agents/core/catalogue/replacements.py#L1065)按商品和数量行检查库存、规格、预算和候选。未指定的属性尽量保持不变。[范围确认](../../agents/core/planning/selection.py#L176)处理仅改一件、追加或删除某件等回答。[报价](../../agents/core/catalogue/offers.py#L254)分别核算退款与换货节省金额，冲突时由顾客选择。
5. [生成预览](../../agents/core/order_planner.py)后，每一项单独审批。支付方式的 Yes 只能填写支付字段。第一笔成功后，系统重新读取状态再准备下一笔。后续追问从[已验证记录](../../agents/core/reads/followup.py#L74)回答。

这套路径仍采用串行交易控制。分句、否定、代词和商品属性仍有规则依赖，复杂英文表达可能漏识别。评测里的“多任务”指一段对话需要多笔业务操作，不等同于多个模型并行自治。

## 本地复现

在 CartPact 仓库根目录用原项目 Python 环境运行。以下演示不需要 API 密钥，运行时禁止联网。输出路径必须是新文件。

```powershell
python -B -m evaluation.harness.v93_walkthrough --out reports/archive/replay-local.html
```

脚本从 [合成场景](../../evaluation/fixtures/v9_blind/revocation32/cases.json)读取固定回复，逐轮调用实际服务，比对预览、撤销记录、业务数据、账本和原始回归报告，核验通过后才生成离线页面。测试环境只适配合成种子的数量检查。这个演示不衡量模型理解自然语言的能力。

正式 GLM 评测由原有批处理启动，开关依次包含 GUIDED_TOOLS、SERVICE_V2、TASKS_V3、FLOW_V4、COMPOSE_V5、STATE_V6、SEQUENCE_V62、V7、V8 和 V9，均以 ORDERWEAVE_ 为前缀并设置为 1。实验链路仅用于本地零售服务。运行快照中的代码版本决定 V9.0、V9.3 或 V9.4。本文定位更新至 V9.4，示例保留 V9.3 的首次录制。旧分支与原版保留。原始对话、测试数据库、计费流水和密钥不随发布包分发。
