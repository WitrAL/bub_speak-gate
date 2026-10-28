# bub-speak-gate

独立 Bub 插件：接收 QQ 开放平台 WebSocket 群消息，用 TypeSafe Jev 决定是否唤醒 DeepSeek V4 Flash。被拦截的输入仍由 Bub 正常写入 tape，主模型也可用 `<no_reply/>` 沉默。没有修改 Bub core 或 bub-qq 源码。

## 安装与启动

VPS 上用 systemd 部署的完整步骤见 [deploy/README.md](deploy/README.md)。

需要 Python 3.12+、uv、QQ 开放平台的官方 Bot 和对应群的接入权限。在解压后的项目目录执行：

```bash
uv venv --python 3.12
uv pip install --python .venv/bin/python \
  --overrides upstream-overrides.txt -e '.[test]'
```

**使用上述固定源码组合安装。** 本项目核对并测试的版本：

| 组件 | 源码版本 |
| --- | --- |
| Bub | `a3f62c23d2fbf1e71127cbd1c1597a338c8b2bd0` |
| bub-contrib / bub-qq 0.4.0 | `f73f876bbd08a3a04371854912a7d0a8355dbe55` |
| TypeSafe Python SDK 0.7.5 | `f36e68549ceca3191e5791e5f99ea1baa1a258b5` |

Bub 的这个主分支提交可能被 hatch-vcs 标成 `0.5.x.dev`，而 bub-qq 的依赖元数据要求 `>=0.6.0a1`。`upstream-overrides.txt` 仅在依赖解析时固定已验证源码，不改源码、不篡改版本。Bub `0.6.0a3` 标签缺少当前 bub-qq 所需的 `provide_tools` 等接口，不能仅依赖版本号安装。部署后保持这组源码不变；升级时先重跑测试。插件启动时也校验必需接口。

把 `examples/config.yml` 的内容合并进 `~/.bub/config.yml`，**不要覆盖原有配置**；将 `examples/persona.txt` 复制到启动工作目录，修改人设、群 openid、管理员 openid 和机器人显示名称。QQ AppID、Secret 和模型密钥用环境变量配置，下面通过隐藏输入避免真实密钥出现在 shell 历史中：

```bash
read -rp 'QQ AppID: ' BUB_QQ_APPID
read -rsp 'QQ Secret: ' BUB_QQ_SECRET; echo
read -rsp 'TypeSafe API key: ' TYPESAFE_API_KEY; echo
read -rsp 'DeepSeek API key: ' DEEPSEEK_API_KEY; echo
export BUB_QQ_APPID BUB_QQ_SECRET TYPESAFE_API_KEY DEEPSEEK_API_KEY
.venv/bin/bub gateway
```

密钥只从环境变量读取；不要放入 YAML、人设、源码或日志。Bub 会加载工作目录的 `.env`，因此实际部署也可由进程管理器注入环境变量。不要启用 SDK 的请求正文调试日志。当前插件配置没有 key 字段，传入未知字段会报错。DeepSeek 主模型读取 `DEEPSEEK_API_KEY` 或 `BUB_DEEPSEEK_API_KEY`；维护摘要读取 `summary_api_key_env` 指定的变量（及其 `BUB_` 前缀形式），默认同为 `DEEPSEEK_API_KEY`。Jev 默认使用官方 Python SDK 的 `TYPESAFE_API_KEY`。

