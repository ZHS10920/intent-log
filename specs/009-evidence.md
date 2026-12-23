# 009 v0.1 上游 owner 转交验收

用户批准 D-01～03。先运行 `python3 -B -m unittest tests.test_upstream_handoff.UpstreamHandoffTests.test_original_deliveries_survive`，新增用例在缺少上游转交接口时失败。实现后运行 `python3 -B -m unittest discover -v`，134 项通过。

历史命令（仓库根目录，输出目录须为新目录）：

```sh
python3 -B experiments/complex_return_coordinator.py /private/tmp/ccc-coordinator.git artifacts/ccc-return-handoff-009-verified --upstream-handoff
```

| 条件 | 核验 |
|---|---|
| AC-01、02 | U1 上两个 owner 原交付为 seq 4、8；U2 发布为 seq 10，两份原交付的复检为 seq 13、14。复数实得 7+4i，标量实得 3。 |
| AC-03 | seq 15 将复数失败转交给 lowering。seq 16 发布在 U2 上应用历史 Rust 补丁后构建通过的 U3。下游 bundle 只含各自的 C 文件，零编辑额度；发布候选及发布事件各只有两次，均为初次交付。 |
| AC-04、05 | seq 19、20 引用 U3 的依赖投影和原交付 4、8。seq 21 联合验收输出 3、4、3；seq 22 解决转交，seq 23 完成。7 次实际探针执行，包括两次初验、两次 U2 复检、两次 U3 复检和一次集成。 |
| AC-06、07 | [离线回归](../tests/test_upstream_handoff.py)覆盖重复通知、重复命令、冲突命令、owner 或路径不符、过期基版本、验收竞态、无路由、额度耗尽、补丁或构建失败、复检或集成失败、超时和取消。构建成功而后续复检失败时保留 U3 发布，禁止成功终止。 |

[汇总](../artifacts/ccc-return-handoff-009-verified/summary.json) · [协调器事件](../artifacts/ccc-return-handoff-009-verified/events.json) · [实际输出和可执行文件哈希](../artifacts/ccc-return-handoff-009-verified/probes.json) · [上游快照清单](../artifacts/ccc-return-handoff-009-verified/upstream-manifest.json)

重放使用预声明路由、宿主绑定的上游编辑回调、独立构建目录和只读断网容器。两个下游的验证回调使用同一历史可执行探针，各自只评价本路径；集成回调评价两项。模型调用为 0。权限结论限于受信宿主的候选发布接口，未测试任意外部代码隔离或自动根因定位。
