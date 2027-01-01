# 从一条顾客请求到两笔回执

[交互报告](plan-v7.html) · [结果与局限](plan-v7.md) · [历史基线](plan-state.md)

## 在本地读一遍实际代码

例如有位顾客想取消 A 订单，同时修改 B 订单的配送地址。两笔操作分别需要核对所属人和当前状态，取消还需要原因。下文用这个例子讲代码路径，数据表里的成绩来自另外保存的真实运行。

1. **处理本轮输入**　[RetailService](../../agents/retail_agent.py) 的 `_prepare_turn` 先检查已展示操作。拒绝或修改参数会使旧预览失效。实验分支在英文、开启技能和请求计划、确认及计划客户端均可用、关闭扩展支持场景时启用。启用后跳过旧版并行事实和计划更新，沿用确认判断、范围检查及回复守卫。
2. **明确账户**　[identify](../../agents/core/identity/evidence.py) 从用户提供的信息中识别账户邮箱或姓名与邮编，区分账户输入和配送内容。[Controller.read](../../agents/legacy/v7_controller.py) 刷新绑定后的订单快照，并再次核对所有者。账户查询按本地模拟零售环境的规则工作，真实电商仍需独立登录与授权。
3. **建立目标**　[分句](../../agents/core/planning/frames.py) 保留订单指代和话题变化。[Plan](../../agents/core/planning/tasks.py) 保存每个目标的稳定标识、订单、动作、证据位置、状态和操作号。状态写到会话请求计划的 `v7` 字段。V7.4 起先执行 [bind](../../agents/core/planning/binding.py)，已有可推进任务时优先处理。缺少目标才请求模型提出结构化候选，再校验来源、订单归属和状态。风险在于规则只识别部分意图时，遗漏的同轮任务可能无法及时进入队列。
4. **收集和验证参数**　[compile_task](../../agents/core/planning/slots.py) 独立编译每个目标，返回工具参数或一个待补字段及具体问题。A 缺少取消原因时，B 可以先生成预览。收到商品编号清单后，[对话状态](../../agents/core/planning/turns.py) 能用明确答案替换此前多个同名商品的候选。V7.5 还增加了 [商品目录查询](../../agents/core/catalogue/filters.py)，在原规格解析失败时尝试用其他目录约束识别唯一有货款式。
5. **调度与冲突**　[schedule](../../agents/core/planning/tasks.py) 对所有未结束目标重新计算依赖。同一订单先改支付和地址，再处理会改变订单可修改状态的商品变更。取消与修改、退货与换货需要先 [解决冲突](../../agents/core/planning/conflicts.py)。不同订单可以跳过缺参目标。一个会话同一时间只展示一个操作，执行仍为串行。
6. **确认后执行**　[Controller.submit](../../agents/legacy/v7_controller.py) 核对唯一已展示操作、审批范围、操作号、订单和当前账户。真正提交经现有零售工具与存储层。获取匹配的执行事件后把相应任务置为完成。B 写入成功后立即重读快照，继续问 A 的取消原因。生成确认回执时保留这条经编译的追问。用户给出原因后会看见新的预览，还需要单独确认。
7. **没有进展时**　重复追问检测根据问题、任务、有效参数和状态工作，达到阈值后可转交模拟人工。这样可以避免部分无意义循环。转人工也可能提前结束原本有机会成功的对话。

该实验路径会绕过旧版串行角色协作和部分钩子，直接走本地零售处理器。原有服务中 MCP 和角色编排的性质不能自动套用到新路径。当前版本仍有基于英文规则的字段识别，任务文本中可能包含地址等模拟数据，未做生产级隐私留存治理。

## 可选的两步入口

本地实验副本的 FastAPI 应用新增 `POST /retail/intake`。它只接受用户标识和一种账户定位信息，生成新会话，调用正常的第一轮处理。API 拒绝已有会话号、操作号和任意业务指令字段。正常响应仅包含 `conv_id`、`matched` 和 `next_step`。绑定后再经原有 `POST /chat` 提交用户的实际请求。不能通过该入口触发已有预览的确认。

