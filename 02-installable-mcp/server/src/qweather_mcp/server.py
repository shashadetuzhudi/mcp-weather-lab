"""The only MCP-facing module: expose four existing weather methods as tools."""
from __future__ import annotations

import logging
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import __version__
from .config import Settings
from .weather import QWeatherClient, WeatherError

logger = logging.getLogger("qweather_mcp.server")


def build_server(settings: Settings) -> MCPServer:
    """Create an MCP server with its own QWeather client."""
    client = QWeatherClient(
        api_key=settings.api_key,
        api_host=settings.api_host,
        timeout=settings.timeout,
        trust_env=settings.trust_env,
    )
    mcp = MCPServer(
        name="qweather-mcp",
        title="和风天气只读查询",
        version=__version__,
        instructions="查询城市实况、3/7 天预报、空气质量与预警、未来两小时降水。回答以工具结果为准。",
    )
    read_only = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )

    def invoke(operation):
        try:
            return operation()
        except WeatherError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            logger.exception("Unexpected QWeather tool failure")
            raise ToolError("天气工具暂时不可用，请稍后重试") from exc

    @mcp.tool(annotations=read_only)
    def weather_now(city: str) -> dict[str, Any]:
        """查询某城市此刻的实况天气：天气现象、温度、体感、风向风力、湿度、观测时间。"""
        return invoke(lambda: client.weather_now(city))

    @mcp.tool(annotations=read_only)
    def weather_forecast(city: str, days: Literal[3, 7] = 3) -> dict[str, Any]:
        """查询某城市未来 3 天或 7 天的逐日天气预报，days 只能是整数 3 或 7。"""
        return invoke(lambda: client.weather_forecast(city, days))

    @mcp.tool(annotations=read_only)
    def air_and_alert(city: str) -> dict[str, Any]:
        """查询某城市实时空气质量 AQI、首要污染物，以及当前生效的天气预警。"""
        return invoke(lambda: client.air_and_alert(city))

    @mcp.tool(annotations=read_only)
    def rain_next_2h(city: str) -> dict[str, Any]:
        """查询某城市未来两小时是否有降水，并返回降水概率最高时段的开始时间。"""
        return invoke(lambda: client.rain_next_2h(city))

    return mcp
