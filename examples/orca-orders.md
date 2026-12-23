# 在 Orca 比较订单契约

[Spec 011](../specs/011-orca-worktree-compatibility.md) 的本地开发插件，限 macOS、受信订单示例、Orca 1.4.311，使用系统 Git、Python 3 和通过自检的 sandbox-exec。无需模型、密钥或额外包。保留源码目录结构，worker 从插件目录向上两级找 Python 组件。直接安装一份孤立的插件目录无法运行。

## 准备

在仓库根目录执行。第一条命令在忽略目录 `artifacts/orca-011` 创建独立仓库和两个 linked worktree，已有目录时拒绝覆盖。示例只在本机生成提交。

```sh
python3 -B -m examples.orca_orders
orca repo add --path "$PWD/artifacts/orca-011/Orders"
orca repo set --repo "path:$PWD/artifacts/orca-011/Orders" --external-worktree-visibility show
orca worktree list --repo "path:$PWD/artifacts/orca-011/Orders"
orca plugin validate plugins/orca
orca plugin inspect plugins/orca
orca plugin dev load "$PWD/plugins/orca"
```

核对三个工作区 api、client、format。首次加载会提示授权。只在确认当前代码可信、申请的 Host 权限为 `workspace:read` 后使用 CLI 当场给出的带 `--approve` 的加载命令。受信 worker 拥有本机用户权限，开发目录的修改会自动重载。请勿在示例工作区放入不受信代码。完成 Orca 首次引导，打开工作区后运行：

```sh
orca plugin open local.intent-log --panel compare
```

## 比较

面板从预设路径绑定三个工作区，每个下拉框对应该分支 HEAD 及其第一父提交。标签按示例生成时的顺序命名。仅对原始示例使用；提交移动后重新预览并核对完整 ID。未提交的修改不参与。

1. 保持 A 基线 v1、目标 v2，B 选 v1，C 选修订版。点「比较版本」。预期 B 新增四项失败，C 通过。
2. 将 B 换为 v2 再比较。预期基线的四项失败在目标消失，目标全部通过。
3. B 选回 v1，C 选初版。此时两组都无法格式化小额订单，`formatting.holdout` 归入持续失败。
4. 展开明细核对提交、每一项检查、输入 SHA-256 和套件标识。结果仅针对这四个文件，不能推断 Agent 使用过哪个版本、完整分支能合并或修复已交付。

若显示无法判定，检查三个工作区是否在同一本地项目下、外部工作区是否可见，以及系统 Python、沙箱自检是否可用。不要关闭隔离来运行样本。

## 结束

```sh
orca plugin dev unload "$PWD/plugins/orca"
```

从 Orca 移除此次添加的 Orders 项目。确认没有要保留的工作后可移走或删除示例目录 `artifacts/orca-011`。开发插件卸载不会自动清除示例。
