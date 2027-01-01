# V10 源码导读 | 从一句“还有两样”走到三笔回执

[回到评测结论](../plan-v10.md) · [打开逐轮对照](plan-v10.html) · [查看旧版逐题诊断](plan-v10-disclosure.md)

先在报告中选“最终版 · 按分记账”和“多任务 44”，搜索 **30**。左边看旧版，右边看 V10.2。每个字母只在该题里代表一个订单。右侧数字是这一轮日志中处于 open、waiting 或 blocked 的任务数。绿色是本地工具已经提交，预览只表示系统给出了可以确认的提案。

## 先读一段真实轨迹

这题涉及未发货的充电宝和两件已收货商品。客户想取消前者、退运动鞋，还想把平板换成完全一样的版本。业务只允许换同种商品的另一规格。旧版在第 3 轮询问替代方案，第 4 到 6 轮反复处理冲突，第 7 轮转交，三笔都没提交。

| V10.2 轮次 | 右侧事件 | 为什么这样走 |
| --- | --- | --- |
| 1、2 | identity → intake | 核验身份后列出可选订单，让客户把各单诉求讲清。 |
| 3、4 | preview → await | 保留三个待办，只展示取消订单的预览。等待明确授权。 |
| 5、6 | 已提交取消 → collect | 取消有回执，剩两项。平板无法原样换新，客户重新选择退货。随后补退款方式。 |
| 7 至 9 | preview → await → 已提交退货 | 运动鞋按原支付方式申请退货。只剩平板，继续问这一笔的退款方式。 |
| 10 至 12 | preview → await → receipt | 平板选礼品卡。单独预览和确认后提交，待办归零，三笔与参考匹配。 |

这两次的客户发言由模型分别生成。对照能说明两次执行发生了什么，单题无法排除用户措辞变化。工具提交退货请求也不能证明银行已经到账。

## 把断点打在这条调用链上

