# 部署手册（SSE_Market 单服务器）

> 小秋只部署 chat 面；ops 面与论坛前厅均已下线，运维由 Skein 控制台/Agent 接管。

## 前置

| 组件 | 位置 | 说明 |
|---|---|---|
| agent 专用 Postgres | 容器 `sse_agent_pg`（pgvector/pgvector:pg16） | `127.0.0.1:5433`，user/pass `agent`，库 `sse_agent`，**只绑 127.0.0.1** |
| 论坛 MySQL | 容器 `sse_market_db` | `3506` 端口，库 `ssemarket`（只读使用） |
| embedding 模型 | 本地 `paraphrase-multilingual-MiniLM-L12-v2` | 首次运行自动下载（HF 镜像） |

## 服务器上部署

```bash
cd /root/SSE_Market/SSE-Agent/sse-agent   # 代码目录
cp .env.example .env                      # 填 secrets：LLM key / DB DSN / JWT_SECRET(>=32字节) / SMTP
docker compose -f docker/compose.yml up -d --build
docker logs -f sse_agent
curl -s localhost:8100/health/ready       # {"status":"ok"}
```

首次：灌 RAG 索引（本机 python 或容器内执行）：

```bash
docker exec sse_agent python -m app.rag.sync --limit 300
```

## nginx（SSE 必配，否则流式会被缓冲/超时）

```nginx
location /agent/ {
    proxy_pass http://127.0.0.1:8100/;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_buffering off;                    # 关键：SSE 不缓冲
    proxy_read_timeout 300s;                # 长回复/工具调用等待
    add_header X-Accel-Buffering no;
}
```

## LLM 端点环境变量（部署覆盖）

生产可用环境变量覆盖 `config/settings.yaml` 的 `llm.endpoints`，不必改挂载的 settings.yaml：

- 主端点单字段覆盖：`XIAOQIU_LLM_NAME`、`XIAOQIU_LLM_BASE_URL`、`XIAOQIU_LLM_MODEL`、
  `XIAOQIU_LLM_API_KEY`、`XIAOQIU_LLM_EXTRA_BODY`（JSON 对象）。
- 整表覆盖：`XIAOQIU_LLM_ENDPOINTS`（JSON 数组，字段同 `llm.endpoints`）。
- 优先级：`config/llm-admin.json`（管理台热覆盖，非空时）> 环境变量 > `settings.yaml`。
- 平台 qwen4 的 base_url 必须是 `https://platform.ssemarket.cn/v1`（`api.ssemarket.cn` 的
  POST `/v1/chat/completions` 返回 404 HTML），model 为 `qwen4-35ba3b`。
- 邮箱收件人：`MAIL_FEEDBACK_TO`（feedback 收件人）、`OPS_GUARD_EMAIL_TO`（守卫邮件收件人），
  仓库不保存个人邮箱。

## 邮件切换到真实 SMTP

`config/settings.yaml`：

```yaml
mail:
  mode: smtp            # dev 是 log（落盘 var/mail_outbox）
  recipients:
    admins: 真实邮箱@xxx.com
```

`.env` 加 `SMTP_USER` / `SMTP_PASS`（163 用授权码）。切换后跑
`POST /admin/jobs/digest/run {"force": true}` 验证收信。

## 例行动手项

- 每日备份：`docker exec sse_agent_pg pg_dump -U agent sse_agent | gzip > backup/$(date +%F).sql.gz`（cron）
- 评测：改 prompt/换模型后跑 `python -m app.eval.run_eval`，看 `eval/reports/` 趋势

## 已知信任边界（ADR-6）

agent 容器持有 docker 控制能力（经 SSH 或本机 docker.sock），约等于 root。
缓解：容器名白名单 + L3 人工审批 + 行动台账。彻底解（独立低权限 executor）见 ARCHITECTURE.md §18。

## 论坛前厅（已下线）

原论坛前厅（轮询帖子/评论/楼中楼、自动回帖、建 Skein 工单）已于 2026-12-15 下线，
代码与开关一并移除：`FRONTDESK_*` 环境变量不再读取，启动时不再拉起任何前厅 monitor。

- `POST /internal/skein/notify` 保留为停用占位：鉴权通过后直接返回
  `{"ok": true, "discontinued": true}`，不再向帖子或评论写任何内容，仅用于兼容仍在调用它的旧 Skein 工单。
- 镜像：`docker/Dockerfile.skein-frontdesk`（直接用当前仓库 `app/` 覆盖基础镜像）。