在已配置本地零售数据、模型和凭据的实验环境中使用英文配置。开关默认保留原状，测试数据只适用于隔离环境。下列命令在实验副本根目录的 cmd.exe 中运行，虚拟环境沿用同级原项目。

```bat
set RETAIL_MODE=true
set RETAIL_LANGUAGE=en
set RETAIL_SUPPORT_ENABLED=false
set RETAIL_SKILL_MODE=on_demand
set RETAIL_REQUEST_PLAN=true
set ORDERWEAVE_GUIDED_TOOLS=1
set ORDERWEAVE_SERVICE_V2=1
set ORDERWEAVE_TASKS_V3=1
set ORDERWEAVE_FLOW_V4=1
set ORDERWEAVE_COMPOSE_V5=1
set ORDERWEAVE_STATE_V6=1
set ORDERWEAVE_SEQUENCE_V62=1
set ORDERWEAVE_V7=1
python -m uvicorn api.main:app --host 127.0.0.1 --port 8027
```

[FastAPI 本地调试页](http://127.0.0.1:8027/docs) 在本地服务运行时可用。以下是合成测试库使用的演示字段。

```json
{"user_id":"client","identity":{"kind":"email","email":"alexa@example.test"}}
```

另一种输入使用姓名和邮编。保留邮编前导零。

```json
{"user_id":"client","identity":{"kind":"name_zip","first_name":"Alexa","last_name":"Frost","zip_code":"02110"}}
```

拿到 `matched=true` 后，第二次请求沿用相同用户与返回的会话号。

```json
{"user_id":"client","conv_id":"替换为返回的会话号","message":"Please cancel order #W1100001 because it was ordered by mistake."}
```

该订单只存在于测试夹具。可用以下离线测试完整复现两种输入、拒绝回填旧会话、展示预览和再次确认。测试以真实 SQLite 与脚本模型运行，不需要线上凭据。

```bat
python -m pytest tests/test_v7_controller.py -k intake -q
```

[HTTP 入口](../../api/retail_intake.py) · [服务集成测试](../../tests/test_v7_controller.py) · [分轮顾客模拟与计分](../../evaluation/harness/plan_challenge.py)

分轮实验将身份信息放到第一轮，第二轮原样重发整段用户原话，使用原服务的 `handle_turn`。分轮使用与同轮相同的 7 轮上限，用户用于办事的轮次少一轮。HTTP 入口在该实验之后新增，集成测试单独验证。没有将 HTTP 入口成绩等同于完整评测。

## 版本与复核

| 版本 | 本地 Git 提交 | 可核实范围 |
| --- | --- | --- |
| V7.2 | `630a61f` | 新的任务控制器、全量、A 组 |
| V7.3 | `207ecbf` | 多句和订单关联、B 组、A 复测 |
| V7.4 | `73f8d94` | 补参、调度、冲突、回执衔接、全量、C 组 |
| V7.5 | `900c45c` | 区分身份与收货信息、商品规格补充解析、D 组 |
| V7.6 | `703a2a4` | 修复邮箱识别回退、全量、D 复测、E 组、分轮对照 |

旧批次脚本文件的校验摘要对应 `5e45681` 时的评测程序。分轮对照使用新增 `--identity-first` 开关。原始模型记录、顾客脚本及临时数据库保留在本机运行目录，分发包只含脱敏数据、源码、合成单测和离线报告。实验副本沿用原项目许可与第三方声明。

[全量逐题比较](../../evaluation/harness/v7_compare.py) · [重复与身份诊断](../../evaluation/harness/v7_diagnose.py) · [模型对照](../../evaluation/harness/v7_experiments.py) · [分轮对照](../../evaluation/harness/v7_staged.py) · [离线报告构建](../../evaluation/harness/v7_report.py)
