# MCP Server 调用链解析

> 对应本地源码：[cli.py](src/qweather_mcp/cli.py)、[server.py](src/qweather_mcp/server.py)、[weather.py](src/qweather_mcp/weather.py)、[config.py](src/qweather_mcp/config.py)。
> 运行环境：Python 3.15、MCP Python SDK 2.4.0、requests 2.32.5、`qweather-mcp==0.2.0`。

客户端侧的 [MCPAgent 调用链解析](../client/MCPAgent调用链解析.md) 讲模型如何发现并调用工具；这篇从服务端看：**程序怎样启动、四个工具怎样注册、`tools/list` 返回什么、`tools/call` 怎样一路走到和风天气，再把结果或错误包装回 MCP。**

## 1. 服务端在整体中的位置

```text
MCPAgent（Host 客户端）
  │
  │ stdio：stdin / stdout 上的 JSON-RPC
  ▼
qweather-mcp.exe（独立子进程）
  │
  ├─ 读 server/config.toml：/geo 与 /v7 等调用需要的 api_key、api_host
  ├─ 注册工具：weather_now、weather_forecast、air_and_alert、rain_next_2h
  └─ 收到 tools/call 后：
        SDK 参数校验 → Python 工具函数 → QWeatherClient → requests → 和风 API
        结果沿原路返回 → SDK 包装成 CallToolResult → 客户端
```

服务端是**被动**的：它启动后等待客户端发请求，不主动调用模型，也不主动连接客户端。stdio 子进程由客户端创建，stdin/stdout 在进程创建时已经接好。

整个服务端只有一条依赖链：

```text
cli.main()
  → config.Settings.load()
  → server.build_server(settings)
      → weather.QWeatherClient
      → MCPServer，并注册四个函数
  → MCPServer.run("stdio")
      → 等待 JSON-RPC
          → tools/list
          → tools/call → 工具函数 → QWeatherClient → requests
```

没有模型、对话历史、MCPAgent 路由、运行额度或 HTTP 网关。此次客户端集成百度地图也没有改动这里的任何文件。

## 2. 进程入口：`qweather-mcp.exe` 怎样启动

`pip install .` 根据 `pyproject.toml` 生成：

```toml
[project.scripts]
qweather-mcp = "qweather_mcp.cli:main"
```

客户端启动 `qweather-mcp.exe` 后，实际进入 [cli.py](src/qweather_mcp/cli.py) 的 `main()`：

```python
def main() -> None:
    parser = argparse.ArgumentParser(...)
    parser.add_argument("--version", ...)
    parser.parse_args()
    try:
        settings = Settings.load()
    except ConfigError as exc:
        print(f"qweather-mcp 配置错误：{exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    build_server(settings).run("stdio")
```

执行顺序：

1. 解析命令行；`--version` 在此直接输出版本并退出，不加载凭据。
2. `Settings.load()` 自动读取 `server/config.toml`，构造只读的 `Settings` 数据对象。
3. 日志配置为 stderr。**stdout 留给 MCP JSON-RPC，任何日志都不能写入 stdout。**
4. `build_server(settings)` 创建业务客户端和 MCP 服务对象。
5. `.run("stdio")` 阻塞运行，直到客户端关闭 stdin 或进程被结束。

### 2.1 配置自动加载

`config.find_config_file()` 的候选顺序：

```text
1. QWEATHER_CONFIG 环境变量（若设置）
2. 源码布局：src/qweather_mcp/config.py → 上两级 server/config.toml
3. 安装入口：server/.venv/Scripts/qweather-mcp.exe → 上三级 server/config.toml
4. 当前工作目录/config.toml
```

`Settings.load()` 用标准库 `tomllib` 读取 `[qweather]`：

```toml
[qweather]
api_key = "<和风天气 API Key>"
api_host = "https://<专属 API Host>"
timeout = 10
trust_env = false
```

校验内容：

- `api_key`、`api_host` 必须是非空字符串；
- `api_host` 必须以 `https://` 开头；
- `timeout` 是大于 0 的数字；
- `trust_env` 必须是布尔值。

