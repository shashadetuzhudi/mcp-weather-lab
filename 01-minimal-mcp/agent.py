# -*- coding: utf-8 -*-
"""带工具调用的简单 MCP 天气 Agent，支持单问和交互式多轮对话。

单问：
    .\\.venv\\Scripts\\python.exe agent.py "北京现在天气怎么样？"

交互：
    .\\.venv\\Scripts\\python.exe agent.py
    你: 北京现在天气怎么样？
    你: 那明天呢，需要带伞吗？
    你: exit
"""
import asyncio
import json
import sys
from pathlib import Path

import requests
from mcp import Client
from mcp.client.stdio import StdioServerParameters

ROOT = Path(__file__).resolve().parent
import config  # 自动读取同目录的 config.toml，包含模型和和风配置

PYTHON = sys.executable
MCP_PARAMS = StdioServerParameters(
    command=str(PYTHON),
    args=[str(ROOT / "server.py")],
    cwd=str(ROOT),
    env={"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
)

HTTP = requests.Session()
HTTP.trust_env = False
SYSTEM = (
    "你是天气助手。涉及天气、气温、空气质量、预警、降水的问题，必须先调用提供的工具取真实数据，"
    "不要凭记忆回答。结合此前的对话理解“那明天呢”“那里”等指代。"
    "回答用简体中文、三句话内，末尾可附一句生活建议。"
)


def to_model_tool(tool):
    """MCP 工具定义 → OpenAI Chat Completions 的 function 工具定义。"""
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.input_schema or {"type": "object", "properties": {}},
        },
    }


def call_model(messages, tools):
    """把当前全部对话历史和工具声明交给模型，由模型决定回复还是调用工具。"""
    response = HTTP.post(
        config.LLM["base_url"].rstrip("/") + "/chat/completions",
        headers={"Authorization": "Bearer " + config.LLM["api_key"]},
        json={"model": config.LLM["model"], "messages": messages, "tools": tools, "tool_choice": "auto"},
        timeout=float(config.LLM.get("timeout", 30)),
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]


def result_value(result):
    """取 MCP 工具返回值；出错时把文本错误交给模型看。"""
    text = "\n".join(getattr(item, "text", str(item)) for item in result.content)
    if result.is_error:
        return {"error": text}
    if result.structured_content is not None:
        return result.structured_content
    return text


async def answer_turn(mcp, question, messages, model_tools):
    """处理用户的一轮提问；工具调用和结果都追加到同一个 messages。"""
    messages.append({"role": "user", "content": question})
    for _ in range(config.MAX_TURNS):
        message = await asyncio.to_thread(call_model, messages, model_tools)
        message.pop("reasoning_content", None)
        message["content"] = message.get("content") or ""
        messages.append(message)

        if not message.get("tool_calls"):
            print("\n助手：" + message["content"])
            return

        # 模型只给出名称和 JSON 参数；Host 把它翻译成真正的 MCP 调用。
        for call in message["tool_calls"]:
            name = call["function"]["name"]
            try:
                arguments = json.loads(call["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                arguments = {}
            print("[模型决定] %s(%s)" % (name, json.dumps(arguments, ensure_ascii=False)))

            result = await mcp.call_tool(name, arguments, read_timeout_seconds=30)
            value = result_value(result)
            preview = json.dumps(value, ensure_ascii=False)
            print("[MCP 返回] " + preview[:140] + ("…" if len(preview) > 140 else ""))

            # tool_call_id 必须配对，模型才知道这是刚才那次调用的观测结果。
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(value, ensure_ascii=False),
                }
            )

    print("达到最大工具轮数，本轮未得到最终回答。")


async def interactive(mcp, messages, model_tools):
    """同一个进程、同一个 messages：每轮追加，因此后续问题能引用前文。"""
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
        if not question:
            continue
        await answer_turn(mcp, question, messages, model_tools)


async def main():
    async with Client(MCP_PARAMS, read_timeout_seconds=30) as mcp:
        # 整个对话期间只发现一次工具；messages 跨轮保留。
        listing = await mcp.list_tools()
        model_tools = [to_model_tool(tool) for tool in listing.tools]
        print("[Agent] 从 MCP 发现工具：" + "、".join(tool.name for tool in listing.tools))
        messages = [{"role": "system", "content": SYSTEM}]

        if len(sys.argv) > 1:
            await answer_turn(mcp, " ".join(sys.argv[1:]), messages, model_tools)
        else:
            await interactive(mcp, messages, model_tools)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
