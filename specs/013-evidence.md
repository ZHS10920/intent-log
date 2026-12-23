# 013 v0.1 · 日常工作流离线验收

2026-12-16，macOS、系统 Python 3.9、Node 22、Orca 1.4.311 的离线测试工具。覆盖 [D-01～05、T-01～03](013-orca-daily-coordination.md) 及 AC-01～08 离线部分。[使用说明](../examples/orca-daily.md)

**结论**。两个交付顺序均在真实 Git 副本中复现 `caller.C1` 不兼容，B 通过原终端标识领取一次修复任务，修订后联合检查通过。兼容变化与 B 原有错误均没有派修。八个场景的预期结果全部符合。没有新增 Orca 主应用、Agent 会话或模型请求，预算使用 0 元。未开发加载到个人 Orca，没有更改个人配置或实际项目分支。

## 验收对象

- 基线 `3435c1e5bf3ff3aaa96ee9572b26d95021c8cea4`。每个场景用独立临时本机克隆及三个 Git 工作区。A 在副本修改 project_intents 的参数名并更新对应测试，B 首投保留旧调用，C 增加额度边界测试。代码修改和提交由[离线驱动](../examples/orca_daily/trial.py)完成。工具进程使用固定的模拟终端标识，调用真实 [sync、deliver、wait](../bin/intent-log) 和 Unix socket。
- 受信套件 `projection-v1`，SHA-256 为 `df47b87d337df63e165c9c766acfce97ce445cc23332600c60c9af8f3ab9485d`。固定检查包括投影边界、库测试、调用方 C0/C1 执行及历史偏移、预算边界和预算测试。初始、按角色复检及最终组合均使用 [macOS 隔离目录](../examples/orca_daily/isolation.py)。只披露已知形状的函数签名，不把源码和测试原文放入事件。
- early、late、offline 还经过 [Node worker](../plugins/orca/daily.mjs) 的实际目录查询、预览、启动、续租及结束路径，[假 Host](../examples/orca_daily/trial-worker.mjs) 只回应 workspace.list。其余场景直接向真实 Python 协调器送入控制消息，以便注入故障。Orca 面板在独立的离线挂载测试中验证。
- 每个运行退出前核对唯一终态、提交头、工作区清洁度、子进程退出、凭据与 socket 清理。原始临时仓库与 SQLite 随场景删除。完整提交引用、工具数和结果摘要保存在本机忽略路径 `artifacts/orca-013/2026-12-16-offline.jsonl`。重跑会生成新的运行号和提交号。

## T-03 场景记录

| 场景 | 运行号 | 结果 | 派修 / 领取 | 证据 |
|---|---|---|---|---|
| early | 06054f98f5edb2b6 | complete | 1 / 1 | A2 先发布，B1 在新版失败、旧版通过，#33 联合通过 |
| late | c16e08f07ed2e016 | complete | 1 / 1 | B1 先通过，A2 到达后重验相同 B1，#33 联合通过 |
| compatible | fd6e4b1a37021606 | complete | 0 / 0 | A 只改注释，B 可用，#24 联合通过 |
| broken | 110cb0ecf89abcbd | incomplete | 0 / 0 | B 在原依据也失败，failed_on_original_basis |
| offline | e12b4182c3db8971 | complete | 1 / 1 | B 首投工具退出，同一标识另起工具按原票领取，#33 联合通过 |
| unclaimed | 8d4b4c32a166eee3 | interrupted | 1 / 0 | 明确显示待领取，随后取消，无联合通过 |
| cancel | 0422eb3f525e8c41 | interrupted | 0 / 0 | 主动取消，终态原因 cancelled |
| disconnect | 5fc81f3b450f0901 | interrupted | 0 / 0 | 关闭控制管道，终态原因 host_lost |

## 条件和回归命令

| 条件 | 检查与限制 |
|---|---|
| AC-01 | [工作区准入](../examples/orca_daily/project.py) 核对 Host 归属、规范路径、Git 公共目录、基线、每次差异和套件哈希。错库、截断、重复、脏树、链接、越界后撤回、配置多余命令均被拒绝 |
| AC-02 | 只有签发并经工具确认的依据可交付。另一终端抢占失败，同一请求重放只收一次，同标识改内容被拒绝。冻结依据独立于最新依赖，未写 checkpoint_delivered |
| AC-03、04 | 上表两种时序、两组无修复对照、同票恢复、无人领取。测试用假时钟和模拟响应核对本地续查只重复 wait。C 在首投前已独立通过 |
| AC-05 | 基线、允许路径、固定断言、Git 字节及历史检查。联合验证挂起期间推进分支，原结论被拒。隔离自检覆盖外部文件读写、网络及执行其他程序，失败无宿主回退 |
| AC-06 | 面板重开只读状态，按运行号停止。测试覆盖租约超时、断连、取消、迟到交付、缺终态及残留活动标记。未确认清理时旧成功显示待核查 |
| AC-07 | 独立测试驱动限制可启动程序，假 Host 仅允许 workspace.list，复用同一 Host 连续跑两轮并模拟失联。插件测试使用打包 CLI，系统策略禁止启动 Orca 主程序、open 和外网。回归前后均只观察到同一个主应用进程 PID 39724。未为此执行需真实应用的专用批次，跨样本切换专用配置仍须另测 |
| AC-08 | 本机真实源码副本、真实 Git 提交、固定检查和独立工具进程。无人手工转述修复信息。Agent 由脚本替代，没有验证真实模型遵守约定、真实终端身份持续性或宿主工具时限 |

- `python3 -B -m unittest discover -v` 通过 181 项，含 [013 测试](../tests/test_orca_daily.py)。首轮全量回归发现修改 006 的沙箱会触发 007 源码冻结校验，已恢复原文件并分离 013 的树验证器，未改冻结哈希。
- `node --test plugins/orca/tests/*.test.mjs` 通过 12 项。Orca 打包 CLI 的 `plugin validate plugins/orca`、`plugin test plugins/orca`、`plugin check plugins/orca` 均通过。含 [面板交互](../plugins/orca/tests/daily.test.ts) 共 16 项，3 个面板共 6 个渲染场景。清单权限仍只有 workspace:read。
- `python3 -B -m examples.orca_daily.trial` 跑完上表八个场景。验收中曾发现修复票据查询只接受首投票据，以及空值选项导致下拉框无法渲染。两项均已修复并复验。
- D-06、T-04 未批准。不能把离线结果视作真实 Agent 自动修复成功，也不能将 012 的合成订单授权用于本仓库源码。
