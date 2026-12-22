"""Genie's code-level rules, exercised with a scripted fake LLM against the real MCP server."""

import json

import anyio
import httpx

from app.agent.genie import Conversation, Genie
from app.agent.llm import Completion, Usage


class ScriptedLLM:
    """Returns pre-baked completions in order; records the messages it was shown."""

    def __init__(self, script):
        self.script = list(script)
        self.seen: list[list[dict]] = []

    async def stream(self, messages, tools):
        self.seen.append(messages)
        content, calls = self.script.pop(0) if self.script else ("ok", [])
        comp = Completion(content=content, usage=Usage(prompt_tokens=10, completion_tokens=5, calls=1))
        comp.tool_calls = [{"id": f"c{i}", "name": n, "arguments": json.dumps(a)} for i, (n, a) in enumerate(calls)]
        if content:
            yield "text", content
        yield "done", comp


async def _turn(genie, conv, text):
    return [ev async for ev in genie.run_turn(conv, text)]


def _orders(base_url, token):
    return httpx.get(f"{base_url}/api/orders", headers={"Authorization": f"Bearer {token}"}).json()


def test_model_cannot_place_orders_and_yes_is_required(base_url, make_user):
    token = make_user(diet="nonveg", city="Bengaluru")
    llm = ScriptedLLM([
        ("", [("add_to_cart", {"dish_id": "D0001"}), ("place_order", {"confirmation_id": "cnf_x"})]),
        ("", [("preview_order", {})]),
        ("Here's your order. Reply yes to place it.", []),
    ])
    genie = Genie(token, llm=llm, mcp_url=f"{base_url}/mcp")
    conv = Conversation(id="t1", user_id=0)

    events = anyio.run(_turn, genie, conv, "one mysore masala dosa from R001")
    blocked = [e for e in events if e["type"] == "tool_result" and e["name"] == "place_order"]
    assert blocked and not blocked[0]["ok"]
    assert any(e["type"] == "preview" for e in events)
    assert "confirmation_id" not in next(e for e in events if e["type"] == "preview")["preview"]
    assert conv.pending.confirmation_id not in json.dumps(conv.messages)  # the model never sees the real id
    assert _orders(base_url, token) == []

    events = anyio.run(_turn, genie, conv, "yes")
    assert any(e["type"] == "order" for e in events)
    assert len(_orders(base_url, token)) == 1


def test_high_value_needs_two_yeses(base_url, make_user):
    token = make_user(diet="veg", city="Hyderabad", budget=400)
    search = httpx.get(f"{base_url}/api/restaurants", params={"q": "paneer biryani"},
                       headers={"Authorization": f"Bearer {token}"}).json()
    dish = search["restaurants"][0]["matching_dishes"][0]
    qty = 2000 // dish["price"] + 1
    llm = ScriptedLLM([("", [("add_to_cart", {"dish_id": dish["id"], "quantity": qty})]),
                       ("", [("preview_order", {})]), ("Reply yes to confirm.", [])])
    genie = Genie(token, llm=llm, mcp_url=f"{base_url}/mcp")
    conv = Conversation(id="t2", user_id=0)
    anyio.run(_turn, genie, conv, f"order {qty} paneer biryanis for the office")
    events = anyio.run(_turn, genie, conv, "yes")
    assert any(e["type"] == "confirm_again" for e in events)
    assert _orders(base_url, token) == []
    anyio.run(_turn, genie, conv, "yes")
    assert len(_orders(base_url, token)) == 1


def test_stated_constraints_are_injected_into_tool_calls(base_url, make_user):
    token = make_user(diet="nonveg", city="Bengaluru")
    llm = ScriptedLLM([("", [("search_restaurants", {"query": "dosa"})]), ("Found some.", [])])
    genie = Genie(token, llm=llm, mcp_url=f"{base_url}/mcp")
    conv = Conversation(id="t3", user_id=0)
    events = anyio.run(_turn, genie, conv, "dosa under 200, no peanuts, I am vegetarian")
    call = next(e for e in events if e["type"] == "tool_call")
    assert call["args"]["avoid_allergens"] == ["peanut"]
    assert call["args"]["diet"] == "veg"
    assert call["args"]["max_price"] == 200


def test_cart_change_after_preview_drops_pending(base_url, make_user):
    token = make_user(diet="nonveg", city="Bengaluru")
    llm = ScriptedLLM([("", [("add_to_cart", {"dish_id": "D0001"})]), ("", [("preview_order", {})]),
                       ("Reply yes.", []),
                       ("", [("update_cart_item", {"dish_id": "D0001", "quantity": 2})]), ("Updated. Want a preview?", [])])
    genie = Genie(token, llm=llm, mcp_url=f"{base_url}/mcp")
    conv = Conversation(id="t4", user_id=0)
    anyio.run(_turn, genie, conv, "a dosa from R001")
    assert conv.pending is not None
    anyio.run(_turn, genie, conv, "make it two")
    assert conv.pending is None
    anyio.run(_turn, genie, conv, "yes")  # no pending preview: goes to the model, does not order
    assert _orders(base_url, token) == []
