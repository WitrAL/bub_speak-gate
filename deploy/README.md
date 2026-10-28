# VPS 部署

以 Ubuntu/Debian、systemd 为例。路径与 `bub-speak-gate.service` 一致：运行用户 `bub`，代码在 `/home/bub/app`，工作目录 `/home/bub/bot`，Bub 数据在 `/home/bub/.bub`。

## 0. 准备

- QQ 开放平台：官方 Bot 的 AppID、Secret；开通群聊能力，接收方式选 WebSocket；后台若有 IP 白名单，加入 VPS 公网 IP。
- `TYPESAFE_API_KEY`、`DEEPSEEK_API_KEY`；或改用中转站 key 与 Viorant 托管的 Jev，见下文“中转与 Viorant”。
- VPS 能访问 GitHub：依赖从固定的 git 提交安装。

## 中国大陆 VPS 额外注意

- **TypeSafe 封锁大陆 IP**：直连 `api.typesafe.ai` 返回 `451 Typesafe is not available in your region`。Jev 失败时插件按设计放行，门控形同虚设、费用上升。需要本机代理（如 mihomo），并安装 systemd drop-in：
  ```bash
  sudo mkdir -p /etc/systemd/system/bub-speak-gate.service.d
  sudo cp /home/bub/app/deploy/proxy.conf /etc/systemd/system/bub-speak-gate.service.d/
  sudo systemctl daemon-reload
  ```
  QQ 与 DeepSeek 由 `NO_PROXY` 保持直连。代理节点所在地区同样不能被 TypeSafe 封锁，可用 `curl -x http://127.0.0.1:7890 https://api.typesafe.ai` 检查：404 正常，451 说明该节点地区不可用。
- **PyPI 很慢**：阿里云等国内机房访问 pypi.org 的 CDN 可能卡住十几分钟。给 bub 用户的 uv 设置镜像，写入 `~/.config/uv/uv.toml`：
  ```toml
  [[index]]
  url = "https://mirrors.aliyun.com/pypi/simple/"
  default = true
  ```
- **Jev 超时**：经代理的往返约 1 秒，`jev_timeout_seconds` 默认 3 秒。若决策中 `jev_timeout` 频繁出现，适当调大。

## 中转与 Viorant

主模型和摘要走 OpenAI 兼容中转、Jev 走 Viorant 时，`~/.bub/config.yml` 的相关部分（以 `nloli` 为例）：

```yaml
model: nloli:deepseek-flash
providers:
  nloli:
    type: openai
    api_base: https://chatapi.nloli.xyz/v1
speakgate:
  jev_backend: viorant
  jev_timeout_seconds: 8
  summary_api_base: https://chatapi.nloli.xyz/v1
  summary_api_key_env: NLOLI_API_KEY
  summary_model: deepseek-flash
```

env 文件填 `NLOLI_API_KEY`，`TYPESAFE_API_KEY`、`DEEPSEEK_API_KEY` 留空。Viorant 登录一次：

```bash
sudo -iu bub /home/bub/app/.venv/bin/bub-speak-gate-viorant login   # 按提示在浏览器授权，粘贴跳转地址
sudo -iu bub /home/bub/app/.venv/bin/bub-speak-gate-viorant tools   # 能列出 jev_choice 即可
```

中转站在国外时保持走代理（不加入 `NO_PROXY`）。中转是否转发 `thinking` 参数要实测：响应 usage 里没有 `reasoning_tokens` 即已关闭。

## 1. 获取代码并安装

```bash
sudo apt install -y git curl
sudo useradd -m -s /bin/bash bub
sudo -iu bub

curl -LsSf https://astral.sh/uv/install.sh | sh
git clone git@github.com:WitrAL/bub_speak-gate.git ~/app   # 私有仓库需配置 deploy key；公开仓库可用 https 地址
mkdir -p ~/bot
cd ~/app
~/.local/bin/uv venv --python 3.12
~/.local/bin/uv pip install --overrides upstream-overrides.txt -e '.[test]'
.venv/bin/pytest -q
.venv/bin/bub plugins          # 应列出 speak_gate 和 qq
```

不用 GitHub 时，在本机执行 `git archive -o bub-speak-gate.tar.gz HEAD`，上传后 `tar -xzf bub-speak-gate.tar.gz -C ~/app`。

## 2. 配置

```bash
mkdir -p ~/.bub
cp ~/app/examples/config.yml ~/.bub/config.yml     # 已有 config.yml 时改为合并，不要覆盖
cp ~/app/examples/persona.txt ~/bot/persona.txt
```

修改 `persona.txt` 和 `config.yml` 中的 `bot_names`。群和管理员的 openid 要等首次运行后才能查到；插件要求 `admin_users` 非空，第一次先填占位值：

```yaml
  admin_users: "group:PENDING:PENDING"   # 不匹配任何人
  allow_groups: ""                       # 空表示允许所有群
```

## 3. 密钥与服务

```bash
exit   # 回到有 sudo 的用户
sudo install -m 600 -o root -g root /home/bub/app/deploy/bub-speak-gate.env.example /etc/bub-speak-gate.env
sudo nano /etc/bub-speak-gate.env             # 填入四个值
sudo cp /home/bub/app/deploy/bub-speak-gate.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bub-speak-gate
journalctl -u bub-speak-gate -f
```

配置不符合安全要求时，服务会在启动时直接退出，日志说明原因。`qq.bub.prerelease` 警告是正常的：Bub 用的是固定的开发版提交。

## 4. QQ 群设置与 openid

1. 把 Bot 加入目标群。群主或管理员：手机 QQ → 群聊 → 右上角“更多” → 群机器人 → 管理 → 消息范围选**全部消息**。
2. 自己在群里发一条消息，然后查 openid：
   ```bash
   sudo -iu bub sh -c "grep -ohE '(group_openid|sender_id)[^,]*' ~/.bub/tapes/* | sort -u"
   ```
3. 填回 `~/.bub/config.yml`，然后 `sudo systemctl restart bub-speak-gate`：
   ```yaml
     admin_users: "group:<群openid>:<你的成员openid>"
     allow_groups: "<群openid>"
   ```

## 5. 验收

用两个账号分别发普通消息、@ 机器人、引用机器人的回复。普通闲聊多数不接话，@ 和引用必回。查看决策：

```bash
sudo -iu bub sh -c "grep -h 'speak_gate.decision' ~/.bub/tapes/* | tail -5"
```

`reason`：`direct` 直接触发，`jev` Jev 判断，`cooldown` 冷却中，`reserved` 另一轮正在回复。

## 日常

- 统计最近 24 小时：`sudo -iu bub /home/bub/app/.venv/bin/bub-speak-gate-stats --tape-dir /home/bub/.bub/tapes`
- 调参：改 `~/.bub/config.yml` 的 `speakgate` 段后重启服务。
- 更新：
  ```bash
  sudo -iu bub sh -c 'cd ~/app && git pull && ~/.local/bin/uv pip install --overrides upstream-overrides.txt -e . && .venv/bin/pytest -q'
  sudo systemctl restart bub-speak-gate
  ```
- 备份 `/home/bub/.bub/tapes`：聊天记录、冷却和统计都在里面。
