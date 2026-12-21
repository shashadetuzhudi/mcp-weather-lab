# -*- coding: utf-8 -*-
r"""MCPAgent：客户端里专门负责 MCP 的模块。

它只做四件事：按配置启动多个 MCP 服务、列出并汇总工具、转换工具声明、路由工具调用。
模型对话、历史记忆和最终回答由同一目录下的 agent.py 负责。
"""
from __future__ import annotations

import re
from contextlib import AsyncExitStack
from typing import Any

from mcp import Client
from mcp.client.stdio import StdioServerParameters


class MCPAgent:
    def __init__(self, servers: dict[str, dict[str, Any]]):
        self.servers = servers
        self.tools: list[dict[str, Any]] = []
        self.failures: dict[str, str] = {}
        self.connected_servers: list[str] = []
        self._connections: dict[str, Client] = {}
        self._routes: dict[str, tuple[Client, str, float]] = {}
        self._stack: AsyncExitStack | None = None

    async def connect(self) -> list[dict[str, Any]]:
        """逐个启动已启用的 stdio 服务；单个服务失败时保留其余服务并记录原因。"""
        if self._stack is not None:
            return self.tools

        stack = AsyncExitStack()
        await stack.__aenter__()
        connections: dict[str, Client] = {}
        routes: dict[str, tuple[Client, str, float]] = {}
        model_tools: list[dict[str, Any]] = []
        failures: dict[str, str] = {}

        for alias, config in self.servers.items():
            timeout = float(config.get("timeout", 30))
            env = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
            env.update({str(key): str(value) for key, value in config.get("env", {}).items()})
            params = StdioServerParameters(
                command=config["command"],
                args=config.get("args", []),
                env=env,
            )
            client = Client(params, read_timeout_seconds=timeout)
            try:
                await stack.enter_async_context(client)
                listing = await client.list_tools()
            except Exception as exc:
                failures[alias] = str(exc).splitlines()[0][:300]
                continue

            connections[alias] = client
            prefix = re.sub(r"[^A-Za-z0-9_-]", "_", alias)
            for tool in listing.tools:
                # 工具名带服务器前缀：qweather__weather_now、baidu_map__map_geocode。
                exposed_name = f"{prefix}__{tool.name}"
                routes[exposed_name] = (client, tool.name, timeout)
                model_tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": exposed_name,
                            "description": tool.description or "",
                            "parameters": tool.input_schema or {"type": "object", "properties": {}},
                        },
                    }
                )

        if not connections:
            await stack.aclose()
            detail = "；".join(f"{name}: {message}" for name, message in failures.items())
            raise RuntimeError("所有 MCP 服务连接失败。" + detail)

        self._stack = stack
        self._connections = connections
        self._routes = routes
        self.connected_servers = list(connections)
        self.failures = failures
        self.tools = model_tools
        return self.tools

    @property
    def tool_names(self) -> list[str]:
        return [tool["function"]["name"] for tool in self.tools]

    async def call_tool(self, name: str, arguments: dict[str, Any]):
        """按前缀查到对应服务器，再用该服务原本的工具名发 MCP tools/call。"""
        if self._stack is None:
            raise RuntimeError("MCP 服务尚未连接")
        route = self._routes.get(name)
        if route is None:
            raise RuntimeError(f"未知 MCP 工具：{name}")
        client, original_name, timeout = route
        return await client.call_tool(original_name, arguments, read_timeout_seconds=timeout)

    async def close(self) -> None:
        """关闭全部 MCP 连接以及对应子进程。"""
        if self._stack is not None:
            await self._stack.aclose()
        self._stack = None
        self._connections = {}
        self._routes = {}
        self.connected_servers = []
        self.tools = []

    async def __aenter__(self) -> "MCPAgent":
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()
