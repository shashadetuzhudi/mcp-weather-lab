# 01 · 最小可运行 MCP＋内嵌 Agent

这是整个学习路线的起点：一个短小的 MCP stdio 服务，加一个能调用模型、发现 MCP 工具并完成多轮对话的 Agent。实验二会把它拆成独立可安装服务端与独立客户端；本目录保持单层、直观。

> 非官方社区学习示例。使用自己的和风天气与模型 API 凭据。

## 文件

| 文件 | 作用 |
|---|---|
| `server.py` | 用 `@mcp.tool()` 注册四个和风天气只读工具，经 stdio 提供 MCP 服务 |
| `weather_tools.py` | 独立的和风 HTTP 客户端 `QWeatherClient`：四个接口、超时、城市定位缓存、错误分类 |
| `agent.py` | 模型调用循环、动态发现 MCP 工具、执行 `tool_calls`、最终回答、多轮 `messages` 记忆 |
| `config.py` | 启动时自动读取同目录 `config.toml`（`[llm]`、`[qweather]`、`[agent]`） |
| `config.example.toml` | 可提交的占位符模板；真实 `config.toml` 被 `.gitignore` 排除 |
| `requirements.txt` | `mcp==2.4.0`、`requests==2.32.5` |

`server.py` 和 `agent.py` 都只使用本目录代码与已安装依赖，不依赖仓库外部路径。

## 配置

在 `01-minimal-mcp` 中复制模板并填写自己的凭据：

```powershell
Copy-Item .\config.example.toml .\config.toml
```

```toml
[llm]
base_url = "https://<模型端点>/v1"
api_key = "<模型 API Key>"
model = "<模型名>"
timeout = 30

[qweather]
api_key = "<和风天气 API Key>"
api_host = "https://<专属 API Host>"
timeout = 10

[agent]
max_turns = 6
```

`config.toml` 按设计不进入 Git。`agent.py` 与 `server.py` 启动时各自读取它；Agent 启动的服务端子进程与 Agent 使用同一个 Python 解释器 `sys.executable`。

## 安装与运行

在本目录执行：

```powershell
py -3.15 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

交互式多轮：

```powershell
.\.venv\Scripts\python.exe .\agent.py
```

实测对话：

```text
[Agent] 从 MCP 发现工具：weather_now、weather_forecast、air_and_alert、rain_next_2h
天气 Agent 已就绪。输入 exit 退出，输入 /clear 清空对话历史。

你: 北京现在天气怎么样？
[模型决定] weather_now({"city": "北京"})
[MCP 返回] 北京：晴、0℃、体感-2℃、西南风1级、湿度47%
助手：北京晴，0℃……建议穿羽绒服保暖。

你: 那明天呢？需要带伞吗？
[模型决定] weather_forecast({"city": "北京", "days": 3})
助手：北京明天白天晴、夜间多云，-6~3℃，降水概率0%，不需要带伞。

你: /clear
已清空对话历史。

你: 深圳未来七天天气怎么样？
[模型决定] weather_forecast({"city": "深圳", "days": 7})
助手：深圳未来七天以晴到多云为主……
```

输入 `exit`、`quit`、`q` 或“退出”结束。

单问：

```powershell
.\.venv\Scripts\python.exe .\agent.py "深圳未来七天天气怎么样？"
```

## 数据怎样流动

```text
用户 → agent.py 保存 messages 并请求模型
     → 模型返回 tool_calls（工具名+参数）
     → agent.py 通过官方 MCP Client 发 tools/call
     → server.py 执行工具 → weather_tools.py 调和风 API
     → MCP CallToolResult → agent.py 作为 role=tool 回灌模型
     → 模型生成中文回答
```

- 工具定义只有服务端这一份，SDK 从函数签名、类型和 docstring 生成；Agent 启动时通过 `tools/list` 动态获得并转换为模型 function tools。
- 上下文记忆在 `agent.py` 的 `messages`：同一交互进程内保留用户消息、助手回复、工具调用和工具结果。`/clear` 清空；退出后释放，没有磁盘持久化。
- `server.py` 不调用模型，不保存会话；`agent.py` 不含和风接口实现。
- 四个工具：`weather_now`、`weather_forecast(city, days=3|7)`、`air_and_alert`、`rain_next_2h`。

## 文档

- [项目背景](项目背景.md)
- [实验说明](实验说明.md)
- [实测结果](结果.md)

下一步看 [实验二](../02-installable-mcp/README.md)：把服务端做成独立安装包，把客户端拆为 `agent.py` 与 `mcp_agent.py`，并同时连接多个 MCP 服务。
