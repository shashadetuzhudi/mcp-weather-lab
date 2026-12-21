"""Console entry point installed by the qweather-mcp server package."""
from __future__ import annotations

import argparse
import logging
import sys

from . import __version__
from .config import ConfigError, Settings
from .server import build_server


def main() -> None:
    parser = argparse.ArgumentParser(prog="qweather-mcp", description="QWeather MCP stdio server")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_args()
    try:
        settings = Settings.load()
    except ConfigError as exc:
        print(f"qweather-mcp 配置错误：{exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    build_server(settings).run("stdio")
