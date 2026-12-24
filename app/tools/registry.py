"""工具注册表：单文件纯 dict（ADR：集中可审计），build_graph 按 role 过滤注入。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Risk = Literal["L1", "L2", "L3"]
Role = Literal["user", "admin"]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    risk: Risk
    min_role: Role = "user"


# 唯一事实来源。文档中的权限矩阵必须与此一致（tests/test_registry.py 校验）。
# 风险分级：
#   L1 只读查询/检索/记忆写入（无对外副作用）
#   L2 可逆或有明确自身边界的副作用（反馈邮件、点赞、投票）
#   L3 代表用户写论坛内容（发帖、评论）：模型调用前必须先把最终稿展示给用户并得到
#      明确同意；机器层没有 interrupt，靠提示词约束 + 幂等台账 + 每日限频 + 内容审核。
TOOL_REGISTRY: dict[str, ToolSpec] = {
    "sql_post_search": ToolSpec("sql_post_search", "L1"),
    "sql_latest_posts": ToolSpec("sql_latest_posts", "L1"),
    "sql_post_stats": ToolSpec("sql_post_stats", "L1"),
    "sql_post_comments": ToolSpec("sql_post_comments", "L1"),
    "sql_my_posts": ToolSpec("sql_my_posts", "L1"),
    "sql_hot_posts": ToolSpec("sql_hot_posts", "L1"),
    "sql_board_stats": ToolSpec("sql_board_stats", "L1"),
    # 通用只读 SQL：安全边界在 DB 层（xiaoqiu_ro 仅两个公开视图的 SELECT），
    # 工具层只是友好报错 + 行数预算，L1
    "sql_read": ToolSpec("sql_read", "L1"),
    "memory_save": ToolSpec("memory_save", "L1"),
    "list_recent_actions": ToolSpec("list_recent_actions", "L1"),
    "kb_search": ToolSpec("kb_search", "L1"),
    "web_search": ToolSpec("web_search", "L1"),
    # L2 = 对外副作用（发一封反馈邮件），每小时限 1 条 + 台账，无需审批
    "submit_feedback": ToolSpec("submit_feedback", "L2"),
    "create_post": ToolSpec("create_post", "L3"),
    "create_comment": ToolSpec("create_comment", "L3"),
    "toggle_like_post": ToolSpec("toggle_like_post", "L2"),
    "toggle_vote_post": ToolSpec("toggle_vote_post", "L2"),
}


def tools_for_role(role: Role) -> list[str]:
    """角色可见工具名列表：未授权工具不进入上下文。"""
    return [spec.name for spec in TOOL_REGISTRY.values()
            if role == "admin" or spec.min_role == "user"]
