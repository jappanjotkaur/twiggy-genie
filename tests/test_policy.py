import pytest

from app.agent.policy import SessionConstraints, ambiguity_hint, is_affirmative, is_negative


@pytest.mark.parametrize("text", ["yes", "Yes!", "yes please", "ok go ahead", "haan", "haan kar do", "theek hai",
                                  "confirm", "place the order", "yep 👍"])
def test_affirmative(text):
    assert is_affirmative(text)


@pytest.mark.parametrize("text", ["yes but make it two", "no", "is it spicy?", "yes, swap the paneer",
                                  "what's the total", "yesterday's order"])
def test_not_affirmative(text):
    assert not is_affirmative(text)


def test_negative():
    assert is_negative("no")
    assert is_negative("nahi")
    assert not is_negative("no, make it two")


def test_constraints_from_intent_text():
    c = SessionConstraints()
    c.update_from("order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian")
    assert c.allergens == ["peanut"]
    assert c.diet == "veg"
    assert c.max_total == 300


def test_constraints_are_not_over_eager():
    c = SessionConstraints()
    c.update_from("add a veg manchurian and arrive within 60 minutes")
    assert c.diet is None and c.max_total is None
    c.update_from("jain food, gluten free")
    assert c.diet == "jain" and c.allergens == ["gluten"]
    c.update_from("I am allergic to soy")
    assert "soy" in c.allergens


def test_hinglish_budget():
    c = SessionConstraints()
    c.update_from("kuch meetha chahiye 150 ke andar")
    assert c.max_total == 150


def test_ambiguity_hint():
    assert ambiguity_hint("something nice", has_history=False, cart_empty=True)
    assert ambiguity_hint("make it two", has_history=False, cart_empty=True)
    assert ambiguity_hint("make it two", has_history=True, cart_empty=False) is None
    assert ambiguity_hint("chicken biryani for two", has_history=False, cart_empty=True) is None
