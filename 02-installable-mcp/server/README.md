# 服务端：独立可安装的 qweather-mcp

服务端只负责一件事：**把四个和风天气只读方法注册为 MCP 工具，执行调用并返回结果。** 它不调用大模型，不保存对话历史，也不导入客户端或旧实验代码。

## 目录

```text
server/
  config.toml                当前机器的本地配置，含凭据，自动读取，不提交
  config.example.toml        可分享的占位符模板
  pyproject.toml             安装包与 qweather-mcp 入口
  src/qweather_mcp/
    config.py                自动定位并读取 config.toml
    weather.py               独立和风 HTTP 客户端：四个接口、定位缓存、错误分类
    server.py                注册四个 MCP 工具、输入 Schema、ToolError
    cli.py                   控制台入口，启动 stdio 服务
  tests/test_server.py       离线测试
```

依赖方向：`cli → server → weather/config`。`weather.py` 不依赖 MCP；MCP 定义和上游请求互相独立。

逐行调用链、SDK 参数校验、线程执行、异常映射和结果包装见：[MCPServer调用链解析.md](MCPServer调用链解析.md)。

## 自动读取配置

`qweather-mcp` 启动时调用 `Settings.load()`，自动寻找 `server/config.toml`。查找顺序：

1. 环境变量 `QWEATHER_CONFIG` 指定的文件；
2. 源码布局中包目录上方的 `server/config.toml`；
3. 已安装入口 `server/.venv/Scripts/qweather-mcp.exe` 所对应的 `server/config.toml`；
4. 当前工作目录下的 `config.toml`。

本机实际使用的格式：

```toml
[qweather]
api_key = "<和风天气 API Key>"
api_host = "https://<专属 API Host>"
timeout = 10
trust_env = false
```

| 字段 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `api_key` | 是 | — | 和风天气 API Key |
| `api_host` | 是 | — | 专属 API Host，只接受 `https://` |
| `timeout` | 否 | `10` | 上游请求超时秒数 |
| `trust_env` | 否 | `false` | 是否采用系统代理环境变量 |

当前目录已写好能直接运行的 `config.toml`；模板在 `config.example.toml`。真实配置已被 `.gitignore` 忽略，不应提交或发送给他人。

环境变量适合临时覆盖或 CI：`QWEATHER_API_KEY`、`QWEATHER_API_HOST`、`QWEATHER_TIMEOUT`、`QWEATHER_TRUST_ENV` 一旦设置，优先于文件中的对应项。客户端不需要把上游 Key 传入服务端，服务端读取自己的配置。

## 暴露的四个工具

| 名称 | 说明 | 输入 |
|---|---|---|
| `weather_now` | 此刻天气、温度、体感、风、湿度 | `city: string` |
| `weather_forecast` | 逐日预报 | `city: string`；`days` 只能为整数 3 或 7，默认 3 |
| `air_and_alert` | 实时 AQI、首要污染物、生效预警 | `city: string` |
| `rain_next_2h` | 未来两小时降水结论、最高概率时段 | `city: string` |

SDK 从函数签名、类型注解和 docstring 自动生成工具定义。四个工具都标记只读；预期业务错误转成 `isError: true` 的工具结果。

## 安装与验证

以下命令在 `server` 目录执行：

```powershell
py -3.15 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\qweather-mcp.exe --version
```

预期版本 `0.2.0`。`pip install .` 生成的 `qweather-mcp.exe` 就是客户端 `MCPAgent` 要启动的命令。

本目录 `dist/` 保留当前版本 wheel 与源码包；需要重建时：

```powershell
.\.venv\Scripts\python.exe -m pip install build
.\.venv\Scripts\python.exe -m build
```

离线测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试包含 TOML 自动加载、缺失/非法配置、四个工具 Schema 与只读标注、城市缓存和上游错误分类。

## 运行方式

stdio MCP 服务由客户端作为子进程启动：

```text
qweather-mcp.exe（等待 stdin 的 JSON-RPC）
      ↕ stdin/stdout
客户端的 MCPAgent
```

stdout 是协议通道，日志只走 stderr。通常在普通终端只执行 `--version` 或排障，日常使用是从客户端启动。

## 设计边界

- 只保留本地 stdio；之前的回环 HTTP、Bearer、内存配额和指标已移出本实验。
- 这是学习用安装包，不是官方和风天气服务。
