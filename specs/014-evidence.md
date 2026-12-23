# 014 v0.1 · Orca 只读依赖检查的离线验收

2026-12-17，D-01～05、T-01～04。结论限于 [014](014-orca-dependency-discovery.md) 的 Python 子集、受控 Git 仓库和 013 已有对象。**建议把发现入口用于第一次定位。** 013 首投里，直接定位到一个文件的一处关键字调用。修订后这条告警消失，仍有未覆盖的动态语法。没有从静态结果发起正式协作或派修。

## AC-02～04、08 · 调用点真值

[答案和分母](014-samples.md)及[清单](../tests/discovery_cases.py)先于发现器冻结。首轮 Python 测试缺少发现器模块，worker 测试缺少观察入口，面板测试找不到「选择 · b」。后续反例覆盖 global 重绑定、setattr、间接别名、输入上限、过期响应和个人路径。首次运行留出组前冻结下面两个分析文件，之后的调整限于宿主、界面及验收工作，未据留出结果调规则。

| 文件 | SHA-256 |
|---|---|
| tests/discovery_cases.py | 955cece5260658daeb640cf8e17ee62211514eefb7e372252f06a341133d4cbc |
| specs/014-samples.md | 1731b9acaf4f1b707287abccdef982b00bba0d326f7ed5dab6d9092a7e5b9714 |
| examples/orca_daily/discover.py | 867e86c35ab13efbf9fdd736aa667005819789d70ce60d1afc38a324cf3852e3 |
| examples/orca_daily/call_rules.py | 53b8fb5c064ea7f7de5a11fad9339de8f2e4cb893edaec808edd0bb60f151ca5 |

正例取新接口与当前调用组合失败。四格顺序为旧旧、旧新、新旧、新新。错误拒判计入支持集分母，正例漏检计 FN。拒判不计为匹配。

| 组 | TP | FP | FN | TN | 正确拒判 | 错误拒判 | 确定判断 / 支持项 | 确定判断 / 全组 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 固定 24 | 8 | 0 | 0 | 8 | 8 | 0 | 16/16 | 16/24 |
| 留出 4 | 2 | 0 | 0 | 2 | 不适用 | 0 | 4/4 | 4/4 |

留出组为本地原创两包小仓库，两个 print.py，分支 press、book、other。copper 为 1110 仅组合失败，linen 为 0000 基线已有问题，paper 为 1001 需要新版，wood 为 1111 位置调用匹配。仅导入文件和无关改动未收到调用告警。同一作者预设标签，不能外推到其他团队的生产项目。

- **013 归档**。对保留副本固定共同基线 3435c1e、A b06868f、C 3beda31，只替换 B。B1 276efa5 的 intentlog/coordinator.py 第 45 行仍传 upto_seq，旧版接受，新版拒绝，1100。接口改动已经影响原调用。B2 86bc6d4 改用 through_seq，1001。A 已改测试和原位置调用均未报警，C 无该符号的直接调用。共 5 条调用规则，其中 project_intents 4 条，另 1 条来自 C 的预算测试。输出 15 条测试关联证据，含 test_concurrency_based_on_and_projection 和 test_projection_only_contains_prior_commits。同一测试可有直接、间接两种依据。32 组缺口按文件及原因合并，包含 lambda 与动态查找。B2 显示检查范围不完整。
- **013 动态对照**。[已归档的真实运行](013-d06-evidence.md)由固定套件验证首投、分配一次领修并复验。014 只做静态回放，没有重跑模型、测试候选或推断接单人。
- **第二接口**。临时副本只改 require_budget 的 scan_limit 为 total_limit，并将独立分支 sweep_k 的一个位置实参改成 list(estimates)。四个位置调用仍匹配。三个关键字调用失败，均在未分配的 tests/test_budget.py，关联 test_over_budget_refuses_before_request。未执行被扫描的实验入口。

### 同一批样本的三种提示策略

每格依次列出模块导入、直接调用目标符号、四格绑定失败。调用点只统计清单指定的符号。首种策略只能提示文件。最后一种执行了所有目标调用的检查，表中列出实际报警数。共享索引耗时单列，增量时间为在内存索引上重复 100 次的单次均值，均不含 Git 和界面。

