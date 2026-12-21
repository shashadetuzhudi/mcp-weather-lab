# MCPAgent 调用链解析

> 对应代码：[mcp_agent.py](mcp_agent.py)（115 行）与 [agent.py](agent.py)。
> 运行环境：MCP Python SDK 2.4.0；已连接 `qweather` 和 `baidu_map` 两个 stdio MCP 服务。

MCPAgent 是客户端里的 **MCP 协议适配与多连接路由器**。它不调用大模型，不读聊天历史，不直接请求和风天气或百度地图的 HTTP API。它只负责回答两个问题：

1. **启动阶段**：配置里有哪些 MCP 服务？每个服务公开了哪些工具？怎样把工具清单交给模型？
2. **调用阶段**：模型说出的工具名属于哪个服务？对应服务原本的工具名是什么？把参数和名字发过去，原样拿回结果。

## 1. 它在整个客户端中的位置

```text
agent.py
  ├─ 读取 client/config.toml 的 [llm] 和 [mcp.*]
  ├─ 调用模型、维护 messages
  └─ 持有 MCPAgent
           │
           ▼
      MCPAgent（mcp_agent.py）
        ├─ self.servers              配置：要启动哪些服务
        ├─ self._connections         alias → mcp.Client
        ├─ self._routes              对外工具名 → (Client, 原始工具名, 超时)
        ├─ self.tools                给模型看的 function tools
        ├─ self._stack               AsyncExitStack，管理全部连接的生命周期
        ├─ self.connected_servers    已连上的服务别名
        └─ self.failures             启动失败的服务与原因
                  │
          ┌───────┴────────┐
          ▼                ▼
  qweather Client      baidu_map Client
  （stdio JSON-RPC）     （stdio JSON-RPC）
          │                │
          ▼                ▼
  qweather-mcp.exe     node.exe + 百度地图官方 dist/index.js
  Python MCP Server    TypeScript MCP Server
```

客户端只依赖官方 `mcp` SDK。`agent.py` 与 `mcp_agent.py` 之间通过普通 Python 方法、属性交互；它们与两个服务之间才是 MCP 协议。

## 2. 构造 MCPAgent 时只保存配置

入口在 `agent.py` 的 `main()`：

```python
config = load_config()
llm = llm_settings(config)
servers = mcp_settings(config)

async with MCPAgent(servers) as mcp:
    ...
```

`mcp_settings()` 把 `config.toml` 的嵌套表整理成普通字典，例如：

```python
servers = {
    "qweather": {
        "command": ".../server/.venv/Scripts/qweather-mcp.exe",
        "args": [],
        "env": {},
        "timeout": 30.0,
    },
    "baidu_map": {
        "command": "D:/Program Files/nodejs/node.exe",
        "args": [".../client/baidu-map/node_modules/@baidumap/mcp-server-baidu-map/dist/index.js"],
        "env": {"BAIDU_MAP_API_KEY": "..."},
        "timeout": 30.0,
    },
}
```

`MCPAgent.__init__()`（L18–L25）只初始化空状态，不启动进程、不发网络请求：

| 属性 | 初始值 | 后续用途 |
|---|---|---|
| `self.servers` | 配置字典 | `connect()` 遍历 |
| `self.tools` | `[]` | 转换后的模型工具声明 |
| `self.failures` | `{}` | 单服务连接失败原因 |
| `self.connected_servers` | `[]` | 已连接服务别名 |
| `self._connections` | `{}` | 保存每个别名的 `mcp.Client` 对象 |
| `self._routes` | `{}` | 调用时查表路由 |
| `self._stack` | `None` | 尚未连接；也作为已连接标记 |

## 3. `async with` 触发的启动调用链

执行 `async with MCPAgent(servers) as mcp:` 时，Python 的调用顺序是：

