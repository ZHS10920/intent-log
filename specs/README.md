# Spec-driven 开发流程

Spec 是预期行为、边界与验收依据；代码是实现，测试是证据，三者不能互相冒充。
本项目采用仓库内的轻量 Markdown 流程，不引入生成器、付费服务或自动化平台。

## 索引

| ID | 范围 | 状态 | 验证证据 |
|---|---|---|---|
| 001 | [全并行臂 harness 与失败分类](001-parallel-arm-harness.md) | 0.4 Verified；0.3 与 D-12～D-16 已批准，0.4 的 30 CNY 上限另获批准 | [实施与验证记录](001-evidence.md)；20 run 与 30 对人工盲评完成，5 对部分重合标“不确定” |
| 002 | [D1 校验失败的一次性诊断探针](002-d1-validation-probe.md) | 0.1 Verified；用户于 2026-10-03 批准一次请求与 0.10 CNY 预检上限 | [验证记录](002-evidence.md)；2026-10-08 用户报告一次真实探针定位 `anchor` 格式问题 |
| 003 | [意图先行的增量接受实验](003-intent-first-acceptance.md) | 0.4 Verified；2026-10-18 用户批准范围、机制与本地预算闸；12 run 网格、30 对成题盲评与 14 次拒绝诊断完成；效果不等于获证 | [实施与实验记录](003-evidence.md)；[真实网格汇总](../artifacts/intent-grid-v4-2026-10-18/summary.md) |
| 004 | [拒绝后由协调器提出替代意图](004-revised-intent-after-rejection.md) | 0.2 Verified；获批小试、四 run 网格与 30 对人工盲评完成；语义效果仍有边界 | [实施与实验记录](004-evidence.md)；[A 阶段综合报告](../reports/phase-a-synthesis.md) |
| 005 | [受控时序下的候选过时与接受校验](005-controlled-admission-timing.md) | 0.1 Verified；用户于 2026-11-09 批准；离线 26 run 完成，13 对回放一致，不代表真实模型效果 | [实施与验证记录](005-evidence.md)；起草依据：[36 run 历史只读核查](../reports/concurrency-history-audit-2026-11-06.md) |
| 006 | [真实 API 迁移任务中的运行中局部修补](006-live-local-repair.md) | 0.1 Verified；2026-11-09 获批；两小试、16 正式 run 及全部人工代码盲评完成，效果只限该任务 | [实施记录](006-evidence.md)；90 tests；18 真实 run、81 请求、871 项独立检查、194 项解盲核对；16 run 人工无硬编码／迁移遗漏；折算 0.0944832 CNY |
| 007 | [无屏障并行与迟到变更修补](007-unbarriered-late-repair.md) | 0.1 Verified；2026-11-09 获批；两迟到小试、16自然正式run与全部人工盲评完成，效果边界保留 | [实施记录](007-evidence.md)；106 tests，34 D4/17隔离集成、18真实run、83请求；折算0.0988248 CNY；人工10组/18run完成，217项解盲核对通过；自然H无首轮完成后更新样本 |
| 008 | [Agent 协作组件的仓库接入与局部修补](008-repository-agent-local-repair.md) | 0.12 的 T-09b 双语说明 B1～B4 作者走读通过，首次读者未实测；0.11 的 T-09a 无凭据 API 迁移示例切片 S1～S4 Verified；AC-05、AC-06、AC-10、AC-11、AC-12、AC-14 离线部分及 AC-07、AC-09、AC-21 的两条交付后离线路径 Verified，其余范围 Draft | [重复通知与额度回归](../tests/test_duplicate_repair.py)与既有专项共 25 项通过；T-09a 全套 136 项通过。[中文](../examples/README.md)与[英文](../examples/README.en.md)各从独立源码副本运行通过 |
| 009 | [下游复检失败后转交上游 owner 修复](009-upstream-owner-handoff.md) | 0.1 已批准；交付后转交已实现 | [确定性回归与历史重放](009-evidence.md) |
| 010 | [交付结果解释](010-delivery-explanation.md) | 0.1 Draft，待评审 | 四组订单归档及 009 转交分析，六种版本组合离线重放；正式入口待实现 |
| 011 | [Orca 跨 Worktree 交付兼容性复检](011-orca-worktree-compatibility.md) | 0.1 Verified，限本机订单样本 | [验收记录](011-evidence.md) · [插件使用说明](../examples/orca-orders.md) |
| 012 | [Orca 中围绕交付自动协调](012-orca-coordinated-delivery.md) | 0.1 Verified，限 D-01～04、T-01～03 的受控脚本。[0.2 真实 Agent 设计](012-d05-real-agents.md) 已验证[探针](012-d05a-evidence.md)与[真实自然轮](012-d05b-evidence.md)，T-04d 未触发 | [验收记录](012-evidence.md) · [运行说明](../examples/orca-coordination.md) |
| 013 | [在日常 Orca 项目中协调并行开发](013-orca-daily-coordination.md) | 0.1 Verified，限 D-01～05、T-01～03 离线部分。[0.2 原会话领修试点](013-d06-real-agents.md) Verified，限 D-06、T-04 的一次受控迟到轮 | [真实验收](013-d06-evidence.md) · [离线验收](013-evidence.md) · [使用说明](../examples/orca-daily.md) |
| 014 | [Orca 自动发现跨工作区依赖与生成兼容性检查](014-orca-dependency-discovery.md) | 0.1 Verified，限 2026-12-17 批准的 D-01～05、T-01～04 离线范围。[0.2 D-06 复用已有测试](014-d06-existing-tests.md) Implementing，2026-12-21 已批准。0.5 真实 N 联合通过，受控补测混合失败未派修，两类代码修复仅离线验证 | [已有测试实测](014-d06-evidence.md) · [离线验收](014-evidence.md) · [使用说明](../examples/orca-daily.md) · 24 个固定场景、4 个留出场景、013 归档与第二组接口 |

