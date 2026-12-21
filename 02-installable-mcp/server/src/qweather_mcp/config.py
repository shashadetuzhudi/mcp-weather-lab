r"""Load server settings from server/config.toml; environment variables can override."""
from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """The config file or environment contains a missing or invalid value."""


def find_config_file() -> Path:
    """Locate config.toml without importing or referencing any other project directory."""
    override = os.environ.get("QWEATHER_CONFIG", "").strip()
    if override:
        return Path(override).expanduser().resolve()

    candidates = [
        # Editable/source layout: server/src/qweather_mcp/config.py -> server/config.toml
        Path(__file__).resolve().parents[2] / "config.toml",
    ]
    # Installed console script: server/.venv/Scripts/qweather-mcp.exe -> server/config.toml
    executable = Path(sys.argv[0]).resolve()
    candidates.append(executable.parent.parent.parent / "config.toml")
    candidates.append(Path.cwd() / "config.toml")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


@dataclass(frozen=True)
class Settings:
    api_key: str
    api_host: str
    timeout: float = 10.0
    trust_env: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        """Environment-only constructor, useful for deployment overrides and tests."""
        return cls(
            api_key=os.environ.get("QWEATHER_API_KEY", "").strip(),
            api_host=os.environ.get("QWEATHER_API_HOST", "").strip().rstrip("/"),
            timeout=_timeout(os.environ.get("QWEATHER_TIMEOUT", "10")),
            trust_env=_bool(os.environ.get("QWEATHER_TRUST_ENV", "false")),
        ).validated()

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Settings":
        """Read [qweather] from config.toml. Any set QWEATHER_* variable overrides the file."""
        config_path = Path(path).expanduser().resolve() if path is not None else find_config_file()
        try:
            with config_path.open("rb") as stream:
                document = tomllib.load(stream)
        except FileNotFoundError as exc:
            raise ConfigError(f"未找到服务端配置文件：{config_path}") from exc
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"服务端配置文件格式错误：{config_path}") from exc

        section = document.get("qweather")
        if not isinstance(section, dict):
            raise ConfigError("服务端 config.toml 缺少 [qweather] 段")
        api_key = section.get("api_key", "")
        api_host = section.get("api_host", "")
        timeout = section.get("timeout", 10)
        trust_env = section.get("trust_env", False)
        if not isinstance(api_key, str) or not isinstance(api_host, str):
            raise ConfigError("api_key 和 api_host 必须是字符串")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ConfigError("timeout 必须是大于 0 的数字")
        if not isinstance(trust_env, bool):
            raise ConfigError("trust_env 必须是 true 或 false")

        # Environment variables take precedence when explicitly set.
        return cls(
            api_key=os.environ.get("QWEATHER_API_KEY", api_key).strip(),
            api_host=os.environ.get("QWEATHER_API_HOST", api_host).strip().rstrip("/"),
            timeout=_timeout(os.environ.get("QWEATHER_TIMEOUT", str(timeout))),
            trust_env=_bool(os.environ.get("QWEATHER_TRUST_ENV", str(trust_env))),
        ).validated()

    def validated(self) -> "Settings":
        if not self.api_key or not self.api_host:
            raise ConfigError("请在 server/config.toml 的 [qweather] 段填写 api_key 和 api_host")
        if not self.api_host.startswith("https://"):
            raise ConfigError("api_host 必须是 https:// 地址")
        if self.timeout <= 0:
            raise ConfigError("timeout 必须大于 0")
        return self


def _timeout(value: str) -> float:
    try:
        timeout = float(value)
    except ValueError as exc:
        raise ConfigError("QWEATHER_TIMEOUT 必须是数字") from exc
    if timeout <= 0:
        raise ConfigError("QWEATHER_TIMEOUT 必须大于 0")
    return timeout


def _bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes")
