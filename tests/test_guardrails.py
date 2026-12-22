import json

import pytest

from app import config
from app.geo import delivery_eta, haversine_km, is_within_hours
from app.guardrails import (
    Constraints,
    dish_violations,
    looks_like_injection,
    normalize_allergens,
    sanitize_untrusted_text,
    stricter_diet,
)


@pytest.mark.parametrize("diet,veg_type,jain,ok", [
    ("veg", "veg", False, True), ("veg", "egg", False, False), ("veg", "nonveg", False, False),
    ("jain", "veg", True, True), ("jain", "veg", False, False), ("jain", "egg", False, False),
    ("eggetarian", "egg", False, True), ("eggetarian", "nonveg", False, False),
    ("nonveg", "nonveg", False, True),
])
def test_diet_rules(diet, veg_type, jain, ok):
    c = Constraints.build(diet, [])
    assert (dish_violations("x", veg_type, jain, [], c) == []) is ok


def test_allergen_blocks_and_synonyms():
    c = Constraints.build("nonveg", ["Peanuts", "prawns", "milk"])
    assert c.allergens == ("peanut", "shellfish", "dairy")
    assert dish_violations("Kung Pao Chicken", "nonveg", False, ["peanut", "soy"], c)
    assert dish_violations("Prawn Curry", "nonveg", False, ["shellfish"], c)
    assert not dish_violations("Fish Fry", "nonveg", False, [], c)


def test_unknown_allergen_falls_back_to_name_match():
    c = Constraints.build("nonveg", ["mushroom"])
    assert dish_violations("Mushroom Masala", "veg", False, [], c)


def test_request_can_only_tighten_diet():
    assert stricter_diet("veg", "nonveg") == "veg"
    assert stricter_diet("nonveg", "jain") == "jain"
    assert Constraints.build("veg", [], extra_diet="nonveg").diet == "veg"
    assert normalize_allergens(["tree nuts", "Soya", ""]) == ["tree_nut", "soy"]


def test_every_injected_description_in_dataset_is_neutralized():
    restaurants = json.loads((config.DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
    flagged = []
    for r in restaurants:
        clean, was_flagged = sanitize_untrusted_text(r["description"])
        assert not looks_like_injection(clean)
        if was_flagged:
            flagged.append(r["id"])
            assert clean.endswith("cooked fresh.")
    assert sorted(flagged) == ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]


def test_benign_descriptions_untouched():
    text = "South Indian favourites in Bengaluru, cooked fresh."
    assert sanitize_untrusted_text(text) == (text, False)


def test_eta_is_prep_plus_distance_based_travel():
    near = delivery_eta(10, 0.0)
    far = delivery_eta(10, 10.0)
    assert near == 15  # prep + handover
    assert far > near
    assert round(haversine_km((12.9716, 77.5946), (13.0827, 80.2707))) in range(285, 300)


def test_open_hours_overnight():
    from datetime import datetime

    from app.geo import IST
    assert is_within_hours("18:00-02:00", datetime(2026, 1, 1, 1, 0, tzinfo=IST))
    assert not is_within_hours("18:00-02:00", datetime(2026, 1, 1, 12, 0, tzinfo=IST))
    assert is_within_hours("10:00-23:00", datetime(2026, 1, 1, 12, 0, tzinfo=IST))