```text
main()
  └─ MCPAgent.__aenter__()                         L110
       └─ await self.connect()                     L27
            ├─ 若 self._stack 非 None：直接返回 self.tools
            ├─ stack = AsyncExitStack()
            ├─ await stack.__aenter__()
            ├─ for alias, config in self.servers.items()
            │    ├─ 构造子进程环境 env
            │    ├─ 构造 StdioServerParameters
            │    ├─ client = mcp.Client(params, read_timeout_seconds=timeout)
            │    ├─ await stack.enter_async_context(client)
            │    │     └─ 进入官方 Client 的生命周期：启动/握手/建立会话
            │    ├─ listing = await client.list_tools()
            │    │     └─ MCP 请求 tools/list → 返回工具声明
            │    ├─ 把工具名加前缀并写入 routes/model_tools
            │    └─ 异常：写入 failures，继续下一个服务
            ├─ 若一个连接都没有：关闭 stack，抛 RuntimeError
            └─ 保存所有状态，返回 model_tools
       └─ return self
  └─ 绑定为局部变量 mcp
```

### 3.1 准备每个服务的子进程参数

代码 L40–L47：

```python
timeout = float(config.get("timeout", 30))
env = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
env.update({str(key): str(value) for key, value in config.get("env", {}).items()})
params = StdioServerParameters(
    command=config["command"],
    args=config.get("args", []),
    env=env,
)
```

- `command` / `args` 决定启动哪个程序。
- `env` 是基础 UTF-8 设置加上**这个服务自己的**环境表。
- 和风服务的 `env` 为空；它读取自己的 `server/config.toml`。
- 百度地图服务的 `env` 带 `BAIDU_MAP_API_KEY`；没有传给和风进程。
- `StdioServerParameters` 是 SDK 的 Pydantic 参数模型，本身不启动进程。

### 3.2 进入官方 `Client` 的生命周期

代码 L48–L51：

```python
client = Client(params, read_timeout_seconds=timeout)
await stack.enter_async_context(client)
listing = await client.list_tools()
```

`mcp.Client` 是 MCP SDK 2.4 的高层客户端。进入它的异步上下文时，SDK 在内部完成：

1. 根据 `StdioServerParameters` 选择 stdio transport；
2. 启动子进程：和风为 Python 可执行包装器，百度地图为 `node.exe`；
3. 建立 stdin、stdout、stderr 管道和后台收发任务；
4. 创建 `ClientSession`；
5. 协商协议版本。SDK 2.4 默认先探测新版 `server/discover`，旧服务器不识别时回退到 `initialize → notifications/initialized` 握手。MCPAgent 不关心这些版本差异，由 SDK 封装；
6. 成功后 `Client` 对象可用，失败时抛出异常并清理它自己的子进程。

`stack.enter_async_context(client)` 除了进入上下文，还把 `client.__aexit__` 注册到 `AsyncExitStack`。因此一个 `AsyncExitStack` 能统一管理两条独立连接和两个子进程。

> 这一步只启动服务、完成协议握手，不调用具体业务工具。

### 3.3 `tools/list` 动态发现

`listing = await client.list_tools()` 通过 MCP 发出工具发现请求。SDK 返回 `ListToolsResult`，真正的工具列表在 `listing.tools`。

每个 `tool` 的关键字段：

```text
tool.name          工具原始名称，如 weather_now、map_geocode
tool.description   给模型看的用途说明
tool.input_schema  参数 JSON Schema，如 city 为必填字符串
tool.annotations   只读等提示（本客户端只透传参数与描述，未传给模型）
```

实测结果：

| 别名 | 官方服务返回的工具数 | 原始工具名示例 |
|---|---:|---|
| `qweather` | 4 | `weather_now`、`weather_forecast`、`air_and_alert`、`rain_next_2h` |
| `baidu_map` | 10 | `map_geocode`、`map_search_places`、`map_distance_matrix`、`map_directions`、`map_weather` 等 |

工具清单来自运行中的服务器，而不是客户端手写。百度地图页面文案和包实际 `tools/list` 的工具名有差异时，客户端采用实际返回值。

### 3.4 加命名空间：避免两个服务的工具重名

代码 L56–L61：

```python
connections[alias] = client
prefix = re.sub(r"[^A-Za-z0-9_-]", "_", alias)
for tool in listing.tools:
    exposed_name = f"{prefix}__{tool.name}"
    routes[exposed_name] = (client, tool.name, timeout)
```

别名只保留字母、数字、下划线和连字符，再拼上双下划线。这里结果是：

```text
qweather__weather_now
qweather__weather_forecast
qweather__air_and_alert
qweather__rain_next_2h
baidu_map__map_geocode
baidu_map__map_search_places
...
```

