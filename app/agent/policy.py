"""Deterministic conversation policy for Genie: things we never leave to the LLM.

- Whether a user message is an explicit confirmation (only then may an order be placed).
- Constraints the user states in chat ("no peanuts", "I'm vegetarian", "under 300"), which are injected into
  every tool call so the server enforces them even if the model forgets.
- A cheap ambiguity check that nudges the model to ask one clarifying question.
"""

import re
from dataclasses import dataclass, field

from app.guardrails import normalize_allergen, stricter_diet

_YES = (
    r"y|ya|yes|yeah|yep|yup|yess+|sure|ok|okay|okk+|k|confirm|confirmed|go ahead|go for it|do it|place it|"
    r"place (the |my )?order|order it|book it|proceed|done|correct|looks good|perfect|"
    r"haan|haa|ha|han|haanji|haan ji|ji haan|ji|theek hai|thik hai|theek h|thik h|kar do|kardo|order kar do|"
    r"order karo|chalega|bilkul|done hai"
)
_AFFIRM_RE = re.compile(
    rf"^\s*(?:(?:{_YES})(?:[\s,!.]+(?:please|pls|plz|bhai|yaar|thanks|thank you|confirm|go ahead|place it|"
    rf"place the order|do it|{_YES}))*)\s*[!.👍]*\s*$",
    re.IGNORECASE,
)
_NEGATIVE_RE = re.compile(
    r"^\s*(no|nope|nah|cancel|stop|don'?t|do not|wait|hold on|nahi|nahin|mat karo|rehne do|abhi nahi)\b[\s!.]*$",
    re.IGNORECASE,
)


def is_affirmative(text: str) -> bool:
    return bool(_AFFIRM_RE.match(text.strip()))


def is_negative(text: str) -> bool:
    return bool(_NEGATIVE_RE.match(text.strip()))


_ALLERGEN_WORDS = (
    r"peanuts?|groundnuts?|tree[ -]?nuts?|nuts|dairy|milk|lactose|gluten|wheat|soy|soya|eggs?|shellfish|"
    r"prawns?|shrimps?|crabs?"
)
_ALLERGEN_PATTERNS = [
    re.compile(rf"\b(?:no|without|avoid|skip|exclude|not|zero|allergic to|allergy to|intolerant to)\s+"
               rf"(?:any\s+|the\s+|a\s+)?({_ALLERGEN_WORDS})\b", re.IGNORECASE),
    re.compile(rf"\b({_ALLERGEN_WORDS})[- ]?(?:free|allergy|allergic)\b", re.IGNORECASE),
    re.compile(rf"\b({_ALLERGEN_WORDS})\s+(?:nahi|mat|nahin)\b", re.IGNORECASE),
]
_DIET_PATTERNS = [
    (re.compile(r"\bjain\b", re.IGNORECASE), "jain"),
    (re.compile(r"\beggetarian\b", re.IGNORECASE), "eggetarian"),
    # Only self-descriptions tighten the diet; naming a veg dish ("veg manchurian") must not.
    (re.compile(r"\b(?:i am|i'm|im|we are|we're|main|hum)\s+(?:a\s+|pure\s+|strictly\s+)*"
                r"(?:vegetarian|veg|veggie|shakahari)\b|\b(?:pure|only|strictly)\s+veg(?:etarian)?\b|"
                r"\bveg(?:etarian)?\s+only\b|\bvegetarian\s+(?:food|dinner|lunch|meal|breakfast|options?|thali)\b",
                re.IGNORECASE), "veg"),
]
_MONEY = r"(?:₹|rs\.?|inr|rupees)?\s*(\d{2,5})\b(?!\s*(?:min|mins|minute|minutes|hr|hrs|hour|hours|km)\b)" \
         r"(?:\s*(?:₹|rs\.?|rupees|bucks|inr))?"
_BUDGET_PATTERNS = [
    re.compile(rf"\b(?:under|below|within|less than|max(?:imum)?|upto|up to|not more than|budget(?: of| is)?)\s*{_MONEY}",
               re.IGNORECASE),
    re.compile(rf"{_MONEY}\s*(?:ke andar|tak|se kam|max)\b", re.IGNORECASE),
]


@dataclass
class SessionConstraints:
    allergens: list[str] = field(default_factory=list)
    diet: str | None = None
    max_total: int | None = None

    def update_from(self, text: str) -> list[str]:
        """Merge constraints stated in `text`. Returns human-readable notes for anything new."""
        notes: list[str] = []
        for pat in _ALLERGEN_PATTERNS:
            for m in pat.finditer(text):
                allergen = normalize_allergen(m.group(1).replace("-", " "))
                if allergen == "nuts":
                    allergen = "tree_nut"
                if allergen not in self.allergens:
                    self.allergens.append(allergen)
                    notes.append(f"avoid {allergen}")
        for pat, diet in _DIET_PATTERNS:
            if pat.search(text):
                tightened = stricter_diet(diet, self.diet)
                if tightened != self.diet:
                    self.diet = tightened
                    notes.append(f"diet {tightened}")
                break
        for pat in _BUDGET_PATTERNS:
            m = pat.search(text)
            if m:
                amount = int(m.group(1))
                if amount >= 50:
                    self.max_total = amount
                    notes.append(f"max total ₹{amount}")
                break
        return notes

    def as_text(self) -> str:
        parts = []
        if self.diet:
            parts.append(f"diet={self.diet}")
        if self.allergens:
            parts.append(f"avoid={','.join(self.allergens)}")
        if self.max_total:
            parts.append(f"max_total=₹{self.max_total}")
        return "; ".join(parts) or "none"


_FOOD_SIGNAL = re.compile(
    r"\b(biryani|dosa|idli|vada|paneer|chicken|mutton|fish|prawn|crab|egg|rice|noodles?|manchurian|chinese|"
    r"south indian|north indian|street food|chaat|pav|bhaji|puri|thali|dessert|sweet|gulab|rasmalai|brownie|"
    r"custard|salad|healthy|khichdi|upma|paratha|roll|dal|curry|seafood|spicy|veg|jain|lunch|dinner|breakfast|"
    r"snack|meal|food|order|usual|hungry|bhook|bhookh|khana|khaana|chahiye|chahie|meetha|teekha|tikha|"
    r"nashta|nashta|kuch|anything|surprise|cheap|budget|under|\d{2,4})\b",
    re.IGNORECASE,
)
_REFERENCE = re.compile(r"\b(it|that|this|them|those|same|again|two|2|three|3|another|more|less|swap|remove)\b",
                        re.IGNORECASE)


def ambiguity_hint(text: str, has_history: bool, cart_empty: bool) -> str | None:
    """Return a hint for the model when the request can't be acted on safely without one question."""
    if not has_history and cart_empty and _REFERENCE.search(text) and not _FOOD_SIGNAL.search(
            re.sub(_REFERENCE, "", text)):
        return ("The user refers to something ('it', 'two', 'same'...) but there is no earlier dish and the cart "
                "is empty. Ask one short clarifying question about what they want; do not call tools.")
    if not _FOOD_SIGNAL.search(text) and len(text.split()) <= 6 and not has_history:
        return ("The request has no dish, cuisine, or meal signal. Ask exactly one short clarifying question "
                "(e.g. cuisine or dish preference), offering 2-3 concrete options. Do not call tools yet.")
    return None
