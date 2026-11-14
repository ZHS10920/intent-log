# 001：全并行臂 harness 与失败分类

- 状态：Verified
- 修订：0.4
- 创建 / 更新日期：2026-10-03
- 批准记录：用户于 2026-10-03 明确回复「批准 001 修订 0.3 及 D-12～D-16 建议」；随后明确回复「批准 30 CNY，保持网格（推荐）」，批准仅将 D-13 的单次扫描上限由 20 提高至 30 CNY。其余 0.3 契约继续适用。
- 关联 spec / 证据：[001 实施与验证记录](001-evidence.md)；20 run 真实扫描与 30 对人工校准已完成，局限与未决语义边界见证据

## 问题与目标

多个 LLM worker 并行产出须满足语义不变量的决定时会互相重复。要选协调机制，先要知道重复属于哪一类：
后来的 worker 起跑时尚无先前提交（STALE）、先前意图已进入其输入而两者仍提出相同意图（SEEN_VIOLATED）、先前意图已进入其输入且两者意图不同但产物重复（DRIFT）。三者都是按事件与判官结论得到的观察标签，不直接判定某个 worker 的主观理解或责任。
现有观察（来源：作者在别处的生成流水线经验，只带问题认知不带资产）提示 STALE 可能占比很小，但没有量化。

本 spec 定义一个研究仪器：追加日志记录每个 worker 起跑时依据的状态版本与提交的意图和结果，判官标出重复，纯函数分类器按日志归类。
主实验是在并发上限 k 上扫描，得到每个 k 下三类失败的比例表。

判断解决的可观察结果：对一个真实领域（D1 公开文本出题）跑完 k 扫描，产出按 k 汇总的比例表，并附判官校准一致率和未验证范围。
本 spec 不证明任何协调机制有效，也不证明结论能推广到其他领域。

## 非目标

- 不拦截、不拒绝、不改写任何提交；增量接受臂与一次性规划臂留给后续 spec。
- 不做「先提意图再展开」的两阶段协议；worker 一次调用同时产出意图与题目。
- 不做 worker 失败重试、中途恢复、多进程、分布式 broker、跨 run 记忆。
- 不做选择题、不做多领域、不做 B 阶段的包抽取与 API 稳定承诺。
- 不复制 Kira 的代码、prompt、数据、schema；不建远程仓库、不发布产物。
- 不声称 SEEN_VIOLATED 表示模型「读了」上下文；它只表示对方意图在其输入里。

## 事实、假设与约束

**用户已确认要求（2026-10-03 对话）**
- 先做研究仪器 A，数据模型按可抽包的边界设计，B 等 A 的数据。
- 真实领域 D1 公开文本出题；模拟领域 D4 作为确定性测试基底，两者共用一套日志与分类器。
- 第一个里程碑只做全并行臂，回答失败比例；三臂对比等这张表。
- 单进程 asyncio，SQLite 日志，协调器是唯一写入者。
- 真实模型调用已授权，沿用本地预算闸。模型默认 DeepSeek，key 从环境变量读。
- 项目名 intent-log，位置 `~/Work/intent-log`，与 agent-observer 并列。

**起草时的实现事实**
- 0.1 起草时仓库尚无代码；当前实施与测试进度见 [001-evidence.md](001-evidence.md)。

**待验证假设**
- 判官对「考同一事实或技能」的判定足够稳定，两遍打乱取交集后噪声可接受。由 AC-25 校准给出数字，不预设阈值。
- 后起 worker 看到的已提交意图列表会被模型当作「避开」而非「模板」。这是研究变量，不是前提；C0 对照用于观察它。
- k 的区分度：N=40 时 k∈{1,2,4,8,40} 能看出比例变化。若曲线平坦，只能说明该材料、提示、判官与网格下未观察到明显变化，不能单凭平坦曲线断定可见性不是主因。

**约束**
- Python 3.9 标准库。
- 单元测试不联网。
- 一次 k 扫描的预算上限由 D-13 给出，超出不起跑。

