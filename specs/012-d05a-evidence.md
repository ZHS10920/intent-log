# 012 v0.2 · T-04a 原生启动探针验收

2026-12-16，macOS arm64，Orca 1.4.311，Node 22.22.3，系统 Python 3.9.6。仅 [D-05a 和 T-04a](012-d05-real-agents.md) 的 AC-08a、AC-08d 探针范围。模型调用 0，费用 0 USD，未使用模型凭据，未运行真实 Agent。

## 结论

原生 agent.launch 经过了同插件的 agent.launch.before。四个工作区能各自绑定唯一终端和进程。四个进程曾同时存活。通过公开接口可以继续探索真实 CLI 接入，目前无需改 Orca 源码。

工作区列表返回 identity 键，钩子实测返回项目 ID 与绝对路径组成的物理键。两者通过同一本机项目、受信路径、分支和 Git 基线关联。启动请求不发 prompt。钩子预分配的终端号、Host 返回值、子进程继承的 ORCA_TERMINAL_HANDLE 逐字相同。CLI 标识选用本机没有安装的 aider，实际命令为受限 Python 占位程序。此结果不证明 Claude Code 的信任检查、启动参数、模型调用、工具权限或子进程回收。

## 最终复验的逐次对照

表中工作区标识取末八位，终端号取 term_ 之后八位。完整 ID 先比对再缩写。PID 退出由独立 Python 监督进程检查，最后再用系统进程表复核。回执丢失行故意忽略执行者的最终确认。

| 场景 | 工作区 | 钩子 | Host | 进程环境 | PID | 结果 |
|---|---|---|---|---|---:|---|
| 初始 A | Orders · 8422e917 | 6ff9b83c | 6ff9b83c | 6ff9b83c | 93046 | 已退出 |
| 初始 B | Client · 9a254503 | 0df54472 | 0df54472 | 0df54472 | 93076 | 已退出 |
| 初始 C | Format · 95541385 | 651a6bb7 | 651a6bb7 | 651a6bb7 | 93106 | 已退出 |
| 新修复区 B2 | Repair · daa8fca4 | 56ca59cd | 56ca59cd | 56ca59cd | 93149 | 已退出 |
| 取消 | Orders · 8422e917 | 31007a20 | 31007a20 | 31007a20 | 93730 | 已退出 |
| 丢确认 | Orders · 8422e917 | 02e3bd38 | 02e3bd38 | 02e3bd38 | 93972 | 确认超时，已退出 |
| 停心跳 | Orders · 8422e917 | a2be7191 | a2be7191 | a2be7191 | 94279 | 租约到期，已退出 |
| 控制连接断开 | Orders · 8422e917 | 3ee4b905 | 3ee4b905 | 3ee4b905 | 95263 | 已退出 |
| 运行中卸载 | Orders · 8422e917 | 0ceb3673 | 0ceb3673 | 0ceb3673 | 95557 | 已退出 |
| 退出独立宿主 | Orders · 8422e917 | 40dd251a | 40dd251a | 40dd251a | 96887 | 宿主和进程均退出 |

- 七轮按表中顺序为 `ecd14f7926f2c160`（前四行）、`cb83ae2f97bfe3cd`、`043224ca175a956d`、`f59e89f414e525e8`、`fcbcd127613b5799`、`4a9d1c8498042c45`、`00a964ef64c4c752`。在初始三者启动后创建 Repair，发现新工作区后单独绑定。重复启动 A 取得原记录。各组间先核对退出再继续。
- 本机忽略目录 `artifacts/orca-012-probe/` 中保留每轮 `<run>/events.sqlite` 及 `attempts.csv`。14 轮自动化归档共 20 次关联，包含修复前的失败与复测。筛选 final_suite 为 True 可得上表。独立只读检查每库 integrity_check、事件顺序、唯一终态、三个来源的完整编号、工作区、退出记录和故障结果。更早的单次手动联通检查和两个对照不计入该总数。
- 隔离配置在插件加载前和加载后分别通过 Orca CLI 在非目标 Control 工作区启动无害占位命令。两次都只触发本次临时 bin/aider 写入固定标记并退出。所有目标探针均未增加该标记。实验插件只申请 workspace:read、agent:launch、terminal:send。终端写权限仅用来按已确认的自有句柄调用 terminal.close。没有 terminal.sendText 或读取终端正文来判断进度。

## 发现与处理

