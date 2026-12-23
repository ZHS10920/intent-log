# 012 v0.2 · D-05 由 Orca 启动真实开发 Agent

- 状态为 Verified，覆盖无模型探针、离线 CLI 和一次自然轮。D-05a 和 T-04a 的无模型探针见[实机记录和复现步骤](012-d05a-evidence.md)。2026-12-16，hanshi 明确批准 Spec 012 v0.2 的 D-05a 和 T-04a 并要求开始实施。D-05b～e、T-04b～c 已完成验证，T-04d 因自然轮已派修而未触发。[真实会话与费用证据](012-d05b-evidence.md)。
- 这是 [012 v0.1](012-orca-coordinated-delivery.md) 的增量修订，细化 D-05、T-04、AC-08。[v0.1 的验收](012-evidence.md) 仅覆盖受控脚本。D-01～04、AC-01～07 与 011 手动比较保持原范围。
- **无模型探针已完成。** 在同版 Orca 中证明指定工作区、终端、执行者能一一对应，并能在失联时停机。通过后才接模型。探针结果单列。

### 实测授权与预算（2026-12-16）

2026-12-16，hanshi 明确批准 Spec 012 v0.2 的 D-05b～D-05e 和 T-04b～T-04d，使用 Claude Code 接 DeepSeek Flash，按方案外发合成订单样本及必要信息，总预算 20 元，要求开始实施。已批准实验范围和预算内的请求、故障排查与重试由执行者直接推进。D-05a、T-04a 的零调用限制只适用于启动探针。以下调整已批准，不改变已验收的结果。

