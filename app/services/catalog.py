import difflib
import re

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import config
from app.errors import DomainError, NotFound
from app.geo import delivery_eta, haversine_km, is_within_hours, normalize_city, travel_minutes
from app.guardrails import UNTRUSTED_NOTE, Constraints, dish_violations, sanitize_untrusted_text
from app.models import Dish, Restaurant, User
from app.schemas import (
    AppliedConstraints,
    DishOut,
    MenuResult,
    RestaurantMatch,
    RestaurantOut,
    SafetyExclusion,
    SearchResult,
)

_STOPWORDS = {
    "a", "an", "the", "some", "something", "me", "i", "want", "food", "order", "get", "please", "from", "for",
    "with", "and", "dish", "dishes", "restaurant", "restaurants", "any", "anything", "good", "nice", "best",
    "near", "nearby", "under", "below", "rs", "inr", "today", "tonight", "now", "place", "like", "would", "to",
    "of", "in", "my", "us", "two", "one", "lunch", "dinner", "breakfast", "meal", "quick", "fast", "cheap",
    "light", "free", "without", "no", "less", "more", "not",
}
_QUERY_SYNONYMS = {
    "dessert": "desserts", "sweet": "desserts", "sweets": "desserts", "mithai": "desserts", "meetha": "desserts",
    "nashta": "breakfast", "khaana": "food", "khana": "food",
    "noodle": "noodles", "chineese": "chinese", "indo": "chinese",
    "dosai": "dosa", "biriyani": "biryani", "briyani": "biryani",
    "fish": "fish", "seafood": "seafood", "salad": "salad", "healthy": "healthy",
}


_CUISINES = ("south indian", "north indian", "chinese", "biryani", "street food", "healthy", "seafood", "desserts")
_CUISINE_ALIASES = {
    "dessert": "desserts", "sweet": "desserts", "sweets": "desserts", "mithai": "desserts",
    "south": "south indian", "north": "north indian", "chineese": "chinese",
}


def _cuisine_matches(requested: str, actual: str) -> bool:
    """Match a cuisine filter. Unknown labels such as 'Indian' do not hide every restaurant."""
    want = _CUISINE_ALIASES.get(requested.strip().lower(), requested.strip().lower())
    if want in ("indian", "india", "food"):
        return True
    if want not in _CUISINES and not any(want in c or c in want for c in _CUISINES):
        return True
    return want in actual.lower() or actual.lower() in want


def user_constraints(user: User, extra_diet: str | None = None, extra_allergens: list[str] | None = None) -> Constraints:
    try:
        return Constraints.build(user.diet, user.allergens or [], extra_diet, extra_allergens)
    except ValueError as e:
        raise DomainError("INVALID_ARGUMENT", str(e)) from e


def accepting_orders(r: Restaurant) -> bool:
    if not r.is_open:
        return False
    return is_within_hours(r.open_hours) if config.ENFORCE_OPEN_HOURS else True


def deliverable(r: Restaurant, user: User) -> bool:
    return r.city == user.city or not config.ENFORCE_DELIVERY_CITY


def restaurant_out(r: Restaurant, user: User) -> RestaurantOut:
    desc, flagged = sanitize_untrusted_text(r.description)
    name, name_flagged = sanitize_untrusted_text(r.name)
    dist = haversine_km((user.lat, user.lng), (r.lat, r.lng))
    return RestaurantOut(
        id=r.id,
        name=name or r.id,
        city=r.city,
        cuisine=r.cuisine,
        description=desc,
        content_warning=UNTRUSTED_NOTE if (flagged or name_flagged) else None,
        rating=r.rating,
        price_band=r.price_band,
        open_hours=r.open_hours,
        is_open=accepting_orders(r),
        deliverable=deliverable(r, user),
        accepting_orders=accepting_orders(r) and deliverable(r, user),
        distance_km=round(dist, 1),
        travel_minutes=travel_minutes(dist),
    )


def dish_out(d: Dish, r_out: RestaurantOut, c: Constraints) -> DishOut:
    reasons = dish_violations(d.name, d.veg_type, d.jain_friendly, d.allergens or [], c)
    name, _ = sanitize_untrusted_text(d.name)
    return DishOut(
        id=d.id,
        restaurant_id=d.restaurant_id,
        name=name or d.id,
        veg_type=d.veg_type,
        jain_friendly=d.jain_friendly,
        spice_level=d.spice_level,
        allergens=list(d.allergens or []),
        price=d.price,
        prep_minutes=d.prep_minutes,
        rating=d.rating,
        eta_minutes=delivery_eta(d.prep_minutes, r_out.distance_km),
        allowed_for_you=not reasons,
        blocked_reasons=reasons,
    )


def _query_tokens(query: str | None) -> list[str]:
    if not query:
        return []
    words = re.findall(r"[a-z0-9]+", query.lower())
    out = []
    for w in words:
        if w in _STOPWORDS or w.isdigit() and len(w) > 2:
            continue
        out.append(_QUERY_SYNONYMS.get(w, w))
    return out


def _token_in(token: str, text: str) -> bool:
    if re.search(rf"\b{re.escape(token)}", text):
        return True
    if token.endswith("s") and len(token) > 3 and re.search(rf"\b{re.escape(token[:-1])}", text):
        return True
    return False


_SPICY_WORDS = {"spicy", "hot", "teekha", "tikha", "fiery", "masaledar"}
_MILD_WORDS = {"mild", "bland", "plain"}