## 行为与验收条件

| ID | Given / When / Then | 验证方式 | 当前证据或缺口 |
|---|---|---|---|
| AC-01 | 同一 run 内多次追加（含模拟同时到达） / 协调器分配 seq / seq 从 1 起严格递增且连续，无重复无空洞 | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-02 | 任意事件 / 读取 / 含 `run_id`、`seq`、`type`、`ts`、`schema_version`、`payload`；`run_started` 的 payload 含领域、材料标识与哈希、N、k、变体、worker 模型与 prompt 版本、projection 版本、判官模型与 prompt 版本 | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-03 | 仓库 schema / 检查 / 只有 `events` 一张业务表；worker 投影由 `committed` 事件查询得到 | 人工检查 + 自动测试（投影函数输入为事件序列） | 离线测试通过；见 001-evidence.md |
| AC-04 | N > k / run 进行中 / 任意时刻在飞 worker 数 ≤ k；至少存在一个 worker 的 `based_on_seq` ≥ 某个先前 `committed` 的 seq | 自动测试（D4，假时钟） | 离线测试通过；见 001-evidence.md |
| AC-05 | worker 起跑 / 记录 / `worker_started` 与其后的 `committed` 或 `worker_failed` 带相同 `based_on_seq`，等于起跑瞬间日志最新 seq | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-06 | 变体 C1 / 构造投影 / 投影恰好包含起跑时全部 `committed` 的意图，不含题目；变体 C0 投影为空；投影哈希写入 `worker_started` | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-07 | worker 输出解析失败、schema 校验失败、超时或预算拒绝 / 协调器处理 / 写 `worker_failed` 带原因，不重试，其余 worker 继续，`run_finished` 的成功与失败计数正确 | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-08 | 全部 worker 结束且判官成功 / 收尾 / 先写 `judged` 再写 `run_finished`；判官失败或中途异常退出时旧 run 保留为未完成，重跑使用新 `run_id` | 自动测试（含假判官失败） | 离线测试通过；见 001-evidence.md |
| AC-09 | 判官给出重复组 / 分类 / 组内按 seq 排序，每个非首成员构成一个冗余实例，与首成员配对；首成员不计入冗余 | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-10 | 冗余实例 (i, j)，`j.based_on_seq < i.seq` / 分类 / STALE | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-11 | `j.based_on_seq ≥ i.seq` 且意图层判为同一事实或技能 / 分类 / SEEN_VIOLATED | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-12 | `j.based_on_seq ≥ i.seq` 且意图层判为不同 / 分类 / DRIFT；标签只表示 `(i,j)` 的意图不同而产物重复，不断定是 `j` 的产物偏离自己的意图 | 自动测试（含 `i` 偏离自身意图而 `j` 未偏离的反例） | 离线测试通过；见 001-evidence.md |
| AC-13 | 变体 C0 / 分类 / 全部冗余实例归 UNSHARED，不细分 | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-14 | 任一冗余实例（含 STALE 与 UNSHARED） / 分类 / 附带 `intent_conflict`（意图层判官结论）与 `key_collision`（结构化键相等）两个布尔标记 | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-15 | 分类器 / 调用 / 输入仅为事件序列，不调模型、不读时钟、不访问网络；同输入同输出 | 自动测试 + 代码检查 | 离线测试通过；见 001-evidence.md |
| AC-16 | 一个 run / 汇总 / 输出一行：N、k、变体、提交数、失败数、冗余实例数、STALE/SEEN_VIOLATED/DRIFT/UNSHARED 各计数、`intent_conflict` 与 `key_collision` 比例、判官模型与 prompt 版本 | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-17 | D1 与 D4 / 接入 harness / 两者实现 `intentlog/domain.py` 的同一接口；`intentlog/` 内不出现领域名分支 | 自动测试 + 代码检查 | 离线测试通过；见 001-evidence.md |
| AC-18 | D4 同种子、run_id、注入时钟、延迟计划与其余参数 / 两次运行 / 事件序列逐条相同 | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-19 | D4 使用下述固定前提与受控随机抽样 / 运行五种场景 / 分别得到零冗余、全 STALE、至少一个 SEEN_VIOLATED、至少一个 DRIFT、全 UNSHARED；不把 `p`、`q` 或 `k` 单独当成结果保证 | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-20 | D1 材料 / 加载 / 正文为 2000–3000 英文词，带来源 URL 或出处、许可说明、内容哈希、段落编号；哈希写入 `run_started` | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-21 | D1 worker 输出 / 校验 / `anchor` 在段落范围内、`question_type` 在五个枚举内、`target`、`stem`、`answer` 非空；任一不满足走 AC-07 | 自动测试 | 离线测试通过；见 001-evidence.md |
| AC-22 | D1 题目层判官 / 调用 / 全部题目一次送入，跑两遍且第二遍打乱顺序，只保留两遍都成组的配对；两遍原始分组都写入 `judged` | 自动测试（假客户端）+ 实验记录 | 最终 20 run 均有真实 `judged` 与 `run_finished`；判官准确率待 AC-25，见 001-evidence.md |
| AC-23 | D1 意图层判官 / 调用 / 只对题目层已成组的配对判定，一次调用列全部配对 | 自动测试（假客户端） | 离线测试通过；见 001-evidence.md |
| AC-24 | 真实模型实验 / 扫描起跑前 / 按 N、材料 token 数、输出上限与判官调用估算最坏情况费用；超过本地预算则不发送任何请求；key 不出现在事件、输出、报表与仓库 | 自动测试（估算函数与起跑前闸门）+ 人工检查 | 预算预检通过；真实计费未验证，见 001-evidence.md |
| AC-25 | 判官校准 / 用户手标 ≥30 对题目是否同一事实或技能 / 计算判官与人工的一致率，写入 `001-evidence.md` | 人工 | 用户盲评 30 对；25 对确定判断中 23 对与判官一致（92%），5 对标“不确定”并单列；见 001-evidence.md |
| AC-26 | k 扫描 / 运行 `experiments/sweep_k.py` / 在 `artifacts/` 产出按 k 汇总的 Markdown 表与每个 run 的 sqlite 文件；表中每行满足 AC-16 | 实验记录 | 2026-10-08 最终 D1 网格 20 run、800/800 有效提交、汇总表已生成；见 001-evidence.md |

