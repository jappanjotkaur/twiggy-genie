"""Word list the browser uses to repair speech-recognition mistakes on dish and city names."""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo import CITY_CENTERS
from app.models import Dish, Restaurant

_cache: list[str] | None = None


def lexicon(s: Session) -> list[str]:
    global _cache
    if _cache is None:
        names = set()
        for name in s.scalars(select(Dish.name)):
            base = re.sub(r"\s*\((Combo|Large|Regular|Special)\)\s*$", "", name)
            names.add(base)
        for name in s.scalars(select(Restaurant.name)):
            names.add(name)
        names.update(CITY_CENTERS)
        names.update([
            "paneer", "biryani", "dosa", "idli", "vada", "puri", "chaat", "thali", "khichdi",
            "manchurian", "noodles", "fried rice", "gulab jamun", "rasmalai", "jain", "vegetarian",
            "haan", "theek hai", "kar do", "chahiye", "meetha", "teekha", "bhook",
        ])
        _cache = sorted(names, key=len, reverse=True)
    return _cache
