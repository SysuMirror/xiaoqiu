"""小秋模型配置内部管理 API：仅 Go 管理台持 INTERNAL_TOKEN 可达。"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app import runtime
from app.config import ADMIN_LLM_FILE, LlmCfg, get_config, llm_env_overridden
from app.model.pool import LEDGER, ModelPool

_lock = asyncio.Lock()


def _authorized(request: Request) -> bool:
    expected = os.environ.get("INTERNAL_TOKEN", "")
    supplied = request.headers.get("X-Internal-Token", "")
    return bool(expected) and hmac.compare_digest(expected, supplied)


def _unauthorized() -> JSONResponse:
    return JSONResponse(status_code=401, content={"code": 401, "msg": "unauthorized"})


def _has_override() -> bool:
    try:
        raw = json.loads(ADMIN_LLM_FILE.read_text(encoding="utf-8"))
        return isinstance(raw, dict) and bool(raw.get("endpoints"))
    except (OSError, json.JSONDecodeError):
        return False


def _payload() -> dict:
    cfg = get_config()
    pool = runtime.state.get("pool")
    endpoints = []
    for ep in cfg.llm.endpoints:
        endpoints.append({
            "name": ep.name,
            "base_url": ep.base_url,
            "model": ep.model,
            "api_key_env": ep.api_key_env,
            "has_api_key": bool(ep.api_key or (ep.api_key_env and os.environ.get(ep.api_key_env))),
            "extra_body": ep.extra_body,
        })
    return {
        "llm": {
            "endpoints": endpoints,
            "request_timeout_seconds": cfg.llm.request_timeout_seconds,
            "retry_attempts": cfg.llm.retry_attempts,
            "breaker_failure_threshold": cfg.llm.breaker_failure_threshold,
            "breaker_cooldown_seconds": cfg.llm.breaker_cooldown_seconds,
        },
        "chain": pool.chain_status() if pool else [],
        "breakers": pool.breaker_status() if pool else {},
        "source": ("admin-override" if _has_override()
                   else "env" if llm_env_overridden() else "settings.yaml"),
    }


def _validate(llm: LlmCfg) -> str:
    if not 1 <= len(llm.endpoints) <= 8:
        return "模型端点数量必须在 1–8 个之间"
    names: set[str] = set()
    for ep in llm.endpoints:
        name = ep.name.strip()
        if not name or name in names:
            return "端点名称不能为空且必须唯一"
        names.add(name)
        if not ep.model.strip():
            return f"端点 {name} 缺少模型名"
        parsed = urlparse(ep.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return f"端点 {name} 的 Base URL 非法"
        if not ep.api_key and not (ep.api_key_env and os.environ.get(ep.api_key_env)):
            return f"端点 {name} 未配置 API Key"
    for value, label, lo, hi in (
        (llm.request_timeout_seconds, "请求超时", 5, 300),
        (llm.retry_attempts, "重试次数", 1, 10),
        (llm.breaker_failure_threshold, "熔断阈值", 1, 100),
        (llm.breaker_cooldown_seconds, "熔断冷却", 5, 3600),
    ):
        if not lo <= value <= hi:
            return f"{label}必须在 {lo}–{hi} 之间"
    return ""


def _persist(llm: LlmCfg) -> None:
    # 生产把该文件作为单文件 bind mount，os.replace 会跨挂载点失败；
    # 因此原地写入并 fsync，保持 0600。配置很小，写入窗口可接受。
    ADMIN_LLM_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(ADMIN_LLM_FILE, "w", encoding="utf-8") as f:
        json.dump(llm.model_dump(), f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.chmod(ADMIN_LLM_FILE, 0o600)


async def get_llm_config(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _unauthorized()
    return JSONResponse(_payload(), headers={"Cache-Control": "no-store"})


async def update_llm_config(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _unauthorized()
    raw = await request.body()
    if len(raw) > 128 * 1024:
        return JSONResponse(status_code=413, content={"code": 413, "msg": "配置过大"})
    try:
        incoming = LlmCfg(**json.loads(raw or b"{}"))
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        return JSONResponse(status_code=422, content={"code": 422, "msg": str(exc)[:1000]})

    current = {ep.name: ep for ep in get_config().llm.endpoints}
    for ep in incoming.endpoints:
        # 留空 Key 表示保持不变；新端点必须显式给 Key 或已配置的 env 名。
        if not ep.api_key and not ep.api_key_env and ep.name in current:
            previous = current[ep.name]
            ep.api_key = previous.api_key
            ep.api_key_env = previous.api_key_env
    problem = _validate(incoming)
    if problem:
        return JSONResponse(status_code=400, content={"code": 400, "msg": problem})

    pool = runtime.state.get("pool")
    if pool is None:
        return JSONResponse(status_code=503, content={"code": 503, "msg": "模型池尚未就绪"})
    async with _lock:
        try:
            candidate = ModelPool(
                incoming.endpoints,
                timeout=incoming.request_timeout_seconds,
                retry=incoming.retry_attempts,
                breaker_threshold=incoming.breaker_failure_threshold,
                breaker_cooldown=incoming.breaker_cooldown_seconds,
                ledger=LEDGER,
            )
        except Exception as exc:  # noqa: BLE001 —— 端点 Key/URL 配置错误统一回 400
            return JSONResponse(status_code=400, content={"code": 400, "msg": str(exc)[:1000]})
        try:
            _persist(incoming)
            get_config.cache_clear()
            pool.adopt(candidate)
        except OSError as exc:
            get_config.cache_clear()
            return JSONResponse(status_code=500, content={"code": 500, "msg": f"保存失败: {exc}"})
    return JSONResponse(_payload(), headers={"Cache-Control": "no-store"})
