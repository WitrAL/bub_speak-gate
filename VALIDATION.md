# 验证记录

日期：2026-10-28。Python 3.12.14。未配置或调用真实 QQ、Jev、DeepSeek 账户。

- `uv pip install --overrides upstream-overrides.txt -e '.[test]'`：成功；固定源码从远端获取并构建安装。
- `pytest -q`：39 passed。使用真实 Bub Agent、tape fork、hook runtime 和 TypeSafe SDK；外部 HTTP 使用 mock。
- `ruff check .`：All checks passed。
- `ruff format --check .`：15 files already formatted。
- `bub plugins`：发现 `builtin`、`speak_gate (bub-speak-gate 0.1.0)`、`qq (bub-qq 0.4.0)`。
- `bub-speak-gate-stats --help`：成功；统计逻辑另用真实 FileTapeStore 临时文件测试。
- `python -m build --no-isolation`：源码包和 wheel 均构建成功。
- Bub、bub-contrib、TypeSafe SDK 三个源码 checkout 的 `git status --short` 均为空，没有修改上游代码。

Bub 当前固定提交的构建版本为 `0.5.2.dev33+ga3f62c23d`；bub-qq 会输出预发布版本提示。这是上游元数据情况，README 和 overrides 已说明。

覆盖的关键行为：高/低置信边界、@ 和引用、转发不误触发、Jev 异步超时及异常、群间隔离、并发预约、60 秒到期、冷却跨重启恢复、模型沉默/取消释放预约、合并批次与工具续轮、跨 anchor 最近 N 条、hand-off 保留原 tape 与失败不换 anchor、摘要请求完整性和截断拒绝、环境覆盖及安全配置、24 小时窗口和多次实际模型调用计费、DeepSeek 请求关闭思考。

真实环境待验证：QQ 机器人后台和群授权、全部消息实际推送、引用 payload/显示名、中文群聊 Jev 判断效果、DeepSeek 模型权限和服务端别名、QQ 投递结果、实际账单。假设及边界详见 README。

## 2026-10-28 修复复验

Windows 11，Python 3.13（本机未安装 3.12），同一组 `upstream-overrides.txt` 固定源码。未调用真实 QQ、Jev、DeepSeek。

- `pytest -q`：47 passed。
- `ruff check .`：All checks passed；`ruff format --check .`：16 files already formatted。

修复内容：

- 摘要改为后台执行，下一轮开始时写入 anchor；快照之后的条目放入 `carried_over`，期间出现其他 anchor 则作废。此前摘要在 `RunFinished` 中同步等待，会让同群消息排队最长 `summary_timeout_seconds`。
- 此前 anchor 的 state 不进入模型上下文（Bub 默认上下文从最后一个 anchor 之后开始），交接后模型看不到摘要。现在 anchor 之后追加一条同格式的助手消息，集成测试验证交接后的真实请求包含摘要。
- 主动插话预约增加 `reservation_timeout_seconds` 期限，被预约挡下的决策原因记为 `reserved`。上方第一节提到的“60 秒到期”测试验证的是冷却，不是预约。
- 工具续轮没有新消息时不读取 tape；冷却时间每群只从 tape 恢复一次；读取历史时只取 `message` 条目；交接判断只读取最后一个 anchor 之后的条目。
- 摘要失败也记 `speak_gate.summary_call(success=False)`，截断时带上供应商返回的 usage；未发出请求的失败不计调用。统计增加 `summary_failed_calls`。