1. 测试先因缺模块失败。初版未复核启动期间工作区身份，缺确认时还会继续维持租约。新增失败测试后，启动前后核对映射，确认超时 3.5 秒即断开。启动器对控制连接设置 3 秒读取期限，断连或收不到心跳就退出。关联总时限 20 秒，探针最多驻留 60 秒。候选 CLI 没有在这些路径出现。
2. 初次实机卸载 `db6148a9d296a0ab` 的 PID 91166 已退出，但终端仍连接且可写。归档记为 unknown，按该次确切句柄清理。补测后改用 exec 让占位进程替代交互 shell，卸载复测 `8ef693abb1a49ac8` 和最终复验通过。核对原句柄消失，再按路径排查替换的活跃终端。Orca 可能保留新句柄的断开标签，只有不可写、未连接且无 PTY 时才记作 inactive。最后一次卸载时该工作区累计有 5 个这种标签，无活跃探针。
3. 宿主退出使用核对过独立配置路径的实例发送 TERM，未模拟掉电。退出后无法再调用已退出宿主的 terminal.list，独立核对宿主 PID、探针 PID 和临时路径相关进程。清理整个专用目录和断开标签，确认日常 Orca 仍运行且没有加载探针。
4. 真实故障注入覆盖执行者确认丢失。Host 启动响应遗失、错误句柄、乱序与身份变化由假 Host 覆盖。此轮使用开发请求驱动，没有新增面板，面板切换证据仍限 [v0.1](012-evidence.md)。没有强杀真实工具子进程、没有验证付费拦截，也没有取得 AC-08 整体验收。

## 回归

- `python3 -B -m unittest discover -v` 在允许调用 macOS 原生沙箱的环境运行，155 项通过，无跳过。包括[进程与终端审计测试](../tests/test_orca_probe.py)。
- `node --test plugins/orca-probe/tests/*.test.mjs` 和 `orca plugin test plugins/orca-probe` 同一组 [8 项测试](../plugins/orca-probe/tests/probe.test.mjs)通过。实验清单 validate、inspect、check 通过，无面板待渲染。
- `node --test plugins/orca/tests/*.test.mjs` 10 项通过，`orca plugin test plugins/orca` 含面板共 12 项通过，`orca plugin check plugins/orca` 四个渲染场景通过。原插件代码和权限未变。

## 复现步骤

仅在本机没有安装 aider 的环境使用。需要系统 Git、sandbox-exec 和本次验证的 Command Line Tools Python 3.9 路径。准备器写入一次性 shell 配置和固定替身，原生沙箱自检验证拒绝 IP 连接、允许本轮 Unix socket，并核对退出。失败即停止，不能换成真实 CLI 或去掉隔离。

在仓库根目录的专用 shell 执行，保持相同的 HOME 和 ORCA_USER_DATA_PATH 到验收结束。

```sh
probe_root="$(python3 -B -m experiments.orca_probe)" || exit 1
export HOME="$probe_root/home" ORCA_USER_DATA_PATH="$probe_root/profile"
open -ngj --env HOME="$HOME" --env ZDOTDIR="$HOME" \
  --env ORCA_USER_DATA_PATH="$ORCA_USER_DATA_PATH" \
  --env PATH="$probe_root/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
  /Applications/Orca.app --args --user-data-dir="$ORCA_USER_DATA_PATH" \
  --use-mock-keychain --disable-background-networking
orca status --json
orca repo list --json
```

确认新 PID 和空配置中仅有临时 HOME。确认临时登录 shell 的 aider 只解析到本次 bin/aider。不同配置或真实工具可达时停止。

```sh
/usr/bin/env -i HOME="$HOME" PATH="$probe_root/bin:/usr/bin:/bin" /bin/zsh -lic 'whence -a aider'
orca repo add --path "$probe_root/sample/Orders"
orca repo set --repo name:Orders --external-worktree-visibility show
orca agent launch --environment local --agent aider --surface terminal \
  --worktree "path:$probe_root/sample/Control" --json
wc -l "$probe_root/fallback"
```

等待标记为一行，按返回的确切句柄用 orca terminal close 关闭对照。首次授权可先准备空尝试清单。下列命令只授权开发加载前的配置，不能启动任何尝试。

```sh
python3 -B - <<'PY'
import json, secrets, time
from experiments.orca_probe_run import preflight
root, project, _ = preflight()
config = dict(project=project, run=secrets.token_hex(8), expires=int(time.time()*1000)+180000,
              attempts=[], scenario='preflight')
(root/'round.json').write_text(json.dumps(config))
PY
orca plugin inspect plugins/orca-probe
orca plugin dev load "$PWD/plugins/orca-probe"
```

核对权限和本地路径后按本次指纹完成 dev load。重复 Control 对照，标记应增至两行。关闭该次对照句柄并执行 `orca plugin dev unload "$PWD/plugins/orca-probe"`。下列每轮使用[监督入口](../experiments/orca_probe_run.py)新建编号、载入和卸载，只允许在成功清理后开始下一轮。group 需要全新样本。host 放在最后，等打印 Await isolated host exit 后从另一窗口核对临时配置路径，仅退出该独立实例。

```sh
for scenario in group cancel lost expire disconnect unload host
do
  python3 -B -m experiments.orca_probe_run "$scenario" || break
done
```

核对独立实例和本轮进程退出后清理专用临时目录，保留本机事件。实验插件不得加载进日常配置。代码入口见[工作区和沙箱准备](../experiments/orca_probe.py)、[占位进程](../experiments/orca_probe_child.py)、[启动钩子和控制通道](../plugins/orca-probe/worker.mjs)与[关联逻辑](../plugins/orca-probe/probe.mjs)。
