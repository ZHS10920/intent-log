# 011 v0.1 验收记录

2026-12-16，macOS 27.2.1 arm64，Orca 1.4.311，Python 3.9.6，Node 22.22.3，Apple Git 2.50.1。仅本地受信示例。无模型或付费调用，无外发或发布。实现与复现见[使用说明](../examples/orca-orders.md)。

## 先验缺口和回归

- T-01 的 [Git 测试](../tests/test_orca_compatibility.py) 首次运行缺少样本模块而失败。补齐[样本](../examples/orca_orders.py)和[比较器](../examples/orca_compare.py)后纠正测试中的临时目录名。嵌套沙箱不通过自检，改在本机运行，仍由原 macOS 沙箱执行候选。仓库根目录 `python3 -B -m unittest discover -v` 142 项全部通过，含 011 的 6 项，无跳过。
- T-02 的 [worker 测试](../plugins/orca/tests/worker.test.mjs) 首次缺模块。补测时取消预览仍收到迟到响应、两窗口同时预览有一个被拒，分别复现后修复。现在仅实际比较互斥。面板测试先因缺少带差异数量的明细按钮而失败。[面板回归](../plugins/orca/tests/panel.test.ts) 验证换版清除旧结论、目标通过及明细。最终 `node --test plugins/orca/tests/*.test.mjs` 6 项通过，`orca plugin test plugins/orca` 含面板共 7 项通过。
- T-03 的 `orca plugin validate plugins/orca`、`orca plugin inspect plugins/orca` 与 `orca plugin check plugins/orca` 通过。两个模拟渲染场景分别展示正常选择和缺失样本。仅声明 workspace:read，使用 trusted-worker 本机进程。

## AC-01～08

| 条件 | 验证和界限 |
|---|---|
| AC-01、04 | Git 临时仓库实测脏文件不改变快照，拒绝错误版本、HEAD 前移、非预期契约、缺失、超限、符号链接、跨库及工作区消失。假 Host 验证顺序变化、身份歧义、同路径替换、远程及跨项目。真实 Orca 识别同一项目三个本地 worktree。 |
| AC-02、03 | 在临时样本用 merge-tree 核对 A 与 B、A 与 C 无文本冲突，三个 owner 改动路径互斥。对照结果见下表。 |
| AC-05 | 真实沙箱通过自检。另注入解释器缺失、自检失败、执行超时、输出超限、进程异常、无效及缺失结果。拒绝判定。未对恶意仓库做安全认证。 |
| AC-06 | 重跑结果一致。Node 覆盖并发请求、取消、迟到、重新请求及真实 Python 子进程退出。面板用请求对象关联当次冻结选择，关闭时取消。未实测强杀整个宿主、完整 60 秒超时或系统崩溃后的恢复。 |
| AC-07 | 独立核对 B 文件 SHA-256。真实 worker 三次各返回四个提交、五份内容哈希和同一套件，检查 ID 按 owner 映射。三个样本工作树验后均干净。没有协调日志写入路径。 |
| AC-08 | 隔离 HOME 和应用配置加载开发插件，核对授权，运行面板及 worker 对照，卸载后回读插件清单确认消失。退出独立实例，日常实例仍运行。清理临时仓库、配置、模板、生成类型。未修改日常 Orca 插件。 |

## 实际面板操作与 worker 返回值

以 `orca plugin shot local.intent-log --act` 在隐藏的测试窗口选择 B 或 C、点击比较、按下与期望数量完全匹配的明细按钮。每次自动恢复初始选择。最终三组共 8 个动作成功，无挂起请求或面板报错。再用 `orca plugin dev request local.intent-log orders` 在真实宿主请求 preview 和 compare，按同一版本映射独立断言逐项结果。首次引导遮挡了真实面板截图，未验证无遮挡的实时视觉布局。留存的预览图来自独立的模拟渲染。

| 客户端 / 格式化 | 基线失败 | 目标失败 | 明细按钮的新增 / 消失 / 持续 |
|---|---|---|---|
| B1 / C 修订 | 无 | 四项 B | 4 / 0 / 0 |
| B2 / C 修订 | 四项 B | 无 | 0 / 4 / 0 |
| B1 / C 初版 | formatting.holdout | 四项 B 及 formatting.holdout | 4 / 0 / 1 |

四项 B 为 client.paid、client.pending、examples.paid、examples.pending。检查套件 SHA-256 为 `b82017c29fcaed9262ae5e27f898329d79e38db19bd56fd4a3b3413765aeacf6`。测得提交如下，重新生成时 Git 时间戳会影响 ID。

| 工作区 | 初版 | 修订版 |
|---|---|---|
| A | 0a3e6e666f7a5bd732a6be8e21c9bdec8ebc29f3 | 5381c03a87d20677737b4f2f7bf85ee8a110a132 |
| B | 1903afb1a38fc5b8359488ac56e911175a95e70c | 0fdc2b7d035356d10f544c7ac87f817f80e8a9fc |
| C | 1f45b681a945fffcef140b066b5743b3176e1181 | e76147515ddb0855f9030629211daa9f70ba3218 |

本机 `artifacts/011-evidence/` 保存回归输出、动作回执、worker 核对结果和模拟预览。动作回执里指向临时截图的路径已随测试实例清理。证据不代表完整仓库保证、真实 Agent 协作或持续检测。
