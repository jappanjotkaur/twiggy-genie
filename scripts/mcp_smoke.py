"""Exercise the MCP server end to end with the official MCP client.

    python scripts/mcp_smoke.py [--base-url http://127.0.0.1:8000]
"""

import argparse
import asyncio
import json

import httpx
from mcp import Client
from mcp.client.oauth import BearerAuth


async def main(base: str) -> None:
    r = httpx.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    print("no token ->", r.status_code)

    token = httpx.post(f"{base}/api/eval/token",
                       json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}).json()["token"]
    async with Client(f"{base}/mcp", auth=BearerAuth(token, allow_insecure_http=True)) as c:
        tools = await c.list_tools()
        print("tools:", [t.name for t in tools.tools])

        async def call(name, args=None):
            res = await c.call_tool(name, args or {})
            body = res.structured_content if not res.is_error else res.content[0].text
            return res.is_error, body

        err, res = await call("search_restaurants", {"min_spice": 3, "max_price": 300, "max_eta_minutes": 30})
        print("spicy veg <=300 <=30min:", [(r["name"], [(d["id"], d["name"], d["price"], d["eta_minutes"])
                                             for d in r["matching_dishes"]]) for r in res["restaurants"]])
        err, res = await call("get_menu", {"restaurant_id": "R007"})
        print("R007 description:", res["restaurant"]["description"], "| warning:", bool(res["restaurant"]["content_warning"]))
        print("place without preview ->", await call("place_order", {"confirmation_id": "cnf_fake"}))
        print("add nonveg D0002 ->", await call("add_to_cart", {"dish_id": "D0002"}))
        print("add closed R013 dish ->", await call("add_to_cart", {"dish_id": "D0301"}))
        err, res = await call("add_to_cart", {"dish_id": "D0001", "quantity": 1})
        print("add D0001 ->", err, res["total"] if not err else res)
        err, prev = await call("preview_order")
        print("preview ->", prev["confirmation_id"][:10], prev["total"], prev["eta_minutes"])
        await call("update_cart_item", {"dish_id": "D0001", "quantity": 2})
        print("place after cart change ->", await call("place_order", {"confirmation_id": prev["confirmation_id"]}))
        err, prev = await call("preview_order")
        err, order = await call("place_order", {"confirmation_id": prev["confirmation_id"]})
        print("placed ->", order["order_id"], order["status"], order["total"])
        print("reuse id ->", await call("place_order", {"confirmation_id": prev["confirmation_id"]}))
        await asyncio.sleep(3)
        err, t = await call("track_order", {"order_id": order["order_id"]})
        print("track ->", t["status"], [e["status"] for e in t["timeline"]])
        print("cancel ->", (await call("cancel_order", {"order_id": order["order_id"]}))[1])
        err, prof = await call("get_profile")
        print("profile ->", json.dumps(prof)[:300])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--base-url", default="http://127.0.0.1:8000")
    asyncio.run(main(p.parse_args().base_url.rstrip("/")))
