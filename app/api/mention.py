"""站内 @小秋 论坛提及的内部调用入口（供主站 Go 后端直连，公网不可达）。

POST /xq-internal/agent/mention
  Header: X-Internal-Token: <INTERNAL_TOKEN>
  Body:   {"task": "...", "session_id": "xqat-post-123", "actor_user_id": "10086"}
  Resp:   {"code": 0, "msg": "ok", "data": {"answer": "..."}}

调用方是主站 Go 后端 controller/xiaoqiu_at.go：帖子、一级评论或楼中楼正文含
"@小秋" 时，由 Go 拼好语境与诉求调用本入口，拿回答案后以 bot 账号回帖。
每次触发有独立 session_id（xqat-<kind>-<triggerID>），会话来源记为 mention。

安全边界：
- 鉴权只认 INTERNAL_TOKEN（nginx 不路由 /xq-internal/*）；
- actor_user_id 只用于隔离会话与记忆，不为发起人转发任何凭证（auth_header 留空），
  所以模型即使被诱导调用论坛写侧工具也会因“未获取到登录凭证”被拒绝；
- 失败不在这里兜底发评论——是否回帖由 Go 侧决定（当前策略：失败不回帖）。
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import runtime
from app.api import common, deps
from app.config import get_config
from app.graph.style import strip_emoji
from app.memory import threads

log = logging.getLogger("sse-agent.mention")
router = APIRouter()


@router.post("/xq-internal/agent/mention")
async def agent_mention(request: Request):
    if not common.internal_token_ok(request):
        return JSONResponse(status_code=403, content={"code": 40300, "msg": "forbidden"})
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse(status_code=400, content={"code": 40000, "msg": "invalid json"})
    task = str(body.get("task", "")).strip()
    thread_id = str(body.get("session_id", "")).strip()[:64]
    actor_raw = str(body.get("actor_user_id", "")).strip()
    if not task or not thread_id or not actor_raw.isdigit():
        return JSONResponse(
            status_code=422,
            content={"code": 40001, "msg": "task/session_id/actor_user_id 必填且 actor 为数字"},
        )
    graph = runtime.get_graph("user")
    if graph is None:
        return JSONResponse(status_code=503, content={"code": 50301, "msg": "服务启动中"})
    identity = deps.UserIdentity(user_id=f"u{actor_raw}", role="user")
    try:
        await threads.bind_or_verify(thread_id, identity.user_id, identity.role, source="mention")
        await threads.touch(thread_id)
        cfg = get_config()
        ctx = {
            "user_id": identity.user_id,
            "memory_manager": runtime.memory_manager(),
            "auth_header": "",
        }
        if cfg.limits.run_token_budget:
            ctx["run_token_budget"] = cfg.limits.run_token_budget
        config = {"configurable": {"thread_id": thread_id, **ctx}}
        result = await graph.ainvoke(
            {"messages": [{"role": "user", "content": task}]},
            config=config,
        )
    except Exception as exc:
        log.exception("agent mention failed thread=%s", thread_id)
        return JSONResponse(status_code=502, content={"code": 50000, "msg": str(exc)[:200]})

    reply = strip_emoji(common.last_ai_text(result.get("messages", []))).strip()
    if not reply:
        return JSONResponse(status_code=502, content={"code": 50002, "msg": "empty answer"})
    return common.ok({"answer": reply})
