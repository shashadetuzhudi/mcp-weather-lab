# -*- coding: utf-8 -*-
"""Offline tests; they do not contact QWeather or consume quota."""
import asyncio
import unittest

from qweather_mcp.config import ConfigError, Settings
from qweather_mcp.server import build_server
from qweather_mcp.weather import CityNotFound, QWeatherClient, UpstreamError


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.headers = {}
        self.trust_env = True
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        return FakeResponse(self.payloads.pop(0))


class ConfigTests(unittest.TestCase):
    def test_server_toml_is_loaded(self):
        import os
        import tempfile
        from pathlib import Path

        saved = {key: os.environ.pop(key, None) for key in ("QWEATHER_API_KEY", "QWEATHER_API_HOST", "QWEATHER_TIMEOUT", "QWEATHER_TRUST_ENV")}
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.toml"
                path.write_text(
                    '[qweather]\napi_key = "file-key"\napi_host = "https://example.invalid"\ntimeout = 7\ntrust_env = false\n',
                    encoding="utf-8",
                )
                settings = Settings.load(path)
                self.assertEqual(settings.api_key, "file-key")
                self.assertEqual(settings.api_host, "https://example.invalid")
                self.assertEqual(settings.timeout, 7)
        finally:
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value

    def test_missing_credentials_are_reported_together(self):
        import os
        saved = {key: os.environ.pop(key, None) for key in ("QWEATHER_API_KEY", "QWEATHER_API_HOST")}
        try:
            with self.assertRaisesRegex(ConfigError, "api_key.*api_host"):
                Settings.from_env()
        finally:
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value

    def test_host_scheme_is_validated(self):
        import os
        saved = dict(os.environ)
        try:
            os.environ["QWEATHER_API_KEY"] = "dummy"
            os.environ["QWEATHER_API_HOST"] = "example.com"
            with self.assertRaises(ConfigError):
                Settings.from_env()
        finally:
            os.environ.clear()
            os.environ.update(saved)


class WeatherClientTests(unittest.TestCase):
    def test_locate_caches_geo_result(self):
        client = QWeatherClient("test-key", "https://example.invalid", timeout=3)
        fake = FakeSession(
            [{"code": "200", "location": [{"id": "101", "lat": "39.9", "lon": "116.4", "name": "北京"}]}]
        )
        client._session = fake
        self.assertEqual(client.locate("北京"), ("101", "39.9", "116.4", "北京"))
        self.assertEqual(client.locate("北京"), ("101", "39.9", "116.4", "北京"))
        self.assertEqual(len(fake.calls), 1)

    def test_business_error_becomes_upstream_error(self):
        client = QWeatherClient("test-key", "https://example.invalid")
        client._session = FakeSession([{"code": "403"}])
        with self.assertRaisesRegex(UpstreamError, "403"):
            client.locate("北京")

    def test_empty_city_is_rejected_before_network(self):
        client = QWeatherClient("test-key", "https://example.invalid")
        client._session = FakeSession([])
        with self.assertRaises(CityNotFound):
            client.locate("  ")


class ServerTests(unittest.TestCase):
    def test_four_read_only_tools_and_enum_schema(self):
        server = build_server(Settings(api_key="test-key", api_host="https://example.invalid"))
        tools = asyncio.run(server.list_tools())
        self.assertEqual(
            [tool.name for tool in tools],
            ["weather_now", "weather_forecast", "air_and_alert", "rain_next_2h"],
        )
        forecast = next(tool for tool in tools if tool.name == "weather_forecast")
        self.assertEqual(forecast.input_schema["required"], ["city"])
        self.assertEqual(forecast.input_schema["properties"]["days"]["enum"], [3, 7])
        self.assertTrue(all(tool.annotations.read_only_hint for tool in tools))


if __name__ == "__main__":
    unittest.main()
