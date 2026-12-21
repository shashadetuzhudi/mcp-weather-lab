# -*- coding: utf-8 -*-
r"""客户端里的对话 Agent：读取 client/config.toml，维护模型循环和多轮记忆。

它通过同目录 mcp_agent.py 使用 MCP，不导入服务端代码，也不知道和风接口细节。

交互：
    .\.venv\Scripts\python.exe agent.py
单问：
    .\.venv\Scripts\python.exe agent.py "北京现在天气怎么样？"
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

import requests

from mcp_agent import MCPAgent

CONFIG_PATH = Path(__file__).with_name("config.toml")
SYSTEM = (
    "你是本地助手，可以使用多个 MCP 服务。天气、空气质量和降水问题使用 qweather 开头的工具；"
    "地图、地点、路线、交通和百度地图天气使用 baidu_map 开头的工具。"
    "需要外部数据时必须先调用工具，不要编造；工具报错时如实告诉用户。"
    "结合此前对话理解“那明天呢”“那里”等指代。回答用简体中文，简明扼要。"
)
MAX_TURNS = 6
HTTP = requests.Session()
HTTP.trust_env = False  # 复用实验一在本机代理环境下的处理


class ClientConfigError(RuntimeError):
    pass


def load_config() -> dict[str, Any]:
    """启动时自动读取同目录 config.toml。"""
    try:
        with CONFIG_PATH.open("rb") as stream:
            return tomllib.load(stream)
    except FileNotFoundError as exc:
        raise ClientConfigError(f"未找到客户端配置文件：{CONFIG_PATH}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ClientConfigError(f"客户端配置文件格式错误：{CONFIG_PATH}") from exc


def llm_settings(config: dict[str, Any]) -> tuple[str, str, str, float]:
    section = config.get("llm")
    if not isinstance(section, dict):
        raise ClientConfigError("client/config.toml 缺少 [llm] 段")
    base_url = str(section.get("base_url", "")).strip().rstrip("/")
    api_key = str(section.get("api_key", "")).strip()
    model = str(section.get("model", "")).strip()
    missing = [name for name, value in (("base_url", base_url), ("api_key", api_key), ("model", model)) if not value]
    if missing:
        raise ClientConfigError("client/config.toml 的 [llm] 缺少：" + "、".join(missing))
    try:
        timeout = float(section.get("timeout", 30))
    except (TypeError, ValueError) as exc:
        raise ClientConfigError("llm.timeout 必须是数字") from exc
    if timeout <= 0:
        raise ClientConfigError("llm.timeout 必须大于 0")
    return base_url, api_key, model, timeout


def mcp_settings(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """读取 [mcp.<别名>]；每个别名是一个独立的 stdio MCP 服务。"""
    section = config.get("mcp")
    if not isinstance(section, dict):
        raise ClientConfigError("client/config.toml 缺少 [mcp.<服务名>] 配置")
    servers: dict[str, dict[str, Any]] = {}
    for alias, item in section.items():
        if not isinstance(item, dict):
            raise ClientConfigError(f"mcp.{alias} 格式错误")
        if item.get("enabled", True) is False:
            continue
        command = item.get("command")
        args = item.get("args", [])
        env = item.get("env", {})
        if not isinstance(command, str) or not command.strip():
            raise ClientConfigError(f"mcp.{alias}.command 必须是非空字符串")
        if not isinstance(args, list) or any(not isinstance(value, str) for value in args):
            raise ClientConfigError(f"mcp.{alias}.args 必须是字符串数组")
        if not isinstance(env, dict) or any(isinstance(value, (dict, list)) for value in env.values()):
            raise ClientConfigError(f"mcp.{alias}.env 必须是键值表")
        try:
            timeout = float(item.get("timeout", 30))
        except (TypeError, ValueError) as exc:
            raise ClientConfigError(f"mcp.{alias}.timeout 必须是数字") from exc
        if timeout <= 0:
            raise ClientConfigError(f"mcp.{alias}.timeout 必须大于 0")
        servers[alias] = {"command": command, "args": args, "env": env, "timeout": timeout}
    if not servers:
        raise ClientConfigError("client/config.toml 至少需要启用一个 MCP 服务")
    return servers


def call_model(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    llm: tuple[str, str, str, float],
) -> dict[str, Any]:
    base_url, api_key, model, timeout = llm
    response = HTTP.post(
        base_url + "/chat/completions",
        headers={"Authorization": "Bearer " + api_key},
        json={"model": model, "messages": messages, "tools": tools, "tool_choice": "auto"},
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]


def result_value(result) -> Any:
    """把 MCP result 转成能回灌给模型的 JSON 值。"""
    text = "\n".join(getattr(item, "text", str(item)) for item in result.content)
    if result.is_error:
        return {"error": text}
    if result.structured_content is not None:
        return result.structured_content
    return text


async def answer_turn(
    mcp: MCPAgent,
    question: str,
    messages: list[dict[str, Any]],
    llm: tuple[str, str, str, float],
) -> None:
    """一轮提问；模型选择工具和最终回答都在这个循环里完成。"""
    messages.append({"role": "user", "content": question})
    for _ in range(MAX_TURNS):
        try:
            message = await asyncio.to_thread(call_model, messages, mcp.tools, llm)
        except Exception as exc:
            print("[模型调用失败] " + str(exc))
            return
        message.pop("reasoning_content", None)
        message["content"] = message.get("content") or ""
        messages.append(message)

        calls = message.get("tool_calls") or []
        if not calls:
            print("\n助手：" + message["content"], flush=True)
            return

        for call in calls:
            name = call["function"]["name"]
            try:
                arguments = json.loads(call["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                arguments = {}
            if not isinstance(arguments, dict):
                arguments = {}
            print("[模型决定] %s(%s)" % (name, json.dumps(arguments, ensure_ascii=False)))

            try:
                result = await mcp.call_tool(name, arguments)
                value = result_value(result)
            except Exception as exc:
                value = {"error": f"MCP 工具调用失败：{exc}"}
            preview = json.dumps(value, ensure_ascii=False)
            print("[MCP 返回] " + preview[:140] + ("…" if len(preview) > 140 else ""))

            # 原始对话、工具调用和结果都留在 messages；下一个用户轮次继续使用。
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(value, ensure_ascii=False),
                }
            )
    print("[Agent] 本轮达到最大工具轮数，未得到最终回答。")


async def interactive(
    mcp: MCPAgent,
    messages: list[dict[str, Any]],
    llm: tuple[str, str, str, float],
) -> None:
    print("天气 Agent 已就绪。输入 exit 退出，输入 /clear 清空对话历史。")
    while True:
        try:
            question = input("\n你: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            break
        if question.lower() in ("exit", "quit", "q", "退出"):
            print("已退出。")
            break
        if question == "/clear":
            messages[:] = [{"role": "system", "content": SYSTEM}]
            print("已清空对话历史。")
            continue
        if question:
            await answer_turn(mcp, question, messages, llm)


async def main() -> None:
    try:
        config = load_config()
        llm = llm_settings(config)
        servers = mcp_settings(config)
    except ClientConfigError as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    # 客户端只启动配置中的 MCP 服务；每个服务自己读取自己的凭据。
    try:
        async with MCPAgent(servers) as mcp:
            print("[Agent] 已连接 MCP 服务：" + "、".join(mcp.connected_servers))
            for alias, reason in mcp.failures.items():
                print(f"[MCP 连接失败] {alias}：{reason}")
            print(f"[Agent] 发现 {len(mcp.tool_names)} 个工具：" + "、".join(mcp.tool_names))
            messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM}]
            if len(sys.argv) > 1:
                await answer_turn(mcp, " ".join(sys.argv[1:]), messages, llm)
            else:
                await interactive(mcp, messages, llm)
    except RuntimeError as exc:
        print(f"[MCP 连接错误] {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
