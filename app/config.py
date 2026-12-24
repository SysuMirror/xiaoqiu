"""配置加载：config/settings.yaml 为行为配置默认来源；secrets 与部署覆盖（如 LLM 端点）走 env。"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
ADMIN_LLM_FILE = ROOT / "config" / "llm-admin.json"


class EndpointCfg(BaseModel):
    name: str
    base_url: str
    model: str
    api_key_env: str = ""
    # 管理台写入的直连 Key；仅存于 0600 的 llm-admin.json，GET 永不回显。
    api_key: str = ""
    extra_body: dict = {}


class LlmCfg(BaseModel):
    endpoints: list[EndpointCfg]
    request_timeout_seconds: int = 60
    retry_attempts: int = 3
    breaker_failure_threshold: int = 3
    breaker_cooldown_seconds: int = 60


class LimitsCfg(BaseModel):
    rate_limit_rps: float = 2
    max_concurrent_runs_per_user: int = 2
    run_token_budget: int = 60000
    sse_heartbeat_seconds: int = 15
    sse_disconnect_grace_seconds: int = 90


class DatabaseCfg(BaseModel):
    dsn_env: str = "AGENT_PG_DSN"


class ForumDbCfg(BaseModel):
    host: str
    port: int
    user_env: str
    password_env: str
    ro_user_env: str = "FORUM_DB_RO_USER"
    ro_password_env: str = "FORUM_DB_RO_PASSWORD"
    database: str
    statement_timeout_seconds: int = 3
    max_rows: int = 50


class ForumDbSecrets(BaseModel):
    user: str = ""
    password: str = ""
    ro_user: str = ""
    ro_password: str = ""


class MailCfg(BaseModel):
    mode: str = "log"  # log | smtp
    smtp_host: str = ""
    smtp_port: int = 465
    user_env: str = "SMTP_USER"
    pass_env: str = "SMTP_PASS"
    from_name: str = "小秋 · SSE Market 助手"
    recipients: dict[str, str] = {}


class RagCfg(BaseModel):
    qdrant_url: str = "http://127.0.0.1:6333"
    qdrant_api_key_env: str = "QDRANT_API_KEY"
    collection: str = "g3dfc5d61_ssemarket_rag"
    embed_base_url: str = "http://127.0.0.1:13012"
    embed_dim: int = 1024
    # 统一 RAG 服务（组内 group-rag；kb/search 只取切片）。生产就地设 127.0.0.1:13019 走 frp 直通
    service_url: str = "https://rag.ssemarket.cn"
    service_enabled: bool = True
    service_timeout_seconds: float = 8.0
    service_category: str = "market"   # market 唯一有数据源；iwiki/college/turing/third_party 待接入
    # 用户记忆向量库（语义召回）；集合沿用组前缀规范
    memory_collection: str = "g3dfc5d61_xiaoqiu_memory"
    memory_recall_k: int = 5
    memory_recall_min_score: float = 0.35


class WebSearchCfg(BaseModel):
    enabled: bool = False           # 填入搜索 API key 后置 true
    provider: str = "baidu"         # baidu(千帆,免费1500次/月按天发放) | tavily(免费1000次/月)
    base_url: str = "https://qianfan.baidubce.com"
    api_key_env: str = "QIANFAN_API_KEY"
    timeout_seconds: int = 15
    per_user_daily: int = 10
    global_daily: int = 50          # 对齐千帆免费档（1500/月 按天发放）
    max_results: int = 5


class GoBackendCfg(BaseModel):
    """Go 后端容器名：docker.sock 动态解析基址的兜底。"""
    container_name: str = "server"


class AuxLlmEndpoint(BaseModel):
    """辅助模型单腿：base_url/api_key_env 缺省时回落 aux_llm 顶层默认。"""
    model: str
    base_url: str | None = None
    api_key_env: str | None = None
    extra_body: dict = Field(default_factory=dict)


class AuxLlmCfg(BaseModel):
    """辅助模型（会话标题/自动记忆抽取）。api_key_env 沿用线上已有的 OPS_LLM_API_KEY。"""
    base_url: str = "https://open.bigmodel.cn/api/paas/v4"
    api_key_env: str = "OPS_LLM_API_KEY"
    models: list[str | AuxLlmEndpoint] = ["glm-5.3-flash", "glm-4.5-flash"]
    timeout_seconds: int = 45
    max_tokens: int = 1024

    def resolved(self) -> list[AuxLlmEndpoint]:
        return [m if isinstance(m, AuxLlmEndpoint) else AuxLlmEndpoint(model=m)
                for m in self.models]

    def as_endpoints(self) -> list[EndpointCfg]:
        """模型链 → 通用端点列表（喂 ModelPool 时复用同一套回落/熔断）。"""
        return [EndpointCfg(
            name=m.model,
            base_url=(m.base_url or self.base_url).rstrip("/"),
            model=m.model,
            api_key_env=m.api_key_env or self.api_key_env,
            extra_body=m.extra_body,
        ) for m in self.resolved()]


class ModerationCfg(BaseModel):
    """辱骂防御：词库粗筛+LLM 复核，24h 内 strike_threshold 次自动禁言+作废 refresh token。"""
    enabled: bool = True
    mute_hours: int = 12
    strike_window_hours: int = 24
    strike_threshold: int = 2
    max_bans_per_day: int = 10


class ForumWriteCfg(BaseModel):
    """论坛写侧（v3）：用户 JWT 转发 Go 写 API，限频 + 内容审核，调用前由提示词要求先征得用户同意。
    enabled=False 时工具一律拒绝执行。"""
    enabled: bool = False
    base_url: str = "http://127.0.0.1:8080"   # 生产 Go 回环；本地不连
    max_title_chars: int = 30                  # Go controller.Post 同款限制
    max_content_chars: int = 5000
    partitions: list[str] = [
        "生活日常", "主页", "学习交流", "技术分享", "课程专区", "实习就业",
        "社团活动", "宿舍生活", "组团捞人", "期末资料", "其他",
    ]
    daily_post_limit: int = 3
    daily_comment_limit: int = 10
    daily_like_limit: int = 30
    daily_vote_limit: int = 30


class AutoMemoryCfg(BaseModel):
    """自动记忆抽取（v3）：run 结束后后台 LLM 抽取稳定事实写入记忆库。"""
    enabled: bool = True
    cooldown_minutes: int = 30       # 每用户两次抽取最小间隔
    min_answer_chars: int = 80       # 答案太短不抽
    max_items: int = 2


class AdminCfg(BaseModel):
    """admin 加固（v3）：非空时，主站 admin token 的 UserID/AdminID 必须在白名单。"""
    uid_allowlist: list[int] = []


class AppConfig(BaseModel):
    env: str = "dev"
    log_level: str = "INFO"
    timezone: str = "Asia/Shanghai"
    http_host: str = "0.0.0.0"
    http_port: int = 8100
    limits: LimitsCfg = Field(default_factory=LimitsCfg)
    llm: LlmCfg
    database: DatabaseCfg = Field(default_factory=DatabaseCfg)
    forum_db: ForumDbCfg
    mail: MailCfg = Field(default_factory=MailCfg)
    websearch: WebSearchCfg = Field(default_factory=WebSearchCfg)
    go_backend: GoBackendCfg = Field(default_factory=GoBackendCfg)
    aux_llm: AuxLlmCfg = Field(default_factory=AuxLlmCfg)
    moderation: ModerationCfg = Field(default_factory=ModerationCfg)
    forum_write: ForumWriteCfg = Field(default_factory=ForumWriteCfg)
    auto_memory: AutoMemoryCfg = Field(default_factory=AutoMemoryCfg)
    admin: AdminCfg = Field(default_factory=AdminCfg)
    rag: RagCfg = Field(default_factory=RagCfg)
    forum_db_secrets: ForumDbSecrets = Field(default_factory=ForumDbSecrets)

    @property
    def pg_dsn(self) -> str:
        return os.environ[self.database.dsn_env]

    @property
    def primary_endpoint(self) -> EndpointCfg:
        return self.llm.endpoints[0]


def _load_yaml() -> dict:
    with open(ROOT / "config" / "settings.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _apply_admin_llm_override(cfg: AppConfig) -> AppConfig:
    """管理台的模型配置覆盖 settings.yaml；文件不存在时保持原始配置。"""
    if not ADMIN_LLM_FILE.exists():
        return cfg
    try:
        raw = json.loads(ADMIN_LLM_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return cfg
    if not isinstance(raw, dict) or not raw.get("endpoints"):
        return cfg
    cfg.llm = LlmCfg(**raw)
    return cfg


LLM_ENV_KEYS = (
    "XIAOQIU_LLM_ENDPOINTS",
    "XIAOQIU_LLM_NAME",
    "XIAOQIU_LLM_BASE_URL",
    "XIAOQIU_LLM_MODEL",
    "XIAOQIU_LLM_API_KEY",
    "XIAOQIU_LLM_EXTRA_BODY",
)


def llm_env_overridden() -> bool:
    """是否通过环境变量覆盖了 LLM 配置（用于管理台展示配置来源）。"""
    return any(os.environ.get(k, "").strip() for k in LLM_ENV_KEYS)


def _json_env(name: str):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} 不是合法 JSON: {exc}") from exc


def _apply_llm_env_override(cfg: AppConfig) -> AppConfig:
    """环境变量覆盖 LLM 端点：整表 XIAOQIU_LLM_ENDPOINTS 或主端点 XIAOQIU_LLM_*。

    优先级：llm-admin.json > 环境变量 > settings.yaml。
    """
    endpoints = _json_env("XIAOQIU_LLM_ENDPOINTS")
    if endpoints is not None:
        if not isinstance(endpoints, list) or not endpoints:
            raise ValueError("XIAOQIU_LLM_ENDPOINTS 必须是非空 JSON 数组")
        data = cfg.llm.model_dump()
        data["endpoints"] = endpoints
        cfg.llm = LlmCfg(**data)
        return cfg

    name = os.environ.get("XIAOQIU_LLM_NAME", "").strip()
    base_url = os.environ.get("XIAOQIU_LLM_BASE_URL", "").strip()
    model = os.environ.get("XIAOQIU_LLM_MODEL", "").strip()
    api_key = os.environ.get("XIAOQIU_LLM_API_KEY", "").strip()
    extra_body = _json_env("XIAOQIU_LLM_EXTRA_BODY")
    if not any([name, base_url, model, api_key, extra_body is not None]):
        return cfg
    if not cfg.llm.endpoints:
        raise ValueError("settings.yaml 未配置 llm.endpoints，无法应用 XIAOQIU_LLM_* 覆盖")
    if extra_body is not None and not isinstance(extra_body, dict):
        raise ValueError("XIAOQIU_LLM_EXTRA_BODY 必须是 JSON 对象")
    data = cfg.llm.model_dump()
    first = dict(data["endpoints"][0])
    if name:
        first["name"] = name
    if base_url:
        first["base_url"] = base_url.rstrip("/")
    if model:
        first["model"] = model
    if api_key:
        first["api_key"] = api_key
    if extra_body is not None:
        first["extra_body"] = extra_body
    data["endpoints"][0] = first
    cfg.llm = LlmCfg(**data)
    return cfg


@lru_cache
def get_config() -> AppConfig:
    raw = _load_yaml()
    app_raw = raw.get("app", {})
    http_raw = raw.get("http", {})
    forum_raw = dict(raw.get("forum_db", {}))
    secrets = ForumDbSecrets(
        user=os.environ.get(forum_raw.get("user_env", ""), ""),
        password=os.environ.get(forum_raw.get("password_env", ""), ""),
        ro_user=os.environ.get(
            forum_raw.get("ro_user_env", "FORUM_DB_RO_USER"), ""),
        ro_password=os.environ.get(
            forum_raw.get("ro_password_env", "FORUM_DB_RO_PASSWORD"), ""),
    )
    mail_raw = dict(raw.get("mail", {}))
    recipients = dict(mail_raw.get("recipients") or {})
    if os.environ.get("MAIL_FEEDBACK_TO", "").strip():
        recipients["feedback"] = os.environ["MAIL_FEEDBACK_TO"].strip()
    mail_raw["recipients"] = recipients
    cfg = AppConfig(
        env=app_raw.get("env", "dev"),
        log_level=app_raw.get("log_level", "INFO"),
        timezone=app_raw.get("timezone", "Asia/Shanghai"),
        http_host=http_raw.get("host", "0.0.0.0"),
        # XIAOQIU_PORT：部署端口覆盖（生产 8119）；不设则 settings.yaml 为准
        http_port=int(os.environ.get("XIAOQIU_PORT") or http_raw.get("port", 8100)),
        limits=LimitsCfg(**raw.get("limits", {})),
        llm=LlmCfg(**raw.get("llm", {})),
        database=DatabaseCfg(**raw.get("database", {})),
        forum_db=ForumDbCfg(**forum_raw),
        mail=MailCfg(**mail_raw),
        websearch=WebSearchCfg(**raw.get("websearch", {})),
        go_backend=GoBackendCfg(**raw.get("go_backend", {})),
        aux_llm=AuxLlmCfg(**raw.get("aux_llm", {})),
        moderation=ModerationCfg(**raw.get("moderation", {})),
        forum_write=ForumWriteCfg(**raw.get("forum_write", {})),
        auto_memory=AutoMemoryCfg(**raw.get("auto_memory", {})),
        admin=AdminCfg(**raw.get("admin", {})),
        rag=RagCfg(**raw.get("rag", {})),
        forum_db_secrets=secrets,
    )
    return _apply_admin_llm_override(_apply_llm_env_override(cfg))