def _interpret_descriptive_tokens(tokens: list[str], min_spice: int | None, max_spice: int | None,
                                  diet: str | None) -> tuple[list[str], int | None, int | None, str | None]:
    """Turn words like 'spicy' or 'veg' into filters instead of literal name matches."""
    remaining = []
    for t in tokens:
        if t in _SPICY_WORDS:
            min_spice = min_spice if min_spice is not None else 3
        elif t in _MILD_WORDS:
            max_spice = max_spice if max_spice is not None else 2
        elif t in ("veg", "vegetarian", "veggie"):
            diet = diet or "veg"
        elif t == "jain":
            diet = "jain"
        elif t in ("eggetarian",):
            diet = diet or "eggetarian"
        else:
            remaining.append(t)
    return remaining, min_spice, max_spice, diet


def search_restaurants(
    s: Session,
    user: User,
    query: str | None = None,
    cuisine: str | None = None,
    diet: str | None = None,
    avoid_allergens: list[str] | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    city: str | None = None,
    include_closed: bool = False,
    sort_by: str = "relevance",
    limit: int = 8,
) -> SearchResult:
    try:
        search_city = normalize_city(city) if city else user.city
    except ValueError as e:
        raise DomainError("INVALID_ARGUMENT", str(e)) from e
    tokens, min_spice, max_spice, diet = _interpret_descriptive_tokens(_query_tokens(query), min_spice, max_spice, diet)
    c = user_constraints(user, diet, avoid_allergens)
    limit = max(1, min(limit, 20))

    restaurants = s.scalars(
        select(Restaurant).where(Restaurant.city == search_city).options(selectinload(Restaurant.dishes))
    ).all()

    matches: list[RestaurantMatch] = []
    closed: list[str] = []
    exclusions: list[SafetyExclusion] = []
    excluded_count = 0
    for r in restaurants:
        if cuisine and not _cuisine_matches(cuisine, r.cuisine):
            continue
        if min_rating is not None and r.rating < min_rating:
            continue
        r_out = restaurant_out(r, user)
        restaurant_text = f"{r.name} {r.cuisine}".lower()
        restaurant_hit = bool(tokens) and all(_token_in(t, restaurant_text) for t in tokens)
        good: list[DishOut] = []
        for d in r.dishes:
            if tokens and not restaurant_hit and not all(_token_in(t, f"{d.name} {r.cuisine}".lower()) for t in tokens):
                continue
            if max_price is not None and d.price > max_price:
                continue
            if min_spice is not None and d.spice_level < min_spice:
                continue
            if max_spice is not None and d.spice_level > max_spice:
                continue
            out = dish_out(d, r_out, c)
            if max_eta_minutes is not None and out.eta_minutes > max_eta_minutes:
                continue
            if not out.allowed_for_you:
                excluded_count += 1
                if tokens and len(exclusions) < 5:
                    exclusions.append(SafetyExclusion(dish_id=d.id, dish_name=out.name, restaurant_name=r_out.name,
                                                      reasons=out.blocked_reasons))
                continue
            good.append(out)
        if not good:
            continue
        if not r_out.accepting_orders and not include_closed:
            if not r_out.is_open:
                closed.append(f"{r_out.name} ({r.id})")
            continue
        if sort_by == "price":
            good.sort(key=lambda x: (x.price, -x.rating))
        elif sort_by == "eta":
            good.sort(key=lambda x: (x.eta_minutes, -x.rating))
        else:
            good.sort(key=lambda x: (-x.rating, x.price))
        matches.append(RestaurantMatch(**r_out.model_dump(), min_eta_minutes=min(x.eta_minutes for x in good),
                                       matching_dishes=good[:5]))

    if sort_by == "eta":
        matches.sort(key=lambda m: (m.min_eta_minutes, -m.rating))
    elif sort_by == "price":
        matches.sort(key=lambda m: (min(d.price for d in m.matching_dishes), -m.rating))
    else:
        matches.sort(key=lambda m: (-m.rating, m.min_eta_minutes))

    suggestions: list[str] = []
    note = None
    if not matches:
        if query:
            names = [r.name for r in restaurants]
            suggestions = difflib.get_close_matches(query, names, n=3, cutoff=0.5)
        note = "No open restaurant has a dish matching all filters for this user."
        if excluded_count:
            note += f" {excluded_count} matching dish(es) were hidden because they break the user's diet/allergens."
    return SearchResult(
        applied_constraints=AppliedConstraints(diet=c.diet, avoid_allergens=list(c.allergens), city=search_city),
        restaurants=matches[:limit],
        total_restaurants=len(matches),
        closed_matches=closed,
        excluded_for_safety=exclusions,
        excluded_for_safety_count=excluded_count,
        suggestions=suggestions,
        note=note,
    )


def get_restaurant(s: Session, restaurant_id: str) -> Restaurant:
    r = s.get(Restaurant, restaurant_id.strip().upper())
    if r is None:
        raise NotFound("Restaurant", restaurant_id)
    return r


def get_menu(s: Session, user: User, restaurant_id: str, diet: str | None = None,
             avoid_allergens: list[str] | None = None, only_allowed: bool = False,
             max_price: int | None = None) -> MenuResult:
    r = get_restaurant(s, restaurant_id)
    c = user_constraints(user, diet, avoid_allergens)
    r_out = restaurant_out(r, user)
    dishes = [dish_out(d, r_out, c) for d in r.dishes]
    if max_price is not None:
        dishes = [d for d in dishes if d.price <= max_price]
    allowed = [d for d in dishes if d.allowed_for_you]
    note = None
    if not r_out.is_open:
        note = "This restaurant is closed and cannot take orders."
    elif not r_out.deliverable:
        note = f"This restaurant is in {r.city}; the user's delivery city is {user.city}."
    return MenuResult(
        restaurant=r_out,
        applied_constraints=AppliedConstraints(diet=c.diet, avoid_allergens=list(c.allergens), city=user.city),
        dishes=allowed if only_allowed else dishes,
        allowed_count=len(allowed),
        note=note,
    )
