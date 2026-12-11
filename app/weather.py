"""Weather from Open-Meteo (free, no API key).

Only the place's rounded coordinates are sent, never anything else about the user.
The place is saved in the kv table, so no schema change is needed.
"""

from __future__ import annotations

import logging
from datetime import date

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app import db as dbmod

log = logging.getLogger(__name__)

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

PLACE_KEY = "weather_place"  # "Name, Country|lat|lon"

# WMO weather codes, as Open-Meteo returns them.
CODES = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "heavy showers",
    85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with hail",
}

PARTS = (("morning", 7, 12), ("afternoon", 12, 18), ("evening", 18, 23))


class WeatherError(Exception):
    pass


async def _get(url: str, params: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(url, params=params)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise WeatherError(f"weather service unavailable ({type(exc).__name__})") from None


async def geocode(name: str) -> tuple[str, float, float]:
    """A place name ("Esch-sur-Alzette", "Luxembourg City") -> (label, lat, lon)."""
    data = await _get(GEOCODE_URL, {"name": name.strip(), "count": 1, "language": "en", "format": "json"})
    results = data.get("results") or []
    if not results:
        raise WeatherError(f"no place found for '{name}'")
    r = results[0]
    label = ", ".join(x for x in (r.get("name"), r.get("admin1"), r.get("country")) if x)
    return label, round(float(r["latitude"]), 2), round(float(r["longitude"]), 2)


async def get_place(db: AsyncSession) -> tuple[str, float, float] | None:
    raw = await dbmod.kv_get(db, PLACE_KEY)
    if not raw:
        return None
    label, lat, lon = raw.rsplit("|", 2)
    return label, float(lat), float(lon)


async def set_place(db: AsyncSession, label: str, lat: float, lon: float) -> None:
    await dbmod.kv_set(db, PLACE_KEY, f"{label}|{lat}|{lon}")


async def forecast(lat: float, lon: float, tz: str, days: int = 1) -> dict:
    days = max(1, min(3, days))
    return await _get(FORECAST_URL, {
        "latitude": lat,
        "longitude": lon,
        "timezone": tz,
        "forecast_days": days,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum,wind_speed_10m_max,sunrise,sunset",
        "hourly": "temperature_2m,apparent_temperature,precipitation_probability,weather_code",
    })


def _n(value) -> str:
    """A rounded number, or '?' when the service left it out."""
    return "?" if value is None else str(round(value))


def _code(value) -> str:
    return CODES.get(int(value), "mixed") if value is not None else "unknown"


def describe(data: dict, label: str) -> str:
    """Plain-text forecast for the coach: one block per day, split into morning, afternoon and evening."""
    daily = data.get("daily") or {}
    hourly = data.get("hourly") or {}
    hours = hourly.get("time") or []
    out = []
    for i, day in enumerate(daily.get("time") or []):
        name = date.fromisoformat(day).strftime("%A %Y-%m-%d")
        line = (
            f"Weather for {label}, {name}: {_code(daily['weather_code'][i])}, "
            f"{_n(daily['temperature_2m_min'][i])} to {_n(daily['temperature_2m_max'][i])}°C, "
            f"chance of rain up to {_n(daily['precipitation_probability_max'][i])}% ({daily['precipitation_sum'][i]} mm), "
            f"wind up to {_n(daily['wind_speed_10m_max'][i])} km/h, "
            f"sunrise {daily['sunrise'][i][-5:]}, sunset {daily['sunset'][i][-5:]}."
        )
        parts = []
        for part, start, end in PARTS:
            idx = [j for j, t in enumerate(hours) if t.startswith(day) and start <= int(t[11:13]) < end]
            if not idx:
                continue
            temps = [hourly["temperature_2m"][j] for j in idx if hourly["temperature_2m"][j] is not None]
            feels = [hourly["apparent_temperature"][j] for j in idx if hourly["apparent_temperature"][j] is not None]
            if not temps or not feels:
                continue
            rain = max(hourly["precipitation_probability"][j] or 0 for j in idx)
            codes = [hourly["weather_code"][j] for j in idx]
            worst = max(codes, key=lambda c: (c or 0))
            parts.append(
                f"{part}: {_code(worst)}, {round(min(temps))}-{round(max(temps))}°C "
                f"(feels {round(min(feels))}-{round(max(feels))}), rain chance {rain}%"
            )
        if parts:
            line += "\n  " + "; ".join(parts)
        out.append(line)
    return "\n".join(out) or f"No forecast data for {label}."


async def report(db: AsyncSession, tz: str, days: int = 1) -> str:
    """The forecast for the saved place, or a note on why there is none. Never raises."""
    place = await get_place(db)
    if place is None:
        return "Weather: no place saved yet. Ask which town they're in and save it with update_settings (weather_place)."
    label, lat, lon = place
    try:
        return describe(await forecast(lat, lon, tz, days), label)
    except WeatherError as exc:
        log.warning("weather: %s", exc)
        return f"Weather for {label}: could not be fetched right now."
    except Exception:
        log.exception("weather report failed")
        return f"Weather for {label}: could not be fetched right now."
