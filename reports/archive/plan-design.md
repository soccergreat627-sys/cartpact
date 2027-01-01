# 多任务规划与执行状态管理

[配对结果](plan-report.html) · [阶段结论](plan-results.md) · [前一版服务层](service-design.md)

## 先看三轮对话

在项目根目录执行 `python -B -m evaluation.harness.task_demo`，依赖已配置的零售种子和政策。运行时使用临时库，模型回复和确认分类由脚本供给。演示真实进入 LangGraph，重启时重新构建服务，重新加载业务操作并核对最终库。它检验状态机，不计入模型通过率。

| 用户操作 | A 取消订单 | B 退货 | 活跃预览 | 实际写入 |
|---|---|---|---:|---:|
| 申请取消 A，退掉 B 的一件商品 | 待确认 | 待确认 | 2 | 0 |
| 重启后仅同意 A | 已执行 | 待确认 | 1 | 1 |
| 明确拒绝 B | 已执行 | 已撤回 | 0 | 1 |

## 沿着右侧链路读

1. **prepare_state**　[retail_agent.py](../../agents/retail_agent.py) 的 `_prepare_turn` 并行更新确认判定、事实和请求清单。客户改变参数或者明确拒绝时，先让真实预览失效。模型提出的删除操作还要与目标、引用和原文核对。顾客忘记单号时，保留仍然需要办理的目标。
2. **任务与订单绑定**　[retail_agenda.py](../../agents/retail_agenda.py) 的 `history` 只取最近的客户原话。`bind` 结合当前身份下的订单快照关联商品，遇到重名或歧义先保留未定位状态。`stages` 从订单状态、冲突与依赖推导下一步。展示给模型的进度只是提示。
3. **route_agent 与 select_role**　[retail_dispatch.py](../../agents/retail_dispatch.py) 的 `arrange` 先处理当前已展示的操作。没有待确认时，`from_goal` 尝试直接编译已确定的请求，仍缺目标时才向规划模型索取结构化候选。`resolve` 核对引用所在完整句、商品数量、状态、付款证据和后续撤回。证据不足可追问或退回原有客服路径。
4. **角色执行**　[retail_bundle.py](../../agents/retail_bundle.py) 按订单整理商品列表。[retail_catalog.py](../../agents/retail_catalog.py) 用同一产品的在售规格计算价格差和排序。[retail_address.py](../../agents/retail_address.py) 限定有证据的完整地址。一次最多排四个独立预览，同一订单一次最多一个写操作。同单改地址后再改商品需要重新读库。同单多件商品改款需要一次列齐。
5. **工具与授权**　[agent_loop.py](../../agents/agent_loop.py) 进入 [retail_service_v2.py](../../agents/retail_service_v2.py) 的 `next_verified_step`，逐次检查角色能力、Skill、会话身份、上一步结果，再发工具调用。[retail_execution_scope.py](../../agents/retail_execution_scope.py) 的 `select_commits` 同时看上轮展示文本、全部待确认记录、顾客逐项授权。普通模型路径仍受工具和存储层校验。最终写入在原有业务事务里完成。
6. **update_result、wait_user 与 resume_input**　[retail_plan.py](../../agents/retail_plan.py) 的 `refresh` 根据实际事件和待确认记录更新清单。`reconcile` 保存最近 24 个任务视图、40 次状态变化。再次启动时，利用持久化清单和业务事件恢复。顾客询问已办理事项时，[retail_task_receipt.py](../../agents/retail_task_receipt.py) 会重新核对当前状态和操作凭证。

## 三类记录各自回答什么

| 记录 | 能回答 | 不能单凭它推断 |
|---|---|---|
| 请求清单与进度视图 | 哪些目标还没办，谁被阻塞，需要哪项参数 | 顾客已同意、交易已提交 |
| 待确认操作 | 本次具体变更内容、是否展示、操作标识 | 其他订单能否一并执行 |
| 交易事件和最终业务库 | 哪些写入已经发生，订单现在是什么状态 | 银行到账、邮件实际送达 |

当前版本仍有适用范围。英文零售规则覆盖常见表达，商品别名、跨轮指代和临时变更可能无法唯一定位。多单操作分别提交，不提供跨订单的整体回滚。前一单成功后，后一单失败需要如实说明，不能重新提交已成功的订单。通过授权审计也不能替代商品范围和最终数据库的正确性。

## V3c 的三处边界

- [retail_clauses.py](../../agents/retail_clauses.py) 用顾客当前消息中可定位的订单号和完整句子补充被漏掉的请求，然后继续走请求清单校验。例如取消 A 与退货 B 同时出现时，只有明确归到 B 的退款方式可从 A 的取消检查中排除。无归属、涉及两单或含条件的句子仍须保留。
- [retail_parameters.py](../../agents/retail_parameters.py) 对照已认证账户的订单和已保存的付款方式。未知订单先让客户核对。客户明确选择了付款方式、目标唯一且模型给出的编号不可用时，可在首次预览前补齐工具参数。既有预览和正式提交不会通过这条路径改写参数。工具调用仍经过既有守卫。
- [retail_bundle.py](../../agents/retail_bundle.py) 增加显式件数约束。客户先说两件，再分别介绍第一件与第二件时，只有一件的提案不能消耗这次变更机会。确认提醒排在其他未完成任务的说明之后，降低简短答复指向错误任务的风险。

当前调度器依然是模型提取和英文规则共同决策。候选模型路径与通用客服路径并存，调度器无法覆盖所有自由表达。涉及多条指代、补充地址、改变条件、同一订单退换冲突时，需要继续验证是否正确追问。

## 启用与回退

评测使用 `plan-multi`，开启 `ORDERWEAVE_GUIDED_TOOLS=1`、`ORDERWEAVE_SERVICE_V2=1`、`ORDERWEAVE_TASKS_V3=1`，语言为英语，启用 Skill 与请求规划。将最后一个变量设为 0 可停用新版任务调度。精确复现对照版需检出 `b019f7373b`，开关不会撤销共享回复守卫等文件的后续修订。

## 验证入口

- [三轮重启演示](../../evaluation/harness/task_demo.py) 与 [整图测试](../../tests/test_task_graph.py) 会检查目标、预览、数据库和重启后的状态。
- [同单多件与选项](../../tests/test_retail_bundle.py)、[调度与证据](../../tests/test_retail_dispatch.py)、[确认范围](../../tests/test_retail_execution_scope.py) 可作为修改业务规则后的首批回归。
- [终态复算](../../evaluation/harness/retail_outcomes.py) 使用独立 τ² 零售环境重放参考动作。[逐题审计](../../evaluation/harness/plan_audit.py) 校验两侧配置、事件和调用记录。[报告生成](../../evaluation/harness/plan_report.py) 从脱敏结果重建离线页面。
- [双任务专项](../../evaluation/harness/plan_challenge.py) 固定顾客脚本与接受条件，客服仍走真实模型、工作流和工具。编题与正式 τ² 题库分开。
