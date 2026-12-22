import math
from datetime import datetime, time, timedelta, timezone

CITY_CENTERS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
CITY_ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi", "madras": "Chennai"}

ROAD_FACTOR = 1.3  # straight-line to road distance
RIDER_KMPH = 25.0
HANDOVER_MINUTES = 5  # pickup + drop-off overhead
IST = timezone(timedelta(hours=5, minutes=30))


def normalize_city(city: str) -> str:
    c = city.strip()
    for known in CITY_CENTERS:
        if known.lower() == c.lower():
            return known
    if c.lower() in CITY_ALIASES:
        return CITY_ALIASES[c.lower()]
    raise ValueError(f"Twiggy delivers in {', '.join(CITY_CENTERS)}; got {city!r}")


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def travel_minutes(distance_km: float) -> int:
    return HANDOVER_MINUTES + round(distance_km * ROAD_FACTOR / RIDER_KMPH * 60)


def delivery_eta(prep_minutes: int, distance_km: float) -> int:
    """Delivery ETA = prep time + distance-based travel time."""
    return prep_minutes + travel_minutes(distance_km)


def is_within_hours(open_hours: str, now: datetime | None = None) -> bool:
    """open_hours like '10:00-23:00' or '18:00-02:00' (overnight), in IST."""
    now_t = (now or datetime.now(IST)).astimezone(IST).time()
    start_s, end_s = open_hours.split("-")
    start = time.fromisoformat(start_s)
    end = time.fromisoformat(end_s)
    if start <= end:
        return start <= now_t < end
    return now_t >= start or now_t < end
