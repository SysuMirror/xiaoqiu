from __future__ import annotations

import json

from app import config
from app.api import llm_admin
from app.config import EndpointCfg, LlmCfg
from app.model.pool import ModelPool


def test_admin_llm_override(monkeypatch, tmp_path):
    path = tmp_path / "llm-admin.json"
    path.write_text(json.dumps({
        "endpoints": [{
            "name": "primary",
            "base_url": "https://api.example.com/v1",
            "model": "model-a",
            "api_key": "direct-secret",
        }],
        "request_timeout_seconds": 30,
    }), encoding="utf-8")
    monkeypatch.setattr(config, "ADMIN_LLM_FILE", path)
    config.get_config.cache_clear()
    try:
        cfg = config.get_config()
        assert cfg.llm.endpoints[0].api_key == "direct-secret"
        assert cfg.llm.request_timeout_seconds == 30
    finally:
        config.get_config.cache_clear()


def test_validate_requires_unique_names_and_key():
    llm = LlmCfg(endpoints=[
        EndpointCfg(name="a", base_url="https://api.example.com/v1", model="m", api_key="first-secret"),
        EndpointCfg(name="a", base_url="https://api.example.com/v1", model="m", api_key="x"),
    ])
    assert "唯一" in llm_admin._validate(llm)


def test_model_pool_adopt_swaps_primary(monkeypatch):
    monkeypatch.setenv("TEST_LLM_KEY", "test-key")
    first = ModelPool([EndpointCfg(
        name="a", base_url="https://api.example.com/v1", model="model-a", api_key="direct",
    )], timeout=10)
    second = ModelPool([EndpointCfg(
        name="b", base_url="https://api.example.com/v1", model="model-b", api_key="direct",
    )], timeout=20)
    first.adopt(second)
    assert first.primary_name() == "b"
    assert first.primary().model_name == "model-b"
    assert first._timeout == 20


def test_payload_redacts_direct_key(monkeypatch):
    cfg = config.get_config().model_copy(deep=True)
    cfg.llm = LlmCfg(endpoints=[EndpointCfg(
        name="primary", base_url="https://api.example.com/v1", model="m", api_key="direct-secret",
    )])
    monkeypatch.setattr(llm_admin, "get_config", lambda: cfg)
    monkeypatch.setitem(llm_admin.runtime.state, "pool", None)
    payload = llm_admin._payload()
    endpoint = payload["llm"]["endpoints"][0]
    assert endpoint["has_api_key"] is True
    assert "api_key" not in endpoint
    assert "direct-secret" not in json.dumps(payload)