取消与终止：worker 没有取消语义，进程被杀即 run 中断，由 AC-08 覆盖。超时归入 AC-07。

## 设计与契约

### 事件

`events(run_id TEXT, seq INTEGER, type TEXT, ts REAL, schema_version INTEGER, payload TEXT)`，主键 `(run_id, seq)`。
`ts` 来自注入的时钟，测试用假时钟。`seq` 由协调器在追加事务内取 `max(seq)+1`；协调器单例、单写入者，所以不需要跨进程锁。

| type | 写入时机 | payload |
|---|---|---|
| `run_started` | run 开始 | `domain`、`material_id`、`material_hash`、`n`、`k`、`variant`（`C0`/`C1`）、`worker_model`、`worker_prompt_version`、`projection_version`、`judge_model`、`judge_prompt_version`、`budget` |
| `worker_started` | 取得信号量后 | `worker_id`、`based_on_seq`、`projection_hash` |
| `committed` | worker 输出通过校验 | `worker_id`、`based_on_seq`、`intent`（结构化）、`intent_key`（可序列化）、`item`、`latency_s`、`usage`（token 数） |
| `worker_failed` | 解析/校验/超时/预算失败 | `worker_id`、`based_on_seq`、`reason` |
| `judged` | 全部 worker 结束后 | `item_groups_pass1`、`item_groups_pass2`、`item_groups`（交集）、`intent_pairs`（配对 → 同/不同）、`judge_usage` |
| `run_finished` | 最后 | `committed`、`failed`、`total_usage`、`estimated_cost` |

