# 部署手册（SSE_Market 腾讯云 · 小秋 chat 面）

> 小秋是 SSE Market 主站的独立对话 Agent，只部署 chat 面；ops 面、论坛前厅、猜拳、语音、开放 API 与进程内定时任务均已移除。

## 生产现状（2026-12-24）

| 组件 | 说明 |
|---|---|
| 容器 | `xiaoqiu-chat`，`--network host`，`python run.py`，`XIAOQIU_PORT=8119` |
| 镜像 | `xiaoqiu:auto-<sha8>-<ts>`（GitHub main 自动部署）或 `xiaoqiu:mention-20261222`（12-22 手工构建） |
| 环境文件 | `/etc/skein/xiaoqiu-chat.env`（`LLM_API_KEY_1/2`、`XIAOQIU_LLM_*`、`AGENT_PG_DSN`、`FORUM_DB_*`、`JWT_SECRET`、`INTERNAL_TOKEN`、`MAIL_FEEDBACK_TO`、`OPS_LLM_API_KEY`、`XIAOQIU_PORT` 等） |
| 行为配置 | 宿主文件挂载为 `/srv/sse-agent/config/settings.yaml:ro`（当前 `/etc/skein/xiaoqiu-chat-settings.speech-20261202.yaml`）。**镜像里的 `config/settings.yaml` 只用于本地，生产以宿主挂载文件为准** |
| 模型管理 | `/etc/skein/xiaoqiu-llm-admin.json` 挂载为 `config/llm-admin.json`（rw，管理台热更新） |
| 自动部署 | 推送 `main` → 自托管 runner `xiaoqiu-prod-01` → `sudo -n /usr/local/sbin/ssemarket-deploy-xiaoqiu <checkout> <sha>` |

### 宿主发布脚本要点（不在仓库，改动需人工同步宿主）

- 基础镜像 `xiaoqiu:speech-restore-20261215`，覆盖层 `/root/xiaoqiu-build/Dockerfile.overlay`：
  `FROM <base>` → `COPY run.py` → `rm -rf /srv/sse-agent/app` → `COPY app`。**不覆盖 `config/`**。
- 脚本在构建前校验 checkout 必须包含 `run.py`、`app/main.py`、`app/api/speech.py`。语音能力已下线，仓库保留 `app/api/speech.py` 空模块仅为此校验；等宿主脚本去掉该校验后可删除。
- 新容器健康检查 `/health/live`，脚本等待 `/health/ready` 与 docker health；失败回滚重命名后的旧容器 `xiaoqiu-chat-pre-<tag>`。
- 宿主仍挂载 `/etc/skein/xiaoqiu-voice-studio.key`（语音已下线，挂载无害）。

### 已知配置漂移（需人工处理宿主文件）

当前宿主挂载的 `settings.yaml` 仍是旧版本：`forum_write.enabled: true`、`limits.run_token_budget: 0`（不限预算）、`mail.mode: log`、`ops_llm` 等旧段。代码已忽略未知段，但上述两个开关仍生效。建议人工把宿主文件同步为仓库 `config/settings.yaml` 的字段（保留生产地址/端口类覆盖），并去掉已下线功能的段落。

## 本地开发

```bash
python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"
cp .env.example .env
bash scripts/dev_tunnel.sh &        # PG / Qdrant / embedding / 论坛 MySQL 隧道
bash scripts/restart_server.sh      # 默认 8100 端口
.venv/Scripts/python -m pytest tests -q
```

## nginx（SSE 必配）

```nginx
location /api/v1/agent/ {
    proxy_pass http://127.0.0.1:8119/api/v1/agent/;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_buffering off;
    proxy_read_timeout 300s;
    add_header X-Accel-Buffering no;
}
```

`/xq-internal/*`、`/internal/*`、`/metrics` 不对外暴露；Go 后端经 `host.docker.internal:8119` 访问 mention 与 RAG webhook，并携带 `X-Internal-Token`。

## 模型端点环境变量

- 主端点单字段覆盖：`XIAOQIU_LLM_NAME`、`XIAOQIU_LLM_BASE_URL`、`XIAOQIU_LLM_MODEL`、`XIAOQIU_LLM_API_KEY`、`XIAOQIU_LLM_EXTRA_BODY`（JSON 对象）。
- 整表覆盖：`XIAOQIU_LLM_ENDPOINTS`（JSON 数组，字段同 `llm.endpoints`）。
- 优先级：`config/llm-admin.json`（管理台热覆盖）> 环境变量 > `settings.yaml`。
- 平台 qwen4 的 base_url 必须是 `https://platform.ssemarket.cn/v1`（`api.ssemarket.cn` 的 POST `/v1/chat/completions` 返回 404 HTML），model 为 `qwen4-35ba3b`。
- 邮箱收件人：`MAIL_FEEDBACK_TO` 注入 feedback 组；管理员通知组在 `mail.recipients.admins` 配置。

## 邮件

`mail.mode`：`log` 落盘 `var/mail_outbox`；`smtp` 时需 `SMTP_USER` / `SMTP_PASS`。反馈提交与管理处罚通知共用 `app/tools/notify/mail.py` 与组白名单。

## 评论区 `@小秋`

- Go 后端在帖子/评论/楼中楼含 `@小秋` 时调用 `POST /xq-internal/agent/mention`；`XQ_BOT_UID=95317`、`INTERNAL_TOKEN` 与 agent 侧一致、`XQ_AT_URL` 默认 `http://host.docker.internal:8119/xq-internal/agent/mention`。
- 失败或空答案时 Go 只记日志、不回帖；成功则以 bot 账号回帖。
- Go 侧相关代码：`controller/xiaoqiu_at.go`（入口与回帖）；`controller/xiaoqiu_internal.go` 的 `/internal/xiaoqiu/reply` 已无调用方，待清理。

## 发布与回滚

- 推送 `main` 触发自动部署；发布脚本自动保留旧容器用于回滚。紧急回滚：`docker stop xiaoqiu-chat && docker rm xiaoqiu-chat && docker rename xiaoqiu-chat-pre-<tag> xiaoqiu-chat && docker start xiaoqiu-chat`（需人工在宿主执行）。
- 行为配置或宿主脚本变更不由自动部署覆盖，需要人工同步宿主文件。

## 备份

每日备份 `sse_agent` 库（脚本 `scripts/pg_backup.sh` 供人工在宿主执行/定时），保留 7 天，可选推 COS。
