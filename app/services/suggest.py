"""Time-of-day and weather suggestions. Weather comes from Open-Meteo (no API key)."""

import time
from datetime import datetime

import httpx

from app.geo import CITY_CENTERS, IST

_cache: dict[str, tuple[float, dict]] = {}
_TTL = 30 * 60


def _weather_label(code: int, temp: float, rain: float) -> str:
    if code in range(95, 100) or rain >= 1 or code in range(51, 68) or code in range(80, 83):
        return "rain"
    if temp >= 34:
        return "hot"
    if temp <= 16:
        return "cool"
    return "clear"


def weather_for(city: str) -> dict | None:
    hit = _cache.get(city)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    lat, lng = CITY_CENTERS[city]
    try:
        r = httpx.get(
            "https://api.open-meteo.com/v1/forecast",
            params={"latitude": lat, "longitude": lng, "current": "temperature_2m,precipitation,weather_code"},
            timeout=4,
        )
        r.raise_for_status()
        cur = r.json()["current"]
        info = {
            "temp_c": round(float(cur["temperature_2m"])),
            "rain_mm": float(cur["precipitation"]),
            "label": _weather_label(int(cur["weather_code"]), float(cur["temperature_2m"]), float(cur["precipitation"])),
        }
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return None
    _cache[city] = (time.time(), info)
    return info


def meal_period(now: datetime | None = None) -> str:
    h = (now or datetime.now(IST)).hour
    if 5 <= h < 11:
        return "breakfast"
    if 11 <= h < 16:
        return "lunch"
    if 16 <= h < 19:
        return "snack"
    if 19 <= h < 23:
        return "dinner"
    return "late night"


_MEAL_IDEAS = {
    "breakfast": ["idli sambar", "masala dosa", "upma"],
    "lunch": ["veg thali", "biryani", "dal makhani"],
    "snack": ["pani puri", "vada pav", "chaat"],
    "dinner": ["paneer", "biryani", "dosa"],
    "late night": ["something light", "fried rice", "rolls"],
}
_WEATHER_IDEAS = {
    "rain": ["pakora and chai-time snacks", "hot soup-style khichdi"],
    "hot": ["a cold lassi-style dessert", "a light salad"],
    "cool": ["something hot and spicy"],
    "clear": [],
}


def suggestions(city: str, diet: str) -> dict:
    period = meal_period()
    weather = weather_for(city)
    ideas = list(_MEAL_IDEAS[period])
    if weather:
        ideas = _WEATHER_IDEAS.get(weather["label"], []) + ideas
    if diet in ("veg", "jain"):
        ideas = [i for i in ideas if "chicken" not in i and "mutton" not in i]
    # Keep chips short and sendable as chat messages.
    chips = []
    for idea in ideas:
        text = f"{idea} for {period}" if period != "late night" else idea
        if text not in chips:
            chips.append(text)
    summary = f"{period} in {city}"
    if weather:
        summary += f", {weather['temp_c']}°C, {weather['label']}"
    return {"period": period, "weather": weather, "summary": summary, "chips": chips[:5]}
