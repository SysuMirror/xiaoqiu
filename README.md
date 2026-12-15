# SSE-Agent · 小秋（主站对话 Agent）

> 小秋是 SSE Market 主站的独立对话 Agent：面向论坛与知识库的问答助手。
> 不包含 ops 运维面；论坛前厅与 Skein 集成已移除，不会以机器人账号在评论区自动发言。

## 定位

- **chat 面**：`/task/sse`（兼容旧前端）与 `/api/v1/agent/*`（主站新版会话 API）。
- **论坛写侧**：仅在用户本人于对话中明确同意（L3 人审）后，以用户身份执行 `create_post` / `create_comment` 等操作；不存在机器人自动评论。

## 核心特性

| 能力 | 说明 |
|---|---|
| 多轮对话 | SSE 流式（token/工具进度/审批卡片事件），断连宽限 90s 不丢结果 |
| 论坛问答 | 模板化 SQL（防注入/防 DoS/脱敏）+ 向量语义检索 |
| 引用溯源 | 知识类回答强制附帖子链接；检索不到明说，不编造 |
| 行动台账 | append-only：自主操作可追溯，对话中可被问询 |
| 记忆治理 | 写时合并 + hash 去重 + 容量/TTL |
| 论坛写侧 | L3 人审：create_post / create_comment 经用户「同意」后执行 |
| 可靠性 | run 状态机 + 启动孤儿对账 + 并发上限 + 单 run token 预算 + LLM 熔断回退 |
| 评测 | golden cases 回归（手动跑，JSON 报告看趋势） |

## 快速开始（开发）

```bash
python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"
cp .env.example .env        # 填 secrets
bash scripts/dev_tunnel.sh &
bash scripts/restart_server.sh
python tests/sse_client.py "论坛最新3条帖子" t-demo
```

## 架构

```
app/
  api/           对外 HTTP 路由（chat、会话、MCP、开放 API、语音、后台管理、RAG 内部端点）
  graph/         LangGraph 对话图（工具选择、风格、上下文）
  memory/        会话/运行/台账/用户记忆/反馈
  rag/           向量库、统一 RAG、同步
  model/         模型池（主备回落 + 熔断）
  tools/         工具注册表（论坛读写、记忆、搜索、反馈、猜拳）
  observability/ Prometheus 指标
  tasks/  moderation.py  game.py
  runtime.py     进程内运行时状态（run 注册/断连宽限/取消）
config/          行为配置 settings.yaml（secrets 与部署覆盖走环境变量）
tests/           单元与验收脚本
docker/          镜像构建
docs/            部署与架构文档
```

## 文档

- [docs/DEPLOY.md](docs/DEPLOY.md) — 部署手册（chat、nginx SSE、镜像、环境变量、自动部署）
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — 架构基准（历史 ADR；ops/前厅章节已过时）
- [docs/README.md](docs/README.md) — 文档地图

## 测试

```bash
pytest tests/test_registry.py tests/test_llm_env.py tests/test_llm_admin.py \
  tests/test_model_pool_fallback.py tests/test_recovery.py tests/test_limiter.py \
  tests/test_sql_read.py tests/test_prep_refresh.py
```

完整验收脚本见 `tests/`；依赖 qdrant/langgraph/数据库的用例在生产镜像内跑。