- **D-05b～d** 沿用下文的 Claude Code、隔离写入、适配器代提交、预算与停机契约。T-04b 作为进入实测前的离线回归，通过后连续进入 T-04c。不增加日常 Orca 权限，不使用个人订阅。
- **D-05e 的批准方案**。本项目已有 DeepSeek 配置，未验证凭据有效性。按 [DeepSeek 的 Claude Code 接入说明](https://api-docs.deepseek.com/zh-cn/quick_start/agent_integrations/claude_code/) 使用 `deepseek-flash`，限定 `https://api.deepseek.com/anthropic/v1/messages`。仅实验进程从环境读取 `DEEPSEEK_API_KEY` 用于认证。外发限合成订单任务、其生成文件和检查信息、必要的 CLI 系统与工具指令。禁止发送个人配置、仓库文档、真实业务数据或密钥正文。不得回退到其他提供商。选用此方案时替代下文的 Haiku 与美元提案，两份预算不能叠加。
- **T-04c、T-04d** 自然轮优先，未触发修复时才补一次受控迟到轮。两轮共用 20 元总上限。每轮最多 3 个初始会话、1 个 B 修复会话、24 次上游请求，每尝试不超过 6 次，重试计入。先保留额度才允许发出请求。按[官方价格表](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)的高峰未命中价每百万输入 2 元、每百万输出 8 元，[兼容接口说明](https://api-docs.deepseek.com/guides/anthropic_api/)指出部分 Claude Code 请求的实际输出上限可能高于请求值。因此按模型的完整上限保守预留，按 1,048,576 输入和 393,216 输出计算，每请求 5.24288 元，三路同时在途 15.72864 元。预留随结算释放，并发预留不足时等在途请求结算，额度用尽即停。按实际返回用量以高峰价核算费用上界，记录未知用量并停止新请求。开跑前复核价格、上限和工具兼容性，不能证明上界时不外发。

### 已完成的探针范围

只评 D-05a 和 T-04a。专用插件在隔离配置中使用 workspace:read、agent:launch、terminal:send 和启动钩子。用固定、无模型、无外网能力的占位程序回报终端关联和退出情况。每个成功场景至多启动三个初始进程和一个模拟修复进程。故障场景逐项执行，清理后才进入下一项。先用假 Host 验证拒绝路径，只有在证明漏钩也不会进入日常 CLI 后才加载到隔离实例。

本阶段不用真实模型密钥、不建计费网关、不修改现有插件权限。交付一张逐尝试对照表，列出工作区、三个来源的终端号、进程退出结果及未覆盖项。任一来源无法核对时给出复现，停止向真实调用推进。

## 问题与目标

人在独立 Orca 实例里选择一次订单任务。Orca 在 A、B、C 三个工作区各开一个新 Agent 终端。三个独立 CLI 会话自主编写文件。intent-log 在交付时发现不兼容，必要时只给 B 新开一次修复会话。面板能回答哪次尝试拿到了哪份材料，哪次交付通过，为什么花了这笔费用，还有没有进程在运行。

成功需同时具备三组证据。Orca 确实通过原生入口启动并绑定了会话，真实 CLI 自主产生候选，协调器对同一组冻结交付完成联合验收和执行清理。单靠终端标题、状态变为 idle 或脚本跑通均不足以满足 AC-08。

### 非目标

限本机、专用配置、一次性订单样本、单活、一种 CLI、一次 A 换版和至多一次 B 修复。不接日常项目或登录态，不读历史聊天，不恢复会话，不向现有终端模拟键入，不做 MCP、通用调度平台、自动合并或推送。保留交付时协调，不声称外部 CLI 每次推理都消费了最新上下文。

## 已核实的边界

| 事实 | 对设计的影响 |
|---|---|
| 本机 Orca 1.4.311。[Host 参数校验](https://github.com/stablyai/orca/blob/v1.4.311/src/shared/plugins/workers/plugin-host-api-workspace-methods.ts#L208-L222) 限已知 TUI agent，输入只有 workspaceId、agent 和可选 prompt。[启动绑定](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/host-api/plugin-host-workspace-method-bindings.ts#L143-L183) 可在提示送达前返回 terminalId | 插件不能直接传自定义命令、预算或模型参数。不能把启动返回当作已领任务。命令行的 model、effort、retry-launch 也不能直接套给 Host |
| [启动钩子](https://github.com/stablyai/orca/blob/v1.4.311/src/main/ipc/pty/spawn/spawn-agent-launch-plugin-hook.ts#L27-L70) 可改 command 和 env，覆盖多种启动来源，终端号可缺，恢复路径可绕过。[工作区列表](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/host-api/plugin-host-workspace-list.ts#L193-L216) 可能用 identity key，钩子可能给物理工作区键 | 必须实测同插件发起的启动是否经过钩子、两种工作区键的映射与终端号一致性。仅在隔离实例使用，不能按活跃窗口、名称或先后顺序猜测 |
| [预分配终端](https://github.com/stablyai/orca/blob/v1.4.311/src/main/runtime/terminal/launch/terminal-create.ts#L80-L115) 和 [PTY 环境](https://github.com/stablyai/orca/blob/v1.4.311/src/main/ipc/pty/runtime/spawn-preflight.ts#L141-L144) 提供核对 ORCA_TERMINAL_HANDLE 的可能。[关闭实现](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/host-api/plugin-host-terminal-method-bindings.ts#L90-L103) 明示本机可先返回。插件停用后[终端归属会丢失](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/host-api/plugin-opened-terminals.ts#L1-L9) | 独立核对执行进程退出，终端关闭只做清理。终端号只用于关联，不能充当认证凭据 |
| [当前 Node 入口](../plugins/orca/coordination.mjs#L13-L49) 只传 PATH、LANG 和一行启动参数。[Python 会话](../examples/orca_session.py#L63-L93) 把后续可读事件当取消信号。[插件进程环境](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/parent-process/plugin-worker-env.ts#L45-L94) 有白名单 | 不能沿用原管道回写启动回执，也不能假定 worker 能读取模型密钥。保留脚本入口，另设仅限实验的一轮进程 |
| [现有收件](../examples/orca_run.py#L74-L164) 直接建脚本任务，脚本掌握标准答案和时序。[修复区](../examples/orca_delivery.py) 在失败后才生成 | 分离执行与收件。真实模式禁用答案生成器和时序信号。修复 worktree 需重新解析 Orca 身份，不能沿用 B1 的 ID |

## 决策与备选

优先级由高到低为可证明的费用与停止边界、真实 Orca 身份、隔离范围、改动量。以下采用 D-05a 路径。

| D-05a 路径 | 原生启动 | 控制能力和代价 | 建议 |
|---|---|---|---|
| 直接 agent.launch 并发 prompt | 有 | 最简单，插件参数无法逐次指定执行限制，交互式进程和模型流量难核对 | 暂缓 |
| agent.launch 加专用启动钩子，执行受控的真实 CLI | 有，需探针实证 | 可以让 CLI 在放行前等待身份核对，控制其环境、材料、子进程和计费入口。钩子影响面大，需要隔离实例 | 首选验证 |
| terminal.create 在 Orca 终端运行相同 CLI | 只能证明 Orca 托管终端 | 可复用进程控制，缺少原生 agent.launch 证据 | 若钩子不可用，提交差异另审，不能标 AC-08 通过 |
| 给 Orca 提交小改动 | 需维护补丁 | 若实测缺少关联，优先补插件作用域启动标识、可查启动收据和退出回执 | 有复现后再评估，无上游提交授权 |

## 建议的运行契约

### 1. 先建立隔离边界

- 保留 [原插件](../plugins/orca/orca-plugin.json) 的 workspace:read。实验使用单独的开发清单、插件 ID、HOME、Orca 配置和样本根目录。仅额外申请 agent:launch 和 terminal:send，后者用于 terminal.close，权限本身也能输入终端，需明示。声明 agent.launch.before 并设 onError 为 deny。无需 terminal:read、agent:read、history:read、workspace:create 或 MCP。见 [Host API 权限与钩子](https://github.com/stablyai/orca/blob/v1.4.311/docs/reference/plugin-host-api.md)。
- 真实执行入口放在 experiments/。由本机明确启动的一轮 Python 实验进程从专用环境读取授权配置，复用事件日志、验证器和协调器。它负责收件、预算和唯一事件写入。插件只管交互、Host 调用及回执。通过本轮私有的本地 Unix socket 交换带版本、长度限制的白名单消息。目录仅本用户可访问，单连接认领，按轮换挑战值。凭据和原始材料均不进入面板或 Orca 命令行。
- 新样本不复用已跑过的 Git 历史，初始仅含 A1。禁用自动恢复、其他插件、自动启动脚本和个人配置。确认默认 CLI 路径在探针漏钩时也只能无害退出，不能使用已有登录或访问付费服务。独立 HOME 本身不能证明钥匙串、网络和文件隔离。预检失败就不启动。
- 单轮排他锁和一次性授权绑定版本、提供商、金额、失效时间、样本与运行编号。页面只能选择已准备的运行，不能传任意路径、命令、模型、提示或金额。重开只查状态，失联不自动续跑。

### 2. 每一次启动都先关联再放行

1. Python 在分配时冻结 run、owner、attempt、command_id、起点、分支、依赖序号、允许路径、任务清单摘要和截止时间。先落 launch_requested，消耗一次启动名额，再给 worker 发送 launch。每个 attempt 只允许一次有副作用的 Host 调用。相同请求复用状态，同标识不同内容停止。
2. worker 复核同一本机项目、工作区 ID、路径、分支与 Git 基线。每个工作区最多一个待启动项。调用 agent.launch 时省略 prompt。启动钩子仅同步查本轮登记表，核对已知 CLI、工作区和预分配终端号，替换为固定的受信启动器。钩子内不等 Host 返回。专用样本内缺失、歧义或重复一律拒绝。拒绝在非实验实例加载，绝不改写用户的其他启动。
3. 启动器先等待。协调器交叉核对钩子观察的终端号、Host 返回的 terminalId、启动器继承的终端号和实际工作目录。允许回执乱序。核对一次性挑战、活动租约和该工作区的 terminal.list，列表截断或身份不一致即停止。验证前不发材料、不发模型请求。绑定只证明受信本机实验链路，不抵御同一用户下的恶意进程。
4. 核对通过后，启动器从冻结快照准备限定目录，校验材料哈希并回 materials_received。以固定参数启动真正的 CLI，独立新会话，通过标准输入交任务。核对进程身份、实际请求及最终回执。终端不展示原始回复。确认完成的标志必须包含本次 attempt 和输入清单摘要。分别记录材料装配、执行器确认和模型调用证据，不写 checkpoint_delivered，不声称模型理解了内容。
5. 启动结果未知即撤销本次放行，关闭已确认属于本次的终端，禁止按新编号重试。不接管其他终端。上一轮遗留、身份不明或清理未确认时阻止再次付费启动。

### 3. 任务和交付

| 尝试 | 可见材料与任务 | 唯一允许交回 |
|---|---|---|
| A | A1 和迁移要求。查询参数改为 state，paid、pending 对应 settled、open，其余字段保持不变 | api_contract.json |
| B1 | A1、客户端函数约定和两组示例要求。不给 A2 或参考答案 | client.py、examples.json |
| C | A1 中的响应字段和金额格式约定 | formatting.py |
| B2 | 冻结 B1、实际发布的 A2、失败检查 ID、两条允许路径、修复后剩余额度 0 | 修订后的完整 B 文件组 |

按 [D2 任务定义](../domains/d2_api/__init__.py#L35-L79) 给要求，模型自主决定实现。CLI 只读写该尝试的隔离副本，无权访问 Git 元数据、其他 worktree、日志、验证器或凭据。不允许调用 shell、子 Agent 和外部工具。受信启动器在收到显式完成回执、进程正常退出后冻结文件。拒绝缺件、越界、链接、超限或材料改动。适配器仅按字节把候选交回指定工作区，代做带 Intent-Delivery 标记的 Git 提交，记录提交者为适配器。禁止补写、格式化或替换模型结果。该职责调整已获批准。

复用 [Attempt.collect](../examples/orca_delivery.py)、[发布入口](../intentlog/bundle_publication.py) 和 [迟到复检](../intentlog/late_delivery.py)。提交必须同时匹配有效回执、已冻结的文件哈希、分支、基线和标记。B1 按 A1 登记依据，不能改写成收件时的最新序号。仅在已经发布后复检失败，或同一首投在 A1 成功、A2 失败且命中授权路由时派修。B2 使用全新修复 worktree，等 Orca 唯一识别后再启动，超时停止。C 不等 B，不安排额外会话。

### 4. Claude Code 与受控计费入口

本机 Claude Code 路径指向 2.1.345，也能找到 Codex CLI。建议先验证 Claude Code 的非交互模式。在 Orca 终端启动由实验启动器监督的真实 Claude Code 子进程，用户能看到角色和进度，首轮不保留可接着对话的聊天记录。Codex CLI 的 [exec 模式](https://developers.openai.com/codex/cli/reference/) 也是候选，若优先目标变为复用日常 Codex 工作流，再单独验证其工具范围、会话和计费链路。两者不在同一轮混用。

- 根据 [Claude Code CLI 文档](https://code.claude.com/docs/en/cli-reference)，候选配置为 print、restricted、仅 Read/Write/Edit、不持久化会话、限定轮数和结构化完成回执。不依赖裸模式或指令文字限制权限。需要用本机版本验证组合、权限提示、配置继承和实际工具集。系统层另限文件访问和出站连接。隔离自检不通过就停止，不降级到无限制模式。
- 在 experiments/ 内启动同进程的临时本机计费入口。仅监听回环随机端口，按 attempt 区分短期授权，结束即撤销。CLI 只持本次入口凭证，不能拿到上游密钥。真实 API 密钥只从该 Python 进程的专用环境读取。按[官方网关说明](https://code.claude.com/docs/en/llm-gateway)指定唯一目的地和凭证，并独立验证没有直连、订阅或其他账户回退。禁止把凭证传给 Orca、写进命令行或事件。
- 只准指定提供商、指定模型的普通文本推理和本地工具。禁止额外计费工具、外部检索、重定向、模型回退、后台服务及未识别的计费选项。只发送合成订单任务及文件和 CLI 必需的系统及工具描述。请求、回复、终端原文仅可在内存中处理，无请求体日志，不保留 CLI 历史或原始调试文件。无法满足外发范围则不接通。
- 现有 [PhaseBudget](../experiments/local_repair_sweep.py#L29-L94) 有预留、结算和未知用量留账的做法。其旧模型价格及 token 假设不适用。Claude Code 的 max-budget-usd 在 print 模式以估算值检查，可能超出，只做第二层保护。每个上游请求包括 CLI 重试都需先串行核算并持久记录预留。已结算费用加未结预留加本次最坏费用超过上限即拒绝。同一 attempt 最多一个在途请求，禁止网关自动重发。中断、流缺尾或用量不全时保留预留、停止新请求、标费用未知。
- **已放弃的备选，不可执行。** 优先验证 [Claude Haiku 4.5 固定版本](https://platform.claude.com/docs/en/about-claude/model-deprecations) `claude-haiku-4-5-20251001`。按[模型上限](https://platform.claude.com/docs/en/models/overview)和[直接 API 标准价格](https://platform.claude.com/docs/en/about-claude/pricing)，示例保守预留按 200,000 输入全部以 2 USD/百万计入最高缓存写价，64,000 输出以 5 USD/百万计，每请求 0.72 USD，三路同时预留 2.16 USD。首轮建议最多 **3 USD 的 API 用量**、最多 24 次上游推理请求、每尝试最多 6 次，任一上限先到即止。实际支出按用量结算。计费单位为 USD，不复用旧实验的人民币金额或汇率。开跑前须重新核对模型可用性、单价、缓存分类、上下文限额与附加费用，无法证明上界就不启动。结算按实际分项用量，不把预留当花费。

### 5. 终止与证据

- 建议单轮 600 秒，单次关联 20 秒，单个 CLI 180 秒，修复工作区发现 30 秒。每次取剩余总时长和本阶段限额的较小值。真实模式不继承脚本的 120 秒超时和 Node 的 1.4 秒强杀策略。
- 主动取消、超时、启动不明、缺失材料、额度不足或 worker 失联时，先关接收和模型入口，撤销本轮授权，再停止所属执行进程。启动器持有独立进程组和短租约，控制连接关闭或租约过期自行回收，先请求退出，5 秒后仅强制停止已确认归属的残留进程组。绝不按进程名、活动焦点或整个工作区关闭。停用不能依赖 Orca 给 worker 的退出宽限期。
- 正常交付后同样核对退出状态、没有存活子进程、用量结清和本次终端清理。仅在 Host 仍授权时按自有 terminalId 关闭，核对列表。失去归属、无法确认退出或费用未知，面板明确显示待核查，保留证据和样本，不自动重派或显示成功。断电缺终态仍沿用未知语义。
- Python 追加启动、身份关联、材料回执、请求预留与结算、候选冻结、退出和停止结果，关联 run、attempt、命令、工作区、终端、版本哈希、耗时、原因码和人工干预次数。复用既有发布事件与 Git 引用，不建第二份状态表。成功前必须把执行清理纳入联合验收的前置条件。异常路径封闭后只允许追加清理证据再写唯一终态。面板状态从事件投影，未知和检查失败分开显示。

## 验收与实施顺序

AC-08 子项继承 v0.1 全部条件。AC-08a～e 的覆盖与限制见[验收记录](012-d05b-evidence.md)。

| ID | 通过标准 | 证据 |
|---|---|---|
| AC-08a | 原生入口在三个指定工作区和新修复区能关联唯一终端与实际进程。回执乱序、缺失、重复、换工作区、漏钩、错误句柄不执行模型 | 假 Host 和独立 Orca 的无模型探针，含一次非目标工作区对照 |
| AC-08b | 独立 CLI 只能改允许目录，不能写 Git、修改验证器、读取参考答案或直连计费端。确认任务清单与交回材料匹配，代提交没有更改候选 | 本机 CLI 配合本地模拟响应，越界、链接、缺件、伪造回执和篡改测试 |
| AC-08c | 并发预留不超限，流中断和重复请求不漏记，计费未知即停。没有凭据、提示、终端原文或原始回复落盘 | 假时钟、模拟请求与用量、出站和日志核查 |
| AC-08d | 关闭面板继续运行，取消、进程丢失、插件卸载和宿主退出后没有孤儿执行或新计费。迟到交回无效，未证实清理不能判成功 | 受控挂起、丢回执和真实宿主停用，独立检查存活进程、终端和计费入口 |
| AC-08e | 三个独立 Agent 自主产出真实候选，自动收回、按 AC-03～06 处理并通过固定组合验收。记录实际调用和人工干预，人工改文件不计自主成功 | 核对真实进程、付费请求用量、任务摘要、Git 差异和 SQLite 引用。自然轮与人为控制时序分列 |

| 任务 | 前置决策 | 验证与停止条件 |
|---|---|---|
| T-04a 原生可行性探针 | D-05a 和隔离权限 | 先写 AC-08a、d 假 Host 失败测试，再在专用 Orca 用无模型占位进程验证关联、第四工作区发现、回执丢失及停机。0 模型调用、0 USD，无真实 CLI 推理或上游连接。若启动钩子或身份关联不成立，停在这里，交付复现 |
| T-04b 真实 CLI 离线演练 | a 通过，批准 D-05b～d 的离线部分 | 先写 AC-08b～d 故障测试，再接受限 CLI 和全本机假响应，验证启动、编辑、收件、预算、停机。0 云端请求、0 USD。原生启动和模型效果分开报告 |
| T-04c 自然时序小试 | a、b 通过，已批准 D-05e | 一轮，3 次初始启动和至多 1 次 B 修复，默认不加等待信号、不替写文件、不重跑失败轮。核对 AC-08e |
| T-04d 受控迟到补测 | 仅当自然轮未触发修复且共用预算允许 | 另轮暂存已交回的 A2，待 B1 在 A1 被接受后发布 A2，记录人为延迟。不能把脚本结果或强制时序记作自然修复。未跑则保留覆盖缺口 |

各阶段先跑关联失败用例。回归包括 `python3 -B -m unittest discover -v`、`node --test plugins/orca/tests/*.test.mjs`、`orca plugin test plugins/orca` 和 `orca plugin check plugins/orca`。实验清单另跑 validate、inspect、test 和 check。只做本地开发加载，回退时撤销一轮授权、核实退出、卸载实验插件，清理本次配置和工作区，保留脱敏证据。原插件无需迁移。

## 决策记录与实施门槛

| 决策 | 建议和影响 | 风险及可逆性 | 状态 |
|---|---|---|---|
| D-05a | 单独实验插件，原生启动钩子，受限新增 Host 权限。先验证 T-04a | 高。钩子范围广，隔离实例可撤回 | 已批准，限探针 |
| D-05b | Claude Code 先行，真实 CLI 在 Orca 终端受监督运行。首版不开放交互接管 | 中。可以换成 Codex，需重新验证 | 已批准 |
| D-05c | CLI 负责写文件和明确交回，可信适配器代提交。用户如要求 Agent 自行操作 Git，需另审写权限 | 高。提交职责可改，需重测隔离 | 已批准 |
| D-05d | 一轮实验进程负责预算和控制通道，独立租约管退出。禁止借用日常账户 | 高。隔离、回执、停止均为开跑门槛 | 已批准 |
| D-05e | DeepSeek Flash，仅授权合成订单与必要信息，共 20 元 | 高。真实费用和外发不可撤销 | 已批准 |

T-04a～c 已完成。未通过离线验收不得外发。若必须保留日常交互式聊天或要求原生会话内逐轮注入消息，需要重新评估启动与回执契约。

## 变更记录

- 0.2 草案，2026-12-16。补充 D-05 原生启动、授权、材料回执、费用、停止和分阶段验收，未实施。
- 2026-12-16，批准并完成 D-05a、T-04a。原生启动与三路终端关联通过，卸载后残留 shell 的问题已复现、修复和复验。T-04b～d 未启动。

- 2026-12-16，批准 D-05b～e、T-04b～d。自然轮自动修复一次并通过联合检查，按条件跳过 T-04d。预算、限制及实机记录见[验收证据](012-d05b-evidence.md)。
