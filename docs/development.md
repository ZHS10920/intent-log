# Development and validation / 开发与验证

[English overview](../README.md) · [中文概览](../README.zh-CN.md)

## Tests / 测试

Run from the repository root / 在仓库根目录运行：

```bash
python3 -B -m unittest discover -v
```

The suite uses fake model transports and makes no paid model calls. Real OS sandbox integration is reported separately. The current generated-code sandbox uses macOS `/usr/bin/sandbox-exec`.

测试使用假模型传输，不调用付费模型；真实 OS 沙箱集成另行报告。现有生成代码沙箱使用 macOS `/usr/bin/sandbox-exec`。

**Known fresh-clone limitation:** three tests in `tests/test_reactive_sweep.py` require `artifacts/local-repair-grid-2026-11-09/config.json`, the historical frozen source-hash manifest for spec 006. It is not distributed. A source-only copy discovers 106 tests and ends with three `FileNotFoundError` errors. This does not affect the log example in the README or the offline simulation below.

**首次克隆的已知限制**：`tests/test_reactive_sweep.py` 中三个测试依赖历史配置 `artifacts/local-repair-grid-2026-11-09/config.json`，其中保存了 006 的冻结源码哈希；该文件未随仓库发布。仅有源码的副本发现 106 个测试，并以三个 `FileNotFoundError` 错误结束。这不影响 README 的日志示例或下面的离线模拟。

## Offline protocol validation / 离线协议验证

```bash
python3 -B -m experiments.admission_timing --out artifacts/first-offline-run
```

This executes 26 deterministic simulations, checks matching replays, and writes configuration, SQLite logs, JSON results, and `summary.md`. Use a fresh output directory. It needs no credentials, makes no network requests, and does not execute model-generated code. These checks validate protocol behavior rather than agent effectiveness.

该命令运行 26 个确定性模拟，核对回放一致，并保存配置、SQLite 日志、JSON 结果和 `summary.md`。每次需使用新输出目录。它无需凭据、不联网、不执行模型生成代码；这些检查验证协议行为，不证明 agent 效果。

## Historical evidence / 历史证据

- [Spec index / Spec 索引](../specs/README.md)
- [Local repair evidence / 局部修补证据](../specs/007-evidence.md)
- [Early-stage findings / 早期研究结论](../reports/phase-a-synthesis.md)

Spec 007's natural-timing grid delivered 64 artifacts across 16 runs and passed 176 functional checks. A separate controlled late-update pilot demonstrated repair after initial worker completion. The natural harmful-change samples did not exercise that late-arrival path. Neither the experiments nor unit tests establish stable speedups, superiority over direct messaging, production readiness, or applicability to arbitrary agent tasks.

007 的自然时序网格中，16 个 run 交付 64 个产物，通过 176 项功能检查；另一个受控迟到小试验证了首轮完成后的修补。自然有害更新样本没有覆盖该迟到路径。实验与单元测试均不能证明稳定加速、日志优于直接消息、生产就绪或对任意 agent 任务有效。

`Verified` means a spec's approved validation work is complete, not that its mechanism is generally effective. Evidence summaries are published; raw databases, generated artifacts, configuration, and human review materials under `artifacts/` are not distributed. Historical links into that directory do not resolve in a source-only copy, and the repository is not a complete historical reproduction dataset.

`Verified` 表示对应 spec 的批准验证工作完成，不表示机制普遍有效。公开仓库保留证据汇总，`artifacts/` 下原始数据库、生成产物、配置及人工评阅材料不随仓库分发；指向该目录的历史链接在仅有源码的副本中不可访问，仓库不是完整历史复现数据集。

## Live runs and contributions / 真实运行与开发

Live model calls stay under `experiments/`, use credentials from the environment, and require a local budget gate and the input/execution scope documented in the corresponding spec. API keys and raw model replies must not enter logs or commits. Proposed behavior or contract changes go through a numbered spec before implementation; spec 008 remains a draft and does not authorize execution.

真实模型调用放在 `experiments/`，凭据从环境变量读取，受本地预算闸和对应 spec 的输入／执行范围约束；API key 和原始模型回复不得进入日志或提交。行为及契约变化先用编号 spec 评审、再实现；008 仍为草案，不授权执行。
