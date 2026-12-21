# 客户端：对话 Agent＋MCPAgent＋多 MCP 服务

客户端是本地 Harness 的缩小版。它不导入任何服务端源码；所有外部能力都经 MCP 协议获取。现在同一个客户端同时连接和风天气与百度地图两个独立 stdio 服务。

| 文件/目录 | 角色 | 负责 |
|---|---|---|
| `agent.py` | 对话 Agent / Host | 读 `config.toml`、模型循环、处理 `tool_calls`、维护多轮 `messages` |
| `mcp_agent.py` | MCPAgent | 按配置启动多个 MCP 服务、汇总 `tools/list`、给工具名加前缀、路由 `tools/call` |
| `config.toml` | 本地配置 | 模型配置和两个 MCP 服务的启动参数；自动读取、含凭据、不提交 |
| `config.example.toml` | 配置模板 | 占位符版本，供重建时复制 |
| `baidu-map/` | 百度地图官方 npm 包的本地依赖 | `package.json`、锁文件，以及本机已安装的 `node_modules` |

## 完整链路

```text
用户问题
  → agent.py 把 messages + MCPAgent.tools 发给模型
  → 模型选择带前缀的工具，如 qweather__weather_now 或 baidu_map__map_geocode
  → agent.py 调 mcp.call_tool(前缀名, 参数)
  → MCPAgent 根据前缀找对应 Client，还原原始工具名并发 tools/call
  → 对应服务端执行：和风进程或百度地图 Node 进程
  → agent.py 收集结果，作为 role=tool 追加到 messages
  → 再请求模型，形成最终回答
```

MCPAgent 不调用模型；Agent 不发天气或地图 HTTP 请求。新增一个 MCP 服务主要改客户端配置，服务端项目保持独立，无需修改。

内部逐步调用链、状态字典和异常分支见专门文档：[MCPAgent调用链解析.md](MCPAgent调用链解析.md)。

## 多服务配置

[config.toml](config.toml) 由 `agent.py` 启动时自动读取。本机结构如下（真实密钥不在文档中展示）：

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

- `[mcp.<别名>]` 的每个表是一个独立 stdio MCP 服务；`enabled = false` 可暂时不启动。
- `command/args` 指定如何启动服务；`env` 只属于该服务。和风上游 Key 由 `server/config.toml` 自己读取，客户端配置里没有它；百度地图官方包通过 `BAIDU_MAP_API_KEY` 接收自己的 AK。
- 工具统一加前缀：和风四个工具变为 `qweather__weather_now` 等；百度地图十个工具为 `baidu_map__map_geocode`、`baidu_map__map_search_places`、`baidu_map__map_directions` 等。模型看到的名字与实际路由一致。
- 某个服务连接失败时，`MCPAgent.failures` 记录原因，其余服务继续工作；全部失败才让 Agent 报错退出。

## 百度地图 MCP 的安装与 AK

本机已经完成客户端侧安装，版本固定在 `@baidumap/mcp-server-baidu-map==1.0.5`，位于 `client/baidu-map/node_modules`。这是官方 npm 包，单独运行在 Node.js 进程，不修改和风服务端。

需要重建依赖时，在 `client/baidu-map` 执行：

```powershell
npm install
```

要真正获取地图数据，需要由你本人到百度地图开放平台申请服务端 AK，启用所需 API 权限，然后替换 `client/config.toml` 中 `[mcp.baidu_map.env]` 的 `BAIDU_MAP_API_KEY`。当前本机值是占位符：

- 官方百度地图进程仍能启动，`tools/list` 能返回 10 个工具；
- 模型也会正确选择 `baidu_map__...` 工具；
- 真正调用地图 API 时返回 `APP不存在，AK有误`，模型会如实告知用户。这验证了连接、发现与调用路由；真实地图数据需要有效 AK。

上游凭据只用于对应服务端进程。不要把真实 AK 写入 README、Git 或聊天记录。

## 安装与运行客户端环境

本机 `client/.venv` 已安装 `mcp==2.4.0`、`requests==2.32.5`。重建时在 `client` 目录执行：

```powershell
py -3.15 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

启动客户端：

```powershell
.\.venv\Scripts\python.exe .\agent.py
```

单问：

```powershell
.\.venv\Scripts\python.exe .\agent.py "北京现在天气怎么样？"
```

## 上下文记忆

`agent.py` 在一个进程里只维护一份 `messages`：系统要求、用户消息、助手回复、模型工具调用及工具结果全部保留。下一轮在同一份历史后追加，因此可以继续追问。

- `/clear`：只保留 system 消息，清空对话历史；MCP 连接仍然保留。
- `exit`、`quit`、`q` 或“退出”：结束本轮客户端并关闭所有 MCP 子进程。
- 历史仅在内存，退出后释放；没有磁盘持久化或压缩。

## 实测摘要

```text
[Agent] 已连接 MCP 服务：qweather、baidu_map
[Agent] 发现 14 个工具：qweather__weather_now、...、baidu_map__map_geocode、...

你: 北京现在天气怎么样？
[模型决定] qweather__weather_now({"city": "北京"})
[MCP 返回] 北京晴、2℃……真实和风数据，退出码 0。

你: 那明天呢？需要带伞吗？
[模型决定] qweather__weather_forecast({"city": "北京", "days": 3})
助手：北京明天晴/多云，-6~3℃，不需要带伞。

你: 请用百度地图搜索北京南站附近的餐厅。
[模型决定] baidu_map__map_geocode({"address": "北京南站"})
[模型决定] baidu_map__map_search_places({"query": "北京南站附近餐厅", "region": "北京"})
[MCP 返回] AK 无效错误；模型如实说明密钥配置问题。
```

## 边界

- 本次只修改客户端：新增多服务器配置、环境透传、工具前缀和安全路由；和风服务端代码与配置保持原样。
- 百度地图真实数据查询待填入有效 AK；没有用假数据伪装成功结果。
- 客户端仍是单 Agent、单轮内顺序工具调用，模型请求同步；没有并行 MCP 调用、取消或上下文压缩。
