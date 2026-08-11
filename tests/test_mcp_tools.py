import json

import pytest

from app.mcp_tools import McpConfigError, build_mcp_tools


def test_build_mcp_tools_from_json_list_with_authorization_env() -> None:
    raw_config = json.dumps(
        [
            {
                "server_label": "docs",
                "server_url": "https://developers.openai.com/mcp",
                "allowed_tools": ["search_openai_docs"],
                "require_approval": "never",
                "authorization_env": "DOCS_MCP_TOKEN",
            }
        ]
    )

    tools = build_mcp_tools(raw_config, environ={"DOCS_MCP_TOKEN": "Bearer token"})

    assert tools == [
        {
            "type": "mcp",
            "server_label": "docs",
            "server_url": "https://developers.openai.com/mcp",
            "allowed_tools": ["search_openai_docs"],
            "require_approval": "never",
            "authorization": "Bearer token",
        }
    ]


def test_build_mcp_tools_rejects_missing_transport() -> None:
    raw_config = json.dumps([{"server_label": "broken"}])

    with pytest.raises(McpConfigError, match="exactly one"):
        build_mcp_tools(raw_config)


def test_build_mcp_tools_accepts_url_string_shorthand() -> None:
    raw_config = json.dumps(["http://72.61.37.169:8090/mcp"])

    tools = build_mcp_tools(raw_config)

    assert tools == [
        {
            "type": "mcp",
            "server_label": "mcp_72_61_37_169_8090",
            "server_url": "http://72.61.37.169:8090/mcp",
            "require_approval": "never",
        }
    ]


def test_build_mcp_tools_url_shorthand_uses_path_to_avoid_duplicate_labels() -> None:
    raw_config = json.dumps(
        [
            "https://mcp.example.com/mcp/osrm/mcp",
            "https://mcp.example.com/mcp/evolution/mcp",
        ]
    )

    tools = build_mcp_tools(raw_config)

    assert [tool["server_label"] for tool in tools] == [
        "mcp_mcp_example_com_mcp_osrm_mcp",
        "mcp_mcp_example_com_mcp_evolution_mcp",
    ]


def test_build_mcp_tools_rejects_duplicate_labels() -> None:
    raw_config = json.dumps(
        [
            {"server_label": "docs", "server_url": "https://example.com/mcp"},
            {"server_label": "docs", "server_url": "https://example.org/mcp"},
        ]
    )

    with pytest.raises(McpConfigError, match="Duplicate"):
        build_mcp_tools(raw_config)
