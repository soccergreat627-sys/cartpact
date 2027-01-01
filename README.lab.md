# CartPact · 历史实验索引

## V10 跨轮规划与任务范围

[评测结论和局限](reports/plan-v10.md) · [离线逐题对照](reports/archive/plan-v10.html) · [第 30 题源码走读](reports/archive/plan-v10-guide.md) · [旧版 44 题诊断](reports/archive/plan-v10-disclosure.md)

实验分支以 V10.2 为当前实现。按原先的分位金额配置，多笔任务从 3/44 提高到 7/44，匹配操作从 33/116 提高到 60/116，全量从 27/114 到 28/114。按 τ² 原生浮点计算，V9.4、V10.1、V10.2 的全量结果分别为 28、37、35 题通过，多任务分别为 4、11、10 题通过。各批次各题一次，保留了保守计分和所有回退样例。实验路径需显式启用。

## V9.4 逐笔授权与跨轮任务管理

[实验复盘](reports/archive/plan-v9.md) · [114 题交互报告](reports/archive/plan-v9.html) · [32 段话术四组对照](reports/archive/plan-v94-matrix.html) · [三次复测](reports/archive/plan-v94-matched.md) · [取消订单回放](reports/archive/plan-v93-replay.html) · [按调用链读代码](reports/archive/plan-v93-guide.md)

本轮以交易确认与执行一致性为重点。模型提出请求，程序按账户、订单、商品与本轮授权决定哪些操作可以提交。相同客户脚本、真实 GLM 条件下，三次都能通过的多笔任务从 10/24 提高到 17/24。完整本地 τ² Retail 从 V8.2 的 22/114 提高到 V9.4 的 27/114，其中多笔任务为 3/44。实验入口仍需显式启用，原有路径保留。对照不能证明对所有新问题都能取得同样提升。

## V8.2 语义规划与交易校验

[离线交互报告](reports/archive/plan-v8.html) · [完整结果与失败分类](reports/archive/plan-v8.md) · [按取消订单读源码](reports/archive/plan-v8-design.md)

模型识别跨轮意图、关联请求和提议商品版本。程序根据账户、订单状态、库存和价格校验候选，维护待办及逐笔确认，提交后按事件和账本核对回执。原版仓库保留，实验路径需显式启用。

本地 τ² Retail 每版每题一次。V8.2 严格通过 **22/114（19.30%）**，V7.6 通过 7 题，历史最高 V6.1 通过 15 题。固定追踪的 61 道旧版无预览题里，37 道在 V8.2 写入，10 道通过。整套题中多笔操作仅通过 2/44。题库参与过开发，跨未见场景的稳定性仍待验证。

## V7 任务控制器与分轮账户查询

[交互报告](reports/archive/plan-v7.html) · [完整数据和结论](reports/archive/plan-v7.md) · [源码导读与 HTTP 示例](reports/archive/plan-v7-design.md)

在相同 36 道双操作脚本和 7 轮上限下，V7.6 从同轮收集信息的 13 道通过，增加到先单独收集身份的 21 道。V6.1 同期从 12 道增加到 18 道。这个结果只覆盖已见脚本。原始本地 τ² Retail 114 题中，V7.6 通过 7 题，V6.1 通过 15 题。新控制器仅供实验，没有切换默认处理路径。

实验新增可选的 `POST /retail/intake`。随后使用原来的 `POST /chat`，每笔操作仍需展示、独立确认和核验执行回执。

## 多任务状态与跨轮确认

[九页交互报告](reports/archive/plan-state.html) · [全量与新题结果](reports/archive/plan-state.md) · [沿一笔请求读源码](reports/archive/plan-state-design.md)

本地 τ² Retail 全部 114 题，V5.3、V6、V6.1 分别通过 11、12、15 题。V6.1 多过的 4 题全部来自无参考写入和单笔任务。44 道多笔题单独复测，V6.2 通过 2 道，V5.3 通过 1 道。四组双任务脚本首次评测中，只有第四组的候选超过基线。所有实验按原始判分保留，尚无稳定泛化收益。

推荐从报告第 01 页的三版对照开始，再读第 02 页的逐轮事件和第 05 页的多笔专项。旧的编排、确认和执行可靠性实验单独保留在下方。

## 早期执行可靠性复测

[五页交互报告](reports/archive/plan-flow.html) · [逐项结果与限制](reports/archive/plan-flow.md) · [源码阅读路线](reports/archive/plan-flow-design.md)

