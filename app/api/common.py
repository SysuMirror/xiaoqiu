"""API 公共小工具：统一响应包装、内部令牌校验、从消息序列取最后助手回答。"""
from __future__ import annotations

import hmac
import os

from fastapi import Request


def ok(data=None) -> dict:
    return {"code": 0, "msg": "ok", "data": data or {}}


def internal_token_ok(request: Request) -> bool:
    """内部端点鉴权：X-Internal-Token 必须与 INTERNAL_TOKEN 一致（常量时间比较）。"""
    expected = os.environ.get("INTERNAL_TOKEN", "")
    supplied = request.headers.get("X-Internal-Token", "")
    return bool(expected) and hmac.compare_digest(expected, supplied)


def last_ai_text(messages) -> str:
    """取消息序列里最后一条无工具调用的助手文本；没有则返回空串。"""
    from langchain_core.messages import AIMessage

    for m in reversed(list(messages or [])):
        if isinstance(m, AIMessage) and m.content and not getattr(m, "tool_calls", None):
            return m.content if isinstance(m.content, str) else str(m.content)
    return ""
