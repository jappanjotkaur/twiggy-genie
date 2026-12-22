"""Load the Twiggy dataset into the database (idempotent: only seeds an empty catalogue)."""

import json

from sqlalchemy import func, insert, select

from app import config
from app.db import init_db, session_scope
from app.models import Dish, Restaurant


def seed() -> int:
    init_db()
    with session_scope() as s:
        if s.scalar(select(func.count()).select_from(Restaurant)):
            return 0
        restaurants = json.loads((config.DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
        dishes = json.loads((config.DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
        s.execute(insert(Restaurant), restaurants)
        s.execute(insert(Dish), dishes)
        return len(restaurants)


if __name__ == "__main__":
    n = seed()
    print(f"seeded {n} restaurants" if n else "already seeded")
