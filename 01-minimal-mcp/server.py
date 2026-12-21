# -*- coding: utf-8 -*-
"""把四个和风天气只读方法暴露为最小 MCP stdio 服务。

这个文件只负责工具端：注册工具、校验参数、调用 weather_tools、返回结果。
模型调用循环和对话历史都在 agent.py。
"""
import logging
from typing import Any, Literal

import config
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from weather_tools import QWeatherClient, WeatherError

client = QWeatherClient(
    api_key=config.QWEATHER["api_key"],
    api_host=config.QWEATHER["api_host"],
    timeout=float(config.QWEATHER.get("timeout", 10)),
    trust_env=bool(config.QWEATHER.get("trust_env", False)),
)
mcp = MCPServer(
    name="qweather-tools",
    instructions="查询城市实况、逐日预报、空气质量与预警、未来两小时降水。回答以工具结果为准。",
)


def invoke(operation):
    try:
        return operation()
    except WeatherError as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        logging.getLogger("minimal_qweather").exception("unexpected weather failure")
        raise ToolError("天气工具暂时不可用，请稍后重试") from exc


# SDK 从函数名、类型注解和 docstring 自动生成 MCP 工具定义。
@mcp.tool()
def weather_now(city: str) -> dict[str, Any]:
    """查询某城市此刻的实况天气：天气现象、温度、体感、风向风力、湿度。"""
    return invoke(lambda: client.weather_now(city))


@mcp.tool()
def weather_forecast(city: str, days: Literal[3, 7] = 3) -> dict[str, Any]:
    """查询某城市未来 3 天或 7 天的逐日天气预报，days 只能是整数 3 或 7。"""
    return invoke(lambda: client.weather_forecast(city, days))


@mcp.tool()
def air_and_alert(city: str) -> dict[str, Any]:
    """查询某城市实时空气质量 AQI、首要污染物，以及当前生效的天气预警。"""
    return invoke(lambda: client.air_and_alert(city))


@mcp.tool()
def rain_next_2h(city: str) -> dict[str, Any]:
    """查询某城市未来两小时是否有降水，并返回降水概率最高时段的开始时间。"""
    return invoke(lambda: client.rain_next_2h(city))


if __name__ == "__main__":
    mcp.run("stdio")
