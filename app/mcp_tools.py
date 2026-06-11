from __future__ import annotations

import json
import os
import re
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit


class McpConfigError(ValueError):
    pass


MCP_ALLOWED_FIELDS = {
    "allowed_tools",
    "authorization",
    "connector_id",
    "headers",
    "require_approval",
    "server_description",
    "server_label",
    "server_url",
}


def build_mcp_tools(raw_config: Optional[str], environ: Optional[Mapping[str, str]] = None) -> list[dict[str, Any]]:
    if not raw_config:
        return []

    environ = environ or os.environ
    payload = _load_json(raw_config)
    servers = payload.get("servers") if isinstance(payload, dict) else payload
    if not isinstance(servers, list):
        raise McpConfigError("MCP_SERVERS must be a JSON list or an object with a servers list")

    tools: list[dict[str, Any]] = []
    labels: set[str] = set()
    for index, server in enumerate(servers):
        if isinstance(server, str):
            server = {
                "server_label": _label_from_url(server, index),
                "server_url": server,
                "require_approval": "never",
            }
        if not isinstance(server, dict):
            raise McpConfigError(f"MCP server at index {index} must be an object or URL string")
        if server.get("enabled", True) is False:
            continue

        tool = _build_mcp_tool(server, environ=environ, index=index)
        label = tool["server_label"]
        if label in labels:
            raise McpConfigError(f"Duplicate MCP server_label: {label}")
        labels.add(label)
        tools.append(tool)

    return tools


def _load_json(raw_config: str) -> Any:
    try:
        return json.loads(raw_config)
    except json.JSONDecodeError as exc:
        raise McpConfigError(f"MCP_SERVERS is not valid JSON: {exc.msg}") from exc


def _build_mcp_tool(server: dict[str, Any], *, environ: Mapping[str, str], index: int) -> dict[str, Any]:
    server_label = server.get("server_label")
    if not isinstance(server_label, str) or not server_label.strip():
        raise McpConfigError(f"MCP server at index {index} must define server_label")

    has_server_url = bool(server.get("server_url"))
    has_connector_id = bool(server.get("connector_id"))
    if has_server_url == has_connector_id:
        raise McpConfigError(
            f"MCP server {server_label} must define exactly one of server_url or connector_id"
        )

    tool: dict[str, Any] = {"type": "mcp"}
    for key in MCP_ALLOWED_FIELDS:
        if key in server and server[key] is not None:
            tool[key] = server[key]

    authorization_env = server.get("authorization_env")
    if authorization_env:
        if "authorization" in tool:
            raise McpConfigError(f"MCP server {server_label} cannot use both authorization and authorization_env")
        token = environ.get(str(authorization_env))
        if not token:
            raise McpConfigError(f"MCP server {server_label} authorization_env {authorization_env} is not set")
        tool["authorization"] = token

    headers = tool.get("headers")
    if headers is not None and not isinstance(headers, dict):
        raise McpConfigError(f"MCP server {server_label} headers must be an object")
    if isinstance(headers, dict) and any(key.lower() == "authorization" for key in headers):
        if "authorization" in tool:
            raise McpConfigError(
                f"MCP server {server_label} cannot use both authorization and headers.Authorization"
            )

    allowed_tools = tool.get("allowed_tools")
    if allowed_tools is not None and not _is_string_list(allowed_tools):
        raise McpConfigError(f"MCP server {server_label} allowed_tools must be a list of strings")

    return tool


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _label_from_url(server_url: str, index: int) -> str:
    parsed = urlsplit(server_url)
    base = parsed.netloc or f"server_{index + 1}"
    if parsed.path and parsed.path != "/mcp":
        base = f"{base}_{parsed.path.strip('/')}"
    label = re.sub(r"[^a-zA-Z0-9_-]+", "_", base).strip("_").lower()
    return f"mcp_{label or index + 1}"
