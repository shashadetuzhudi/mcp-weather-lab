# mcp-weather-lab

把和风天气只读接口封装为 MCP 服务的渐进式学习实验。内容从最小可运行的协议示例，推进到服务端/客户端分离、可安装服务端，以及同时连接和风天气与百度地图的客户端。

> 非官方社区学习项目，与和风天气、百度地图官方无隶属或背书关系。

## 实验目录

| 目录 | 内容 | 适合看什么 |
|---|---|---|
| [01-minimal-mcp](01-minimal-mcp/README.md) | 单文件式最小 MCP Server＋内嵌 Agent | 四个 `@mcp.tool()` 如何生成工具定义；一个模型循环如何发现和调用工具；如何在内存中保留多轮对话 |
| [02-installable-mcp](02-installable-mcp/README.md) | 独立安装包服务端＋独立客户端 | `server/` 如何打包、配置并暴露工具；`client/agent.py` 与 `client/mcp_agent.py` 如何分开模型对话和 MCP 连接；多 MCP 服务如何命名、发现、路由和关闭 |

## 阅读路线

1. [实验一说明](01-minimal-mcp/实验说明.md)：先看清一个 MCP Server 和一个调用它的最小 Agent。
2. [实验二总览](02-installable-mcp/README.md)：再看真实 Host/服务端边界、安装包、多 stdout MCP 服务。
3. 两份调用链对照：
   - [MCPAgent 调用链解析](02-installable-mcp/client/MCPAgent调用链解析.md)：启动多个服务、`tools/list`、命名空间与 `call_tool` 路由。
   - [MCP Server 调用链解析](02-installable-mcp/server/MCPServer调用链解析.md)：注册、参数校验、工作线程、和风请求、结果与错误包装。

## 两个实验的独立环境

每个实验自行创建 `.venv`，服务端与客户端也各用独立环境：

```text
01-minimal-mcp/.venv                    实验一运行环境
02-installable-mcp/server/.venv         实验二服务端
02-installable-mcp/client/.venv         实验二客户端
```

虚拟环境、`node_modules`、本地构建产物都不进仓库。

## 本地配置与密钥

代码从 `config.toml` 或环境变量读取模型与天气服务凭据。仓库只提交 `config.example.toml` 占位模板；

```text
01-minimal-mcp/config.toml
02-installable-mcp/server/config.toml
02-installable-mcp/client/config.toml
```

均被 `.gitignore` 排除。使用前复制对应 `config.example.toml` 为 `config.toml`，填入自己的凭据。百度地图客户端还需自己的 `BAIDU_MAP_API_KEY`；该字段在当前机器上为占位符。
