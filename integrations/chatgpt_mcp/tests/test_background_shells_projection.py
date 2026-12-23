"""The gateway returns the number of background shells and nothing about them."""
from orrery_chatgpt_mcp.tools import project_agent


def test_projection_returns_only_the_count():
    row = {"name": "Kid", "background_shells": 2, "background_commands": ["/private/x"]}
    projected = project_agent(row)
    assert projected["background_shells"] == 2 and "background_commands" not in projected
    assert project_agent({"name": "Kid"})["background_shells"] is None
