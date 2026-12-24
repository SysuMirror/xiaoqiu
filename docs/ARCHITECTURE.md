# 小秋架构说明（现状基线 · 2026-12-24）

> 取代 2026-09 的 v2 架构文档。ops 面、论坛前厅、猜拳、语音、开放 API、进程内定时任务均已移除。

## 1. 运行形态

- 单个 FastAPI 进程（容器 `xiaoqiu-chat`，`python run.py`，生产 `XIAOQIU_PORT=8119`，`--network host`）。
- 进程内状态：`runtime.state["graphs"]`（user / admin 两份图）、`"pool"`、`"memory_manager"`；`runtime.producers` / `thread_runs` / `grace_tasks` 管理运行中的 run。
- 生产发布：推送 GitHub `main` → 自托管 runner 调宿主机 `/usr/local/sbin/ssemarket-deploy-xiaoqiu` → 基于旧基础镜像叠加 `app/` 与 `run.py` 构建 `xiaoqiu:auto-<sha>-<ts>`，重建容器失败自动回滚。宿主机文件不在此仓库，详见 DEPLOY.md。

## 2. 入口

| 入口 | 实现 | 说明 |
|---|---|---|
| `/api/v1/agent/conversation/bootstrap`、`/close` | `api/compat.py` | 恢复最近会话 / 关闭会话 |
| `/api/v1/agent/task` | `compat.task_sync` | 同步对话（`graph.ainvoke`） |
| `/api/v1/agent/task/sse` | `compat.task_sse` + `_compat_stream` | 主站前端流式对话（唯一流式实现） |
| `/api/v1/agent/conversations/*`、`/memory/*`、`/feedback/*`、`/suggestions`、`/me/*` | `api/client_api.py` | 会话中心、记忆管理、消息反馈、导出/删除权 |
| `POST /api/v1/agent/mcp` | `api/mcp_service.py` | MCP 2025-06-18 stateless 网关；PAT `sk_xq_` → Go `/api/auth/token/verify` 换 user_id/scopes；9 个工具按 scope 过滤 |
| `POST /xq-internal/agent/mention` | `api/mention.py` | Go 后端 `@小秋` 提及回调：同步跑图并返回答案；`X-Internal-Token` 鉴权 |
| `/internal/rag/upsert`、`/delete`、`/reconcile` | `api/internal.py` | 论坛帖子/评论变更时维护 Qdrant 索引；对账端点手动触发 |
| `/internal/admin/llm` | `api/llm_admin.py` | 管理台读写 `config/llm-admin.json`，热切换模型池 |
| `/health/live`、`/health/ready`、`/health/deep`、`/metrics` | `main.py` | 存活 / 就绪（图已建） / 全部 PG 池 SELECT 1 / Prometheus 文本 |

鉴权：用户侧 JWT（HS256，`api/deps.py`，支持本服务 dev mint 与主站 Go Claims）；内部端点 `X-Internal-Token`（`api/common.internal_token_ok`）；MCP 使用 PAT。

## 3. 对话图（`graph/build.py`）

按角色编译 `user` / `admin` 两张图（工具集当前相同），结构 `prep → agent → tools → agent`：

1. **prep**：每轮重建 system prompt（按开关拼接联网/写侧提示词）；注入最近 5 条行动台账与语义召回的用户记忆；普通用户消息触发辱骂粗筛与异步审核；清除旧 System 消息后写入新的。
2. **agent**：检查单 run token 预算；统计本轮工具轮数（上限 10）、同参复读（≥3）、同工具连击（≥5），到顶摘工具强制收口（`pool.ainvoke_no_tools`）；正常走 `pool.ainvoke_with_fallback`（主端点 → 备用端点，单端点重试、熔断）；模型把 `<tool_call>` 写成正文时做漂移恢复（`common/toolcall_recover.py`）。
3. **tools**：`common/react.IdempotentToolNode` 统一执行工具并把图运行的 `config` 传给工具（工具通过 `RunnableConfig` 读取 `user_id` / `auth_header` / `memory_manager`）；非 L1 工具按 `(thread_id, tool_call_id)` 查 `actions` 台账做重放幂等。

## 4. 工具（`tools/registry.py`，18 个）

