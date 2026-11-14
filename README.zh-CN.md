# intent-log

**[English](README.md) · [简体中文](README.zh-CN.md)**

**面向并行 AI agent 的协作组件：共享决定日志、依赖追踪与局部修补。**

intent-log 的目标是接入 agent 运行时，让多个 agent 并行工作，通过日志交换影响协作的决定，在依赖变化后修补受影响的部分，同时让无关任务继续推进。

**当前状态：组件原型。** 已有决定日志和有限修补运行时；可复用的 agent 接入接口及仓库 agent 参考适配器正在 [008 spec](specs/008-repository-agent-local-repair.md) 中设计，尚未形成稳定 SDK。

## 解决什么问题

以三个 agent 同时开发 API 项目为例：

- Agent A 修改接口契约。
- Agent B 正在按旧契约编写客户端。
- Agent C 正在处理独立模块。

预期流程是：A 发布的决定进入共享日志；B 在检查点收到相关变化；协调器验证受影响的工作，并在需要时安排局部修补；C 继续自己的任务。组件追踪每份结果使用的版本，并在接受替换结果前复核版本。

## 组件职责

| 职责 | 作用 |
|---|---|
| 决定日志 | 为已发布决定提供有序、可核查的历史。 |
| 上下文与依赖追踪 | 用序号和依赖版本记录每份提交基于什么。 |
| 变化交付 | 在 agent 检查点提供相关更新，记录消费边界。 |
| 验证与局部修补 | 重检受影响工作，失败后向原 owner 交付有额度的修补任务。 |
| 发布与结束检查 | 防止旧候选覆盖新工作，或把尚未处理的修补计为完成。 |

协调器是日志唯一写入者；agent 通过适配层提交决定和候选。日志记录决定、版本引用与结果，不记录 token 流或私有推理。

## Agent 如何接入

计划中的接入边界是在 agent 既有工作循环外增加适配层。Agent 运行时负责模型调用和工具执行；intent-log 负责共享决定、依赖变化及修补工作的协调。

```mermaid
flowchart LR
    Agents[并行 agents] <--> Adapter[运行时适配层]
    Adapter <--> Coordinator[intent-log 协调器]
    Coordinator --> Log[决定日志]
    Coordinator <--> Checks[验证回调]
    Coordinator --> Repair[局部修补任务]
    Repair --> Adapter
```

此图描述目标接入方式，可复用适配器契约仍在 008 中评审。

| 接入位置 | 运行时提供或接收的内容 |
|---|---|
| 任务上下文 | 任务标识、owner、允许修改的范围、产物快照和显式依赖。 |
| 安全检查点 | 自上次消费边界以来的相关决定，在下一模型步骤前交付。 |
| 候选提交 | 产物引用、基版本及实际使用的依赖版本。 |
| 修补处理 | 已变依赖、失败检查、允许的修补范围和剩余额度。 |

接入方需要提供能检查任务实际约束的验证回调。首个适配器使用显式依赖和文件归属；任意语义依赖的自动发现属于后续工作。首轮工作结束后，在整个 run 结束之前，owner 仍可能取得范围内的修补任务。

## 当前可用内容

- **决定日志原语**：[`EventLog`](intentlog/log.py) 提供 SQLite 追加、顺序读取和序号追踪。
- **有限协调与修补**：[`reactive_repair.py`](intentlog/reactive_repair.py) 已在当前有限任务结构中实现依赖重检、修补调度、owner 重新唤回与结束检查；入口仍使用实验专用配置。
- **领域接入示例**：[`domains/d2_api/`](domains/d2_api/__init__.py) 为 API 迁移提供产物生成、依赖指纹和验证。
- **下一个接入里程碑**：[008](specs/008-repository-agent-local-repair.md) 提议交付组件接入原型、带文件与测试工具的 agent 参考适配器，以及集成文档。目前为待评审草案。

源码已在本仓库提供；尚未发布安装包，也没有稳定的跨框架适配器 API。

## 试用日志原语

克隆仓库后，在根目录执行以下协调器侧示例：

```bash
git clone https://github.com/ZHS10920/intent-log.git
cd intent-log
```

```python
from intentlog.log import EventLog

log = EventLog(":memory:")
cursor = 0

# Application-defined event, appended by the coordinator.
log.append("demo", "contract_changed", {
    "worker_id": "api-agent",
    "query_parameter": "state",
})
updates = [event for event in log.read("demo") if event["seq"] > cursor]
print([(event["seq"], event["type"]) for event in updates])
cursor = updates[-1]["seq"] if updates else cursor
log.close()
```

预期输出为 `[(1, 'contract_changed')]`。示例使用已有 API 演示存储和按游标消费；自定义事件本身不会自动触发修补，修补需要接入协调器与适配层。

实现使用 Python 标准库，当前[项目元数据](pyproject.toml)声明 Python 3.13 及以上版本。本示例无需 API key，不调用模型。

## 文档

- [Agent 接入设计——008 spec](specs/008-repository-agent-local-repair.md)：拟议生命周期、工具、权限和验收条件。
- [开发与验证](docs/development.md)：测试命令、首次克隆的限制和离线验证。
- [Spec 与设计历史](specs/README.md)：组件行为与设计决策，详细 spec 目前主要使用中文。
- [局部修补验证](specs/007-evidence.md)及[早期结论](reports/phase-a-synthesis.md)：机制依据与当前局限。

已有验证覆盖小型、显式依赖任务。通用仓库接入、生产运行和稳定性能收益仍需后续验证。