## 一次功能迭代

1. **Specify**：复制 [模板](TEMPLATE.md)，定义问题、非目标、假设和有编号的验收条件。先描述外部可观察行为，不预设类和目录结构。
2. **Review**：比较重要替代方案，明确风险、权限、费用和待决项。用户确认具体 spec 修订及关键决策。
3. **Plan**：拆出小任务，逐项关联验收条件和验证方式；受未决项影响的任务不得开工。
4. **Implement**：先写能暴露行为缺口的测试，再做最小实现。无行为变化的重构可以沿用已批准 spec。
5. **Verify**：执行验收、保存命令与结果，注明未验证范围。更新 spec 中的差异和证据链接。

发现 spec 与实现冲突时，先记录差异：修实现，或提出 spec 修订；不得只为让测试通过而降低验收标准。

## 状态与批准

- `Draft`：草案，允许讨论、调查和修改；不授权功能实现。
- `In Review`：提交用户评审；仍不授权未决范围的实现。
- `Approved`：用户已确认该修订的范围及必要决策；记录日期、确认原意和适用修订，不伪造批准记录。
- `Implementing`：实现已批准范围。
- `Verified`：批准范围内的验收证据齐备，阻断性缺口已解决；不自动代表算法有效或结论成立。
- `Superseded`：被明确链接的新 spec 或修订替代，保留历史依据。

批准只覆盖记录的内容。实质性契约、权限、范围变化或预计费用超出已记录预算上限，须形成新修订重新评审；预算内的模型调用不逐次审批。拼写修正无需重新批准。

## 粒度与完成条件

- 一个可独立验收的能力对应一份 spec；不为每个函数建文档。
- 每份 spec 包含需求、必要设计、决策、任务和验收映射；仅在跨 spec 复用决策时另建 ADR。
- 每个 MUST 要求有验收 ID；没有证据的条目标记未验证，不留隐含承诺。
- 测试未覆盖的设计假设单独列出，尤其区分模拟 worker、真实模型调用和判官噪声。
- API 调用须有本地预算上限与用量记录；已批准范围内且未超上限的调用无需另行确认。远程发布、数据使用权限须单独确认。

当前没有 CI 或脚本强制执行此流程；约束由 `AGENTS.md` 和评审落实。
