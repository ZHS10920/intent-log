# 002 实施与验证记录

- 日期：2026-10-03
- 批准依据：用户在获知 002 修订 0.1、最多一次请求及独立 0.10 CNY 预检上限后回复「可以」
- 当前状态：一次真实探针已由用户报告；本 spec 的一次请求额度已用完

## 条件与证据

| 条件 | 证据 | 限制 |
|---|---|---|
| AC-01 | `tests/test_d1_probe.py` 对缺 key、价格不符、超预算均验证 0 次客户端调用；无 key CLI 实跑返回 `preflight_refused` | 当前官方价格须运行当天人工核对；本地估算不是账单硬上界 |
| AC-02 | 假客户端的校验失败与成功响应都恰好调用一次；探针代码不创建 SQLite、不调用判官；用户报告一次真实探针输出 | 未从用户终端独立核对请求次数或本地文件；代码路径上限一次 |
| AC-03 | 假响应含私有 target、stem、answer 与占位 key；真实安全输出仅列出五字段类型、有效性、失败字段名与 usage，未含字段内容 | 一次响应不能代表先前 800 次响应 |
| AC-04 | 假客户端 JSON 解析与传输失败返回安全状态，不返回错误消息、原始回复或 key | 尚未真实触发错误路径 |

## 运行记录

- 在实现前执行 `python3 -B -m unittest tests.test_d1_probe -v`：因模块尚不存在而失败，暴露缺口。
- 实现后执行 `python3 -B -m unittest tests.test_d1_probe -v`：3 tests 通过；增加有效响应回归后，完整 `python3 -B -m unittest discover -v`：32 tests 通过，不联网。
- 无 key 执行 `python3 -B experiments/diagnose_d1_once.py --checked-input-price 0.30 --checked-output-price 1.20 --checked-on 2026-10-03 --budget-cny 0.10`：退出码 2，输出 `{"reason": "missing_key", "status": "preflight_refused"}`；未发送请求。
- `git diff --check`：通过。
- 2026-10-08 用户提供一次探针安全输出：`status=validation_error`，`failed_fields=[anchor]`；`anchor` 存在、类型 `str`、无效；`question_type`、`target`、`stem`、`answer` 均存在、类型 `str`、有效；`prompt_tokens=3289`、`completion_tokens=95`。用户消息中的 `DeepSeek API key:` 是提示文字，未包含实际密钥。未提供原始回复，不能判断字符串具体内容，也不能逐次证明首次扫描 800 次失败均由此造成。
- 根据该证据，001 的 AC-21 修复将纯 ASCII 正整数字符串段号归一为整数，并把正式 worker 提示改成明确要求 JSON 整数；完整离线测试 33 项通过。修复后的真实响应尚未验证。

## 限制与后续

- 002 的一次性探针已完成，不重复运行。后续真实验证属于 001 的修复验证或新实验安排。
- 探针记录了该次请求的 prompt/completion token；供应商实际账单仍须从 DeepSeek 账户核对。首次 800 次失败请求的用量无法由现有日志恢复。