显式设置的 `QWEATHER_*` 环境变量会覆盖文件对应项。异常时 `ConfigError` 回到 `cli.main()`，输出到 stderr，退出码 2。`QWeatherClient` 源码里没有硬编码 Key，密钥也不会进入工具参数或返回。

## 3. `build_server()`：准备业务对象和 MCP 服务

代码在 [server.py](src/qweather_mcp/server.py) L18–L68。

### 3.1 创建一份和风客户端

```python
client = QWeatherClient(
    api_key=settings.api_key,
    api_host=settings.api_host,
    timeout=settings.timeout,
    trust_env=settings.trust_env,
)
```

构造时只做本地准备：

```python
self._session = requests.Session()
self._session.trust_env = trust_env
self._session.headers.update({
    "X-QW-Api-Key": api_key,
    "Accept": "application/json",
})
self._geo_cache = {}
self._lock = threading.Lock()
```

它保存 Session、请求头、城市定位缓存和锁。此时不请求和风 API。四个工具函数通过闭包共享这一个 `client`，因此同一服务进程内城市定位缓存可以复用。

### 3.2 创建 MCPServer 与只读提示

```python
mcp = MCPServer(
    name="qweather-mcp",
    title="和风天气只读查询",
    version=__version__,
    instructions="查询城市实况、3/7 天预报、空气质量与预警、未来两小时降水。回答以工具结果为准。",
)
```

这些信息用于 MCP 初始化/发现响应的 `serverInfo` 与 `instructions`。SDK 2.x 的类是 `mcp.server.mcpserver.MCPServer`。

`ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)` 是对 Host 的提示，不是服务端强制执行机制。服务端真正只读的原因是只暴露了这些 GET 查询，没有提供写、删或命令执行工具。

### 3.3 `@mcp.tool` 何时注册

四个函数定义在 `build_server()` 每次执行时发生：

```python
@mcp.tool(annotations=read_only)
def weather_now(city: str) -> dict[str, Any]:
    """查询某城市此刻的实况天气：天气现象、温度、体感、风向风力、湿度、观测时间。"""
    return invoke(lambda: client.weather_now(city))
```

其余三个是 `weather_forecast(city: str, days: Literal[3, 7] = 3)`、`air_and_alert(city: str)`、`rain_next_2h(city: str)`。

装饰器在**服务启动、定义函数的时刻**执行。SDK 内部调用链：

```text
@mcp.tool(...)
  → MCPServer.tool(...) 返回装饰器
  → decorator(weather_now)
      → MCPServer.add_tool(fn, annotations=...)
      → ToolManager.add_tool(...)
      → Tool.from_function(fn, ...)
      → 存入 ToolManager._tools[工具名]
```

`Tool.from_function` 利用 Pydantic 从函数签名和类型构建参数模型及 JSON Schema、根据返回类型构建输出模型，并把 Python 函数保存为可调用对象。此阶段只“登记”，不调用函数，不请求天气 API。

注册结果：

| 工具 | 参数模型 | 输出模型 |
|---|---|---|
| `weather_now` | `city: str` 必填 | `dict[str, Any]` |
| `weather_forecast` | `city: str` 必填；`days: Literal[3,7]=3` | `dict[str, Any]` |
| `air_and_alert` | `city: str` 必填 | `dict[str, Any]` |
| `rain_next_2h` | `city: str` 必填 | `dict[str, Any]` |

`dict[str, Any]` 生成的输出 Schema 是宽松的 object（`additionalProperties: true`），所以输入校验明确，输出结构主要由函数返回的实际字典决定。

### 3.4 `invoke()`：业务函数与 MCP 错误之间的薄层

```python
def invoke(operation):
    try:
        return operation()
    except WeatherError as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        logger.exception("Unexpected QWeather tool failure")
        raise ToolError("天气工具暂时不可用，请稍后重试") from exc
```