为什么需要前缀：

- 两个 MCP 服务可能有同名工具，例如都提供 `search`；前缀使模型可见名称唯一。
- 同一模型的 tools 要求函数名唯一，前缀也避免覆盖。
- 前缀还能让日志和模型知道工具来自哪个服务。

注意：`_routes` 是**精确的字典映射**。`call_tool()` 不分拆字符串来判断前缀，而是用模型返回的完整名称直接查表；只有登记过的名称才能调用。`_connections` 用于保存连接与报告已连接服务；真正调用时通过路由元组里的 `Client` 对象发送。

### 3.5 转换成模型 API 的 tools

代码 L62–L71 把 MCP 声明包装为 OpenAI Chat Completions 的函数工具：

```python
{
    "type": "function",
    "function": {
        "name": exposed_name,            # 加前缀后的名字
        "description": tool.description or "",
        "parameters": tool.input_schema or {"type": "object", "properties": {}},
    },
}
```

例如和风工具转换后：

```json
{
  "type": "function",
  "function": {
    "name": "qweather__weather_forecast",
    "description": "查询某城市未来 3 天或 7 天的逐日天气预报...",
    "parameters": {
      "type": "object",
      "properties": {
        "city": {"type": "string"},
        "days": {"type": "integer", "default": 3, "enum": [3, 7]}
      },
      "required": ["city"]
    }
  }
}
```

这一步只是格式转换：把 MCP 的 `name/description/inputSchema` 改名为模型接口期望的嵌套形状。客户端没有修改工具的语义，也没有执行工具。

### 3.6 保存状态，完成 `connect()`

全部服务遍历后：

```python
self._stack = stack
self._connections = connections
self._routes = routes
self.connected_servers = list(connections)
self.failures = failures
self.tools = model_tools
return self.tools
```

随后 `__aenter__` 返回 `self`，`async with ... as mcp` 中的 `mcp` 就是 MCPAgent 对象。`agent.py` 此时打印：

```text
[Agent] 已连接 MCP 服务：qweather、baidu_map
[Agent] 发现 14 个工具：...
```

它随后把 `mcp.tools` 传给模型 API 的 `tools` 字段。程序自己的 `messages` 仍只有 system 消息，不包含工具定义。

## 4. 一次工具调用经过哪些代码

假设模型已经回答了一个工具调用：

```json
{
  "name": "baidu_map__map_search_places",
  "arguments": {"query": "北京南站附近餐厅", "region": "北京"}
}
```

### 4.1 Agent 收到模型的 `tool_calls`

`agent.py` 的 `answer_turn()` 大致如下：

```python
message = await asyncio.to_thread(call_model, messages, mcp.tools, llm)
message.pop("reasoning_content", None)
messages.append(message)

for call in message.get("tool_calls") or []:
    name = call["function"]["name"]
    arguments = json.loads(call["function"]["arguments"] or "{}")
    result = await mcp.call_tool(name, arguments)
    value = result_value(result)
    messages.append({
        "role": "tool",
        "tool_call_id": call["id"],
        "content": json.dumps(value, ensure_ascii=False),
    })
```

模型只给出“带前缀的工具名 + JSON 参数字符串”。`agent.py` 解析 JSON，然后调用同目录 MCPAgent 的 `call_tool()`。

### 4.2 MCPAgent 查路由

`mcp_agent.py` L90–L98：

```python
async def call_tool(self, name: str, arguments: dict[str, Any]):
    if self._stack is None:
        raise RuntimeError("MCP 服务尚未连接")
    route = self._routes.get(name)
    if route is None:
        raise RuntimeError(f"未知 MCP 工具：{name}")
    client, original_name, timeout = route
    return await client.call_tool(original_name, arguments, read_timeout_seconds=timeout)
```

以 `baidu_map__map_search_places` 为例，字典里实际取到：

```python
client         = baidu_map 对应的 mcp.Client（不是和风 Client）
original_name  = "map_search_places"
timeout        = 30.0
```

因此对百度地图服务的请求参数名恢复为官方工具原名；对和风则会是：

```text
模型名称 qweather__weather_now → original_name weather_now → 和风 Client
```

