# Orca 插件接入 intent-log 的可行性

2026-12-16 · 调研记录，未批准新行为。分析基于 [Orca v1.4.311](https://github.com/stablyai/orca/releases/tag/v1.4.311) 的 Host API 1.10 和 intent-log 当前工作区（含未提交文件）。仅核对源码、文档及已有 SQLite 归档。没有启动 Orca、Agent、模型或插件，也没有验证实际安装包。

## 结论与首选切入点

可以用插件交付。建议先支持**一个本机项目中，由用户选定的几份 Git 交付，在一次上游换版后是否仍能一起通过检查**。Orca 提供面板、工作区和启动 Agent 的能力。intent-log 持有交付版本、决定、校验与修复责任。第一版用显式操作划定交付边界，避开对任意 Agent 内部循环的假设。

| 想要的体验 | 可行路径 | 保证范围 |
|---|---|---|
| 查看一次历史交付 | 沙箱 HTML 面板手选脱敏 JSON，或受信 worker 调本地 Python 读取归档 | 只解释现有证据。010 仍是草案，尚无可直接调用的正式解释命令 |
| 判断三份实际交付能否共存 | 受信 worker 选定本地 worktree 与提交，Python 适配器冻结内容并调用领域检查 | 可以评价所选快照，不能保证之后的分支头、PR 或合并结果 |
| 只让失败的一方重做 | 复检失败后用户确认，由 worker 在明确的工作区启动一个新 Agent，显式交回候选 | 需要补接运行生命周期、请求关联和提交校验；不依赖 Orca 实验性编排 |
| Agent 自助领取变化、提交候选 | 可选插件 MCP 服务 | 自愿调用。需要额外证明请求来自哪个执行者，不保证每轮都会调用 |
| 所有原生 Agent 在每次推理前必定消费最新依赖 | 公开插件接口不足 | 需能控制模型请求的适配器，或宿主和 Agent 提供新的同步边界；单改 Orca 终端层也未必足够 |

## 逐条核对 Orca 的调用链

### 1. 插件入口与权限

- [manifest v2](https://github.com/stablyai/orca/blob/v1.4.311/src/shared/plugins/manifest/plugin-manifest.ts#L131-L179) 支持 `execution: trusted-worker`、`main`、`pluginApi: 1` 和贡献项。可从官方 [worker-panel 清单](https://github.com/stablyai/orca/blob/v1.4.311/examples/plugins/hello-worker-panel/orca-plugin.json) 与 [worker 入口](https://github.com/stablyai/orca/blob/v1.4.311/examples/plugins/hello-worker-panel/worker/main.mjs) 起步。开发目录可本地加载，无需发布到商店。
- 面板调 `plugin.request` → 本插件的 `orca.panels.handle` → worker → 本机 Python。反向用 `orca.panels.post` 发刷新提示，重新打开面板时重查当前投影。[面板协议](https://github.com/stablyai/orca/blob/v1.4.311/docs/reference/plugin-authoring.md#L244-L292) 限制输入 64 KiB、返回 1 MiB、默认 30 秒、最多 120 秒，关闭面板会取消请求。长任务应快速返回运行标识，单独查进度。不要传原始终端、源码或整库。
- [沙箱面板](https://github.com/stablyai/orca/blob/v1.4.311/docs/reference/plugin-authoring.md#L104-L117) 支持文件选择器；只展示用户选择的 JSON 可以免 worker。要自动访问本地 Git 与 Python，就需要用户信任 worker。[环境过滤](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/parent-process/plugin-worker-env.ts#L45-L94) 和 [运行位置](https://github.com/stablyai/orca/blob/v1.4.311/docs/reference/plugin-authoring.md#L212-L242) 表明它能用 Node 内置模块，拥有当前用户的本机文件权限。Manifest capabilities 只约束 Host API。不能从当前 worktree 自动加载可执行的 Python、验证器或任意命令。建议使用预先确认的解释器、组件路径与固定参数，禁用 shell 拼接。
- [公开 API 注册表](https://github.com/stablyai/orca/blob/v1.4.311/src/shared/plugins/workers/plugin-host-api.ts#L27-L43) 与 [方法列表](https://github.com/stablyai/orca/blob/v1.4.311/docs/reference/plugin-host-api.md#L11-L56) 中没有通用运行时 RPC 或 Run/Task/Dispatch 管理方法。[agents.list 绑定](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/host-api/plugin-host-method-bindings.ts#L185-L213) 取得的是工作区 Agent 投影，任务标题不能充当派工 ID。需要原生监督任务时，可另测受信 worker 调用 [Orchestration CLI](https://orca.dev/docs/cli/orchestration) 的 JSON 输出、调用者身份及权限。文档仍标实验性，不能预设插件拥有协调器身份，也无需读写 Orca 私有数据库。

### 2. 如何找到执行者，如何知道它完成了

| 路径 | 源码事实 | 接入判断 |
|---|---|---|
| [workspace.list 与 project.list](https://github.com/stablyai/orca/blob/v1.4.311/docs/reference/plugin-host-api.md#L226-L240) | worker 可取 ID、hostId、路径、分支，结果可能截断 | 只绑定明确选中的本机 Git 工作区。保存项目、工作区和 owner 映射，重新解析并核验路径与仓库；缺失、跨机、歧义时停止 |
| [workspace.created / agent.status.changed](https://github.com/stablyai/orca/blob/v1.4.311/docs/reference/plugin-host-api.md#L394-L404) | 事件中的 workspaceListId 对应列表 ID，terminalId、sessionId 等可缺失；workspace.changed 描述焦点和终端变化 | 不能用焦点推断负责人，也不能把 workspace.changed 当文件变化。状态仅刷新 UI，缺失映射时不派工 |
| [状态转发](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/runtime/plugin-runtime-binding.ts#L154-L215)、[事件队列](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/parent-process/plugin-worker-event-window.ts) | 无监听者会丢弃事件，队列有上限 | 不用 Orca 通知补造决定、确认消费或实现 exactly-once。重复通知不扣第二次修复额度 |
| [agent.launch 绑定](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/host-api/plugin-host-workspace-method-bindings.ts#L143-L183) | 在指定 worktree 启动后台终端，可能先返回 terminalId，提示词仍在投递，失败可能只记日志 | 按修复任务预先分配尝试标识，等待独立回执或人工提交。超时标未知，先查已有尝试再重试 |
| [agent.resume](https://github.com/stablyai/orca/blob/v1.4.311/docs/reference/plugin-host-api.md#L338-L344)、[terminal.sendText](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/host-api/plugin-host-method-bindings.ts#L199-L213) | resume 参数没有新 prompt；sendText 校验终端属于当前活动工作区 | 首版启动一个新的修复会话。后台切换焦点或向旧终端模拟键入不可靠 |
| [驻留条件](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/workers/worker-admission/plugin-resident-worker.ts#L9-L17)、[时间限制](https://github.com/stablyai/orca/blob/v1.4.311/src/shared/plugins/workers/plugin-host-protocol.ts#L115-L122) | 普通 worker 空闲约 5 分钟可被回收；有 main 且提供 hooks 或状态栏项才自动常驻；退出宽限 2 秒 | 历史查看按需启动。若有长运行，状态栏显示待处理修复并让 worker 驻留；进程退出依旧可能中断。缺终态显示未完成，不承诺断点续跑 |

### 3. 为什么不能透明实现 008 的检查点

[终端输入路径](https://github.com/stablyai/orca/blob/v1.4.311/src/main/runtime/terminal/input/terminal-send-plugin-hook.ts#L109-L142) 的 `agent.prompt.before` 处理 Orca 提交的启动、派工等提示，排除用户手动输入。终端里的 Agent 收到一次提示后可以连续发出多次模型请求。[钩子定义](https://github.com/stablyai/orca/blob/v1.4.311/src/shared/plugins/events/plugin-hook-payloads.ts#L172-L211) 还说明会话恢复绕过启动钩子，编辑器保存钩子只覆盖显式保存。

[工具钩子处理](https://github.com/stablyai/orca/blob/v1.4.311/src/main/agent-hooks/tool-events/agent-tool-plugin-hooks.ts#L28-L64) 对 after 直接通知返回。before 只有 Claude 且带指定决策标记才等待。[各客户端差异](https://github.com/stablyai/orca/blob/v1.4.311/src/main/agent-hooks/README.md#L93-L111) 确认 Claude Code POSIX 脚本可等待，超时或链路出错仍可能放行，Codex 丢弃回复。单个钩子的拒绝策略无法补足调用方未等待的路径。

因此，收到事件、成功投递提示、MCP 返回了上下文、上下文已装进下一次模型输入，是四种不同强度的证据。现有 [CheckpointHost](../intentlog/checkpoints.py) 在宿主控制的 `model_step` 前组装输入，不能把整个外部 Agent 会话包成一次回调就宣称满足 AC-05/06。也不能将提示发送时间换算成 `based_on_seq`。

### 4. MCP 适合什么

[声明格式](https://github.com/stablyai/orca/blob/v1.4.311/src/shared/plugins/contributions/plugin-mcp-server-contribution.ts#L11-L76) 从 Orca 1.4.276 支持 `contributes.mcpServers`，支持 URL 或 stdio command/args/env。[已批准插件同步](https://github.com/stablyai/orca/blob/v1.4.311/src/main/plugins/contributions/plugin-mcp-server-sync.ts#L25-L48) → [主机服务清单](https://github.com/stablyai/orca/blob/v1.4.311/src/main/mcp-servers/mcp-plugin-server-sync.ts#L90-L140) → [终端适配](https://github.com/stablyai/orca/blob/v1.4.311/src/main/mcp-servers/terminal/terminal-mcp-adapters.ts#L152-L186) → [Codex 参数构造](https://github.com/stablyai/orca/blob/v1.4.311/src/main/mcp-servers/terminal/codex-terminal-mcp-args.ts#L69-L111)。配置可能被跳过，应实际检查工具是否可见。[会话生效规则](https://github.com/stablyai/orca/blob/v1.4.311/docs/site/content/docs/agents/mcp-servers.mdx#L9-L15) 规定已有终端需要重启才能获得新配置。

重要边界在 [工作区范围定义](https://github.com/stablyai/orca/blob/v1.4.311/src/shared/mcp-servers/mcp-servers.ts#L15-L39)。MCP 分配按仓库或文件夹，同仓库三个 worktree 不能依靠开关隔离。[共享进程选项](https://github.com/stablyai/orca/blob/v1.4.311/docs/site/content/docs/agents/mcp-servers.mdx#L42-L49) 还允许共享服务进程，此时不能以当前目录判断调用者。公开 manifest 不能放凭据，声明 command 也未提供自动解析本地 Python 组件位置的保证。

可从“读取分配给本次尝试的快照”和“请求宿主收取候选”两项协作工具开始评估。服务只转发给唯一协调器。不能从 Agent 自报的 owner、目录或任意 seq 授权发布。没有可信的会话绑定时只做人工指定或受限只读。每个 stdio 实例各自写 SQLite 会破坏单写者和内存中的校验状态。第一轮显式操作即可，不必先引入 MCP 服务或常驻网络端口。

## 推荐的实际工作流

先用本机 macOS、三个预先存在的 worktree、[订单 API 示例](../examples/README.md) 的显式文件归属与检查器。不自动扫描整个仓库推断语义依赖。以下是设计建议，尚未开发。

1. **选版本。** 面板让人选择 A 的契约 v1、v2，B 的客户端与示例、C 的格式化程序。worker 用 `workspace.list` 定位仓库，把用户指定的提交解析为固定的 commit ID，显示未提交改动不在本轮内。按预设清单从同一提交取每个 owner 的全组普通文件，拒绝符号链接、缺件和越权；算内容 SHA-256 并保留可复取对象。Git commit ID 用于追溯，不能直接填入文件哈希字段。
2. **先证实旧组合。** 对 B、C 原交付在 v1 上跑检查，再把同一批字节换到 v2 复检。若原本就失败，不能把问题归因于 v2。给出差异和受影响 owner。仅导入历史提交时，界面写“在 v1 验证过”，不能声称“生成时看到了 v1”。无原始依据时不要伪造 `based_on_seq` 或 `checkpoint_delivered`。第一步可直接用独立的对照检查报告；无需冒充一次完整的 008 协作。
3. **再接有执行依据的修复。** 宿主在发起工作前固定当时的自有 bundle、上游依赖和允许路径，向人展示失败项与修复额度。确认后再在限定工作区启动新会话，确保它能实际取得 v2 内容和待修文件，不能仅把 A 分支名写进 B 的提示。首轮用人工选定的候选提交收口，验证仓库、尝试、基版本、路径差集与所有文件引用。无法确认依据时标未知。验证器在受控目录对冻结对象执行，不在 Agent 可改写的环境中运行任意仓库脚本。Worktree 隔离不能强制限制 Agent 的文件权限。
4. **分开显示结果。** “检查通过”附精确版本映射。用户换了比较对象就失效或重新检查。只有具备完整协调器证据的 run 才显示交付终态。插件不接管 Git push、GitHub 合并或其他入口的写入。若要强制拦截合并，还需要托管端对精确提交执行必需检查。

| 阶段 | 建议权限与组件 | 先排除 |
|---|---|---|
| 看已有结果 | 手选 JSON 的沙箱面板可无 Host 权限。SQLite 则用受信 worker + 受信只读 Python 入口 | 复制一套判断成功的 TS 逻辑，或加载任意数据库后执行归档代码 |
| 选定组合复检（首选） | `trusted-worker`、`workspace:read`、本地 Python，按次运行并返回结构化差异 | `agent:launch`、终端读写、MCP、常驻服务、模型费用 |
| 人确认后修复 | 增加 `agent:launch`，按需加 `agent:read` 观察进度。一个活跃 run 只由一个 Python 协调器持有，通过标准输入输出交互 | 任意重启续跑、第二个写者、自动合并、跨主机 |
| 后续自动化 | 确认需要自动收件再评审 MCP。需要监督任务身份再评审 CLI | 让两套调度器分别重试同一修复 |

### 哪些能复用，哪些能力还缺

- [示例](../examples/api_migration.py) 的存取、fingerprint、validate 和 evaluate 展示了所需职责。初始文件和修复答案由示例生成，多处函数是局部闭包。直接运行示例不会验证从 Orca 选择的 Git 提交。需要可信的输入适配、实际内容读取和隔离检查入口。
- [BundlePublisher.submit](../intentlog/bundle_publication.py) 接收 `command_id, base_bundle_seq, based_on_seq, dependency_seq, files`。宿主发放并保存与尝试绑定的依据，重试沿用同一命令和同一候选，变更内容须新命令。它校验完整路径集、旧基版本和指纹变化，不会自行证明文件来源或 Agent 身份。相同内容可能只确认旧版。
- [finish_after_delivery](../intentlog/late_delivery.py) 适用于一次上游发布和有界修复。域回调复检失败后才派工，`repair_started` 与扣额发生在调用 repair 之前。不能让等待人工决定、启动不明、用户拒绝被误读成已交付。将“先预览后批准”放在独立预检中，批准时再核对版本；若要改变现有扣额时点需另审。当前函数在额度为零时可能提前结束，不能直接当成收集全部失败的预检工具。
- [UpstreamHandoff](../intentlog/handoff.py) 要求预设路由、授权编辑与构建回调。009 不会自动找根因。不要只因 B 检查失败就默认派给 B。
- [EventLog](../intentlog/log.py) 构造时会建表，读归档应另用真正只读连接。[010](../specs/010-delivery-explanation.md) 拟提供可共用的解释投影，仅覆盖归档。若后来接入，应依据未失效的最终检查而非“最近一次通过”。当前协调器不支持中途恢复，worker 或 Python 丢失后应报告证据缺失，避免自动重派。
- 本地源码示例用 Python 3.9 标准库；[包元数据](../pyproject.toml) 标 3.13+。没有现成的通用插件后端、MCP 命令或可假设已安装的 SDK。受信 Python 的发现和版本检测需在目标机实测。

## 核对过的五份已有证据

只读查询 `sqlite3 -readonly <归档> "SELECT seq,type,payload FROM events ORDER BY seq"` 的相关字段。以下是 UI 后续可用的对照基准，序号只在各自 run 内有意义。归档留在本地，不随报告发布。

| 本地样本 | 预期显示 | 需要识别的陷阱 |
|---|---|---|
| 008 control | B 修复至 #19，C 保留 #8，#20 通过，#21 完成 | C 没有派工 |
| 008 same | C #22 确认相同内容，最终仍用 #8 | 有确认不等于换版 |
| 008 changed | C 自行发布 #22，#23 作废，#25 通过 | 换版不等于收到修复任务 |
| 008 regression | #23 通过，#24 作废，#25 的 formatting.holdout 失败，#26 未完成 | 旧绿灯不能沿用 |
| 009 verified | #15 转交 lowering，#16 上游换版，#21 联合检查，#22 解决，#23 完成 | 失败路径与修复者不同，两份下游保持 #4、#8 |

本机路径模式为 `artifacts/008-c-replay-*/*/artifacts/api-migration-example/*/events.sqlite` 和 `artifacts/ccc-return-handoff-009-verified/events.sqlite`。没有重新执行生成的代码。

## 批准后最有辨别力的验证

1. 固定版本，在本机用 [官方目录加载与校验流程](https://github.com/stablyai/orca/blob/v1.4.311/docs/reference/plugin-authoring.md#3-validate) 核对 manifest、权限、面板到 worker 的请求和本机 Python 发现。用开发目录与安装副本各验一次。在开发机上未从 PATH 或常用应用目录找到 Orca，本次没有运行这些命令。
2. 不启模型，选择 A v1、v2，固定同一个 B 和 C。旧组合通过，新组合只报 B 的准确失败项。换成兼容 B 后通过。若换版时 Git 无冲突，检查仍应发现语义错误。验证面板关闭、工作区重命名、HEAD 前移、缺失文件、重复点击及错误路径不能产生假成功。
3. 通过后再测试一次受控修复。模拟启动已返回但 prompt 未到、重复 done、旧候选迟到、验证中 C 换版、协调器退出和超时。核对一个修复原因只有一次派工，失效的评价不用作终态。实际 Agent、付费调用、写入权限、自动派工及发布均不属于本次调研。

建议为选定组合复检单独起草编号 spec，保持 008、009、010 的已有范围。最重要的产品判断是用户是否愿意为**两个都正确、合在一起却出错的提交**使用这次检查。先用一个实际失败案例验证，再决定是否承担持续跟踪与自动修复的权限和维护成本。