- `WeatherError` 包括 `CityNotFound` 与 `UpstreamError`，其消息是面向调用者的业务说明。
- 其他未知异常先写服务端 stderr 日志和堆栈，再给客户端通用说明，避免泄漏内部细节。
- `ToolError` 是 SDK 预期错误类型，后续会被映射为 `isError: true` 的工具结果。

## 4. `run("stdio")`：进入协议循环

```python
build_server(settings).run("stdio")
```

SDK 内部（2.4.0）：

```text
MCPServer.run("stdio")
  → anyio.run(self.run_stdio_async)
      → async with stdio_server() as (read_stream, write_stream)
      → self._lowlevel_server.run(
            read_stream, write_stream,
            create_initialization_options()
        )
```

`stdio_server()` 把进程 stdin/stdout 封装成收发流。低层 `Server` 持续读取 JSON-RPC 消息，按方法名分派到初始化、`tools/list`、`tools/call` 等处理函数。

到这一步，进程正在等待。打印 `--version`、导入模块都没有开启业务调用；真正执行服务是 `.run("stdio")`。

## 5. 客户端握手与 `tools/list`

### 5.1 初始化

客户端 SDK 自动协商协议。对于支持新版协商的服务器，可能先 `server/discover`；旧服务器走 `initialize` / `notifications/initialized`。服务端 SDK 处理版本兼容，并把服务器名称、版本、能力、instructions 返回客户端。

这一步不进入 `qweather_mcp/server.py` 的业务函数。

### 5.2 `tools/list` 的数据来源

当客户端发：

```json
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
```

SDK 约按以下链路返回：

```text
低层 Server 的 list tools 处理函数
  → MCPServer._handle_list_tools()
  → MCPServer.list_tools()
  → ToolManager.list_tools()
  → 对每个已注册 Tool 转换：
       name
       title
       description
       inputSchema  ← ToolManager 的参数模型
       outputSchema ← 返回类型模型
       annotations  ← readOnlyHint 等
```

返回客户端的工具定义**完全来自启动时的注册信息**。`tools/list` 不调用 `weather_now` 等函数，也不请求和风天气。

本服务端实测返回四个工具；转换后的 `weather_forecast.inputSchema` 元素：

```json
{
  "type": "object",
  "properties": {
    "city": {"type": "string"},
    "days": {"type": "integer", "default": 3, "enum": [3, 7]}
  },
  "required": ["city"]
}
```

客户端 `MCPAgent` 再把 `weather_now` 等改名为 `qweather__weather_now`。**这个前缀是客户端加的；服务端始终只认原始名。**

## 6. `tools/call`：从协议请求到和风 HTTP

假设客户端 MCPAgent 经查路由后，向本服务发送：

```json
{
  "jsonrpc": "2.0",
  "id": 9,
  "method": "tools/call",
  "params": {
    "name": "weather_forecast",
    "arguments": {"city": "北京", "days": 3}
  }
}
```

### 6.1 SDK 找到工具并校验参数

调用链：

```text
低层 Server tools/call 处理函数
  → MCPServer.call_tool(name, arguments)
  → ToolManager.call_tool(name, arguments, context, convert_result=True)
       → self.get_tool("weather_forecast")
       → Tool.run(arguments, context, convert_result=True)
```

`Tool.run()` 先做参数校验：

```text
fn_metadata.validate_arguments(arguments)
  → pre_parse_json(...)
  → Pydantic arg_model.model_validate(...)
  → 得到类型正确的参数并应用默认值
```

结果：`city="北京"` 是字符串，`days=3` 是整数，`days` 缺省时为 3。

若参数无效，例如 `{"city":"北京","days":5}`：

```text
days=5 不符合 Literal[3,7]
  → Pydantic ValidationError
  → SDK 转成 ToolError("Error executing tool weather_forecast: ... Input should be 3 or 7 ...")
  → 工具函数未被调用
  → 客户端收到 isError:true 的工具结果
```

未知工具名同样在 `ToolManager.get_tool()` 阶段报错，不会进入业务代码。

### 6.2 SDK 调用已注册的 Python 函数

校验通过后，工具包装器执行：

```text
fn_metadata.call_fn(fn=weather_forecast, kwargs={"city":"北京","days":3})
```

