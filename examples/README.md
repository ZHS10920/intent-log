# 订单 API 迁移接入示例

[English](README.en.md)

A 发布订单契约 `api_contract.json`。B 按 v1 交付客户端 `client.py` 和请求示例 `examples.json`，C 交付响应格式化程序 `formatting.py`。随后 A 把查询从 `status=paid`、`status=pending` 迁移为 `state=settled`、`state=open`。响应结构保持相同。运行示例后，可以从事件核对为什么只有 B 需要修复。

## 运行一次

使用包含 `examples/api_migration.py` 的源码副本。需要 macOS、可建立沙箱的 `/usr/bin/sandbox-exec`、Python 3 和 `sqlite3` 命令行工具。示例可直接用系统 Python 3.9.6 从源码运行，只用标准库，无需安装项目、准备凭据或启动模型。

在仓库根目录执行以下命令。示例已提供所有回调，并自动建立本轮数据库。

```sh
python3 -B -m examples.api_migration
```

成功时退出码为 0，输出一行 JSON。`status` 应为 `complete`，`repairs` 应为 `["B"]`，`final_bundle_seqs` 给出最终采用的发布序号。若沙箱自检失败，命令会报错并以非零状态退出。请在允许执行该自检的 macOS 环境重试。

复制本次输出中 `evidence` 的绝对路径，用 `cd` 进入该目录。每次运行都会新建目录，其中 `sandbox.json` 记录隔离自检，`objects/` 保存文件内容，`final-checks.json` 记录逐项业务结果。用下面的只读查询查看所有负责人的事件。

```sh
sqlite3 -readonly events.sqlite 'SELECT seq, type, payload FROM events ORDER BY seq;'
```

## 怎么判断只修了 B

每行依次给出事件序号 `seq`、类型和 JSON 数据 `payload`。下表的序号来自一次运行。核对自己的结果时，用引用字段的值查找对应的 `seq`。同一负责人一次发布的整组文件称为一个 bundle。

| 要核对的问题 | 在本轮事件里找什么 | 一次运行的结果 |
|---|---|---|
| 最初交付了什么？ | 按 `owner` 找 B、C 首次 `bundle_published`，记下序号和 `files`。再找 A 的 `upstream_published`。 | B #4、C #8，随后 v2 #10。 |
| 哪个版本失败了？ | B 的 `published_bundle_rechecked.bundle_seq` 指回旧 B。沿 `dependency_seq` 找到 B 的 `bundle_dependency`，再沿其 `source_seq` 找到 v2。检查 `failed_checks`。 | #13 复检 #4，依赖 #11 指向 #10。四项失败见下文。 |
| 谁接到了修复任务？ | 数完整个库的 `repair_started`，应只有一条，`owner` 为 B，`recheck_seq` 指回上述失败。C 的 `bundle_dependency` 只说明登记了依赖。 | #14 指向 #13。C 有依赖记录 #12，派工为零。 |
| 谁重新发布了？ | B 的第二条 `bundle_published` 用 `base_bundle_seq` 指回旧 B，`files` 包含两份修订。C 全程只有一次发布。 | B #19 基于 #4，C 仍为 #8。 |
| 最终采用了什么？ | `integration_checked.source_seq` 指向 v2，`failed_checks` 为 `[]`，`bundle_seqs` 引用新 B 和原 C。`run_finished.evaluation_seq` 指向这次集成检查，版本映射相同，`status` 为 `complete`。 | #20 在 #10 上验收 B #19、C #8。#21 引用 #20 完成。 |

旧 B 在 v2 上失败的四项为 `client.paid`、`client.pending`、`examples.paid`、`examples.pending`。即使摘要只有 B，若缺少关联事件、C 再次发布或最终验收失败，也无法确认本次迁移只修了 B 并成功交付。

## 接入自己的业务

接入方准备所有权、可写路径、初始文件、检查项和存取文件的方法。示例用 `ArtifactStore` 按内容哈希保存文件。文件引用是取回内容的键，`snapshot` 是契约的文件引用，事件序号由协调器分配。

| 回调签名 | 调用者与时机 | 输入和返回值 |
|---|---|---|
| `async validate(refs, snapshot, suite_hash)` | 每个 `BundlePublisher` 在发布校验和交付后复检时调用。 | `refs` 把路径映射到文件引用，`suite_hash` 标识检查套件。在指定契约上执行检查，返回失败 ID 列表，通过时返回 `[]`。 |
| `async publish_contract()` | 首轮交付后，`finish_after_delivery` 调用它作为 `next_publication`。 | 无参数。校验并保存 v2，返回快照引用。 |
| `fingerprint(owner, snapshot)` | 接入方首次登记时和协调器收到上游发布时同步调用。 | 返回该负责人所依赖内容的指纹。查询变化影响 B，C 只依赖响应结构。 |
| `async repair(job, context)` | 协调器派工后，由 `CheckpointHost.model_step` 调用确定性修复回调。 | 复制 `context.files`，读取 `context.dependency.snapshot`，仅替换 `job.allowed_paths` 中受 `job.failed_checks` 影响的文件。返回完整的路径到引用映射。 |
| `async evaluate(snapshot, bundles)` | 协调器在固定快照上做最终验收时调用。 | 读取契约和 `bundles` 中各负责人的文件，检查客户端、请求示例和格式化结果。写入 `final-checks.json`，返回失败 ID 列表，通过时返回 `[]`。 |

例如，B 的 `validate` 返回上面四个失败 ID 后，`repair` 返回形如 `{"client.py": "<新客户端哈希>", "examples.json": "<新示例哈希>"}` 的一个候选。两个文件一起提交。

1. 给 B、C 各创建一个 `BundlePublisher`，传入同一日志和运行 ID，以及各自的负责人、路径、套件哈希和 `validate`。调用 `dependency_published(old, fingerprint(owner, old))` 登记 v1，记返回值为 `dep`。用 `await publisher.submit("initial", 0, dep, dep, files)` 首次提交，确认两份回执均为 `bundle_published`。把发布器按负责人收进 `publishers`。
2. 调用一次 `await finish_after_delivery(publishers, publish_contract, fingerprint, repair, evaluate, remaining_repairs=dict.fromkeys(publishers, 1))`，给每个负责人一次修复额度。协调器选择复检对象、派工并扣额。`checkpoint_scanned` 和 `checkpoint_delivered` 记录修复上下文的交付。`CheckpointHost.submit` 经 `BundlePublisher.submit` 核对基版本及依赖版本，留下 `bundle_submitted`、`bundle_checked` 和成功时的 `bundle_published`。协调器依据最终检查判定是否完成。

[示例入口](api_migration.py)和[订单校验器](../domains/d2_api/__init__.py)提供完整实现。