**中转与 Viorant**：主模型换中转时，在 `providers` 里加一个 OpenAI 兼容的 provider，key 放 `<PROVIDER>_API_KEY`；摘要同步设置 `summary_api_base`、`summary_api_key_env`、`summary_model`。Jev 也可用 [Viorant](https://docs.viorant.ai/connectors/jev.md) 托管的 MCP 服务（`jev_backend: viorant`）：先以运行用户执行一次 `bub-speak-gate-viorant login`（OAuth，token 存在 `viorant_token_path`，权限 600，自动续期），`bub-speak-gate-viorant tools` 可检查连通。Viorant 下 Choice 与 Score 是两次并发的工具调用，计费按两次的输入 token 之和（`jev_relevance: false` 只调一次）；单次往返约 2 秒，`jev_timeout_seconds` 建议 8。

配置中使用 `deepseek:deepseek-v4-flash`、OpenAI chat 格式和 `thinking.type: disabled`，同时设 `reasoning_effort: none`；HTTP mock 集成测试验证这两个开关实际进入请求。DeepSeek 官方目前保留 `deepseek-v4-flash` 名称，但服务端已把它路由到更新的 Flash 版本；本包保留你指定的模型 ID，具体服务版本由平台决定，见[官方模型表](https://api-docs.deepseek.com/quick_start/pricing/)。

### QQ 群接收全部消息

1. QQ 开放平台为该官方 Bot 开启群聊能力，添加到目标群；选择 WebSocket 接收方式，确保后台没有已生效的 webhook 独占接收。
2. 最新手机 QQ：**进入群聊 → 右上角“更多” → 群机器人 → 管理**。
3. 由群主或管理员把“允许机器人可获取的群聊消息范围”／“机器人可获取的群聊消息范围”设为 **全部消息**，不要选择“@ 最近 10 条”或“仅 @”。
4. 保持 `qq.group_wake: all`。`websocket_intents` 保留 bub-qq 默认的 `1 << 25`。
5. 用两个账号分别发普通消息、@ 消息和引用机器人的回复，检查 tape 的 `message` 与 `speak_gate.decision` 事件。

入口名称以 QQ 客户端实际版本为准。程序只能处理平台实际推送的消息，无法补收未授权范围内的聊天。这里的“主动插话”指没有 @ 的消息触发的一次回复，通常仍走 QQ 的被动回复窗口；不需要把 `active_messages` 打开。若以后希望脱离回复窗口主动发送，再由群管理员允许主动发言并配置平台额度。[来源：bub-qq 官方中文说明](https://github.com/bubbuild/bub-contrib/blob/f73f876bbd08a3a04371854912a7d0a8355dbe55/packages/bub-qq/README.zh-CN.md)。

## 安全配置

**必须配置 `admin_users`。bub-qq 中授权用户发送未知的逗号命令，会进入 Bub 的 bash 执行路径。** 不要把全体群成员加入管理员；QQ 群主/管理员身份本身不等同于此配置的可信管理员。

本包启动时要求：`group_tool_policy: restricted`、非空 `admin_users`、`receive_mode: websocket`、`group_wake: all`、`reply_mode: direct`。配置不符会直接停止启动，不靠会被 Bub 忽略的 LLM 钩子异常来拦截。

示例进一步使用 `group_shell: deny`，禁用 shell。若改成 `approval`，当前 bub-qq 会要求管理员逐条批准 shell 操作；这不改变“未知逗号命令按 bash 解析”的事实。逗号命令不经过 LLM gate，发言门控不是命令权限控制。`restricted` 原样交给 bub-qq 的 Guard 执行，不添加工具权限、不给被引用者任何额外权限。

## 配置

完整可用示例在 `examples/config.yml`。所有 `speakgate` 字段均可由同名大写 `BUB_SPEAKGATE_*` 环境变量覆盖，环境变量优先于 YAML；不支持把 API key 放进该段。

| 字段 | 默认值 | 含义 |
| --- | --- | --- |
| `recent_messages` | `20` | 当前群最近 N 条输入消息，含当前批次，可跨 anchor 读取 |
| `confidence_threshold` | `0.8` | `silent` 达到此置信度才截断 |
| `cooldown` | `60` | 非直接触发回复的群级冷却秒数；0 关闭时间冷却 |
| `persona_path` | 空 | 人设 UTF-8 文件，绝对路径或相对工作目录；空时用内置简短人设 |
| `bot_names` | `[]` | 机器人在 QQ 引用中出现的显示名称列表 |
| `jev_backend` | `typesafe` | `typesafe` 官方 API；`viorant` 走 Viorant 托管的 MCP |
| `jev_model` | `jev-latest` | Jev 模型名称，可改为固定版本（仅 `typesafe`） |
| `viorant_token_path` | `~/.bub/viorant-token.json` | Viorant OAuth token 文件 |
| `jev_relevance` | `true` | 是否同时问 Jev 相关度评分（只记录，不参与判断）；关掉后每次判断省一半 token |
| `skip_media_only` | `false` | 整批只有表情/图片、又没人 @ 或回复机器人时，不问 Jev 直接静默（`media_only`） |
| `jev_timeout_seconds` | `3` | 整次 Jev 判断的超时，禁用 SDK 自动重试 |
| `handoff_token_threshold` | `30000` | 当前 anchor 后模型上下文条目的估算 token 上限 |
| `token_bytes_per_token` | `3` | UTF-8 字节数 / 此值，向上取整；不是官方精确分词器 |
| `summary_api_base` | `https://api.deepseek.com` | 摘要接口（OpenAI 兼容，须 https） |
| `summary_api_key_env` | `DEEPSEEK_API_KEY` | 摘要 key 所在的环境变量名 |
| `summary_model` | `deepseek-v4-flash` | 阶段交接摘要模型 |
| `summary_extra_body` | `{thinking: {type: disabled}}` | 附加到摘要请求的字段，默认关闭思考 |
| `summary_timeout_seconds` | `60` | 完整摘要调用超时 |
| `summary_max_tokens` | `1500` | 摘要输出上限；截断结果不生成 anchor |
| `handoff_retry_seconds` | `60` | 摘要失败后最小重试间隔 |
| `reservation_timeout_seconds` | `600` | 主动插话预约的最长占用秒数；超时视为失效 |
| `jev_input_usd_per_million` | `0.042` | Jev 输入估价；输出免费 |
| `main_input_usd_per_million` | `0.30` | Flash 未命中缓存输入估价 |
| `main_cached_input_usd_per_million` | `0.006` | Flash 命中缓存输入估价 |
| `main_output_usd_per_million` | `1.20` | Flash 输出估价 |

```bash
export BUB_SPEAKGATE_RECENT_MESSAGES=20
export BUB_SPEAKGATE_CONFIDENCE_THRESHOLD=0.8
export BUB_SPEAKGATE_COOLDOWN=60
export BUB_SPEAKGATE_PERSONA_PATH=/srv/qq-bot/persona.txt
export BUB_SPEAKGATE_BOT_NAMES='["小布","Bub"]'
```

Score 只记录用于分析，不额外添加 score 截断阈值。Jev Score API 最多十档，故请求六档（0–5），乘以 2 得到连续 0–10 分，保留 Choice 自身的 `confidence` 作发言判断。[官方 Score 接口](https://docs.typesafe.ai/primitives/score)。

## 决策及 tape 生命周期

1. Bub `system_prompt` 钩子安装公开 agent event 监听器；`StepStarted` 提供当前运行的 tape **fork**。不猜 tape 文件名，不向父 tape 提前写入。
2. `before_llm_call` 从 tape 和本轮 `request.messages` 提取 QQ 顶层 JSON 消息，以 `message_id` 去重。合并消息中任意一条 @ 或引用机器人，直接放行，不调用 Jev。
3. 非直接触发先检查群冷却，否则把人设与最近 N 条完整文本交给 Jev，在一个 `system_one` 请求中同时提 Choice 和 Score。state 含 `sender_name`、`was_mentioned`，不发送附件签名 URL。
4. 高置信 `silent` 返回 `LLMCallDecision.finish("<no_reply/>")`。其他选择、低置信、超时、异常均放行；冷却限制优先于一般 fail-open，直接触发不受冷却限制。
5. Bub 在 `ChatFinished` 将本轮原始输入写入 tape，包括被截断的输入；正常关闭运行后合并 fork。这是源码的实际顺序，不能假设钩子前本轮消息已经落盘。插件没有提前写入/删除/替换输入，避免重复和 fork 冲突。
6. 每群一个异步锁和运行中的预约，防止并发轮次同时主动插话；被预约挡下的决策原因为 `reserved`。生成非空且非 `<no_reply/>` 的最终文本后，在 `RunFinished` 记录冷却时间；沉默、报错、取消释放预约。若某次运行的 `RunFinished` 始终未到，预约在 `reservation_timeout_seconds` 后失效，避免该群永久无法主动插话；代价是极端情况下旧运行仍在进行时新轮次也可能插话。冷却时间在每个群首次决策时从 tape 恢复一次，可跨重启。工具续轮若没有新的 QQ 消息，直接沿用本轮决定，不读取 tape。
7. 已放行的同一工具循环不再重复问 Jev；期间流入的新 steering 消息仍单独记录决策事件，原因为 `ongoing_turn`，继续已有轮次，避免截断未完成的工具调用。新消息中有 @／机器人引用仍标记为直接触发。

每次决策追加 `speak_gate.decision`，字段包括：`choice`、`confidence`、`score`、`allowed`、`jev_ms`、`reason`、`direct`、`message_count`、`message_ids`、`jev_usage`、`jev_model`、`decision_id`、`turn_id`。Jev 失败时另记 `error_type`，Viorant 后端还记 `error_code`（如 `rate_limited`、`low_balance`、`http_502`，固定标签，不含聊天内容）。直接触发、冷却和 Jev 失败没有真实模型分数，`confidence`、`score` 为 `null`，不伪造数值。事件 `context=False`，不把审计内容塞回模型上下文。

实际完成/失败的主模型调用另记 `speak_gate.llm_call`（含 usage），因此一个放行轮次的多步工具调用不会被误算成一次；门控截断没有这个事件。`speak_gate.spoken` 恢复冷却；摘要单独计入 `speak_gate.summary_call`。`llm_rate_limit_per_minute: 0` 是推荐配置，避免另一个门控发通知影响群体验；若另一个插件随后截断，本包的 `allowed` 表示仅通过本门控，调用数仍按实际回调统计。

## 自动 handoff

本轮用户/助手/工具消息全部记录完毕后，在 `RunFinished` 估算当前 anchor 之后进入模型上下文的条目 token；超过 30k 时，记录快照（当前 anchor 名称和阶段条目数），在**后台**用一次独立的 DeepSeek 非思考请求写“本阶段讨论的话题和关键结论”。Bub 要等 `RunFinished` 处理完才结束本轮，同一会话的新消息在此期间排队，所以摘要不能在这里同步等待。

摘要完成后，在该群下一轮开始、调用模型之前，调用原生 `Tape.handoff(name=..., state={"summary": ...})`。快照之后才记录的条目（摘要进行期间结束的轮次）不在摘要里，原样放进 state 的 `carried_over`，新 anchor 不会越过它们；若期间出现了别的 anchor，摘要作废并记 `StaleSnapshot`。Bub 的默认上下文从最后一个 anchor **之后**开始，anchor 条目本身不进模型上下文，因此紧随 anchor 再追加一条与 Bub 渲染格式相同的助手消息，模型才能看到摘要。

摘要请求包含完整阶段条目和上一 anchor 的交接信息，不做截断、抽取压缩、滚动有损缓存或删除旧记录。新的 anchor 改变下次加载范围；全部原始 tape 仍可通过 `tape.search` 找回，Jev 的最近 N 条也跨 anchor 读取。摘要失败/超时/输出截断保持原 anchor，下次达到重试间隔再试，不创建空摘要。维护摘要可能发生在被判沉默的轮次结束后，它不会发到 QQ，费用单独统计：成功和失败的请求都记 `speak_gate.summary_call`（`success` 区分）；截断的输出已计费，带上供应商返回的 usage；超时等拿不到 usage 的失败记空 usage，计入“缺少 usage”；没有发出请求的失败（如缺少密钥）只记 `speak_gate.summary_error`。摘要结果在下一轮写入 tape，若进程在此之前退出，这次摘要及其费用记录会丢失。

## 统计最近 24 小时

```bash
.venv/bin/bub-speak-gate-stats --tape-dir ~/.bub/tapes
.venv/bin/python scripts/tape_stats.py --tape-dir ~/.bub/tapes --json
# 单个 tape，自定义配置和时间窗：
.venv/bin/bub-speak-gate-stats --config ~/.bub/config.yml \
  --tape-dir ~/.bub/tapes --tape WORKSPACE_HASH__SESSION_HASH --hours 24
```

读取 Bub FileTapeStore 的事件，输出输入消息数、按消息数加权的拦截率、放行批次、实际主模型调用次数、Jev 次数、摘要次数（含失败次数）及 USD 估价。默认 UTC 滚动 24 小时，跨群统计；`--tape` 限定一个会话。群管理命令不走 LLM，不计入门控消息数。其他 store 后端可直接调用 `report(store, config)`，传入兼容的同步 Bub TapeStore。

默认估价取核对时的峰时 Flash 单价及 Jev 输入单价，是保守估算，不追踪节假日/峰谷变化。缓存 token 依赖供应商返回；没有 usage 的超时/异常不会伪造零成本，报告会显示缺失次数。Bub 对取消或未消费完的流不触发 `after_llm_call`，这些请求不计入“已完成/已失败调用”计数；若进程被强杀，未合并的 fork 也不能由插件保证恢复。精确结算对照供应商账单。价格来源：[TypeSafe](https://docs.typesafe.ai/models)、[DeepSeek](https://api-docs.deepseek.com/quick_start/pricing/)。

## 测试

```bash
.venv/bin/pytest -q
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/python -m build
```

测试不调用真实 QQ/Jev/DeepSeek。覆盖 @ 放行、引用放行、高置信沉默、低置信放行、真实异步超时、错误放行、群冷却/并发/重启、沉默释放冷却、合并批次、工具续轮、跨 anchor 最近消息、无损 handoff、摘要失败、后台摘要不阻塞群、摘要期间新条目带过 anchor、摘要对模型可见、过期预约、失败摘要计费、环境覆盖和 24 小时费用统计。集成测试用真实 Bub Agent、hook runtime、fork tape 与 TypeSafe SDK，只 mock HTTP，验证截断输入最终存在于 tape、下一轮可见、交接后的请求带有摘要，以及关闭思考的请求参数。

## 假设与实机验收

部署假设：一个工作目录、一个 gateway 进程负责同一 QQ 群；多副本需要共享锁/冷却存储，当前不作跨进程保证。引用识别使用 `message_type=101` 的直接引用：匹配 `bot_names` 或 tape 中助手回复的完整文本；不把转发记录（102/103）当直接回复。bub-qq 当前没有把稳定的引用作者 ID 保留到 payload，显示名可重复，因此这只是发言提示，绝不是授权依据。冷却按生成的最终回复计，QQ 若发送失败仍保守消耗冷却；文本 token 使用可调字节估算。未获取群消息不计，已授权逗号命令由原通道处理。实机需验证 QQ 普通消息推送、显示名称/引用 payload、WebSocket 后台配置、Jev 中文群聊置信度、DeepSeek 模型别名和权限、QQ 实际投递，以及重启后的冷却与统计。

源码依据：[Bub 钩子](https://github.com/bubbuild/bub/blob/a3f62c23d2fbf1e71127cbd1c1597a338c8b2bd0/src/bub/hooks/specs.py)、[Bub agent](https://github.com/bubbuild/bub/blob/a3f62c23d2fbf1e71127cbd1c1597a338c8b2bd0/src/bub/core/agent.py)、[bub-qq 插件](https://github.com/bubbuild/bub-contrib/blob/f73f876bbd08a3a04371854912a7d0a8355dbe55/packages/bub-qq/src/bub_qq/plugin.py)、[TypeSafe Python SDK](https://github.com/typesafe-ai/typesafe-sdk-python/tree/f36e68549ceca3191e5791e5f99ea1baa1a258b5)。

