# CartPact V8.1 语义规划与执行链路

[完整结果](plan-v8.md) · [逐题筛选](plan-v8.html) · [V7 原有确认链路](plan-v7-design.md)

## 从取消一笔订单开始读

假设一名顾客说“取消我昨天买的杯子，买错了”。这段话能表达意图，还不能直接变成写库参数。例如同一笔订单里可能还有一只碗。即使用户真的买错了杯子，取消整张订单也会影响那只碗。

| 入口 | 这一步负责什么 | 可以观察什么 |
| --- | --- | --- |
| [RetailService](../../agents/retail_agent.py) | 按开关选择控制器，保留原有授权与响应校验 | 旧日志字段 `response_guard.v7.path` 在实验中为 `v8` |
| [Controller.run](../../agents/legacy/v7_controller.py) 与 [identify](../../agents/core/identity/projection.py) | 找到本人明确提供的邮箱或姓名及邮编，交给查询工具核验。未绑定时只保留有界的请求线索 | `identity` 和 `identity_retry` 均不能提交 |
| [World、Queue](../../agents/core/planning/world.py) | 把已绑定账户的订单、商品和支付方式映射为短编号，恢复已有任务及追问位置 | 顾客原话、上轮问题和候选清单分别输入模型 |
| [SemanticController.decide](../../agents/legacy/v8_controller.py) | 先处理等待确认的操作。其他轮次尝试处理已完成操作的追问、信息查询或重新规划 | `proposed` 是模型给出的行数，`accepted` 包含重新关联旧任务，不能直接当作新增任务数 |
| [normalize、choose](../../agents/core/planning/navigation.py) 与 [absorb](../../agents/core/planning/resolver.py) | 对齐动作和订单状态，结合订单号、商品名、相对价格等证据消歧。按目标区分取消原因，撤销过的任务需要新证据 | `open` 可处理，`blocked` 有依赖或冲突，`waiting` 等本次确认 |
| [compile_goal](../../agents/core/planning/compiler.py) | 重查账户、目标状态、数量和参数。局部取消先问是否取消整单 | 缺字段返回 `Need`，对话里的 `slot` 记录追问类型 |
| [dispatch](../../agents/legacy/v8_controller.py) | 遍历可办任务。一个任务缺字段时仍可处理其他独立任务。每次最多展示一笔新预览 | 工具调用使用 `allow_execute=False`，预览仍未写入订单 |
| [Controller.submit](../../agents/legacy/v7_controller.py) | 关联上次展示、确认决策、待办号、任务和绑定人。由原存储层核验执行并重读事件 | `receipt` 标识已核实的提交。下一笔操作必须重新确认 |

用户回答“对，取消整单”解的是商品范围问题。若此时才首次生成明细，还要等用户看过明细后的独立确认。取消成功后，用操作号查到执行事件才算做完。出现拒绝、修改或过期，状态分别进入撤销、修订或失效分支。历史记录可以解释前因，不能给下一笔操作授权。

## 两类更容易暴露问题的请求

**“把耳机换成另一款”。** 先区分待发货改规格和已送达换货。[商品规格](../../agents/core/catalogue/specs.py) 区分现有商品的描述和目标要求。[在售目录](../../agents/core/catalogue/inventory.py) 在同商品、不同规格、有库存的范围内校验。明确颜色后再按价格排序。有多个可能选项时，语义模型可以提议候选，程序检查编号、价格和库存。只有“另一款”时需要先问目标规格。程序不能保证所有偏好都被正确理解，尤其在一条消息含有多件商品、软偏好和条件分支时。

**“我还想退一件，有没有更省钱的办法”。** 退换同一单互斥时，[报价模块](../../agents/core/catalogue/comparison.py) 依据实付价和在售版本计算估算金额。选择操作只解除冲突。实际退款以业务系统为准。顾客如果再问已办进度，[退款回执](../../agents/core/reads/receipts.py) 与 [改规格回执](../../agents/core/reads/aftercare.py) 读取会话事件及当前订单，避免将估算金额说成已到账。地址复制走 [地址解析](../../agents/core/planning/destinations.py)，原付款卡、礼品卡余额和在售规格查询走 [只读问答](../../agents/core/reads/answers.py)。

## 怎样验证一条链路

以下命令在实验仓库根目录的 Windows CMD 中执行，沿用本机已有的 Python 环境和零售资源。用例使用合成账户、真实 SQLite 存储和可控的模型输出，不消耗在线额度。

```bat
python -B -m pytest -q tests/test_v8_controller.py tests/test_v8_navigation.py
```

建议先读 [跨单确认和撤销测试](../../tests/test_v8_controller.py)，再读 [报价、订单状态和规格测试](../../tests/test_v8_navigation.py)。先看提交前业务快照是否变化，再看确认后新增了哪些事件。控制器实验继承 V7 的英文零售入口。按 [原有本地启动配置](plan-v7-design.md) 在启动命令前再加入 `set ORDERWEAVE_V8=1` 即可启用。停用 V8 后仍可走 V7。原始项目和实验仓库的默认路由保持原样。

## 实验边界

运行代码只读取当前会话、授权后的账户及目录。题号、参考动作、参考数据库和裁判结果仅供评测端使用。评测工具独立检查批次配置、逐题结果、操作记录和文件指纹。报告中的 61 题按 V7.6 的历史状态预先冻结。一道题即使在 V8 下连身份都没查到，也留在这组分母中。诊断中的“绑定正确”以评测端参考账户为依据，实际客服没有这个标签。

V8.0 和 V8.1 对应两个独立代码快照。V8.1 开发时看过部分 V8.0 失败记录。题库用于开发，比较反映本地回归结果。模拟用户会根据模型回复改变后续对话，单次成对评测不能把每个涨跌都归因于某一行代码。
