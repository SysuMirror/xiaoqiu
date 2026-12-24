"""权限矩阵一致性：代码注册表 <-> 文档预期（防漂移测试）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.tools import TOOL_FUNCS
from app.tools.registry import TOOL_REGISTRY, tools_for_role


def test_registry_covers_all_tools():
    assert set(TOOL_REGISTRY) == set(TOOL_FUNCS), (
        f"registry/tool mismatch: {set(TOOL_REGISTRY) ^ set(TOOL_FUNCS)}"
    )


def test_role_matrix():
    assert set(tools_for_role("user")) == {
        "sql_post_search", "sql_latest_posts", "sql_post_stats",
        "sql_post_comments", "sql_my_posts", "sql_hot_posts", "sql_board_stats",
        "sql_read",
        "memory_save", "list_recent_actions", "kb_search",
        "web_search", "submit_feedback",
        "create_post", "create_comment", "toggle_like_post", "toggle_vote_post",
    }
    assert set(tools_for_role("admin")) == set(tools_for_role("user"))


def test_forum_write_risk_levels():
    assert TOOL_REGISTRY["create_post"].risk == "L3"
    assert TOOL_REGISTRY["create_comment"].risk == "L3"
    assert TOOL_REGISTRY["toggle_like_post"].risk == "L2"
    assert TOOL_REGISTRY["toggle_vote_post"].risk == "L2"