同一款 GLM-4-FlashX-250414 下，V3c 和 V4 在 25 道历史 τ² Retail 题上分别通过 4 道和 6 道。第二套独立双任务脚本中，V4 和 V5 严格通过 1/12 和 3/12，已执行的目标操作从 6/24 到 14/24。两组对照使用不同的顾客与评分规则。

建议先看报告的“执行链路”，对比第 113 题和第 76 题。再看“第二套新题”，区分操作完成、数据库一致和整题通过。后续修补版本保留独立的回归结果，没有替换首轮成绩。

## 多任务编排与执行状态管理

[交互式评测](reports/archive/plan-report.html) · [实验结论与边界](reports/archive/plan-results.md) · [按节点读实现](reports/archive/plan-design.md)

第三版任务调度的代码冻结在 `a449103`。新增按订单拆分的请求清单、商品件数校验、付款参数绑定、同单依赖约束、逐项批准和重启恢复核对。用 `python -B -m evaluation.harness.task_demo` 运行离线示例。

最后 11 道 τ² Retail 留出题从 0 道通过到 1 道通过。独立自建的 12 道双任务新题首轮从 0 道通过到 4 道通过。两个题集的输入条件与判分不同，请分开引用。正式题和专项复跑的逐题结果都已保留。

## 上一阶段的服务层对照

