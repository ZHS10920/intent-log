# 012 v0.1 验收记录

2026-12-16，Orca 1.4.311，macOS arm64，系统 Python 3.9.6。本次仅验收 [Spec 012](012-orca-coordinated-delivery.md) 的 D-01～04、T-01～03、AC-01～07。[复现步骤](../examples/orca-coordination.md)。

## 真实宿主与受控交付

独立 HOME 和 user-data-dir，加载本地开发插件 0.2.0。声明 trusted-worker 和 workspace:read。真实 Orca、Git worktree、SQLite、macOS 沙箱，执行者为本机确定性脚本。模型调用 0，费用 0 CNY。无业务联网、外发、合并或推送。

先走查六轮，收紧过期回执、缺件、异常换版和面板断开处理后，再运行下列六轮及一次运行中卸载。时间取事件首尾间隔。提交列按交付顺序列出 Git 前缀。每轮从同一 A1 起步。

| 场景 | run | 秒 | 交回 | 派修与结论 |
|---|---|---:|---|---|
| B 先发布 | 1797419548617-82049261d714ae36 | 9.35 | B 8efe5f1c → A 145537d7 → C ce482d7a → B e02777aa | 1 次，通过 |
| A 先换版 | 1797419559211-f920481a4d71553c | 10.06 | A 2e02c4f6 → B ac6e119e → C e483b937 → B 90eee4d8 | 1 次，通过 |
| B 主动领取 A2 | 1797419570774-96c79b8fe58c7b93 | 5.34 | A 99051459 → C 6fe12a08 → B aae68140 | 0 次，通过 |
| A 迁移无效 | 1797419577600-c99617be0991302c | 3.03 | A 330dafb2 → B 288beffd → C aa3b1e93 | 0 次，迁移被拒并中断 |
| B 额度为 0 | 1797419582421-0041082630cd3cbc | 4.73 | B 7924c230 → C eb3d016d → A 2d5f2845 | 0 次，repair_exhausted |
| 面板取消 | 1797419588675-a6c35e6c1902a828 | 1.40 | 无 | 0 次，中断 |
| 运行中卸载 | 1797419621453-cdc9f8a4616df1ba | 1.56 | 无 | 0 次，中断 |

- AC-01、02。在真实面板通过 CLI 点击「开始协作」，切到手动比较再切回，同一轮继续。其余时序通过同一宿主的 coordination 请求选择。表中前六轮分别在运行中、终态后重复原请求，各 2 次，共 12 次均返回原编号，没有额外派工。双窗口竞态用假 Host 覆盖。另添加 011 独立样本，原 orders 请求对旧 B、新 A 仍返回四项新增失败。
- AC-03、04。第一轮 B 在 #17 发布，A 在 #19 发布，#22 对原 B 复检失败。第二轮 A 在 #15 发布，B #19 首投依据 #2，#21 在 #16 对应的 A2 下被拒，#22 用原文件在 A1 通过。修复的发布基线分别为 #17 和 0。共同失败项为 client.paid、client.pending、examples.paid、examples.pending。两轮均为 #23 派修、#30 发布 C、#34 发布修订 B、#35 联合检查零失败、#36 完成。校验中途换版由确定性异步测试覆盖。
- AC-05。两次修复都只分给 B，独立工作区包含实际 A2 和原 B 文件。派修扣除唯一额度。用脚本控制提交顺序，C 先写草稿并在修复等待时完成，修复脚本等到 C 交回再提交。协调器不阻塞 C。无需手工补文件、提示或分派。该时序证明可以交错推进，未测自然调度概率。
- AC-06、07。独立以只读 SQLite 和 Git 核对全部 13 轮的唯一终态、分支、交付标记、基线差异路径、每个文件 SHA-256、修复区输入、最终组合及套件。套件 SHA-256 为 `b82017c29fcaed9262ae5e27f898329d79e38db19bd56fd4a3b3413765aeacf6`。未发现模型检查点、提示、终端输出或原始提交正文。取消和卸载时均从 #13 到 #14 中断。卸载后重新读取插件列表确认已移除，协调器进程已退出，三个主工作区均干净。
- 退出独立实例后，默认 Orca 实例仍在运行。清理本次临时配置、011 和 012 示例仓库及生成类型。只在本机忽略目录保留 `artifacts/orca-012-runs/<run>/events.sqlite` 和 `screens/` 内 7 张真实面板图。归档保存完整提交引用、文件哈希和事件，临时 Git 对象已清理。重现需重新生成样本。

## 测试先行与回归

- T-01。[协调测试](../tests/test_orca_coordination.py) 最初因缺少 delivery_routes 失败，[Git 测试](../tests/test_orca_git_delivery.py) 最初缺少样本模块。测试曾暴露 C 先于修复结束、兼容样本时序错误、过期拒绝回执仍能派修、缺文件仍设置交付标记、评价期间额外发布仍能完成。修正后，仓库根目录 `python3 -B -m unittest discover -v` 152 项通过，0 跳过。宿主允许调用系统 sandbox-exec，候选仍需通过隔离自检。
- T-02。[进程测试](../tests/test_orca_session.py)、[控制器测试](../plugins/orca/tests/coordination.test.mjs)、[面板测试](../plugins/orca/tests/coordination.test.ts) 先因缺模块失败，追加的断开测试复现面板通知异常干扰派工。修正后 `node --test plugins/orca/tests/*.test.mjs` 10 项通过，`orca plugin test plugins/orca` 含两项面板测试共 12 项通过。
- T-03。`orca plugin validate plugins/orca`、`orca plugin inspect plugins/orca`、`orca plugin check plugins/orca` 通过，两面板共四个模拟渲染场景。真实插件验证见上表。日常 Orca 未安装本开发插件。

## 证据边界

超时通过缩短计时器注入，未实等 120 秒。实际验证了切换面板、重载后显示未知、取消和卸载。未强杀整个桌面宿主或测试掉电。协调器进程丢失后不重派、不恢复。材料回执只证明脚本核对输入。D-05、T-04、AC-08 未授权，未启动任何真实 Agent，不据此推断其自主协作、成本或停止能力。
