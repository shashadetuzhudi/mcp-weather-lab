# 实验二：服务端与客户端分开的多 MCP 客户端

服务端保持独立；本次集成百度地图**只修改了客户端**：客户端现在可按配置连接多个独立 stdio MCP 服务，并把它们的工具统一交给模型。

```text
02-installable-mcp/
├── server/                         和风天气 MCP 服务端（未修改）
│   ├── config.toml                 服务端自己的上游配置（自动读取）
│   ├── config.example.toml
│   └── src/qweather_mcp/           四个工具 + qweather-mcp 入口
└── client/                         本地 Host
    ├── config.toml                 模型配置 + 多个 MCP 启动配置（自动读取）
    ├── config.example.toml
    ├── agent.py                    对话 Agent：模型循环、多轮记忆
    ├── mcp_agent.py                MCPAgent：多连接、工具汇总、命名空间路由
    └── baidu-map/                  百度地图官方 npm 包及其 package.json / lock
```

## 两边职责

| 目录 | 负责什么 | 配置 |
|---|---|---|
| `server/` | 和风天气工具的执行端 | `server/config.toml` |
| `client/agent.py` | 用户、模型、`messages`、最终回答 | `client/config.toml [llm]` |
| `client/mcp_agent.py` | 启动多个 MCP 子进程、发现/转换/调用工具 | `client/config.toml [mcp.*]` |
| 百度地图官方包 | 独立 Node/stdio MCP 服务，执行地图工具 | 自己的 env `BAIDU_MAP_API_KEY` |

完整分工说明：[服务端 README](server/README.md)｜[客户端 README](client/README.md)｜[实测结果](结果.md)。

两份调用链对照阅读：[MCP Server 调用链解析](server/MCPServer调用链解析.md)｜[MCPAgent 调用链解析](client/MCPAgent调用链解析.md)。

想逐行理解客户端 MCP 代码，直接读 [MCPAgent 调用链解析](client/MCPAgent调用链解析.md)：从 `async with`、子进程握手、`tools/list`、命名空间，到 `call_tool` 路由和 `AsyncExitStack` 退出都有完整链路。

## 客户端配置现在长什么样

```toml
[llm]
base_url = "https://<模型端点>/v1"
api_key = "<模型 API Key>"
model = "<模型名>"
timeout = 30

[mcp.qweather]
enabled = true
command = "F:\\path\\to\\server\\.venv\\Scripts\\qweather-mcp.exe"
args = []
timeout = 30

[mcp.baidu_map]
enabled = true
command = "D:\\Program Files\\nodejs\\node.exe"
args = ["F:\\path\\to\\client\\baidu-map\\node_modules\\@baidumap\\mcp-server-baidu-map\\dist\\index.js"]
timeout = 30

[mcp.baidu_map.env]
BAIDU_MAP_API_KEY = "<你的百度地图开放平台 AK>"
```

本机 `client/config.toml` 已按这个结构生成并自动加载。和风 Key 只留在服务端配置；百度地图 AK 由客户端显式传给百度地图 Node 进程；模型 Key 只在客户端。真实 `config.toml` 被 `.gitignore` 排除。

当前百度地图 AK 是占位符：服务能启动并列出 10 个工具，模型能选择对应工具，真实调用会返回 AK 错误。替换为有效 AK 后即可使用真实地图数据。

## 多服务怎样合并

```text
MCPAgent.connect()
  ├─ 启动 qweather-mcp.exe → tools/list → 4 个工具
  │    名称变为 qweather__weather_now 等
  └─ 启动 node + 百度地图官方包 → tools/list → 10 个工具
       名称变为 baidu_map__map_geocode 等
  → 共 14 个 function tools 交给模型

模型返回 baidu_map__map_search_places(...)
  → MCPAgent 根据前缀查路由
  → 还原原始工具名 map_search_places
  → 向百度地图对应的 Client 发 tools/call
  → 结果回到 agent.py → 回灌模型
```

QWeather 服务端零改动；`MCPAgent` 从“管一个连接”升级为“管多个连接并路由”。任一服务启动失败只记录原因，其余服务继续可用。

## 最短运行步骤

服务端环境、客户端环境、百度地图 npm 依赖都已在本机安装。直接启动客户端即可：

```powershell
cd 02-installable-mcp\client
.\.venv\Scripts\python.exe .\agent.py
```

启动时会显示：

```text
[Agent] 已连接 MCP 服务：qweather、baidu_map
[Agent] 发现 14 个工具：qweather__weather_now、...、baidu_map__map_search_places、...
```

随后可分别测试两个服务：

```text
你: 北京现在天气怎么样？
[模型决定] qweather__weather_now({"city": "北京"})
[MCP 返回] 真实和风数据

你: 那明天呢？需要带伞吗？
[模型决定] qweather__weather_forecast({"city": "北京", "days": 3})
助手：根据前文知道仍问北京……

你: 请用百度地图搜索北京南站附近的餐厅。
[模型决定] baidu_map__map_search_places(...)
[若 AK 无效] MCP 返回鉴权错误，模型如实说明
```

要真正查询地图，在 [client/config.toml](client/config.toml) 的 `[mcp.baidu_map.env]` 中替换 `BAIDU_MAP_API_KEY`。常见真实 Host 使用 `npx` 启动官方包：

```json
{
  "mcpServers": {
    "baidu-map": {
      "command": "npx",
      "args": ["-y", "@baidumap/mcp-server-baidu-map"],
      "env": {"BAIDU_MAP_API_KEY": "<你的 AK>"}
    }
  }
}
```

本实验为离线稳定复现，在本机 `client/baidu-map` 预装了官方包 `1.0.5`，配置直接使用 `node.exe + dist/index.js`。

## 自动配置与上下文记忆

- 服务端 `Settings.load()` 自动读取 `server/config.toml`。
- 客户端 `agent.py` 自动读取同目录 `config.toml`，将 `[llm]` 交给模型请求，把 `[mcp.*]` 交给 `MCPAgent`。
- `agent.py` 仍保存同一份内存 `messages`；工具调用及结果追加其中，连续追问有效。`/clear` 清空历史并保留 MCP 连接，`exit` 关闭全部子进程。

## 示例与实测

- [客户端说明](client/README.md)：多服务配置、百度地图包、调用路由与结果。
- [服务端说明](server/README.md)：和风服务端未改动，仍为独立安装包。
- [实测结果](结果.md)：14 工具发现、和风真实数据、多轮记忆、百度地图真实进程调用和 AK 占位符错误。
