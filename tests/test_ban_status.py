"""禁言状态端点：必须带 Request 注入且需要 JWT（不能退化成查询参数校验 422）。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def test_ban_route_requires_auth():
    client = TestClient(app)
    resp = client.get("/api/v1/agent/me/ban")
    assert resp.status_code == 401
