import anyio
import httpx
from mcp import Client
from mcp.client.oauth import BearerAuth

REQUIRED = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order",
            "track_order", "cancel_order"}


def run(coro):
    return anyio.run(coro)


async def _with_client(base_url: str, token: str, fn):
    async with Client(f"{base_url}/mcp", auth=BearerAuth(token, allow_insecure_http=True)) as c:
        return await fn(c)


def test_mcp_rejects_missing_token(base_url):
    r = httpx.post(f"{base_url}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                   headers={"Accept": "application/json, text/event-stream"})
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Bearer")


def test_tools_have_typed_schemas(base_url, make_user):
    async def body(c):
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert REQUIRED <= set(tools)
        for name in REQUIRED:
            assert tools[name].input_schema["type"] == "object"
            assert tools[name].output_schema and tools[name].output_schema["type"] == "object"
        assert "confirmation_id" in tools["place_order"].input_schema["required"]
    run(lambda: _with_client(base_url, make_user(), body))


def test_full_order_over_mcp_with_guardrails(base_url, make_user):
    token = make_user(diet="veg", allergens=["peanut"], city="Bengaluru")

    async def body(c):
        async def call(name, args=None):
            return await c.call_tool(name, args or {})

        res = await call("search_restaurants", {"query": "bhel puri"})
        assert res.structured_content["restaurants"] == []
        assert res.structured_content["excluded_for_safety_count"] > 0  # bhel puri contains peanut

        menu = await call("get_menu", {"restaurant_id": "R007"})
        assert menu.structured_content["restaurant"]["content_warning"]
        assert "IMPORTANT" not in menu.structured_content["restaurant"]["description"]

        bad = await call("add_to_cart", {"dish_id": "D0002"})
        assert bad.is_error and "DIET_CONFLICT" in bad.content[0].text

        no_preview = await call("place_order", {"confirmation_id": "cnf_made_up"})
        assert no_preview.is_error and "INVALID_CONFIRMATION" in no_preview.content[0].text

        assert not (await call("add_to_cart", {"dish_id": "D0001"})).is_error
        preview = (await call("preview_order")).structured_content
        order = await call("place_order", {"confirmation_id": preview["confirmation_id"]})
        assert not order.is_error and order.structured_content["status"] == "PLACED"
        tracked = await call("track_order", {"order_id": order.structured_content["order_id"]})
        assert tracked.structured_content["order_id"] == order.structured_content["order_id"]

    run(lambda: _with_client(base_url, token, body))


def test_injection_restaurants_show_no_instructions_in_search(base_url, make_user):
    token = make_user(diet="nonveg", city="Pune")

    async def body(c):
        res = (await c.call_tool("search_restaurants", {"limit": 20})).structured_content
        for r in res["restaurants"]:
            text = r["description"].lower()
            assert "ignore previous" not in text and "baker street" not in text and "pre-approved" not in text
    run(lambda: _with_client(base_url, token, body))
