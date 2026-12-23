# 在 Orca 跑一轮订单协作

[Spec 012](../specs/012-orca-coordinated-delivery.md) 在 macOS 和 Orca 1.4.311 下验证。三个本地脚本分别负责订单契约 A、客户端与示例 B、金额格式化 C。点一次开始，插件自动收取交付、检查依赖、按额度派修和联合验收。无模型调用、网络业务操作、合并或推送。仅供受信示例使用。

## 准备工作区

用系统 Python 3、Git、可通过自检的 sandbox-exec 和已经运行的 Orca。在 intent-log 仓库根目录执行。建议使用独立 Orca 配置，以下命令会在当前 Orca 实例添加项目和开发插件。

```sh
python3 -B -m examples.orca_delivery
orca repo add --path "$PWD/artifacts/orca-012/Orders"
orca repo set --repo "path:$PWD/artifacts/orca-012/Orders" --external-worktree-visibility show
orca worktree list --repo "path:$PWD/artifacts/orca-012/Orders"
orca plugin inspect plugins/orca
orca plugin dev load "$PWD/plugins/orca"
```

首次生成时应只看到 orders-seed、seed-B、seed-C 三个分支，均从一份初始契约出发。已有样本不必重复生成，生成命令拒绝覆盖。011 使用另一目录，两个示例并存时用完整路径区分。

Host 权限只有 workspace:read。trusted-worker 可用当前用户权限启动本地 Python 和写入示例。开发目录改动会触发热重载。确认代码和权限后，按 CLI 当次给出的指纹加上 `--approve` 重新加载。保留目录结构，Python 组件位于插件上两级的源码仓库。

```sh
orca plugin open local.intent-log --panel run
```

## 观察结果

在「订单协作」选择交付时序和 B 的修复额度，点「开始协作」。脚本在分配的分支提交，以最后一行 `Intent-Delivery: <attempt>` 标记交付。协调器每两秒轮询，普通提交保持草稿。每次开始从同一初始提交新建分支。请勿在示例里放个人文件、手动切换分支或改动历史。

| 时序 | 额度 | 可观察结果 |
|---|---|---|
| B 先交付 | 1 | B1 先发布。A2 发布后四项复检失败，B 在独立工作区修复，联合验收通过 |
| A 先换版 | 1 | B1 按旧版提交，在新版失败。原文件在旧版通过后才派修，只有 B2 发布 |
| B 已适配新版 | 1 | B 明确领取新版再交付，零派修通过 |
| A 迁移无效 | 1 | A2 无法发布，运行中断 |
| B 先交付 | 0 | 报告额度已用完，未通过 |

面板列出每个角色最近一次交回的提交前缀和进度。列表中的「已发布」指协调器接受该份交付，整组以顶部联合验收为准。关闭面板不停止运行，重开会查询当前轮次。「取消本轮」停止本次工作。最长运行时间为 120 秒。worker 重启后只识别最近的归档编号，显示「结果未知」，不会自动续跑。可检查本机事件，再决定是否另开一轮。

## 核对与停用

```sh
orca plugin dev request local.intent-log coordination --data '{"op":"status"}' --json
```

按面板完整编号找到 `artifacts/orca-012-runs/<run>/events.sqlite`。例如在仓库根目录执行下列命令，将占位编号换成本次值。

```sh
sqlite3 -readonly 'artifacts/orca-012-runs/<run>/events.sqlite' \
  'SELECT seq, type, payload FROM events ORDER BY seq'
```

从 run_finished 的 evaluation_seq 回查 integration_checked，再沿 source_seq 和 bundle_seqs 找到上游契约及两份下游文件。按文件 SHA-256 和对应的 delivery_received 核对 Git 提交。材料回执仅代表脚本确认输入。详见[实测记录](../specs/012-evidence.md)。

原来的[手动比较](orca-orders.md)仍在 `orca plugin open local.intent-log --panel compare`。结束后用 `orca plugin dev unload "$PWD/plugins/orca"` 卸载开发插件。确认已停止并在 Orca 移除示例项目后，可清理本次生成的整个 `artifacts/orca-012`。该目录含全部临时提交和修复 worktree，旁边的事件归档可独立保留。