`weather_forecast` 是同步 `def`，不是 `async def`，因此 SDK 用 `anyio.to_thread.run_sync(...)` 把它放入工作线程执行，避免阻塞事件循环。`requests` 的阻塞 IO 就发生在这个工作线程里。

### 6.3 进入 `qweather_mcp.server`

工作线程进入：

```python
def weather_forecast(city: str, days: Literal[3, 7] = 3) -> dict[str, Any]:
    """..."""
    return invoke(lambda: client.weather_forecast(city, days))
```

`invoke()` 调用 lambda，再进入 `QWeatherClient.weather_forecast()`。其他三个工具的入口完全同构，只是调用不同方法。

## 7. `QWeatherClient`：调用链真正离开 MCP 的部分

[weather.py](src/qweather_mcp/weather.py) 只依赖 `requests` 和标准库，它不知道 MCP 存在。这样四个天气能力可以被其他 Host/入口复用。

### 7.1 `weather_forecast()` 的流程

```python
def weather_forecast(self, city: str, days: int = 3) -> dict[str, Any]:
    if days not in (3, 7):
        raise WeatherError("days 仅支持整数 3 或 7")
    location_id, _, _, name = self.locate(city)
    daily = self._get(f"/v7/weather/{days}d", location=location_id).get("daily")
    if not isinstance(daily, list):
        raise UpstreamError("逐日预报数据暂不可用")
    return {"城市": name, "预报": [...]}
```

MCP Schema 已拦截大多数非法 `days`；这里的判断是独立业务层的再次防御，方便其他 Python 调用者复用。

### 7.2 城市定位 `locate()` 与进程内缓存

```text
city.strip()
  → 检查非空与长度 <=64
  → 加线程锁查询 _geo_cache
       ├─ 命中：立即返回 (id, lat, lon, name)
       └─ 未命中：GET /geo/v2/city/lookup?location=<city>
                    → 从返回 location[0] 取 id/lat/lon/name
                    → 缺失：CityNotFound("找不到城市：...")
                    → 写回缓存
```

缓存只在当前服务进程中存在；子进程退出后清除。它保存的是城市定位结果，不缓存天气实况或预报。

### 7.3 `_get()`：统一 HTTP、超时与业务错误

```python
response = self._session.get(
    self._api_host + path,
    params=params,
    timeout=self._timeout,
)
```

请求头已经由 Session 统一带入：`X-QW-Api-Key`、`Accept: application/json`。

`_get()` 的错误映射：

| 情况 | 抛出 |
|---|---|
| `requests.Timeout` | `UpstreamError("和风天气请求超时")` |
| 其他 `requests.RequestException` | `UpstreamError("连接和风天气服务失败")` |
| HTTP 状态码 ≥400 | `UpstreamError("和风天气返回 HTTP N")` |
| 响应正文不是 JSON | `UpstreamError("和风天气返回了非 JSON 响应")` |
| JSON 有 `code` 且不是 None/"200" | `UpstreamError("和风天气返回业务错误码：...")` |
| 正常 | 返回解析后的字典 |

新版空气质量/预警接口没有顶层 `code`，所以 `None` 视为允许；HTTP 层已检查状态码。

### 7.4 四个工具对应的上游路径

| MCP 工具 | 调用定位 | 后续和风请求 | 结果整形 |
|---|---|---|---|
| `weather_now` | `locate(city)` | `GET /v7/weather/now?location=LocationID` | 取 `now`，输出城市、天气、温度、体感、风、湿度、观测时间 |
| `weather_forecast` | `locate(city)` | `GET /v7/weather/{days}d?location=LocationID`，days 为 3 或 7 | `daily` 列表整形为 `预报` |
| `air_and_alert` | `locate(city)` 取经纬度 | `GET /airquality/v1/current/{lat}/{lon}`，再 `GET /weatheralert/v1/current/{lat}/{lon}` | 第一个 AQI index + alerts 列表；无预警时给中文提示 |
| `rain_next_2h` | `locate(city)` 取经纬度 | `GET /v7/minutely/5m?location=lon,lat` | summary 作为结论；从 `minutely` 取 `precip` 最大项的 `fxTime` |