- 论坛只读（8）：`sql_post_search`、`sql_latest_posts`、`sql_post_stats`、`sql_post_comments`、`sql_my_posts`、`sql_hot_posts`、`sql_board_stats`、`sql_read`（自写 SELECT，查 `v_posts_public` / `v_pcomments_public`，DB 层由 `xiaoqiu_ro` 账号兜底）。
- 检索与记忆（4）：`kb_search`（group-rag `/kb/search` 优先，失败降级本机 Qdrant）、`web_search`（开关 + 每日限额，进程内计数）、`memory_save`、`list_recent_actions`。
- 反馈（1）：`submit_feedback`（L2，每小时 1 条，邮件给 feedback 组）。
- 论坛写侧（4）：`create_post`、`create_comment`（L3 标记：提示词要求先展示最终稿并取得用户明确同意；无 interrupt）、`toggle_like_post`、`toggle_vote_post`（L2）。执行链：配置开关 → 身份/JWT → 禁言检查 → 词库+LLM 内容审核 → 每日限频 → 转发 Go 写 API → 台账与指标。

## 5. 模型与外部依赖

- **模型池** `model/pool.py`：有序端点、单调用重试、跨端点回退、连续失败熔断；`_CountingChatOpenAI` 累计 token。配置优先级：`config/llm-admin.json` > `XIAOQIU_LLM_*` 环境变量 > `settings.yaml`。
- **辅助模型** `aux_llm`：会话标题与自动记忆抽取，直接 httpx 调智谱（沿用 `OPS_LLM_API_KEY`）。
- **论坛 MySQL**：只读池（模板查询）+ `xiaoqiu_ro` 只读账号视图池（`sql_read`）；写操作走 Go 写 API。
- **RAG**：Qdrant 集合 `rag.collection`（帖子+评论）与 `rag.memory_collection`（用户记忆向量镜像）；embedding 服务 bge-m3；group-rag 统一检索服务。
- **邮件**：`tools/notify/mail.py` 单一实现（log 落盘 / SMTP），Jinja2 模板 `feedback.html`；收件人按组别名白名单。

## 6. 数据（PG `sse_agent`）

| 表 / 存储 | 用途 |
|---|---|
| LangGraph checkpointer（`checkpoints` 等三表） | 会话消息与图状态 |
| LangGraph store | 用户记忆事实源 |
| `threads` | 会话属主、标题、软删、来源（chat / mention） |
| `runs` | run 生命周期、token/首 token/模型归因 |
| `actions` | 行动台账：写侧工具、审核、权益删除等审计 |
| `moderation_strikes` | 辱骂判定与禁言记录 |
| `message_feedback` | 消息赞/踩 |
| 历史遗留表 | `game_rps`、`openapi_keys`、`openapi_usage` 已下线不再读写，数据保留 |

## 7. 评论区 `@小秋` 链路

1. 主站 Go 后端 `controller/xiaoqiu_at.go` 在帖子、一级评论、楼中楼创建成功后检查正文是否含 `@小秋`；同人 60s 冷却、同一触发内存去重。
2. Go 组装位置、帖子节选、楼内上下文与诉求，POST `http://host.docker.internal:8119/xq-internal/agent/mention`，`session_id=xqat-<kind>-<triggerID>`，`actor_user_id=<发起人 uid>`。
3. `api/mention.py` 以 `u<uid>` 身份、`source=mention` 绑定会话，`auth_header=""`，同步 `graph.ainvoke`，取最后一条助手文本去 emoji 返回。
4. Go 拿到答案后以 bot 账号（`XQ_BOT_UID=95317`）回帖；**失败或空答案时只记日志、不再发兜底评论**。

## 8. 生命周期与并发

- 同 thread 新请求立即取消仍在跑的旧 producer；每用户并发 run 上限 2。
- SSE 客户端断开：取消 producer 并把 run 标为 `cancelled(client_disconnect)`。
- 启动时 `runs.quarantine_orphans()` 把遗留 `running` 标为 `resumable`。
- 进程内不再有 APScheduler 定时任务；RAG 索引实时维护靠 Go webhook，`/internal/rag/reconcile` 可手动调用。
