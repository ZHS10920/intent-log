# 004 实施与实验记录

- 对应 [004 v0.2](004-revised-intent-after-rejection.md)，2026-11-03 获用户批准。
- 2026-11-06：离线实现、真实四 run 网格及 30 对人工盲评解盲均完成。此前两次 2026-11-03 小试因 HTTP 503 中断，均未进入比较。004 的批准范围已具备验收证据；模型效果仍有下述限制。

## 离线证据

| 条件 | 实现与验证 |
|---|---|
| AC-01～AC-05 | `intentlog/acceptance.py` 的 I2 事件路径、`domains/d1_text` 的修订提示、`domains/d4_sim` 的固定计划；`tests/test_revision.py`、`tests/test_d1_revision.py` 覆盖首提案、修订、再仲裁、失败与展开。受控时序测试在修订期间插入别的接受决定，确认旧投影不直接提交。 |
| AC-06 | `experiments/revised_sweep.py` 固定 I1→I2→I2→I1 顺序；[四 run 汇总](../artifacts/revision-grid-2026-11-06/summary.md)、[用户填写的盲评表](../artifacts/revision-grid-2026-11-06/calibration-30.md)和 [解盲结果](../artifacts/revision-grid-2026-11-06/calibration-30-results.json)已完成；`tests/test_revision_sweep.py`、`tests/test_004_sampling.py`。分层样本只作语义诊断。 |
| AC-07 | 预算预检与逐请求预留沿用 `intentlog/budget.py`；`tests/test_revision_sweep.py` 验证超闸前不发请求或创建输出。新小试和四 run 均无未知 usage 或未结预留，实际供应商账单仍未核对。 |

- 命令：`python3 -B -m unittest discover -v`，63 tests，OK。
- 规划价：2026-11-03 DeepSeek 官方 `deepseek-flash` 峰时未命中价，输入 0.30、输出 1.20 USD/百万 token；规划汇率 8 CNY/USD。最终提示形状预检：I2 八槽小试 1.191360 CNY；40 槽 I1 11.467776，I2 11.521344；四 run 45.978240。分别低于获批的 2／13／50 CNY 闸。预检是规划值，不能充当账单或真实用量。

## 收口

- 004 的运行与人工复核已完成；综合结论见 [A 阶段报告](../reports/phase-a-synthesis.md)。不再追加 004 实验网格。是否启动 B 阶段及其 API、跨领域验收另行评审。

## 真实小试中断记录（2026-11-03）

| 尝试 | 输出目录 | 终态 | 已记录输入／输出 token | 按规划价计算的已记录用量 |
|---|---|---|---:|---:|
| 1 | `artifacts/revision-pilot-2026-11-03/` | HTTP 503；`run_interrupted`，4 份首提案、1 题完成 | 16,735／231 | 0.0423816 CNY |
| 2 | `artifacts/revision-pilot-retry-2026-11-03/` | HTTP 503；`run_interrupted`，8 份首提案、3 份修订提案、1 题完成 | 43,207／624 | 0.1096872 CNY |

- 第一次命令：`python3 -B experiments/revised_sweep.py --domain d1 --pilot --out artifacts/revision-pilot-2026-11-03`；退出码 1，`ModelTransportError: model HTTP 503`。
- 第二次命令：`python3 -B experiments/revised_sweep.py --domain d1 --pilot --scan-budget-cny 1.8 --out artifacts/revision-pilot-retry-2026-11-03`；退出码 1，同为 HTTP 503。第二次的本地闸降低到 1.8 CNY，以为第一次的消耗和未知用量请求预留至少 0.2 CNY。
- 两次日志都以 `run_interrupted` 结束，没有 `run_finished` 或事后判官；不计入 AC-06 的比较分母。已记录用量合计 0.1520688 CNY，仅是日志中带 usage 的请求按规划价折算；HTTP 503 等无 usage 请求仍须按预算预留，不能据此声称供应商最终账单。
- 当时暂停真实调用；此次中断只说明上游请求失败，不检验 I2 的完成率或语义一致性。2026-11-06 用新 run_id 完成正式小试与网格。

## 2026-11-06 真实小试与四 run 网格