1. **入口。** [RetailService](../../agents/retail_agent.py#L1113) 在实验开关满足时选择 [Conversation](../../agents/core/catalogue_planner.py)。它继承 V9 的交易控制器，复用工具层、确认和回执处理。这里是一个串行交易控制器处理多笔任务。原有 LangGraph 多角色图仍可用，不能用这次成绩证明多 Agent 并行有收益。
2. **身份与范围。** [身份核验](../../agents/core/identity/lookup.py#L108) 尝试绑定账户。[decide](../../agents/core/catalogue_planner.py) 区分只读查询、已有待确认事项、修正和新诉求。任务对象还不明确时，[列出订单](../../agents/core/catalogue_planner.py) 并询问涉及哪些订单。客户只说“还有别的事”时可保留主题，不能据此生成可执行的交易。
3. **跨轮状态。** [Agenda](../../agents/core/planning/agenda.py#L55) 在任务、证据、焦点和待补参数之外，记录尚未落到具体操作的主题、已扫描的证据位置和展示历史。恢复时核验账户，保存时检查会话绑定和回合顺序。重点观察 `p.tasks`、`p.focus`、`p.slot`、`p.open_topics`、`p.scanned`。任务计划和数据库中已展示的待确认交易分开存。
4. **语义与校验。** [模型输入](../../agents/core/planning/agenda.py#L81) 补充当前焦点、未完成主题和本轮分句。[compile_turn](../../agents/core/planning/agenda.py#L333) 先复用原有模型提案校验，再对新增证据逐条处理。[分句绑定](../../agents/core/planning/intake.py#L76) 和 [范围修正](../../agents/core/planning/scope.py#L200) 将订单、商品和取消原因绑定到具体请求。任务号、参考答案和评测结果不进入规划接口。
5. **改口与冲突。** [恢复商品范围](../../agents/core/planning/revision.py#L55) 区分“回答这件的规格”和“只保留这件”。[check_scopes](../../agents/core/planning/constraints.py#L106) 对照订单与原话，撤下缺乏对应证据的竞争提案。对同一单的退货与换货不能同时执行时，[追问一个合法替代方案](../../agents/core/catalogue_planner.py)。这里仍依赖英文句式和规则，可能也会误删真实意图。
6. **补参、选品与排序。** [plan_turn](../../agents/core/catalogue_planner.py) 处理各任务自己的支付方式和取消原因。[商品求解](../../agents/core/catalogue/constraints.py#L547) 根据相对规格、保留属性、价格和库存筛选。比如“更大一号”需要相对原商品比较。[地址来源](../../agents/core/planning/address_source.py#L73) 区分用于复制的历史地址、要改的订单和账户默认地址。[调度](../../agents/core/catalogue_planner.py) 在改商品可能锁单时先处理该单未决的地址修正。
7. **预览、同意和回执。** [prepare](../../agents/core/catalogue_planner.py) 拒绝把部分取消直接扩大成整单取消。[确认入口](../../agents/retail_agent.py#L572) 仅在单一已展示预览、同一账户、订单和完整地址等条件都满足时，才把明确复述地址的同意句[规范化](../../agents/legacy/v10_consent.py#L139)。之后仍走原有确认分类、审批与事务流程。按操作 ID 核验提交，再推进下一项。[逐笔差额](../../agents/core/reads/settlement.py#L110) 将预计补款、退款和净额分开表达。
8. **核验。** [只读查询](../../agents/core/reads/pricing.py#L410) 用已核验的订单或目录回答。评测结束后，[账本对账](../../evaluation/harness/v10_audit.py#L130) 检查已消费预览、实际操作和事件的一致性。[轨迹导出](../../evaluation/harness/v10_traces.py#L15) 只保留允许展示的动作标签与计数，用同一题内的字母代替订单号。

## 离线复现

在实验仓库根目录使用已经安装项目依赖的 Python。建议使用 Python 3.12 和 `uv sync --frozen` 准备环境。回归输出必须使用新文件名。第一条跑 40 场已有脚本，固定模型输出。后两条用随包发布的脱敏计数重新生成分组统计和交互报告，不调用 GLM。

```shell
python -I -B evaluation/harness/v10_regress.py multi --root . --out replay-v10-multi.json
python -B -m evaluation.harness.v10_progress
python -B -m evaluation.harness.v10_report
```

同一个回归脚本也接受 `fixed`、`safety` 和 `revocation`。旧驱动只识别 v9 路径，适配层先逐轮断言实际命中 v10，再仅转写驱动读取的路径标签。合成输入、数据库期望、评分和模型输出保持不变。可查 [回归适配层](../../evaluation/harness/v10_regress.py#L29)。

## 配置兼容性

当前版本设置 `CARTPACT_PROFILE=v10` 即可选择历史控制器。[新控制器](../semantic.md)使用 `CARTPACT_PROFILE=semantic`。以下开关列表用于核对历史实验。新名称优先，缺失时兼容旧名称。历史评测驱动和冻结清单仍使用下文列出的原环境变量，复核时使用单独环境，避免与当前服务配置混用。见 [配置读取](../../core/cartpact_config.py)。

## 复跑历史 GLM 评测的条件

- [glm_batch](../../evaluation/harness/glm_batch.py) 负责冻结配置和代码指纹。需要本地 τ² 源码、零售数据及其 Python 环境、项目环境、公开数据许可和本机解密的凭据。运行会计费。每个对照使用独立目录和新会话，不要把已确认的旧会话切换控制器后继续操作。
- 英文零售服务需配置规划与确认客户端、Skill 库并关闭支持模式，详见 [enabled](../../agents/core/planning/tasks.py#L51)。下列开关均加前缀 `ORDERWEAVE_` 并设为 1。依次为 `GUIDED_TOOLS`、`SERVICE_V2`、`TASKS_V3`、`FLOW_V4`、`COMPOSE_V5`、`STATE_V6`、`SEQUENCE_V62`、`V7`、`V8`、`V9`、`V10`。核对日志里的 `response_guard.v7.path` 为 `v10`。V9.4 对照使用原快照并关闭 V10。
- 配置 `ORDERWEAVE_EVAL_MAX_TURNS=24`。评测进程用 `ORDERWEAVE_EVAL_AMOUNT_FORMAT=cents` 或 `tau2-float`，后者只为匹配基准浮点运算。生产业务保持分位金额。模型为 `glm-4-flashx-250414`。多个批次共享调用上限，账本记录保留，不把失败或重试当作新题替换。
- [新封存脚本协议](../../evaluation/fixtures/v10_holdout/README.md) 和 [实测驱动](../../evaluation/harness/v10_live.py) 是另一组独立验证。题目已公开，后续开发不能继续把它当作盲测。
- 原始会话、SQLite、使用量流水、凭据和第三方运行环境均留在本机，发布包提供代码和脱敏证据。重建交互报告不需要这些材料。要独立复核底层提交需在本机重跑 [审计](../../evaluation/harness/v10_audit.py)、[数据库终态复核](../../evaluation/harness/retail_outcomes.py) 和 [精度检查](../../evaluation/harness/v10_precision.py)。

全套历史测试中有工具读取 Git 提交号，部分用例需要外部测试资源。建议先运行仓库首页的离线演示和 V10 测试。
