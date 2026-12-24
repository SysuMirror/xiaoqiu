"""SSE-Agent 服务入口：主站对话 Agent（chat 面）。"""
from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
load_dotenv(BASE_DIR / ".env")

from app.config import get_config
from app.graph.build import build_graph
from app.memory import ledger, runs, threads
from app.model.pool import LEDGER, ModelPool
from app.runtime import state as _state
from app.tools.forum.sql_templates import close_forum_pool, init_forum_pool
from app.win_compat import setup_event_loop

setup_event_loop()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("sse-agent")


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = get_config()
    from app.tools.notify import mail

    mail.setup_mail(mail.MailCfg(**cfg.mail.model_dump()))
    await init_forum_pool()
    await ledger.init_ledger(cfg.pg_dsn)
    from app.moderation import close_moderation, init_moderation

    pool = ModelPool.from_config(cfg, LEDGER)
    await init_moderation(pool, cfg.pg_dsn)
    await threads.init_threads(cfg.pg_dsn)
    await runs.init_runs(cfg.pg_dsn)
    from app.memory import feedback

    await feedback.init_feedback(cfg.pg_dsn)
    await runs.quarantine_orphans()  # 启动对账（XR-1）：遗留 running → resumable 可恢复
    from app.rag import store as rag_store

    try:
        await rag_store.init_rag(cfg)
    except Exception as _rag_err:  # noqa: BLE001 —— Qdrant 不可用时 chat 仍可启动
        log.warning("rag init degraded: %s", _rag_err)
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from langgraph.store.postgres.aio import AsyncPostgresStore

    # checkpointer/store 专用池（psycopg_pool 断线自动重连）：此前 from_conn_string
    # 单连接用到进程死，空闲连接被 PG/网络掐掉后所有对话在首个 checkpoint 写入处
    # 全灭（2026-10-14 ops 面实录：起跑 2.5h 后连接死，重派连败两轮，deep check
    # 测不到——它只探 app 自有池，不探 saver/store 连接）。
    # 陈旧连接根治三件套（2026-10-25）：池连接经 frp 到集市云 PG，NAT/frp 会静默
    # 掐掉空闲连接——发放出来的死连接让首轮操作即炸（ops 面 610ms 秒断实录，
    # classify unknown 无法归因）。①TCP keepalive 保住 NAT 映射+快速识别死链；
    # ②check 发放时验活（SELECT 1，坏连接就地换新）；③max_lifetime 定期换血。
    from psycopg_pool import AsyncConnectionPool

    _ckpt_kwargs = {"autocommit": True, "prepare_threshold": 0,
                    "keepalives": 1, "keepalives_idle": 25, "keepalives_interval": 5,
                    "keepalives_count": 2}
    _pool_opts = {"check": AsyncConnectionPool.check_connection, "max_lifetime": 300}
    ckpt_pool = AsyncConnectionPool(cfg.pg_dsn, min_size=1, max_size=4,
                                    open=False, kwargs=_ckpt_kwargs, **_pool_opts)
    await ckpt_pool.open(wait=True, timeout=30)
    saver = AsyncPostgresSaver(ckpt_pool)
    await saver.setup()
    store_pool = AsyncConnectionPool(cfg.pg_dsn, min_size=1, max_size=2,
                                     open=False, kwargs=_ckpt_kwargs, **_pool_opts)
    await store_pool.open(wait=True, timeout=30)
    store = AsyncPostgresStore(store_pool)
    await store.setup()
    from app.memory.user_memory import UserMemoryManager

    mm = UserMemoryManager(store, pool)
    # 向量语义召回后端：复用 rag 的 qdrant 客户端与 bge-m3 embedding
    mm.setup_vectors(rag_store.embed, rag_store.client(), cfg.rag.memory_collection,
                     recall_k=cfg.rag.memory_recall_k,
                     min_score=cfg.rag.memory_recall_min_score)
    await mm.ensure_collection()
    _state["memory_manager"] = mm
    _state["graphs"] = {
        role: build_graph(pool, role, checkpointer=saver, store=store)
        for role in ("user", "admin")
    }
    _state["pool"] = pool
    log.info("agent ready (env=%s)", cfg.env)
    yield
    await ckpt_pool.close()
    await store_pool.close()
    await close_forum_pool()
    await close_moderation()
    await ledger.close_ledger()
    await threads.close_threads()
    await runs.close_runs()
    await feedback.close_feedback()
    await rag_store.close_rag()
    log.info("shutdown complete")


app = FastAPI(title="SSE-Agent", lifespan=lifespan)

# 客户端生产化 API（会话中心 / 记忆管理 / 消息反馈 / 开场建议）
from app.api import client_api as _client_api

app.add_api_route("/api/v1/agent/conversations", _client_api.conversations_list, methods=["GET"])
app.add_api_route("/api/v1/agent/conversations/{session_id}/messages",
                  _client_api.conversation_messages, methods=["GET"])
app.add_api_route("/api/v1/agent/conversations/{session_id}/title",
                  _client_api.conversation_rename, methods=["POST"])
app.add_api_route("/api/v1/agent/conversations/{session_id}",
                  _client_api.conversation_delete, methods=["DELETE"])