- 当日 [DeepSeek 状态页](https://status.deepseek.com/)显示服务正常，[官方价目](https://api-docs.deepseek.com/quick_start/pricing/)仍为 `deepseek-flash` 峰时未命中输入 0.30、输出 1.20 USD/百万 token。本轮用新 run_id 和 1.5 CNY 小试扫描闸，为此前两次中断的已记录及未知用量保留至少 0.5 CNY 空间。
- 小试命令：`python3 -B experiments/revised_sweep.py --domain d1 --pilot --scan-budget-cny 1.5 --out artifacts/revision-pilot-2026-11-06`。8/8 槽有效成题、3 次拒绝经 3 次修订后接受；事后判官完整、判官冗余 0、未知 usage 0、未结预留 0；70,195 输入／1,204 输出 token，本地折算 0.1800264 CNY，19.818 秒。操作门槛达到；小试不用于估效果。
- 网格命令：`python3 -B experiments/revised_sweep.py --domain d1 --out artifacts/revision-grid-2026-11-06`。四个 run 均有 40 个槽位终态、一次 `judged`、一次 `run_finished`；无 `run_interrupted`、未知 usage 或未结预留。使用同一公开材料、`deepseek-flash`、`d1-judge-v4` 与 `k=4`，顺序 I1→I2→I2→I1。逐 run 数据见 [汇总表](../artifacts/revision-grid-2026-11-06/summary.md)。

| 臂 | 完成 / 目标 | 拒绝 | 修订 | 判官冗余 / 目标 | 输入 / 输出 token | 合计秒 | 本地折算 CNY |
|---|---:|---:|---:|---:|---:|---:|---:|
| I1 | 22 / 80 | 186 | 0 | 2 / 80 | 942,547 / 14,912 | 269.775 | 2.4052680 |
| I2 | 29 / 80 | 183 | 132 | 4 / 80 | 986,021 / 14,765 | 307.503 | 2.5081944 |

- I2 比同期 I1 多完成 7/80 槽，合计墙钟多 37.728 秒（约 14.0%），已记录 token 折算费用多 0.1029264 CNY（约 4.3%）。I2 仍有 51/80 槽失败，不能视为覆盖目标的有效方案。判官冗余差异须结合下述人工样本解释；003 的盲评已证明该判官在 I1 `partial` 边界上可能误报。
- 按已完成阶段反推，I1 至少有 446 次模型请求（208 次提案、208 次仲裁、22 次展开、8 次事后判官）；I2 至少有 461 次（80 次首提案、132 次修订、212 次仲裁、29 次展开、8 次事后判官）。事后判官按每 run 两遍题目、一遍意图、一遍漂移计算；传输重试和题目判官纠错无逐请求事件，因此这些是下界，不是精确 HTTP 总数。
- `python3 -B experiments/sample_004.py artifacts/revision-grid-2026-11-06` 生成固定种子 `20261103` 的 30 对盲评样本：I1、I2 各 15 对；各臂按两次 run 分为 7／8 对。全部候选题目对为 I1 111、I2 196；其中判官阳性分别为 2、7 对。样本纳入 I1 的 2 对与 I2 的 5 对判官阳性，并有 2／5 对仲裁 `partial` 边界。样本为诊断性分层，不能估总体语义重复率。
- 供应商账单未取得；上述费用是事件 usage 按规划峰时价和汇率 8 CNY/USD 折算。004 不再追加实验网格。

## 2026-11-06 人工盲评解盲

- 用户填写了全部 30 对的标签和逐对理由；原始 [盲评表](../artifacts/revision-grid-2026-11-06/calibration-30.md) SHA-256 为 `87d3e4bf090fcb33d934b100e5a84e1f10cd5294d77cbf25a97cf995fca7a799`。解盲只读取封存的定位键，不改用户标签、抽样或 run。派生的 [结果 JSON](../artifacts/revision-grid-2026-11-06/calibration-30-results.json)含标签和分层信息，不含原始回复。标签合计：`same` 0、`partial` 5、`different` 25、`uncertain` 0。

| 臂 | 两遍判官 | 人工 `same` | 人工 `partial` | 人工 `different` | 人工 `uncertain` |
|---|---|---:|---:|---:|---:|
| I1 | 阳性 | 0 | 2 | 0 | 0 |
| I1 | 阴性 | 0 | 0 | 13 | 0 |
| I2 | 阳性 | 0 | 2 | 3 | 0 |
| I2 | 阴性 | 0 | 1 | 9 | 0 |

- 抽样包含 I1 判官阳性的全部 2 对、I2 判官阳性的 7 对中 5 对。7 个被抽中的阳性均未获人工 `same`：P15、P29（I1）及 P12、P19（I2）为 `partial`；P03、P14、P24（I2）为 `different`。P01（I2）是判官阴性但人工 `partial`。这些标签支持“判官把包含关系或相邻事实过度合并”的诊断，不证明整个网格没有真正重复；未抽中的 I2 阳性仍有 2 对。
- 盲评样本按臂、重复 run 和判官阳性分层，I1 与 I2 各 15 对，并刻意纳入边界；因此 `0/30 same` 不是总体重复率估计。判官阳性题目对数（I1 2、I2 7）与报表的冗余实例数（I1 2、I2 4）分母和定义不同，不能按这 7 个标签直接从实例数中相减。语义质量的臂间优劣仍未获证；完成率、用量和耗时的直接观察不受这些标签改变。
