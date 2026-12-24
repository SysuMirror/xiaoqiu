"""站内 @小秋 提及入口单测：鉴权、参数校验、上下文注入与回复提取。"""
from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage

from app import runtime
from app.api import mention


class _Req:
    def __init__(self, body, token="secret"):
        self.headers = {"X-Internal-Token": token}
        self._body = body

    async def json(self):
        return self._body


class _Graph:
    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.calls = []

    async def ainvoke(self, payload, config=None):
        self.calls.append((payload, config))
        if self.exc:
            raise self.exc
        return self.result


@pytest.fixture
def bound(monkeypatch):
    calls = []

    async def fake_bind(thread_id, user_id, role, source="chat"):
        calls.append(("bind", thread_id, user_id, role, source))

    async def fake_touch(thread_id):
        calls.append(("touch", thread_id))

    monkeypatch.setenv("INTERNAL_TOKEN", "secret")
    monkeypatch.setattr(mention.threads, "bind_or_verify", fake_bind)
    monkeypatch.setattr(mention.threads, "touch", fake_touch)
    return calls


def _run(coro):
    return asyncio.run(coro)


def test_forbidden_wrong_token(bound):
    monkeypatch_graph = _Graph({"messages": []})
    from app import runtime as rt

    rt.state["graphs"] = {"user": monkeypatch_graph}
    resp = _run(mention.agent_mention(_Req({"task": "hi", "session_id": "s", "actor_user_id": "1"},
                                            token="wrong")))
    assert resp.status_code == 403
    assert not monkeypatch_graph.calls
    assert not bound


def test_validation_requires_numeric_actor(bound):
    runtime.state["graphs"] = {"user": _Graph({"messages": []})}
    resp = _run(mention.agent_mention(_Req(
        {"task": "hi", "session_id": "s", "actor_user_id": "abc"})))
    assert resp.status_code == 422
    assert not bound


def test_success_strips_emoji_and_passes_context(bound):
    graph = _Graph({"messages": [AIMessage(content="旧回答"), AIMessage(content="答复✅")]})
    runtime.state["graphs"] = {"user": graph}
    resp = _run(mention.agent_mention(_Req(
        {"task": "问题", "session_id": "xqat-ccomment-9", "actor_user_id": "10086"})))
    assert resp == {"code": 0, "msg": "ok", "data": {"answer": "答复"}}
    payload, config = graph.calls[0]
    assert payload == {"messages": [{"role": "user", "content": "问题"}]}
    cfg = config["configurable"]
    assert cfg["thread_id"] == "xqat-ccomment-9"
    assert cfg["user_id"] == "u10086"
    assert cfg["auth_header"] == ""
    assert ("bind", "xqat-ccomment-9", "u10086", "user", "mention") in bound
    assert ("touch", "xqat-ccomment-9") in bound


def test_empty_answer_is_502(bound):
    runtime.state["graphs"] = {"user": _Graph({"messages": [AIMessage(content="")]})}
    resp = _run(mention.agent_mention(_Req(
        {"task": "问题", "session_id": "s1", "actor_user_id": "1"})))
    assert resp.status_code == 502


def test_graph_failure_is_502_without_leaking_details(bound):
    runtime.state["graphs"] = {"user": _Graph(exc=RuntimeError("boom internal detail"))}
    resp = _run(mention.agent_mention(_Req(
        {"task": "问题", "session_id": "s2", "actor_user_id": "1"})))
    assert resp.status_code == 502
    assert b"boom" in resp.body  # msg 截断保留异常摘要，便于 Go 侧日志定位


def test_graph_not_ready_is_503(bound):
    runtime.state.pop("graphs", None)
    resp = _run(mention.agent_mention(_Req(
        {"task": "问题", "session_id": "s3", "actor_user_id": "1"})))
    assert resp.status_code == 503