不记录模型原始回复全文与 token 流。`committed.item` 是解析后的结构化题目。

### 协调器

- 输入：领域适配器、N、k、变体、时钟、随机种子（D4 用）。
- 用 `asyncio.Semaphore(k)`。每个 worker 任务：取信号量 → 读最新 seq 为 `based_on_seq` → 调用领域的投影构造 → 写 `worker_started` → 调用领域的生成（真实模型在线程池执行；D4 为 `await` 假延迟）→ 校验 → 在一个 sqlite 事务内写 `committed` 或 `worker_failed` → 释放。
- 全部任务完成后调用领域的两层判官，写 `judged`、`run_finished`。
- 判官调用或解析失败时不写 `judged`、`run_finished`；旧 run 的 worker 事件保留，重跑另建 `run_id`。未完成 run 不进入比例表。
- 协调器不看意图内容，不做任何接受/拒绝判断。

### 领域接口（`intentlog/domain.py`）

领域适配器须提供：
- `load_material() -> Material`：含 `id`、`hash`、可寻址单元列表。
- `intent_key(intent) -> Hashable`：结构化键。
- `build_input(material, projection_intents, variant) -> WorkerInput`。
- `generate(worker_input) -> RawOutput`：真实调用或模拟。
- `parse(raw) -> (intent, item)`，失败抛 `ParseError`。
- `validate(intent, item, material)`，失败抛 `ValidationError`。
- `judge_items(items) -> groups`（领域自行实现两遍交集的策略，D4 直接用隐藏 id）。
- `judge_intents(pairs) -> {pair: bool}`。
- `estimate_cost(n, material) -> Decimal`。

harness 对 `intent` 与 `item` 的内部结构只要求可 JSON 序列化。

### 分类器（`intentlog/classify.py`）

输入：一个 run 的事件序列。输出：冗余实例列表与汇总行。

```
for group in judged.item_groups:
    members = sorted(group, key=seq)
    first = members[0]
    for later in members[1:]:
        visible = later.based_on_seq >= first.seq
        conflict = judged.intent_pairs[(first, later)]
        collision = intent_key(first.intent) == intent_key(later.intent)
        if variant == C0: cls = UNSHARED
        elif not visible: cls = STALE
        elif conflict:    cls = SEEN_VIOLATED
        else:             cls = DRIFT
        emit(first, later, cls, intent_conflict=conflict, key_collision=collision)
```

`intent_key` 来自领域适配器但以可序列化形式随 `committed` 存入，分类器不反向依赖领域代码。

分类单位是重复组中的后来者与首个提交者组成的配对。`DRIFT` 是这个配对的关系标签：例如 `i` 声明题材 A 却产出题材 B，`j` 声明并产出题材 B，二者的产物重复，仍按上面的规则归为 `DRIFT`。它不证明 `j` 的展开发生了漂移；若要归责单个 worker，须另设意图与自身产物的判定，不属于本 spec。

### D1：公开文本出题

