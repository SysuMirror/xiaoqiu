# SSE-Agent · 小秋（主站对话 Agent）

> 小秋是 SSE Market 主站的独立对话 Agent：面向论坛与知识库的问答助手。
> 不包含 ops 运维面；论坛前厅（轮询帖子自动回帖）已移除。评论区 `@小秋` 走独立的
> 内部提及入口，仅回复明确提及，失败不回帖。

## 定位与入口

| 入口 | 路径 | 调用方 |
|---|---|---|
| 主站对话 API（兼容层） | `/api/v1/agent/conversation/*`、`/task`、`/task/sse` | 主站前端 |
| 客户端能力 API | `/api/v1/agent/conversations/*`、`/memory/*`、`/feedback/*`、`/suggestions`、`/me/*` | 主站前端 |
| MCP 网关（PAT 鉴权） | `POST /api/v1/agent/mcp` | MCP 客户端 |
| 站内 `@小秋` 提及（内部令牌） | `POST /xq-internal/agent/mention` | 主站 Go 后端 `controller/xiaoqiu_at.go` |
| RAG 实时维护（内部令牌） | `/internal/rag/upsert`、`/delete`、`/reconcile` | 主站 Go 后端 webhook |
| 模型配置管理（内部令牌） | `/internal/admin/llm`（GET/PUT） | 管理台代理 |

## 核心特性

| 能力 | 说明 |
|---|---|
| 多轮对话 | SSE 真流式（append/final + 工具 status），断连取消，同 thread 新请求顶替旧 run |
| 论坛问答 | 模板化 SQL + 通用只读 SQL（`xiaoqiu_ro` 仅两个公开视图）+ 语义检索 |
| 引用溯源 | 知识类回答强制附帖子链接；检索不到明说，不编造 |
| 行动台账 | append-only：写侧工具与自动处置留痕，对话中可被问询 |
| 记忆治理 | PostgresStore 事实源 + Qdrant 向量镜像；hash 去重 + LLM 合并 + 容量/TTL；自动抽取 |
| 论坛写侧 | `create_post` / `create_comment` / 点赞 / 投票：经用户 JWT 转发 Go 写 API；**无机器级审批中断**，由提示词要求模型先展示最终稿并征得用户明确同意，另有幂等台账、每日限频与内容审核 |
| 内容安全 | 辱骂粗筛 + LLM 复核，24h 内两次自动禁言；LLM 失败宁漏不误 |
| 可靠性 | run 状态机（含重启后 resumable 对账）、并发上限、单 run token 预算、模型池回退与熔断 |
| 评测 | golden cases 回归（手动跑，JSON 报告看趋势） |

已下线（2026-12-24 清理）：ops 运维面与论坛前厅、猜拳封号、语音回复、开放 API、进程内定时任务（日报 / 保留期清理 / RAG 对账调度）。评论区不再由机器人主动监控回复。

## 快速开始（开发）

```bash
python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"
cp .env.example .env        # 填 secrets
bash scripts/dev_tunnel.sh &
bash scripts/restart_server.sh
.venv/Scripts/python -m pytest tests -q
```

## 架构

```
app/
  api/           对外 HTTP 路由（compat、client_api、MCP、mention、RAG webhook、llm_admin）与公共小工具
  graph/         LangGraph 对话图（prep → agent → tools）、提示词与风格处理
  memory/        会话 / run / 台账 / 用户记忆 / 自动抽取 / 消息反馈
  rag/           向量库、统一 RAG 客户端、同步脚本
  model/         模型池（主备回落 + 熔断 + 记费）
  tools/         工具注册表（论坛读写、记忆、检索、反馈）
  moderation.py  辱骂防御
  observability/ Prometheus 指标
  runtime.py     进程内运行时状态（run 注册 / 取消）
config/          行为配置 settings.yaml（secrets 与部署覆盖走环境变量）
tests/           单元测试（离线可跑）
scripts/         开发与运维脚本
docker/          镜像构建
docs/            部署与架构文档
```

## 文档

- [docs/DEPLOY.md](docs/DEPLOY.md) — 部署手册（生产挂载、环境变量、自动部署、已知陷阱）
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — 当前架构与数据模型
- [docs/XIAOQIU_CLIENT_V2.md](docs/XIAOQIU_CLIENT_V2.md) — 客户端 API 契约
- [docs/README.md](docs/README.md) — 文档地图

## 测试

```bash
.venv/Scripts/python -m pytest tests -q
.venv/Scripts/python -m ruff check app tests scripts
```