这里能看到和风接口参数并不统一：实况/预报用 LocationID，空气质量/预警用经纬度路径，分钟级降水用 `lon,lat` 顺序。`locate()` 统一返回 `(id, lat, lon, name)`，各业务方法选自己需要的字段，MCP 层无需知道这些差异。

## 8. 结果怎样变回 MCP `CallToolResult`

### 8.1 成功结果

以实况为例，`QWeatherClient.weather_now()` 返回普通字典：

```python
{
    "城市": "北京",
    "天气": "晴",
    "温度": "2℃",
    "体感": "-1℃",
    "风": "西南风2级",
    "湿度": "38%",
    "观测时间": "2026-12-21T16:48+08:00",
}
```

返回路径：

```text
QWeatherClient.weather_now()
  → lambda / invoke() 原样返回
  → 工具函数返回 dict
  → Tool.run(..., convert_result=True)
  → FuncMetadata.convert_result(dict)
       ├─ _convert_to_content(dict) → 一个 TextContent，text 是 JSON 字符串
       └─ 按 dict[str, Any] 输出模型生成 structuredContent
  → CallToolResult(content=[...], structured_content={...}, is_error=False)
  → 低层 Server 写成 JSON-RPC response
```

因此客户端同时拿到两部分：给人/模型可读的文本内容，以及供程序消费的结构化字典。`agent.py` 的 `result_value()` 优先使用 `structured_content`，追加为 `role=tool` 内容。

### 8.2 预期业务错误

例一：城市名无法定位。

```text
QWeatherClient.locate("火星")
  → CityNotFound("找不到城市：火星")
  → invoke() 捕获 WeatherError
  → 抛 ToolError("找不到城市：火星")
  → SDK 的 Tool.run() 给消息加 "Error executing tool weather_now: " 前缀
  → 低层 handler 捕获预期 ToolError
  → CallToolResult(content=[TextContent(...)], is_error=True)
```

客户端收到的是正常的 MCP 工具结果，不是服务进程崩溃。`result_value()` 看到 `is_error=True`，转成：

```json
{"error": "Error executing tool weather_now: 找不到城市：火星"}
```

然后回灌模型。

例二：参数 `days=5`。SDK 在进入 `weather_forecast` 前校验失败，直接构造 `is_error=True` 的工具结果，和风 API 的调用次数为零。

### 8.3 未预期异常

例如上游返回结构意外导致 `KeyError`：

```text
KeyError
  → 冒泡到 invoke() 的 except Exception
  → logger.exception 把堆栈写服务端 stderr
  → 抛 ToolError("天气工具暂时不可用，请稍后重试")
  → SDK 包装成 is_error:true 的工具结果
  → 客户端和模型只看到通用说明，连接仍可继续使用
```

只有 JSON-RPC 协议层错误（如畸形消息、未知协议方法等）才走协议 error；业务和参数失败走工具结果 `isError`，让模型能读懂并纠正。

## 9. 完整调用树：`weather_now("北京")`

```text
[客户端 MCPAgent]
  Client.call_tool("weather_now", {"city":"北京"})
    → JSON-RPC tools/call（走 qweather 子进程的 stdin/stdout）
        │
[qweather-mcp.exe]
  MCP SDK 低层 Server
    → MCPServer.call_tool("weather_now", {"city":"北京"})
      → ToolManager.call_tool(...)
        → Tool.run(...)
          → Pydantic 参数模型校验 city 是字符串、必填
          → anyio.to_thread.run_sync(weather_now, city="北京")
              → server.weather_now("北京")
                → invoke(lambda: client.weather_now("北京"))
                  → QWeatherClient.weather_now("北京")
                    → locate("北京")
                      → 缓存未命中时 GET /geo/v2/city/lookup
                      → 得到 LocationID/经纬度/规范名，写入缓存
                    → _get("/v7/weather/now", location=LocationID)
                      → requests.Session.get(...)
                        → X-QW-Api-Key + 专属 API Host + 超时
                        → 和风天气 HTTP API
                      → 检查超时/网络/HTTP/JSON/code
                      → 返回响应字典
                    → 取 now，整形为中文键字典
                  ← dict
                ← dict
              ← dict
          ← FuncMetadata.convert_result(dict)
        ← CallToolResult(content=TextContent(JSON串), structured_content=字典, is_error=False)
    ← JSON-RPC response 写入 stdout
        │
[客户端 MCPAgent → agent.py]
  result.is_error 为 False
    → result_value() 取 structured_content
    → JSON 序列化追加 messages role=tool
    → 再请求模型 → 最终中文回答
```

