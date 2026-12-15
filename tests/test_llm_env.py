from __future__ import annotations

import json

import pytest

from app import config
from app.config import (
    AppConfig,
    EndpointCfg,
    ForumDbCfg,
    LlmCfg,
    _apply_llm_env_override,
)

LLM_KEYS = (
    "XIAOQIU_LLM_ENDPOINTS",
    "XIAOQIU_LLM_NAME",
    "XIAOQIU_LLM_BASE_URL",
    "XIAOQIU_LLM_MODEL",
    "XIAOQIU_LLM_API_KEY",
    "XIAOQIU_LLM_EXTRA_BODY",
)


def _cfg() -> AppConfig:
    return AppConfig(
        llm=LlmCfg(endpoints=[
            EndpointCfg(name="old", base_url="https://api.example.com/v1",
                        model="old-model", api_key_env="OLD_KEY"),
            EndpointCfg(name="backup", base_url="https://backup.example.com/v1",
                        model="backup-model", api_key_env="BACKUP_KEY"),
        ]),
        forum_db=ForumDbCfg(host="h", port=1, user_env="U", password_env="P", database="d"),
    )


def test_primary_env_override(monkeypatch):
    for k in LLM_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("XIAOQIU_LLM_BASE_URL", "https://platform.ssemarket.cn/v1/")
    monkeypatch.setenv("XIAOQIU_LLM_MODEL", "qwen4-35ba3b")
    monkeypatch.setenv("XIAOQIU_LLM_API_KEY", "test-key")
    cfg = _apply_llm_env_override(_cfg())
    first = cfg.llm.endpoints[0]
    assert first.base_url == "https://platform.ssemarket.cn/v1"
    assert first.model == "qwen4-35ba3b"
    assert first.api_key == "test-key"
    assert first.name == "old"
    assert cfg.llm.endpoints[1].name == "backup"


def test_endpoints_json_replaces_list(monkeypatch):
    for k in LLM_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("XIAOQIU_LLM_ENDPOINTS", json.dumps([
        {"name": "n1", "base_url": "https://x.example/v1", "model": "m1", "api_key_env": "K1"},
        {"name": "n2", "base_url": "https://y.example/v1", "model": "m2", "api_key": "k2"},
    ]))
    cfg = _apply_llm_env_override(_cfg())
    assert [e.name for e in cfg.llm.endpoints] == ["n1", "n2"]
    assert cfg.llm.endpoints[1].api_key == "k2"


def test_invalid_json_raises(monkeypatch):
    for k in LLM_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("XIAOQIU_LLM_ENDPOINTS", "not-json")
    with pytest.raises(ValueError):
        _apply_llm_env_override(_cfg())


def test_no_env_keeps_settings(monkeypatch):
    for k in LLM_KEYS:
        monkeypatch.delenv(k, raising=False)
    cfg = _apply_llm_env_override(_cfg())
    assert cfg.llm.endpoints[0].name == "old"


def test_email_env_overrides(monkeypatch):
    monkeypatch.setenv("MAIL_FEEDBACK_TO", "feedback@example.invalid")
    monkeypatch.setenv("OPS_GUARD_EMAIL_TO", "guard@example.invalid")
    config.get_config.cache_clear()
    try:
        cfg = config.get_config()
        assert cfg.mail.recipients["feedback"] == "feedback@example.invalid"
        assert cfg.ops_guard.email_to == "guard@example.invalid"
    finally:
        config.get_config.cache_clear()


def test_admin_override_beats_env(monkeypatch, tmp_path):
    for k in LLM_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("XIAOQIU_LLM_MODEL", "env-model")
    path = tmp_path / "llm-admin.json"
    path.write_text(json.dumps({
        "endpoints": [{
            "name": "admin", "base_url": "https://admin.example/v1",
            "model": "admin-model", "api_key": "k",
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(config, "ADMIN_LLM_FILE", path)
    config.get_config.cache_clear()
    try:
        cfg = config.get_config()
        assert cfg.llm.endpoints[0].model == "admin-model"
    finally:
        config.get_config.cache_clear()
