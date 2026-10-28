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