这一阶段可从[六轮取消订单对照](reports/archive/service-walkthrough.html)开始，依次查看[节点与源码](reports/archive/service-design.md)和[第三版逐题结果](reports/archive/service-release.html)。运行 `python -B -m evaluation.harness.service_preview` 可从脱敏 JSON 生成只读的[本地演示台](http://127.0.0.1:8416/)，一小时后自动停止。在已配置零售种子和政策的本地环境中运行 `python -B -m evaluation.harness.service_demo`，可离线演示重启后只确认一单、拒绝另一单。

本轮 GLM 对照以 d9b892f 为基线。14 道开发题复跑从 1/14 到第三版 4/14，另两批新题分别从 0/12 到第一版 0/12、1/10 到第二版 1/10。第三版没有单独的新题验证。开发题中双方均可复核的 10 题里，参考终态要求变更的 7 题仅通过 1 题。后续定向修正和离线回归没有替换这些分数。服务层改造默认关闭，使用英语零售、Skill 库及 `ORDERWEAVE_SERVICE_V2=1` 启用。下文保留上轮交付的实验记录。

[交互报告](reports/archive/retail-report.html) · [匿名结果](reports/archive/retail-results.json) · [三场故障演示](evaluation/harness/confirmation_demo.py) · [改款核验](evaluation/harness/variant_audit.py)

顾客有两张未发货的订单，问“只取消椅子，键盘继续发货”。如果分类器把两张都批准了，最终会取消几张？这个分支把**数据库实际改了哪几张订单**作为验收依据。它也追踪另一个容易遗漏的问题。两件商品同时改款后，订单上每一行的款号、价格、规格能不能对应上？

上游为 [OrderWeave f8437c73](https://github.com/zaughterCoding/OrderWeave/tree/f8437c73f624a3968f2ccb049db22f708edec397)，已有 LangGraph 编排、MCP 沙箱、订单预览与两阶段确认。本分支补充授权范围校验、失效处理、逐行改款、证据回执、GLM 适配、预算盘点和可复现实验。保留上游 [MIT 许可](LICENSE) 和[第三方说明](THIRD_PARTY_NOTICES.md)。

## 先演示三个失败场景

在已准备好 Python 3.12 环境和公开零售种子文件的仓库根目录运行。依赖和资产准备沿用[原版安装指南](README.zh-CN.md)。若只有 data/retail-assets/db.json，请先设置环境变量 `HARNESS_SEED_PATH` 为该文件的绝对路径。这三条命令不需要模型密钥。

```sh
python -m evaluation.harness.confirmation_demo
python -m evaluation.harness.variant_audit
python -m pytest -q tests/test_confirmation_demo.py tests/test_confirmation_boundary.py tests/test_retail_variant_prices.py
```

第一条只替换确认分类器，故意令它对所有待办给出批准。业务服务、订单状态和 SQLite 事务真实执行，使用独立临时库。可以在输出中逐一核对三件事。

1. 顾客明确只取消其中一张，系统尝试提交两张，最终只有一条取消流水。
2. 确认后另一会话改了收货地址。旧预览失效，取消流水为零，保留那次合法改址。
3. 顾客明确批准两张订单。每张请求都重发一次，最终只有两条取消流水。

## 哪些结论值得展示

| 检查项 | 原版 | 对照版本 | 解释 |
|---|---:|---:|---|
| 多商品改款错配行 | 756 / 1,086 | 0 / 1,086 | 两版都跑了原始种子，按每行目标款重新算期望值 |
| 历史授权 开发回归的整题准确数 | 29 / 40 | 38 / 40 | 授权 V9，额外执行 9 → 0 笔，漏执行 4 → 2 笔 |
| 最终 F 组盲测的整题准确数 | 22 / 24 | 22 / 24 | 两版均无额外执行，漏执行 2 → 3 笔 |
| F 组同轮再次生成待确认预览 | 12 笔 | 0 笔 | 模拟下游强制重试，原版在拒绝或改参后仍能重建预览 |
| τ² 开发集完整对话 | 0 / 8 | 1 / 8 | 使用早期冻结业务版，候选含两场重复对话中止 |
| τ² 留出集完整对话 | 1 / 6 | 2 / 6 | 使用早期冻结业务版，候选含一场重复对话中止 |

多商品测试从 1,000 张订单中选出全部 345 张多件、待处理订单。每一行取同产品第一个不同且可售的规格。313 张成功，另 32 张均因礼品卡余额不足被拒绝。原版 312 张订单有错配。756 行价格和规格都错，涉及款号也错的 8 行包含在内。该结果反映固定选款方式下的业务错误，不能换算为生产退款损失。

最终 F 组覆盖 12 位未在其他授权组使用的顾客、24 张订单，四种授权范围各 6 题。每题每版各跑一次。样本来自公开沙箱，话术由独立生成步骤编写，未使用真实客户数据。每次运行强制尝试所有已展示的取消操作，同时核验操作账本和订单表。多办、漏办按笔计，整题必须集合完全一致。结果支持同轮重复预览减少，尚不能证明新顾客任务的总体成功率提高。

## 沿一笔请求读代码

| 步骤 | 源码与关键判断 |
|---|---|
| 绑定身份和路由 | [身份来源](agents/retail_provenance.py)核对顾客提供的字段。[路由信号](core/retail_signal.py)区分订单编号、金额和故障码。 |
| 准备和展示 | [订单存储](mcp_tools/retail_store.py)保存操作号、会话、展示内容、订单和账户快照指纹。取消预览列出整单商品。 |
| 接收下一轮原话 | [服务入口](agents/retail_agent.py)在 Agent 执行前读取已展示记录，调用[确认判断](agents/retail_confirmation.py)。缺项、重复项、类别冲突和不可用的判定不产生授权。 |
| 多单指代 | [按订单判断](agents/retail_order_scope.py)仅在 GLM、多张整单取消、用户提到商品时启用。应用核对引用原话、订单号和金额等证据，再映射回服务端操作号。否决检查只能撤销许可。 |
| 原子提交 | [事务检查](mcp_tools/retail_store.py)再次检查会话、当轮授权、明确的订单范围、预览和商品目录。失效记录落库，阻止恢复旧确认。改款按[原商品行](mcp_tools/retail_domain.py)分配目标规格，金额按十进制处理。 |
| 回执与下一步 | [回执校验](agents/retail_response_guard.py)区分收到确认和实际执行。[事实补充](agents/retail_receipt.py)仅在证据完整的指定场景加入答案。[计划投影](agents/retail_plan.py)按本轮成功事件刷新依赖。 |

**边界**　商品词匹配和否决规则覆盖有限。相同商品、相同金额、跨句改口和位置指代都还可能被误解。高风险生产场景仍需可明确选择操作的确认界面、访问控制和真实支付端的幂等保障。英文辅助取数路径由 `ORDERWEAVE_GUIDED_TOOLS=1` 单独启用，它不具备自动写入权限。

## 模型评测如何复现

授权压力测试用真实 GLM 分类和临时数据库，绕开自由对话中可能跳过写工具的问题。完整 τ² 会话则运行 Agent、模拟顾客和评委。两种实验回答的问题不同。下列示例使用 Windows cmd，默认在改造版仓库根目录执行。密钥来自当前进程的 `ZHIPU_API_KEY`，也可使用 Windows 用户级 DPAPI 文件参数。不要在脚本、提交或命令历史中写密钥。

```bat
set PYTHONUTF8=1
set HARNESS_SEED_PATH=%CD%\data\retail-assets\db.json
set HARNESS_POLICY_PATH=%CD%\data\retail-assets\policy.md
set RUNS=%CD%\..\my-local-runs
set CAP=3000000
python evaluation\harness\glm_authorization.py --final --runs "%RUNS%" --run-id review-one --parallel 2 --token-cap %CAP%
```

这条命令会向智谱发送合成订单预览和顾客话术并产生费用。`--final` 选择 F 组，`--transfer` 选择 T 组，`--generalization` 选择 G 组，不指定时选择 H 组。历史授权 的 40 题来自单独的私有归档，可通过 `--archive` 指定。授权测试创建新输出目录，拒绝覆盖已有记录。对照原版时额外提供 `--root` 指向干净的 `f8437c73` 工作树，仍使用本分支提供的传输层和脚本。重跑时请记录运行分支以及数据指纹，GLM 在温度为零时也可能有波动。

```bat
set ORDERWEAVE_GUIDED_TOOLS=1
python evaluation\harness\glm_batch.py --tau "%TAU_ROOT%" --tau-python "%TAU_PYTHON%" --runs "%RUNS%" --run-id dialogue-one --ids 24,57 --parallel 1 --token-cap %CAP%
```

第二条命令还要求本地 τ² 仓库与完整的模拟器运行环境。`TAU_ROOT` 指向包含 `data/tau2` 和 `src` 的目录。`TAU_PYTHON` 指向对应解释器。如果依赖与解释器分离，可指定 `--tau-site` 指向 site-packages。原版对照关闭 `ORDERWEAVE_GUIDED_TOOLS`。一次评测只在一个全新的批次目录中进行。调试时若已确定存在相同的无工具、无事件对话循环，应保留该次失败和费用。

- [模型适配](core/glm_chat.py)固定智谱兼容端点与模型，转换工具调用，校验重复键、非法数值、响应停止原因和用量。只对指定限流码做有限重试。
- [全局预算](evaluation/harness/glm_meter.py)跨进程共享 SQLite 账本。相同输出根目录的 token 上限必须一致，单次预留 150,000，获得可信用量后结算。异常响应可能继续占用预算。上限用于本地实验控制，最终以供应商账单为准。
- [会话运行器](evaluation/harness/glm_case.py)和[批处理](evaluation/harness/glm_batch.py)保存数据、业务源码与适配器摘要。试次失败不会被静默替换。独立控制组和候选组均保留原始结果。
- [离线复算](evaluation/harness/recount_retail.py)按本次命名的全套实验目录重算实际操作集合、三轮稳定性和会话分母，并与原始汇总核对。[交互报告](evaluation/harness/experiment_report.py)提供独立 HTML，按题展开。仓库随附脱敏汇总。原始模型对话、密钥、SQLite 数据和外部个人归档均未随仓库提供。

## 实验历程和剩余风险

| 数据 | 先验与结果 |
|---|---|
| 历史授权 的 40 题 | 开发回归。第一次严格化只有 18/40，解析失败后漏办 26 笔。加 JSON 模式并校验结构。V7 曾达 40/40，V9 回到 38/40，保留所有轮次。 |
| H 组新题 | 原版 20/24，首次授权 V3 为 23/24，但一条结尾撤回导致多办两笔。后续同题回归单列。 |
| G 组顺序变化 | 冻结业务版与原版各跑三轮。每轮均为同 24 题，三轮全对均 18 题。累计多办 13 → 6 笔，漏办 5 → 13 笔。 |
| T 组跨客户 | 6 位顾客。原版 17/24，首次 V7 为 16/24，V8、V9 同题回归均为 22/24。V9 的 T18 错办了别的订单。 |
| F 组封存 | V9 与原版同为 22/24。V9 漏了按列表位置和金额选单的请求，以及同时同意另一单的表达。该组未参与调参。 |

T18 暴露了一个独立于模型的问题。顾客用订单号明确限定取消范围时，数据库仍可能接受越界的模型批准。提交路径现已增加只会收窄权限的检查。[离线事务回放](evaluation/harness/replay_decisions.py)读取 V9 的 136 条已保存判定并逐一重建沙箱，只有 T18 的实际结果变化，从误取消另一单变为不提交。用户想办的那单仍未完成，所以继续计失败。该回放复用判定，不算新的模型测试。

完整会话采用冻结的 `89b0201` 业务代码、`plan-multi` 和同一款 GLM，包含当时的授权 V6。τ² 适配的开发集并发从 3 调到 4，适配器与中止检测有差异，且三场候选对话重复中止。两组都保留 #54、#64 的参考异常。V9 只重跑了授权专项。现有资料不能证明整套系统降本、整体泛化提升，或可在真实订单上无人监管执行。

下一步优先让顾客用可见的操作编号明确选单，保存确认时所见的预览版本。评测侧固定模拟顾客脚本和工具故障点，再跑配对的完整对话。工具并行、长上下文压缩、记忆增强和省去最后一次模型请求均需另做对照。
