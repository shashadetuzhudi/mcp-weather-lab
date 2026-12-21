"""Independent QWeather read-only HTTP client; it does not depend on MCP."""
from __future__ import annotations

import threading
from typing import Any

import requests


class WeatherError(RuntimeError):
    """A predictable error that is safe to show to a tool caller."""


class CityNotFound(WeatherError):
    pass


class UpstreamError(WeatherError):
    pass


class QWeatherClient:
    def __init__(self, api_key: str, api_host: str, timeout: float = 10.0, trust_env: bool = False):
        self._timeout = timeout
        self._session = requests.Session()
        self._session.trust_env = trust_env
        self._session.headers.update({"X-QW-Api-Key": api_key, "Accept": "application/json"})
        self._api_host = api_host.rstrip("/")
        self._geo_cache: dict[str, tuple[str, str, str, str]] = {}
        self._lock = threading.Lock()

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        try:
            response = self._session.get(self._api_host + path, params=params, timeout=self._timeout)
        except requests.Timeout as exc:
            raise UpstreamError("和风天气请求超时") from exc
        except requests.RequestException as exc:
            raise UpstreamError("连接和风天气服务失败") from exc
        if response.status_code >= 400:
            raise UpstreamError(f"和风天气返回 HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError("和风天气返回了非 JSON 响应") from exc
        code = payload.get("code")
        if code not in (None, "200"):
            raise UpstreamError(f"和风天气返回业务错误码：{code}")
        return payload

    def locate(self, city: str) -> tuple[str, str, str, str]:
        """Return (location_id, latitude, longitude, canonical_name)."""
        name = city.strip()
        if not name:
            raise CityNotFound("请提供城市名")
        if len(name) > 64:
            raise CityNotFound("城市名长度需在 1..64 个字符之间")
        with self._lock:
            cached = self._geo_cache.get(name)
        if cached is not None:
            return cached
        data = self._get("/geo/v2/city/lookup", location=name)
        locations = data.get("location") or []
        if not locations or not locations[0].get("id"):
            raise CityNotFound(f"找不到城市：{name}")
        item = locations[0]
        result = (str(item["id"]), str(item["lat"]), str(item["lon"]), str(item["name"]))
        with self._lock:
            self._geo_cache[name] = result
        return result

    def weather_now(self, city: str) -> dict[str, Any]:
        location_id, _, _, name = self.locate(city)
        now = self._get("/v7/weather/now", location=location_id).get("now")
        if not isinstance(now, dict):
            raise UpstreamError("实况天气数据暂不可用")
        return {
            "城市": name,
            "天气": now["text"],
            "温度": now["temp"] + "℃",
            "体感": now["feelsLike"] + "℃",
            "风": now["windDir"] + now["windScale"] + "级",
            "湿度": now["humidity"] + "%",
            "观测时间": now["obsTime"],
        }

    def weather_forecast(self, city: str, days: int = 3) -> dict[str, Any]:
        if days not in (3, 7):
            raise WeatherError("days 仅支持整数 3 或 7")
        location_id, _, _, name = self.locate(city)
        daily = self._get(f"/v7/weather/{days}d", location=location_id).get("daily")
        if not isinstance(daily, list):
            raise UpstreamError("逐日预报数据暂不可用")
        return {
            "城市": name,
            "预报": [
                {
                    "日期": d["fxDate"],
                    "白天": d["textDay"],
                    "夜间": d["textNight"],
                    "气温": d["tempMin"] + "~" + d["tempMax"] + "℃",
                    "降水概率": str(d.get("precip", "")) + "%",
                    "风": d["windDirDay"] + d["windScaleDay"] + "级",
                }
                for d in daily
            ],
        }

    def air_and_alert(self, city: str) -> dict[str, Any]:
        _, latitude, longitude, name = self.locate(city)
        air = self._get(f"/airquality/v1/current/{latitude}/{longitude}")
        indexes = air.get("indexes") or []
        if not indexes:
            raise UpstreamError("空气质量数据暂不可用")
        current = indexes[0]
        alerts = self._get(f"/weatheralert/v1/current/{latitude}/{longitude}").get("alerts") or []
        return {
            "城市": name,
            "空气质量": {
                "AQI": current["aqiDisplay"],
                "等级": current["category"],
                "首要污染物": (current.get("primaryPollutant") or {}).get("name"),
            },
            "预警": [
                {
                    "标题": alert["headline"],
                    "类型": (alert.get("eventType") or {}).get("name"),
                }
                for alert in alerts
            ]
            or "当前无生效预警",
        }

    def rain_next_2h(self, city: str) -> dict[str, Any]:
        _, latitude, longitude, name = self.locate(city)
        minute = self._get("/v7/minutely/5m", location=f"{longitude},{latitude}")
        points = minute.get("minutely") or []
        if points:
            peak = max(points, key=lambda item: float(item.get("precip", 0)))
            peak_time = peak.get("fxTime", "-")
        else:
            peak_time = "暂无分钟级降水数据"
        return {"城市": name, "结论": minute.get("summary", "暂无结论"), "降水概率最高的时段": peak_time}