app.add_api_route("/api/v1/agent/memory", _client_api.memory_list, methods=["GET"])
app.add_api_route("/api/v1/agent/memory/{key}", _client_api.memory_delete, methods=["DELETE"])
app.add_api_route("/api/v1/agent/memory/{key}", _client_api.memory_update, methods=["PUT"])
app.add_api_route("/api/v1/agent/feedback", _client_api.message_feedback, methods=["POST"])
app.add_api_route("/api/v1/agent/feedback/stats", _client_api.feedback_stats, methods=["GET"])
app.add_api_route("/api/v1/agent/feedback/list", _client_api.feedback_admin_list, methods=["GET"])
app.add_api_route("/api/v1/agent/suggestions", _client_api.suggestions, methods=["GET"])
app.add_api_route("/api/v1/agent/me/usage", _client_api.me_usage, methods=["GET"])
app.add_api_route("/api/v1/agent/me/export", _client_api.me_export, methods=["GET"])
app.add_api_route("/api/v1/agent/me/delete", _client_api.me_delete, methods=["POST"])
app.add_api_route("/api/v1/agent/conversations/{session_id}/export",
                  _client_api.conversation_export, methods=["GET"])

# MCP 网关（PAT 鉴权，scope 分组工具面）——主站 ApiTokenPanel 帮助文案承诺的接入点
from app.api import mcp_service as _mcp_service

app.add_api_route("/api/v1/agent/mcp", _mcp_service.mcp_endpoint, methods=["POST"])

# 模型配置仅走 Go 管理台内网代理，INTERNAL_TOKEN 守卫；不暴露公网。
from app.api import llm_admin as _llm_admin

app.add_api_route("/internal/admin/llm", _llm_admin.get_llm_config, methods=["GET"])
app.add_api_route("/internal/admin/llm", _llm_admin.update_llm_config, methods=["PUT"])


@app.middleware("http")
async def request_logging(request: Request, call_next):
    import time as _t
    import uuid as _uuid

    rid = request.headers.get("X-Request-Id") or _uuid.uuid4().hex[:12]
    t0 = _t.monotonic()
    try:
        resp = await call_next(request)
    except Exception:
        log.exception("rid=%s %s %s failed", rid, request.method, request.url.path)
        raise
    resp.headers["X-Request-Id"] = rid
    if request.url.path not in ("/health/live", "/health/ready", "/health/deep", "/metrics"):
        log.info("rid=%s %s %s -> %s (%.0fms)", rid, request.method,
                 request.url.path, resp.status_code, (_t.monotonic() - t0) * 1000)
    return resp


@app.get("/metrics")
async def metrics_endpoint():
    """Prometheus 抓取（仅内网：nginx 只路由 /api/v1/agent/，此端点不暴露公网）。"""
    from app.observability import metrics

    pool = _state.get("pool")
    if pool is not None:
        metrics.gauge("agent_llm_calls_total_value", pool.ledger.calls)
        metrics.gauge("agent_llm_tokens_prompt", pool.ledger.prompt_tokens)
        metrics.gauge("agent_llm_tokens_completion", pool.ledger.completion_tokens)
        for name, st in pool.breaker_status().items():
            metrics.gauge("agent_llm_breaker_open", 1.0 if st == "open" else 0.0, {"endpoint": name})
    try:
        active = await runs.active_count_all()
        metrics.gauge("agent_runs_active", active)
    except Exception:  # noqa: BLE001
        pass
    return PlainTextResponse(metrics.expose(), media_type="text/plain; version=0.0.4")


from app.api import compat
from app.api.internal import router as internal_router
from app.api.mention import router as mention_router

app.include_router(internal_router)
app.include_router(mention_router)


@app.get("/api/v1/agent/conversation/bootstrap")
async def compat_bootstrap(request: Request):
    return await compat.bootstrap(request)


@app.post("/api/v1/agent/conversation/bootstrap")
async def compat_bootstrap_post(request: Request):
    return await compat.bootstrap(request)


@app.post("/api/v1/agent/conversation/close")
async def compat_close(request: Request):
    return await compat.close(request)


@app.post("/api/v1/agent/task")
async def compat_task(request: Request):
    return await compat.task_sync(request)


@app.post("/api/v1/agent/task/sse")
async def compat_task_sse(request: Request):
    return await compat.task_sse(request)


# 禁言状态（前端淡悬浮窗轮询）；猜拳已下线，仅剩自动禁言
from app.moderation import ban_status as _ban_status

app.add_api_route("/api/v1/agent/me/ban", _ban_status, methods=["GET"])


@app.get("/health/live")
async def health_live():
    return {"status": "ok"}


@app.get("/health/ready")
async def health_ready():
    pool = _state.get("pool")
    return JSONResponse(
        status_code=200 if _state.get("graphs") else 503,
        content={"status": "ok" if _state.get("graphs") else "starting",
                 "breakers": pool.breaker_status() if pool else {},
                 "chain": pool.chain_status() if pool else []},
    )


@app.get("/health/deep")
async def health_deep():
    """深检：真过全部已注册 PG 池跑 SELECT 1（每次调用自带一次换血重试）。"""
    from app import db

    pools = await db.deep_check()
    ok = bool(pools) and all(v == "ok" for v in pools.values())
    return JSONResponse(
        status_code=200 if ok else 503,
        content={"status": "ok" if ok else "fail", "pools": pools},
    )


if __name__ == "__main__":
    import uvicorn

    c = get_config()
    uvicorn.run(app, host=c.http_host, port=c.http_port)