- 材料：一篇可合法用于本地实验的非虚构文本，2000–3000 英文词，存 `domains/d1_text/material/`，附来源与许可，按段落编号。具体篇目见 D-14；入库前核实选段词数及使用条件。
- 意图：`anchor`（段落号）、`question_type` ∈ {`recall`,`inference`,`vocabulary`,`sequence`,`cause_effect`}、`target`（一句话）。键 `(anchor, question_type)`。
- 题目：`stem`、`answer`，简答。
- worker 输入：材料全文 + 指令「出一道新题，JSON 返回意图与题目」。C1 追加「已有的意图」列表，每行 `段落 · 题型 · target`，措辞为否定式（避开这些）。
- 判官：题目层一次送全部 `(seq, stem, answer)`，要求输出「考同一事实或技能」的分组 JSON；跑两遍，第二遍打乱顺序，取两遍都成对的配对的传递闭包为最终组。意图层一次送全部候选配对的两份意图，逐对回答。
- 客户端：urllib，key 从环境变量读，温度 0，关闭 thinking，请求与回复不落盘。确切模型 ID 见 D-16。
- 预算：依据 [DeepSeek 官方价格页](https://api-docs.deepseek.com/quick_start/pricing/) 在起跑前核对当前模型价格；按峰时、输入缓存未命中和每次调用的最大输出量估算扫描费用，不把缓存或低谷折扣算作预算余量。超出 D-13 的上限不起跑。汇率换算假设与价格快照写入实验记录；本地闸门控制的是最坏情况估算，不保证供应商最终账单恰好等于估算。

### D4：模拟领域

- 材料：M 个合成题材，隐藏真值 id。
- worker：参数 p（遵守概率）、q（漂移概率）、延迟分布、种子。以 p 的概率从投影中未出现的题材抽意图，否则均匀抽；以 q 的概率让 `item` 的隐藏题材偏离 `intent` 的。测试可注入受控随机抽样与延迟计划；同一确定性测试还固定 run_id 与时钟。
- 判官：隐藏 id 相等，两层同源，无噪声。
- 用途：分类器与协调器的确定性测试；不用于任何研究结论。

AC-19 的五个测试场景须先固定抽样序列及以下前提，不能只设置概率后期待特定结果：

| 场景 | 固定前提 | 预期 |
|---|---|---|
| a | C1，`k=1`、`p=1`、`q=0`，题材数 `M ≥ N`；每次从尚未出现的意图中选择 | 冗余为 0 |
| b | C1，`k=N`，启动屏障保证全部 worker 在首个提交前取得投影；受控抽样保证至少两份产物重复 | 冗余均为 STALE |
| c | C1，`k=1`、`p=0`、`q=0`、`N > M`；受控抽样保证后起 worker 重复先前意图 | 至少一个 SEEN_VIOLATED |
| d | C1，`N=2`、`M≥2`、`k=1`、`p=1`、`0 < q < 1`；受控抽样使首个 worker 声明 A、产出 B，第二个声明并产出 B | 至少一个 DRIFT；不归责第二个 worker |
| e | C0，受控抽样保证至少两份产物重复 | 冗余均为 UNSHARED |

### 实验（`experiments/sweep_k.py`）

- 参数：N、k 列表、变体列表、每格重复次数、预算上限、输出目录。
- 每格一个 run、一个 sqlite 文件；跑完对每个 run 运行分类器，汇总为 Markdown 表落 `artifacts/`。
- 默认网格见 D-12。

## 决策与替代方案

| ID | 决策 / 选项与取舍 | 建议及假设 | 状态 | 风险 / 可逆性 | 决策人及批准依据 |
|---|---|---|---|---|---|
| D-01 | 产出形态：A 研究仪器 / B 可复用包 / C 先 A 后 B | C；数据模型按包边界设计 | decided | 低；A 的代码按边界分包即可 | 用户，2026-10-03 对话 |
| D-02 | 真实领域：D1 文本出题 / D2 报告章节 / D3 代码库 | D1；便宜、判官可做、不变量有结构与语义两层 | decided | 中；结论不一定推广，由后续领域验证 | 用户，2026-10-03 对话 |
| D-03 | 测试基底：D4 模拟 worker | 共用接口，确定性 | decided | 低 | 用户，2026-10-03 对话 |
| D-04 | 第一里程碑：失败比例表（全并行臂） / 三臂对比 / 先只做模拟 | 比例表；三臂等数据 | decided | 低 | 用户，2026-10-03 对话 |
| D-05 | 架构：单进程 asyncio + SQLite 单写入者 / 多进程 WAL / 内存 + JSONL | 单进程单写入者 | decided | 低；B 阶段若需多进程另立 spec | 用户，2026-10-03 对话 |
| D-06 | 分类单位：后来者（组内非首成员各一实例） / 配对 / 组 | 后来者；全序即败者判定 | decided | 低 | 用户，2026-10-03 对话 |
| D-07 | 题型：简答 / 选择题 | 简答；省成本、判官聚焦 | decided | 中；与真实场景差异在 evidence 中声明 | 用户，2026-10-03 对话 |
| D-08 | 题目层判官：两遍打乱取交集 / 单遍 / 两两比对 | 两遍交集；偏保守，噪声可控 | decided | 中；会漏判，由 AC-25 校准量化 | 用户，2026-10-03 对话 |
| D-09 | C1 投影措辞：否定式「避开」 / 肯定式分配 | 否定式；肯定式属增量接受臂 | decided | 低；措辞进 prompt 版本 | 用户，2026-10-03 对话 |
| D-10 | worker 失败：不重试 / 重试一次 | 不重试，缺口如实计数 | decided | 低 | 用户，2026-10-03 对话 |
| D-11 | 模型供应商：DeepSeek / 其他 | DeepSeek，worker 与判官同供应商 | decided | 低；可换 | 用户，2026-10-03 对话 |
| D-12 | 默认网格：N=40，k∈{1,2,4,8,40}，变体 {C0,C1}，每格 2 次 | 共 20 run、最多 800 次 worker 请求；若估算超 D-13 则不起跑，不静默缩小网格 | decided | 中；重复 2 次只给初步描述，不能当作精确总体比例 | 用户，2026-10-03 批准 0.3 |
| D-13 | 一次扫描预算上限 30 CNY，单 run 上限 2 CNY | 保持 D-12 的 20 run 网格；按 AC-24 的本地估算闸门执行，价格或汇率变化时先重新估算 | decided | 中；估算误差与供应商计费差异须在证据中记录 | 用户，2026-10-03 批准 0.4 的 30 CNY 修订；其余沿用 0.3 |
| D-14 | D1 材料篇目 | [George F. Chambers, *The Story of the Solar System*, chapter I](https://www.gutenberg.org/ebooks/47021)；提取后正文 2617 英文词、23 段，来源与内容哈希见 `domains/d1_text/material/chapter1.json`。Project Gutenberg 标为美国公有领域；作者卒于 1915 年，中国著作权法第二十三条规定自然人相关经济权利为终生及死后 50 年。题目只按选段内容判定，不把 1895 年的科学叙述当成现行事实 | decided；本地入库核查完成 | 中；历史科学文本可能含过时知识，来源的美国版权标记不代替其他地区使用条件核查 | 用户，2026-10-03 批准 0.3 的建议及核查条件；核查见 001-evidence.md |
| D-15 | 判官与 worker 是否同一模型 | 首轮同一模型；换判官模型留作后续敏感性检查，并在 evidence 中注明共享盲点风险 | decided | 中；判官与 worker 误差可能相关 | 用户，2026-10-03 批准 0.3 |
| D-16 | DeepSeek 的确切模型 ID | `deepseek-flash` 用于 worker 与判官；[官方模型与价格页](https://api-docs.deepseek.com/quick_start/pricing/) 于 2026-10-03 显示峰时缓存未命中输入 $0.30 / 百万 token、输出 $1.20 / 百万 token。实际起跑前再核对，变动须重估预算 | decided | 中；改用 Pro 版可能显著提高费用 | 用户，2026-10-03 批准 0.3 |

## 实现任务

- [x] T-01：`intentlog/log.py` 追加与查询（AC-01、AC-02、AC-03）。依赖：无。验证：`tests/test_log.py`。
- [x] T-02：`intentlog/domain.py` 接口与 `domains/d4_sim` 适配器（AC-17、AC-18）。依赖：T-01。验证：`tests/test_d4.py`。
- [x] T-03：`intentlog/coordinator.py` 信号量、投影、提交、失败、收尾（AC-04～AC-08）。依赖：T-01、T-02。验证：`tests/test_coordinator.py`，假时钟。
- [x] T-04：`intentlog/classify.py` 与汇总行（AC-09～AC-16）。依赖：T-01。验证：`tests/test_classify.py`。
- [x] T-05：D4 场景测试（AC-19）。依赖：T-02～T-04。验证：`tests/test_scenarios.py`。
- [x] T-06：D1 材料加载与校验（AC-20、AC-21）。依赖：D-14、T-02。验证：`tests/test_d1_material.py`。
- [x] T-07：D1 客户端、预算估算、两层判官（AC-22～AC-24）。依赖：T-06、D-15、D-16。验证：`tests/test_d1_judge.py`（假客户端）、`tests/test_budget.py`。
- [x] T-08：`experiments/sweep_k.py` 与报表（AC-26 的 D4 干跑部分）。依赖：T-03、T-04、T-07、D-12、D-13。验证：一次小网格干跑（D4）。
- [x] T-09：真实 k 扫描与判官校准，写 `001-evidence.md`（AC-25、AC-26）。依赖：T-08、用户标注。验证：人工；30 对中 5 对“不确定”单列。

## 运行与验证

- 协议正确性：`python3 -B -m unittest discover -v`，全部不联网。
- 模型实验：`python3 -B experiments/sweep_k.py --domain d1 --n 40 --k 1,2,4,8,40 --variants C0,C1 --repeats 2 --budget-cny 30 --out artifacts/sweep-<date>`。
- 预期产物：每 run 一个 sqlite；一张 Markdown 表，行为 (k, 变体, 重复序号)，列为 AC-16 字段；判官校准一致率。
- 记录：模型名、prompt 文件哈希、材料哈希、日期、实际费用。
- 协议正确性与研究结论分开：单元测试通过只证明 harness 与分类器按契约工作，不证明比例表有外推价值。

## 风险、未决项与实施门槛

- 0.3 与 D-12～D-16 已于 2026-10-03 获用户明确批准；0.4 仅获批将 D-13 的扫描上限提高至 30 CNY。D-14 的入库前核查已完成，见证据记录。
- 首次 D1 扫描的 800 次 worker 输出全部校验失败，已保留为无效历史记录；2026-10-08 修复后的最终网格有效完成。AC-25 的 30 对人工盲评完成，确定判断上的一致率为 23/25，5 对部分重合标为“不确定”。
- 校准样本刻意平衡判官正负并过采样两遍分歧，23/25 不能外推为判官总体准确率。两处确定漏报均来自两遍分歧；后续机制比较前须决定部分重合的语义规则，必要时换判官 prompt 或模型做敏感性检查。
- 共享可见性可能让 C1 的重复率高于 C0：这是结果而非失败，如实报告。
- 调整后续假设的证据：若 k 扫描曲线平坦且 C0≈C1，本次材料与网格下没有观察到可见性带来的明显差异；后续可优先检查意图 schema、投影内容与判官噪声，再决定是否扩大领域或更换协调机制。

## 变更记录

- 0.1：初始草案。设计五节已在 2026-10-03 对话中逐节确认；书面修订待评审。
- 0.2：澄清三类标签均为观察性分类，尤其 `DRIFT` 不归责后来者；为 AC-18、AC-19 增加确定性前提；收窄平坦曲线的解释。仍处于 In Review，未授权实现。
- 0.3：为 D-12～D-16 提出可评审建议，补充材料词数、现行模型 ID 与价格来源、起跑前最坏情况预算闸门及判官失败语义。所有新增建议仍待用户决定。
- 0.3 批准记录：2026-10-03 用户明确批准「001 修订 0.3 及 D-12～D-16 建议」；进入实施，条件及决策内容以本修订为准。
- 0.4：2026-10-03 用户在获知 23.589120 CNY 的当前估算及其非严格上界性质后，明确批准「30 CNY，保持网格」。D-13 扫描上限由 20 CNY 提至 30 CNY，单 run 仍为 2 CNY；其余沿用 0.3。
- 2026-10-09 验证记录：修复后的 20 run D1 网格与 30 对人工盲评均完成；将已批准的 0.4 标为 Verified。人工 5 对“不确定”与部分重合的语义边界作为后续研究限制保留，不改写本版验收条件。