## 10. 为什么第二步调用更快：缓存的作用范围

同一服务进程中：

```text
第一个天气工具调用（城市首次出现）
  → 1 次 GeoAPI 请求 + 1~2 次业务 API 请求

第二个天气工具调用（同一城市）
  → _geo_cache 命中，跳过 GeoAPI 请求
  → 只做业务 API 请求（天气、预报、空气质量/预警或降水）
```

缓存 Key 是 `city.strip()` 后的输入名，不是上游返回的规范城市名。缓存值是 LocationID、经纬度、规范名。不同 Host 客户端进程各自启动独立 `qweather-mcp.exe`，缓存不共享；进程退出即释放。

## 11. 生命周期与退出

```text
客户端 MCPAgent.connect()
  → 启动 qweather-mcp.exe
  → 子进程 cli.main()
       → Settings.load()
       → build_server() 注册四工具
       → run("stdio") 进入等待循环
  → 客户端握手、tools/list
  → 多次 tools/call

客户端退出 async with
  → MCPAgent.close()
  → SDK 关闭 stdio 管道/终止子进程
  → 服务端 read_stream 遇到 EOF
  → 低层 Server.run 返回
  → qweather-mcp.exe 进程结束
  → Session、QWeatherClient、Geo 缓存随进程释放
```

本地源码没有额外守护线程或持久化后台服务；一次连接对应一个服务进程。它的 `requests.Session` 在多次工具调用间复用，用于连接池/头部复用。

## 12. 关键源码索引

| 位置 | 作用 |
|---|---|
| `cli.py` L13–L24 | 控制台入口：解析参数、自动读配置、日志 stderr、构建并运行服务 |
| `config.py` L15–L32 | 定位 `server/config.toml` |
| `config.py` L52–L93 | 读取 TOML、环境覆盖、类型和业务校验 |
| `server.py` L18–L46 | 创建 QWeatherClient、MCPServer、annotations、invoke 错误边界 |
| `server.py` L48–L66 | 装饰器注册四个工具及各自 docstring/签名 |
| `weather.py` L22–L48 | Session、请求头、超时与 HTTP/业务错误映射 |
| `weather.py` L50–L69 | 城市定位与进程内缓存 |
| `weather.py` L71–L142 | 四个天气方法与结果整形 |
| SDK `MCPServer.run("stdio")` | 进入 stdio 收发循环 |
| SDK `ToolManager.call_tool` → `Tool.run` | 工具查找、Pydantic 参数校验、线程执行、结果转换、异常映射 |

## 13. 一图总结

```text
启动一次：
config.toml → Settings → QWeatherClient
                       ↘
                        MCPServer + @tool 注册 4 个闭包函数
                       → run("stdio") → 等待

每次 tools/list：
SDK → ToolManager.list_tools() → 函数签名/类型/docstring 生成的 Schema
    → 原样返回，无上游天气请求

每次 tools/call：
JSON-RPC → SDK 校验参数 → 工作线程执行工具函数 → invoke
         → QWeatherClient.weather_* → locate(缓存) → requests → 和风
         → 字典 → SDK 生成 content + structuredContent
         → JSON-RPC 返回 Host → 模型回答
```

一句话：**MCP 层只做“声明、校验、分派、包装”；和风业务在独立的 `QWeatherClient`；两者通过 `invoke()` 和 `ToolError` 连接。**
