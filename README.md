# CartPact · 多轮电商客服 Agent

一次对话可以涉及多个订单。CartPact 分开记录每笔请求、退款方式和确认结果。顾客改变其中一项，其他订单仍可继续处理。

[**在线查看订单流程**](https://soccergreat627-sys.github.io/cartpact/console/)　·　[确认与撤回](https://soccergreat627-sys.github.io/cartpact/console/#consent)　·　[本地实时沙箱](#local-console)　·　[评测报告](https://soccergreat627-sys.github.io/cartpact/)　·　[当前架构与对照实验](reports/semantic.md)　·　[English](README.en.md)

[![三笔订单的处理步骤与第 6 轮状态](assets/task-lab.png)](https://soccergreat627-sys.github.io/cartpact/console/)

## 怎么看这次回放

[案例 30](https://soccergreat627-sys.github.io/cartpact/console/)默认停在第 6 轮。充电宝订单已取消，运动鞋等待选择退款方式，平板从换新改为退货。选择左侧步骤或切换轮次，可以看每笔订单如何变化。

- **查看本轮执行记录**可核对这轮预览、提交了哪些操作。**版本对比**可查看 V9.4 和 V10.2 的两次独立运行及整体评测结果。
- [确认与撤回](https://soccergreat627-sys.github.io/cartpact/console/#consent)展示第一笔已取消后，顾客对第二笔作出不同决定的结果。
- [对话回放](https://soccergreat627-sys.github.io/cartpact/console/#replay)提供交易核对步骤、数据快照和模型调用详情。

在线版读取实验记录，支持 4 组版本对照、2 条授权分支和 6 段会话回放，无需密钥。前两项使用 CartPact 本地实验。6 段会话中 1 段来自 V10，另 5 段来自上游基础服务。要输入新请求，请使用[本地实时沙箱](#local-console)。

## 命令行对照回放

用 Python 3.12 标准库即可回放，无需 API Key、Docker 或下载数据集。

```bash
git clone https://github.com/soccergreat627-sys/cartpact.git
cd cartpact
python demo.py --task 30
```

- 左侧 V9.4 连续三轮追问相同冲突，最后转交，零提交。
- 右侧 V10.2 为三项诉求分别建任务。第 5 轮先取消订单。顾客选择把无法原样换新的平板改为退货，系统随后分别确认退款方式，在第 9、12 轮申请两笔退货。
- `Preview` 只表示展示，`COMMIT` 表示沙箱已写入。回放使用两次独立生成的对话，只读已记录的结果，不调用模型。

把题号换成 0–113 的任意整数。加 `--pair native` 可查看原生浮点计价下的对照。也可在浏览器直接打开 [reports/plan-v10.html](reports/plan-v10.html) 的本地副本。

## 实时请求怎样变成交易

实时沙箱的「处理方式」可选 **语义规划（实验）**、V10 对照或基础服务。当前智谱模型默认选择 V10，原因是语义规划在自由对话中完成的目标操作更少。在线演示和 CLI 仍回放历史实验。[架构说明和评测明细](reports/semantic.md)列出了两者各自能复现的内容。

```text
用户原话 → 身份核验 → 模型提出结构化任务 → 程序校验订单、商品和参数
                                           ↓
                   逐笔提交 ← 用户确认 ← 展示一笔预览 ← 任务排序
                       ↓
                    回执对账 → 重新读取库存和订单 → 处理下一笔
```

| 设计问题 | 实现与代码 |
| --- | --- |
| 一句话里有多笔订单，后面还会改口 | [模型输出契约](agents/semantic_plan.py)限定任务和字段。[会话清单](agents/semantic_queue.py)按动作和订单合并补充信息，保留独立任务与已完成记录。 |
| 用户只说“之前那个”，可能指多笔订单 | [控制器](agents/semantic_controller.py)在缺少明确目标时另行解析订单指代，隐藏第一次猜测。两次不一致时询问订单号。 |
| 改商品后可能锁单，用户又想先改地址 | [交易调度](agents/transaction_queue.py)优先处理同单地址、支付方式。取消与同单修改互斥，独立订单可先处理。 |
| 模型可能给出错误商品、地址或支付方式 | [参数编译](agents/semantic_compile.py)只从已核验账户、订单、目录及用户提供的信息生成预览。缺少必要信息时集中追问一项。 |
| 怎么防止一次确认改两笔订单 | [授权判断](agents/semantic_consent.py)核对当前账户、完整预览和当前消息。[提交边界](agents/transaction_boundary.py)检查待办与操作号，业务库再核验版本及参数。 |

实时交易在同一会话里串行执行，入口可接 LangGraph。基础服务仍提供角色图、MCP 和工具循环。下面的历史指标只衡量对应控制器，不用于推断多智能体并行的收益。

## 评测结果

[新架构的四轮实测](reports/semantic.md)使用同一款 GLM。第四轮固定脚本中两条路径都通过 10/24，复杂依赖场景从 V10 的 0/6 提升到 4/6。另取历史 20 道多任务题进行自由对话，V10.2 通过 2/20，语义路径通过 0/20，仅匹配 2/51 笔参考操作。语义路径仍处在实验阶段。

### 历史全量基线

τ² Retail 共 114 题，其中 44 题至少有两笔参考操作。客户、客服和适用的语言裁判均用 `glm-4-flashx-250414`，按分记账，每题最多 24 轮。

| 指标 | V9.4 | V10.2 |
| --- | ---: | ---: |
| 多任务整题通过 | 3/44 | **7/44** |
| 匹配的参考操作 | 33/116 | **60/116** |
| 额外或参数不匹配的提交 | 16 | **10** |
| 多任务客服模型调用 | 352 | **265** |
| 全量整题通过 | 27/114 | **28/114** |

多任务多通过 4 题，其他题净回退 3 题。按 τ² 原生浮点计算时，V9.4、V10.1 和 V10.2 分别通过 **28、37、35** 题，多任务分别通过 **4、11、10** 题。两种金额格式分组比较，不把最高单次成绩用作当前版成绩。

每批每题只跑一次，题目参与过开发。原始判分保留了参考操作异常的题，按异常全判失败时，V10.2 原生浮点为 31/114。另设 24 场封存脚本，真实服务模型从 6 场通过提升到 9 场，其中 6 场复杂依赖仍未通过。见 [结果与局限](reports/plan-v10.md)、[固定输入消融](reports/plan-v10-ablation.json) 和 [逐题需求披露分析](reports/plan-v10-disclosure.md)。

<a id="local-console"></a>

## 启动本地控制台

在项目根目录使用 Python 3.12、uv 和 Node.js 20 或 22。仅查看内置回放可以跳过模型配置。

```bash
uv sync --frozen
cd web
npm ci
npm run build
cd ..
uv run python -m api.web_console
```

浏览器打开 [127.0.0.1:8010](http://127.0.0.1:8010/)。如需实时对话，先停止服务，执行 `uv run python -m evaluation.prepare_assets --download` 准备 τ² 沙箱。将以下字段写入根目录的本地 `.env`，保留密钥在自己机器上。也可使用[基础服务指南](README.zh-CN.md)中的 Anthropic 兼容配置。

```dotenv
LLM_MODEL=glm-4-flashx-250414
ZHIPU_API_KEY=
RETAIL_SEED_PATH=./data/retail-assets/db.json
RETAIL_POLICY_PATH=./data/retail-assets/policy.md
```

填好自己的智谱密钥后，重新运行 `uv run python -m api.web_console`。点「实时沙箱」→「一次取消两笔订单」。检查英文示例并发送。看到预览后，先「填入确认」并发送，等第二笔预览出现，再「填入撤回」并发送。模型回复可能因运行而异。控制台使用中文界面，实时场景使用英文。每次会话使用独立的 SQLite 沙箱，消息会发送给模型服务，调用会产生费用。GLM 在同一会话根目录共享 500 万 token 的用量上限，界面费用按实验费率估算。

试用新架构时，在首次发送前选择「语义规划（实验）」。已有会话请先处理待确认项，再点「新建会话」切换。要指定站点默认值，在本地 `.env` 中只需写一行 `CARTPACT_PROFILE=semantic`，也可用下表中的其他配置。

| `CARTPACT_PROFILE` | 用途 |
| --- | --- |
| `semantic` | 模型解析意图，程序生成预览和核对提交，无需开启旧实验开关。 |
| `v10` | `glm-4-flashx-250414` 的 Web 默认值。复跑 V10 的英文规则控制器。 |
| `classic` | 使用基础角色图或单 Agent 工具循环。 |

显式配置优先。未指定配置时，已有的旧实验开关仍然生效。可在每轮日志的 `response_guard.v7.path` 检查交易控制器，`v7` 是沿用的日志字段名。

[![确认与撤回的订单状态对照](assets/approval-trial.png)](https://soccergreat627-sys.github.io/cartpact/console/#consent)

## 复现与开发

前端目录 `web/` 安装依赖后，运行 `npm run test:stories` 核对四组案例的 86 轮记录以及确认与撤回的两条分支。运行 `npm run build:pages` 生成只读演示，输出位于 `web/dist-pages/`。发布到 `docs/console/` 时请保留 [许可证汇总](docs/console/licenses.txt)。

```bash
# 标准库即可运行
python -m unittest discover -s tests -p test_demo.py
python -m evaluation.harness.v10_report

# 安装项目依赖后，在虚构订单上跑真实服务逻辑，使用固定模型回复
uv sync --frozen
uv run python -I -B evaluation/harness/v10_regress.py multi --root . --out replay-v10-multi.json
uv run python -m pytest -q tests/test_semantic_controller.py tests/test_semantic_consent.py tests/test_runtime_profile.py
uv run python -I -B evaluation/harness/semantic_bench.py offline --root . --panel full --out semantic-offline.json
```

回归输出文件必须使用新名字。完整在线复评需要单独准备运行资产和模型凭据，会产生费用。详见 [运行条件与开关](reports/plan-v10-guide.md)、[服务与 Web 控制台](README.zh-CN.md)、[历史实验索引](README.lab.md) 和 [英文服务指南](README.en.md)。

## 项目来源与许可

CartPact 基于 [OrderWeave](https://github.com/zaughterCoding/OrderWeave/tree/f8437c73f624a3968f2ccb049db22f708edec397) 开发，沿用服务框架、工具与两阶段确认机制。此项目的扩展集中在跨轮任务管理、逐笔授权、执行调度和评测复核。详见 [来源与改动说明](PROVENANCE.md)、[MIT 许可](LICENSE) 和 [第三方声明](THIRD_PARTY_NOTICES.md)。