| 样本 | 提示文件 | 误报文件 | 定位并报警的调用点 | 误报调用点 | 建索引 ms | 策略增量 μs |
|---|---|---|---|---|---:|---|
| 013 B1 | 21 / 3 / 1 | 20 / 2 / 0 | — / 4 / 1 | — / 3 / 0 | 171.81 | 10.26 / 2.58 / 55.25 |
| 013 B2 | 21 / 3 / 0 | 21 / 3 / 0 | — / 4 / 0 | — / 4 / 0 | 172.91 | 11.47 / 2.86 / 56.23 |
| require_budget | 10 / 5 / 1 | 9 / 4 / 0 | — / 7 / 3 | — / 4 / 0 | 171.88 | 10.25 / 2.78 / 148.16 |
| 留出组 | 2 / 1 / 1 | 1 / 0 / 0 | — / 4 / 2 | — / 2 / 0 | 1.26 | 0.50 / 0.32 / 50.90 |

## AC-01、05～08 · 工作流和成本

macOS 27.2.1 arm64，系统 Python 3.9.6、Git 2.50.1、Node 22.22.3。模拟 workspace.list，实际启动独立本机 Python 读取器。每次冷扫使用新进程，不清操作系统文件缓存。013 B2 三工作区为 54 个组合文件，基线和改动合计 58 个唯一 Python blob、335,423 字节。最终一轮冷扫依次 728、727、698 ms，均低于 5 秒。再次请求 306、312、276 ms，每次重解析 0 个文件。无大仓库时延结论。

| 操作 | 面板操作数 | 手工输入 / 新检查代码 | 自动化耗时 |
|---|---|---|---|
| 无配置首次发现 | 默认项目选两支再检查共 3 次，三支共 4 次，换项目另加 1 次选择 | 0 项 / 0 行 | 留出组三支，目录 168 ms，扫描 488 ms，6 个文件、796 字节 |
| 重查同一选择 | 点检查 1 次，或点跟踪 1 次后自动轮询 | 0 项 / 0 行 | 留出组刷新 259 ms，未重新解析 |
| 已登记且唯一匹配 | 预览 1 次，正式开始需再确认 1 次 | 复用已有配置及检查，新增 0 项 / 0 行 | 临时受信双分支预览 435 ms。开始只验证模拟请求 |
| 未登记项目进入正式协作 | 未接通 | 仍需受信套件、范围、路由和 Agent 绑定 | 未测 |

点击按控件选择或按下计数。离线挂载未测真人用时，未在实际可见窗口验证插件装载、后台可见性或不同 Orca 版本。未加载开发插件。无新增 Orca 窗口、Agent、模型请求或费用，0 元。

- 额外实测一次真实 10 秒轮询。临时 Git 仓库和真实 reader，模拟宿主。首扫 419 ms，1 处失败。原引用轮询 10,217 ms，重解析 0。两次提交后分别在 10,101 和 10,111 ms 返回 changed，重新判断各用 240 和 234 ms，各解析 1 个文件，告警依次变为 0、1。关闭后进程退出，未创建个人配置目录。订阅随面板请求续期，另有不超过 30 秒的空闲回收。
- [Python 专项](../tests/test_orca_discovery.py)、[worker](../plugins/orca/tests/discovery.test.mjs)和[挂载测试](../plugins/orca/tests/daily.test.ts)覆盖重复、错库、截断、重叠、模拟多基线、污染配置、脏文件、链接、Git 命令白名单、导入哨兵、主目录脱敏、超限、超时、切换、乱序、断开和独立确认。正式预览仍走原 bind 和套件校验，发现摘要不能启动。清单权限保持 workspace:read。
- 边界为 2,000 个 Python 路径、单 blob 256 KiB、合计 16 MiB、单轮 15 秒、最多 100 条且另有响应字节限制。解析器在可终止进程中运行，限制文件描述符、core 和墙钟。系统拒绝额外的 RLIMIT_DATA 设置，未承诺硬内存隔离。解析失败、动态调用、默认值含义、跨语言关系和提交前冲突都不能用参数匹配排除。

## 复验入口

从仓库根目录运行。对照入口要求本机仍保留 013 副本和对应 HEAD，普通测试无此依赖。

~~~sh
python3 -B -m unittest discover -v
node --test plugins/orca/tests/*.test.mjs
python3 -B -m examples.orca_daily.trial
python3 -B -m experiments.orca_discovery_trial
~~~

Python 201 项、Node 17 项通过。用本机 Orca 包内 Node CLI 的 plugin validate、test、check 指向 plugins/orca，临时 HOME、禁止网络出站、禁止 open 和启动 Orca，全部成功。plugin test 共 24 项，含 Node 用例，不重复相加。013 的 early、late、compatible、broken、offline、unclaimed、cancel、disconnect 共 8 个离线场景符合既有预期。T-04 的[对照入口](../experiments/orca_discovery_trial.py)与[工作区驱动](../examples/orca_daily/discovery-trial.mjs)复查以上数据。

后续优先测未参与开发的实际项目，确认真实调用关系覆盖率和接入时间。D-06 未实施。