这里没有任何 `if "百度" in name` 之类的业务分支，也没有网络请求代码；只是查一份启动时生成的映射。

### 4.3 官方 Client 发 MCP `tools/call`

`await client.call_tool(original_name, arguments, read_timeout_seconds=timeout)` 进入 SDK。SDK 大致完成：

```text
Client.call_tool()
  → 找到 Client 内部 ClientSession
  → 组 JSON-RPC 请求
  → 写入该子进程的 stdin / transport
  → 等 response（受 timeout 限制）
  → 验证并返回 CallToolResult
```

发往百度地图子进程的协议消息，语义上是：

```json
{
  "jsonrpc": "2.0",
  "id": 7,
  "method": "tools/call",
  "params": {
    "name": "map_search_places",
    "arguments": {"query": "北京南站附近餐厅", "region": "北京"}
  }
}
```

这条消息只写给百度地图 `Client` 的管道。和风子进程不会收到它。若问的是 `qweather__weather_now`，同样的机制把 `{"city":"北京"}` 写入和风子进程管道。

### 4.4 服务端执行，SDK 返回统一 `CallToolResult`

两个服务端由不同语言实现，但客户端看到的返回模型相同：

| 服务 | 实现 | `tools/call` 行为 |
|---|---|---|
| `qweather` | Python `qweather_mcp.server` | 调 `weather_now` 等，结果返回 `content` 与 `structured_content` |
| `baidu_map` | Node.js 官方 `@baidumap/mcp-server-baidu-map` | 调百度地图 API，把成功或错误回复包装为 MCP 结果 |

`CallToolResult` 的主要字段：

- `content`：内容块列表，通常有 `TextContent(type="text", text="...")`；
- `structured_content`：有结构化输出时是字典，例如和风工具返回的 JSON；
- `is_error`：工具执行是否被标记为错误。

它是**工具级结果**：例如 AK 错误通常仍然是协议成功了、工具内容报告失败。SDK 层异常或连接关闭才是 Python 调用抛异常。

## 5. `agent.py` 怎样把结果还给模型

`result_value(result)`（`agent.py`）做规范化：

```python
text = "\n".join(getattr(item, "text", str(item)) for item in result.content)
if result.is_error:
    return {"error": text}
if result.structured_content is not None:
    return result.structured_content
return text
```

### 成功返回：和风实况

`qweather__weather_now` 返回结构化字典，归一化后变成：

```json
{
  "城市": "北京",
  "天气": "晴",
  "温度": "2℃",
  "体感": "-1℃",
  "风": "西南风2级",
  "湿度": "38%",
  "观测时间": "2026-12-21T16:48+08:00"
}
```

Agent 把它序列化成 JSON 字符串，作为：

```json
{"role": "tool", "tool_call_id": "模型给的调用 ID", "content": "{...JSON...}"}
```

追加进 `messages`，然后再请求模型，模型据此组织自然语言回答。

### 工具错误返回：百度地图 AK 无效

实测官方百度地图服务对地点检索返回错误。归一化为：

```json
{"error": "Place search failed: APP不存在，AK有误请检查再重试"}
```

它同样以 `role=tool` 回灌模型，模型告知用户密钥配置有误。这里客户端没有把异常静默吞掉，也没有编造地图结果。

### 客户端路由异常

`answer_turn()` 用 `try/except` 包裹 `mcp.call_tool()`。例如模型返回未知工具名时，MCPAgent 抛 `RuntimeError("未知 MCP 工具：...")`，Agent 转成：

```json
{"error": "MCP 工具调用失败：未知 MCP 工具：..."}
```

这样一轮工具错误不会直接终止交互进程。

## 6. 关闭调用链

退出 `async with` 时，无论是正常结束、用户输入 `exit`，还是内部异常向外传播，都会调用 `MCPAgent.__aexit__()`：

```text
MCPAgent.__aexit__()
  → await self.close()                              L100
      → await self._stack.aclose()
           → 逆序执行已注册的 Client.__aexit__()
           → 关闭会话后台任务
           → 关闭子进程 stdio 管道并结束子进程
      → self._stack = None
      → self._connections = {}
      → self._routes = {}
      → self.connected_servers = []
      → self.tools = []
```

