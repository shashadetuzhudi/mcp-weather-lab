r"""Load the minimal experiment's model and QWeather settings from config.toml."""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.toml"


class ConfigError(ValueError):
    pass


def _section(document: dict, name: str, keys: tuple[str, ...]) -> dict:
    section = document.get(name)
    if not isinstance(section, dict):
        raise ConfigError(f"config.toml 缺少 [{name}] 段")
    missing = [key for key in keys if not str(section.get(key, "")).strip()]
    if missing:
        raise ConfigError(f"[{name}] 缺少字段：" + "、".join(missing))
    return section


def _load() -> tuple[dict, dict, int]:
    try:
        with CONFIG_FILE.open("rb") as stream:
            document = tomllib.load(stream)
    except FileNotFoundError as exc:
        raise ConfigError(f"未找到配置文件：{CONFIG_FILE}；请从 config.example.toml 复制") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"配置文件格式错误：{CONFIG_FILE}") from exc

    llm = _section(document, "llm", ("base_url", "api_key", "model"))
    qweather = _section(document, "qweather", ("api_key", "api_host"))
    for name, section in (("llm", llm), ("qweather", qweather)):
        value = section.get("timeout", 30)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            raise ConfigError(f"{name}.timeout 必须是大于 0 的数字")
    max_turns = document.get("agent", {}).get("max_turns", 6)
    if not isinstance(max_turns, int) or isinstance(max_turns, bool) or max_turns <= 0:
        raise ConfigError("agent.max_turns 必须是正整数")
    return llm, qweather, max_turns


try:
    LLM, QWEATHER, MAX_TURNS = _load()
except ConfigError as exc:
    print(f"配置错误：{exc}", file=sys.stderr)
    raise SystemExit(2) from exc