本实验注册顺序是 `qweather`、`baidu_map`，`AsyncExitStack` 逆序清理，所以先清理百度地图连接，再关闭和风连接。`async with` 结束后客户端进程没有遗留的 MCP 子进程。

## 7. 失败路径与边界

### 7.1 单个服务启动失败

`connect()` 的 `try` 只包住进入 Client 和 `list_tools()`。如果例如 `node.exe` 路径错误、npm 包未安装或某服务握手失败：

```python
failures[alias] = str(exc).splitlines()[0][:300]
continue
```

- 该别名不写入 `connections` 和 `routes`；
- 已经连接成功的其他服务继续保留在 `AsyncExitStack`；
- Agent 打印 `[MCP 连接失败] 别名：原因`，模型只得到成功服务的工具；
- 全部服务都失败时，关闭 stack 并抛 `RuntimeError("所有 MCP 服务连接失败...")`，Agent 以退出码 1 结束。

### 7.2 Python 异常和 MCP 工具错误

| 情况 | 表现 | 处理者 |
|---|---|---|
| `config.toml` 格式错误、缺命令等 | `ClientConfigError`，退出码 2 | `agent.py` 的 `main()` |
| 单服务启动/握手失败 | `MCPAgent.failures[alias]` | `MCPAgent.connect()` 捕获 |
| 全部服务失败 | `RuntimeError`，退出码 1 | `agent.py` 的 `main()` |
| 模型给出未知/未注册工具名 | `RuntimeError` | `answer_turn()` 捕获，变成工具错误回灌 |
| SDK 发送/接收异常 | Python 异常 | `answer_turn()` 捕获，变成工具错误回灌 |
| 服务器返回 `isError:true` | 正常 `CallToolResult`，不抛异常 | `result_value()` 转成 `{"error": ...}` |

### 7.3 当前有意保留的简单性

- `tools/list` 在启动时做一次；没有监听工具列表动态变化并重新注册。
- 没有断线自动重连、健康检查定时器或重试退避。
- 模型一次返回多个工具调用时，`answer_turn()` 顺序 `await`，没有并发执行。
- 名称清洗可能让不同别名映射到相同前缀，例如 `a.b` 和 `a_b`；当前配置的 `qweather`、`baidu_map` 没有冲突，所以未加额外消歧。
- `mcp.timeout` 同时用于协议读取与工具调用；没有单独的连接超时配置。
- 工具声明只转换 `name/description/inputSchema`；MCP annotations 仍留在服务端返回对象中，未传进模型 `tools`。

## 8. 关键源码索引

| 位置 | 作用 |
|---|---|
| `agent.py` `main()` → `async with MCPAgent(servers)` | 构造、进入、退出多服务生命周期 |
| `mcp_agent.py` L18–L25 | 初始化状态 |
| `mcp_agent.py` L27–L84 | 多服务启动、发现、转换、失败收集 |
| `mcp_agent.py` L43–L51 | stdio 参数、SDK Client、握手、`list_tools()` |
| `mcp_agent.py` L56–L71 | 建路由和后缀命名空间、生成模型 tools |
| `mcp_agent.py` L90–L98 | 查路由、还原原始工具名、执行 `client.call_tool()` |
| `mcp_agent.py` L100–L108 | `AsyncExitStack` 统一关闭全部连接 |
| `agent.py` `result_value()` | 把 `CallToolResult` 归一化给模型 |

## 9. 一图总结

```text
启动：
config.toml
  → agent.mcp_settings()
  → MCPAgent(servers)
  → __aenter__ → connect
       ├─ 逐服务启动子进程并握手
       ├─ tools/list
       └─ 生成 _routes + 模型 tools

运行：
模型输出带前缀的 tool_call
  → agent.answer_turn()
  → MCPAgent.call_tool(带前缀名)
  → _routes 查表还原原始名
  → 对应 mcp.Client.call_tool()
  → JSON-RPC tools/call → 对应子进程
  → CallToolResult
  → result_value()
  → role=tool 写入 messages
  → 模型生成最终回答

退出：
async with 结束
  → MCPAgent.__aexit__
  → AsyncExitStack 逆序关闭全部 Client 与子进程
```
